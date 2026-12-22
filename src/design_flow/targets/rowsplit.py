"""FactorFlow target: the row-split pipe family on the Alveo U55C (rsp80, rsn, rsl, rso, s2n1).

    python FactorFlow/main_cli.py --target src/design_flow/targets/rowsplit.py \\
        --layer 128,128,28,28,3,3 --precision fp32 --board alveo-u55c \\
        --objective efficiency --out DIR          # or --objective time

FactorFlow writes ff_arch.json (schema ff-arch/1, spec() below; README.md documents it):
every module instance, its parameters, loop nests, FIFOs, AXI bundles, host buffers,
the accumulation order and the prediction, so that stage 2 has nothing left to decide;
and ff_choice.json (ff-choice/1), which stage 2 reads today.

The family's hardware (src/design_flow/rowsplit/, generated C through Bambu):

    afeed   one per ROW GROUP: loads the input channels its (chunk, tap) pairs need
            ONCE into an on-chip buffer (one 512-bit word = 16 channels of a pixel),
            over `masters_per_afeed` AXI masters in rounds of `line` beats, then
            streams two positions per 1024-bit FIFO word for every pass
    wfeed   `p_w` weight feeders, each its own AXI master and host buffer; feeder f
            feeds the G/p_w row groups f*G/p_w .. (f+1)*G/p_w - 1: per pass, 16 weights
            of every column of each of its groups (p_w divides G)
    grp     one per row group: `cols` columns x 16 lanes of multiply-accumulate
            units; each column reduces its 16 lanes with an adder tree; output in
            blocks of `block_W` positions -> (W + 3) cycles per block per pass, (W + 1)
            with the nd block control (grp_ctrl, 2026-12-17)
    drain   one per column: sums the G group partials of a pass (balanced tree in
            group order) and accumulates every pass of an output-channel group in
            BRAM, then writes the outputs (during the last pass with stream_last)
    merge, writer   cols -> 1 FIFO -> one AXI master

A POINT of the space is (groups G, cols, block_W, line, wline, masters_per_afeed,
p_w, stream_last, pe, clock_mhz, precision, link_bits, grp_ctrl, linear, wline_count, reduce). link_bits is
the width of every grp -> drain partial-sum link (user decision 2026-12-15): 0 = one 32 x W-bit beat
a block, every build before then; 128 = W/4 words of 128 bits a block, so the G x cols all-to-all
links take a quarter of the wires (or less) at a measured cost in cycles (LINK_* below); 160 = 5
floats a word, for the linear layout's W 10 / 50 blocks. The 2026-12-17 integration of the three
512-ch prototypes (/scratch/dguarnizo/polar_512, F267) added: grp_ctrl (the grp's block control,
nested W+3 / nd W+1 cycles a block), linear (positions in row-major order two a word across rows,
so a 7x7 pass is 50 slots, not the padded 8x8 grid's 64) and wline_count (the weight line cache's
line_count, 4 or 1 = the line in registers, 0 RAMB36); a point without one of them is that
parameter's default (KNOB_DEFAULTS: nested, grid, 4), which is every earlier build, byte for byte.
reduce (2026-12-18) is how the G group partials meet: 'drain' (every grp -> every drain, the drain's tree; every
build before) or 'chain' (gen_grp --chain: group g adds the running sum of groups 0..g-1 it receives from group
g-1 at its tree root and forwards it; only the last group reaches the drains, which have one input). Its cost
and its limits are the CHAIN_* constants (module tests + composed fixtures); the golden follows the chain's
left fold in group order (host_data --reduce chain).
Weight double buffering is NOT in the space: no pop inside the position loop hides the load on
Bambu 2024.10 (padw), and the one-wide-word-a-pass form needs a 4096-bit FIFO never synthesised.
The reduction is split into
(16-channel chunk, filter tap) PAIRS, (C/16)*R*S of them, ppg = pairs/G per group and
output-channel group. The G groups split the reduction PER DIMENSION, (cg, rg, sg) with
cg*rg*sg = G (rows_split(): chunks first), and the pairs each group runs are what the
mapping's levels say (_groups(): SARows the inner digit, ABuf the outer one and the pass
order), so `group_pairs` and the mapping cannot disagree. Output channels go across the
columns, M/cols output-channel groups one after the other.

LEGALITY: legal() refuses every point the generators cannot build (each rule names the
generator check it mirrors): block_W % 8 and P_hw*Q_hw % block_W, stream_last
only at block_W = 16, p_w | G, masters 1 or 2, C % 16, cols | M up to 16, batch, stride
and dilation 1 (the linear layout: any even W, stream_last only with one block a pass, Q even or
2Q <= 14), and every link width or knob value that was never generated and run in a composed
fixture (LINK_RUN, ND_FIXTURES, LINEAR_FIXTURES). The AXI bundle limit is the board's
(fixed_limits, a budget): G x masters + p_w + 1 bundles.
P*Q % 16 and odd Q are not refused: the grid is PADDED (hw_layer, = stage 2's
host_data.hw_layer) and the padded positions are priced as computed work.

The loop nest FactorFlow maps (levels outermost first):
    DRAM    M / cols output-channel groups. Two read channels: the input loaders
            (every round STALLS the stream: the input is loaded before it starts)
            and the weight feeder (runs ahead into G FIFOs of 32 beats)
    ABuf    the afeeds' input buffers: the whole input, read from DRAM once; loops
            the ppg pairs of a group (C, R, S factors, chunk-major)
    Acc     the drains' accumulators: cols x P x Q partial sums; loops P, Q
    SACols  M: cols
    SARows  16 lanes x G groups: C: 16 x cg, R: rg, S: sg (cg*rg*sg = G): the
            inner digit of each reduction dimension; with ABuf's C, R, S they ARE
            `group_pairs` (_groups())
    regs, Compute   pass_t / (P*Q) cycles a position: one pass is
            max(blocks*(W+3) + cols + 1, afeed streaming time), blocks = ceil(PQ/W)
            (nd: blocks*(W+1) + cols + 3; measured 2026-12-16/17, GRP_PASS_*)

ROUTABILITY (2026-12-15; WHOLE-DESIGN basis 2026-12-22): every point's best SLR floorplan is priced
with floorplan.py's model (src/design_flow/rowsplit/floorplan.py RowSplitPrice: whole modules per
SLR plus the PLATFORM's own per-SLR footprint (shell, hmss_0 growing with the bundles in SLR0),
over the SLR's sites, per resource; the net WIRELENGTH each SLR has to route (floorplan.py
WIRE_*: hmss_0, the AXI bundles' HBM paths, owned 50% and 37% of SLR0's in the two failed builds measured);
every FIFO link and AXI bundle's wires across each SLR boundary plus the platform's SLLs; the module
sizes of floorplan_sizes()). A point whose best floorplan needs more than the ROUTED ENVELOPE (an
SLR's LUT <= 0.7116, DSP <= 0.5167, BRAM <= 0.6101 of its sites; wire <= 8.87 M CLB lengths;
<= 15,734 SLLs = 68.3% of a boundary; whole design) is tagged routing 'failed'. The envelope is the
largest ROUTED design's, NOT a measured failure threshold. Failed to route: the three 25-bundle 512-ch
builds p8g7c, p8g7c_fp2 (8 x 7) and p8g6c (8 x 6), priced 10.2..10.7 M CLB in SLR0 (g8c8n128, 19 bundles,
routed at 8.87 M with as many SLLs and, against p8g7c_fp2 and p8g6c, SLR0 LUT within 0.015); s2rs (SLR1 BRAM 78.9%); g8c8m2l2 (128-ch
8 x 8, 512-bit links, 18 bundles: SLR1 85.4% LUT; F260, F265).
Calibration: /scratch/dguarnizo/polar_route/calib/CALIBRATION.txt. Inside the envelope a
point is 'unproven' (necessary, not sufficient) unless its shape routed (ROUTED: BUILT plus g64ff,
FactorFlow's free 64-ch pick, card 3.2778 ms, F266), which is 'measured'. Stage 4 applies the
floorplan FactorFlow priced (floorplan.py's defaults: these sizes, this envelope, FF's assignment).

Cycles outside the levels (fixed_cycles): the output tail and XRT's launch and
completion. Clock: 100 MHz for every point (rso and s2n1 closed 10 ns on Bambu
2024.10 with the one-hot controller rewrite, F243); the evidence says 'unproven'
for every point that was never built at that clock, and 'failed' for Bambu's own fp
units, whose routed column reaches 95.6 MHz. Every 'measured' tag rests on Bambu
2024.10 builds (the flow's release) and evidence_basis() says so.

RELEASE (2026-11-18): a point is priced for the Bambu release it is built with (parameter
`release`, release()). The flow's release is Bambu 2024.10 (user decision 2026-11-18: "stick
with what works"), the only one the space offers. 2026.11 stays reachable by override
(--param release=2026.11, key suffix /b2026.11) and is tagged with its card evidence: the same
128-ch s2n1 ran 3.1672 ms built with 2024.10 and 8.6280 ms built with 2026.11 (F256), because
the 2026.11 grp runs its position loop UNPIPELINED, 7 cycles per 2 positions against 2024.10's
(W+3)/W a position (GRP_*_2611: Bambu's schedule report + FIFO-probed composed fixtures; the
model predicts the card to 0.4%, F257), and the 2026.11 kernel costs more LUT (*_2611
resources: the per-module synthesis of s2n1_b2611 and g8c8_b2611, anchored on the routed
s2n1_b2611). g8c8_b2611 FAILED placement and bounds the space in LUT for both releases
(FAILED_2611: a LUT count the device could not place is a bound whatever built it).

Every constant below names its measurement (F-numbers: the engineering log
close_verilong.md; ":N": src/design_flow/template_rowsplit.py
line N, the stage-1 template this target replaces, kept as the regression
reference). The cycle and resource model is /scratch/dguarnizo/polar_scope/feas/
feas.py (2026-11-13) restricted to the knobs the generator builds in this phase
(no input or weight double-buffering), with its verifier's finding fixed: a drain
with many inputs gets as many adders as it needs to keep up with the pass
(max(8, needed)), and the extra adders are priced.
"""
from __future__ import annotations

import functools
import itertools
import math
import os
import sys

_SRC = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from design_flow.boards import BOARDS, get_board as _get_board  # noqa: E402
from design_flow.rowsplit import flow as F_  # noqa: E402  (the position flow's word counts, the generators' own)

NAME = "row-split-pipe"
DEFAULT_BOARD = "alveo-u55c"
LANES = 16                     # channels of a row group: one 512-bit fp32 activation word

# The Bambu release a point is built with (its parameter "release"). The flow's is 2024.10
# (src/design_flow/rowsplit/bambu_target.py FLOW_RELEASE), the only value the space offers:
# every board run (rsp80, rsn, rsl, rso, s2n1, BUILT below) is a Bambu 2024.10 build. 2026.11
# is kept, NOT offered (FactorFlow: --param release=2026.11): its compute stage runs at a
# different speed (GRP_ITER_CYCLES_2611) and costs different LUT (*_2611 resources), and on the
# card it was 2.72x slower (RELEASE_CARD). Stage 2 builds either (bambu_target.RELEASES); the
# spec names the release and its device (BAMBU_BY_RELEASE).
RELEASE_2410 = "2024.10"
RELEASE_2611 = "2026.11"
RELEASE_FLOW = RELEASE_2410
RELEASES = (RELEASE_2410, RELEASE_2611)
# What each release did on the card (evidence "release"): F256, cert_s2b_1118_0955, 2026-11-18,
# hacc-u55c-01, one host binary, reset before every run, 5/5 byte-identical each.
RELEASE_CARD = {
    RELEASE_2410: ("Bambu 2024.10, the flow's release: every card run (rsp80, rsn, rsl, rso, s2n1); "
                   "s2n1 (128-ch) 3.1672 ms at 100 MHz on 2026-11-18, ties AutoSA 3.1780 (F256)"),
    RELEASE_2611: ("Bambu 2026.11, NOT the flow's release: s2n1_b2611 (128-ch) correct on the card "
                   "but 8.6280 ms at 100 MHz, 2.72x slower than the same design on 2024.10 (F256), "
                   "the grp position loop unpipelined (F257); routed 620,335 LUT, +28.6% (F255)"),
}


def release(p: dict) -> str:
    """The point's Bambu release; a point without one is the flow's (stage 2 builds it)."""
    return p.get("release", RELEASE_FLOW)


# ============================================================================ cycles
# Memory round on the card, fitted on two board points of one session (rsp80 352,112
# cycles at 80 MHz, rsl 335,370 at 70 MHz, cert_rs_1106_1810, F241), latency fixed in ns. :114
ROUND_LATENCY_NS = 263.5
# Input loader, cycles per round over the memory latency, cosim at mem delay 2/20/40
# (F235): 1 beat per master uncached, 2-beat bursts with the line-2 cache; line 4 the
# same cosims (2026-11-06). :107
LOADER_ROUND_OVER_L = {1: 2.0, 2: 9.01, 4: 17.0}
# Weight feeder: a round of `wline` beats costs tm + b*wline (core(): per_beat = b +
# tm/wline), b in the convention tm was fitted in, i.e. the loader's (tm + 2.0 a one-beat
# round, above). Measured on THIS design's wfeed in the composed fixture (Bambu 2026.11,
# Verilator, axi_mem LATENCY 21, 16 reads outstanding allowed) on R1 = 64,64,8,8,3,3
# 4g8c/W16/l1/m2/dump, weight-bound, 2,304 weight beats, both runs bit-exact 4096/4096
# (/scratch/dguarnizo/polar_c/wl/r1lw{1,4}/s2/fixture/axi.txt):
#   wline 1: 2,304 one-beat rounds by cycle 57,602 = 25.00 a round; the loader's own
#            one-beat rounds in the same runs: 50 by cycle 1,252 = 25.04. Equal, so the
#            wfeed round prices like the loader's: b = LOADER_ROUND_OVER_L[1] = 2.00.
#   wline 4: 576 four-beat bursts (ar = beats/4) by cycle 21,573 = 37.45 a round, 12.45
#            more than a one-beat round for 3 more beats: b = (2.00 + 12.45)/4 = 3.61.
# Fitted as round = a*LATENCY + c*wline the two runs give a = 0.993: one line in flight,
# the full latency paid per line. End to end 57,983 / 21,962 = 2.64x. Both runs pay ~4
# cycles over LATENCY a one-beat round where the model's loader pays 2.0 (axi_mem's
# handshakes, or a slower 2026.11 loader): that offset is why b is taken RELATIVE to the
# loader, not as round - LATENCY (which gives 4.00 / 4.11 and would wrongly make the card
# s2n1 point weight-bound). Was 3.06 / 3.11 (the dataflow template's wfeed cosim, designs
# B/A, :119). Longer lines are ASSUMED to cost line 4's (feas.py), so they are unproven.
# Bambu 2024.10 (the flow's release) gives the same two runs to 0.1%: 57,934 and 21,959 cycles
# (ffsim64/r17s/s2, polar_e/fx/r1lw4, 2026-11-18), so the constants stand for both releases.
# 2026-12-15 (wpath, /scratch/dguarnizo/polar_512/wpath): wline 2..64 MEASURED on Bambu 2024.10, which
# replaces both the wline-4 fit above and the "longer lines cost line 4's" assumption. The flow's wfeed
# (gen_small.py, the flow's Bambu flags) in Verilator against the composed fixture's own axi_mem
# (OUTSTANDING 16): ALONE with consumers that never stall (wfx/wfx.py, every beat checked, wfx/sweep.txt:
# wline 1, 2, 4, 8, 16, 32, 64 x latency 21, 43 x NB = 8, 16, 32 beats a pass, line_count 1, 2, 4; and
# 2026-12-16 wfx/sweep3.txt: latency 24, 60, 100 at wline 4..32, line_count 1 at wline 4, 8, 32) and in the
# composed fixture (bit-exact at latency 21 and 43, fx/summary.txt: 2g4c 32,32,4,4 wline 4/8/16/32 and
# 32,32,7,7 wline 4/16; 2g8c p_w 2 = two 1-output x 8-col feeders, wline 4/16), where the weight bundle's
# steady rate is the isolated feeder's to the cycle whenever the weights bind. EVERY run fits to the cycle:
#   wline 1 (no cache): a beat = L + 4 + 2/NB      (the loader's one-beat round, + the pass loop)
#   wline >= 2:         a line = L + 4 + wline * (3 + 2/NB)
# i.e. ONE line in flight (the full latency is paid per line: the latency-43 run is the latency-21 run
# + 22 cycles a line), then WFEED_HIT_CYCLES = 3 a beat served from the cache and WFEED_PASS_CYCLES = 2
# per pass of NB = (G / p_w) * cols beats (the feeder's loop); line_count changes nothing (a sequential
# stream reuses no line). In the loader's convention (fixture L + 4 <-> card tm + 2.0) a beat costs
#   per_beat = tm / wline + b,  b = 3 + 2/NB + 2/wline  (wline >= 2;  wline 1 keeps the card's 2.00)
# R1's feeder (NB 32) at wline 4: b = 3.5625 (was 3.61, from 2026.11's 37.45-cycle round); FactorFlow's
# 512-ch feeders (NB 8): wline 4 3.75, 8 3.50, 16 3.375, 32 3.3125 (8/16/32 were ASSUMED 3.61). Only
# the per-beat terms are fixture-measured: tm is the card fit above (ROUND_LATENCY_NS, on the loader),
# and a fixture has no HBM contention between the feeders' and the afeeds' masters.
WFEED_BEAT_CYCLES = {1: 2.00}           # wline 1: the card's (as the loader's one-beat round)
WFEED_HIT_CYCLES = 3.0                  # a beat served from the line cache (wline >= 2)
WFEED_PASS_CYCLES = 2.0                 # the feeder's pass loop, once per NB beats
WFEED_LINE_OVER_LOADER = 2.0            # a line's fixed cost = the loader's one-beat round (fixture L + 4)
WFEED_MAX_LINE = 32                     # the longest line priced (OOC); wline 64 (4 KB, the AXI burst limit)
                                        # runs in the fixture at the formula's cycles but is not synthesised
# Per pass the compute stage loads 16 weights of each column: 16 cycles for 8 columns
# (2 states a beat), folded with the tail in the one fit on rsp80. :100  -- the template's; since
# 2026-12-17 the 2024.10 model prices the pass head as MEASURED below (GRP_PASS_*).
WEIGHT_LOAD_CYCLES_PER_COL = 16.0 / 8
# Compute stage: (W + 3) cycles per W-position block per pass, cosim W=8 1.375 and
# W=16 1.1875 cycles a position (F228, F229). :95  -- Bambu 2024.10 (release "2024.10").
BLOCK_OVERHEAD = 3
# grp block control (point parameter grp_ctrl, gen_grp --ctrl; 2026-12-17 integration of
# /scratch/dguarnizo/polar_512/blk). Bambu 2024.10 gives every basic block >= 1 FSM state and never
# shares a FIFO op's state with its block's branch, so the nested loops pay 3 states a block (the
# inner loop's entry, the write, the block latch: a state probe on the composed fixture enters each
# once a block, 577 x at w16c4). 'nd' writes the beat from one site after pair 1 of every block and
# jumps back into the body: 1 state a block (the same probe: 3 x 577 -> 1 x 577). Composed fixtures
# (Verilator, latency 21, bit-exact 4096/4096; 16,32,16,16,3,3 2 groups pw2 lw4 dump): W16 c4 15,528 ->
# 15,382, W16 c8 10,182 -> 10,028, W8 c4 17,247 -> 15,382, W8 c8 11,037 -> 10,028 (blk/NOTE.md).
# 'flow' (2026-12-21, polar_512b): no block and no pass head at all. Every 2-state iteration takes a position pair,
# pushes the pair's two sums of every column (a 64-bit link, block_W 2) and pops one weight word into shadow
# registers (gen_grp --ctrl flow, gen_small --wpace): N cycles a pass of N positions. The drain it needs
# (drain_body flow) pops one pair an iteration too. Module tests (Bambu 2024.10, fifos always ready, bit-exact):
# grp 50.0 cycles a pass of 50 at 2 and 8 columns (nd W 10: 60 and 66), drain 2 states a pair (G 4 and G 8).
GRP_CTRLS = ("nested", "nd", "flow")
BLOCK_OVERHEAD_CTRL = {"nested": BLOCK_OVERHEAD, "nd": 1, "flow": 0}
# The pass head, MEASURED (2026-12-16, polar_512/padw P5/P7: grp module cosims, Bambu 2024.10,
# FIFOs always ready, cg2 and cg8, W16 and W50): the cols blocking 512-bit weight pops cost ONE cycle
# a column, plus one: pass = blocks x (W + 3) + cols + 1 (cg2 W16: 79 a pass = 4 x 19 + 3; W50 one
# block 56 = 53 + 3), NOT the template's 2 x cols. nd's pass head is 2 states longer (the pass
# dispatch and the re-entry, blk B17: 7 states vs 5 at 4 cols): blocks x (W + 1) + cols + 3. The
# composed fixtures sit above the module form by ~1 cycle an output beat (padw: l50 +101, l50c8 +158
# in total), not priced. Weight double buffering ('wdb', the load hidden in the position loop) is NOT
# reachable on 2024.10: every in-loop pop tried (cond, peel, stream, wideblk) costs MORE than the
# load it hides (padw P2/P24), so the space has no such knob.
GRP_PASS_PER_COL = 1.0
GRP_PASS_CYCLES = {"nested": 1.0, "nd": 3.0, "flow": 0.0}
# Compute stage, Bambu 2026.11 (release "2026.11", what stage 2 builds): the grp's position loop
# is NOT pipelined. Every 2026.11 grp HLS log (2, 4, 8, 16 columns; W 8, 16, 32; pe vendor and
# bambu: R1-R3, k1top, g2c4, k1fast, p2, k3c16, r17s, x1-x3) reports "minII=2 maxII=7 Loop
# pipelining not possible for loop (BB7)": one iteration, AFEED_PACK = 2 positions, is a 7-state
# schedule run back to back (2024.10 chained its latency-0 units into ~2 states). Measured on
# the composed fixture with every FIFO instrumented (/scratch/dguarnizo/polar_d/d3/probe/
# probe.sh: afeed -> grp FIFO full ~80% of the run, grp -> drain never full, so the grp is the
# limiter), the span of a grp -> drain FIFO's writes (one per block per pass), 2 groups x 2 cols,
# 64 passes of 64 positions, latency 21 (/scratch/dguarnizo/polar_d/d3/pts/*/s2/probe):
#   W  8: 513 writes, cycles 1,641..17,190 -> 242.96 a pass (8 blocks)      (x1_w8)
#   W 16: 257 writes, cycles 1,669..16,706 -> 234.96 a pass (4 blocks)      (polar_c/review/k1top)
#   W 32: 129 writes, cycles 1,725..16,506 -> 230.95 a pass (2 blocks)      (x2_w32)
#   W 16, 8 cols (2 groups, 64 passes of 64 positions, 64,256,8,8,1,1): 257 writes, cycles
#         6,475..21,890 -> 240.86 a pass (4 blocks)                          (x3_2g8c)
# pass = blocks x ((W/2) x 7 + b) + c0 + c1 x cols: the three 2-column runs give b = 2.00 and
# c0 + 2 c1 = 2.96 (to 0.01 cycle a pass), the 8-column run c0 + 8 c1 = 8.86, so c1 = 0.98 and
# c0 = 0.99: one cycle a pass per weight beat the grp reads (one per column) plus one. Taken
# as 2, 1, 1: every residual within 0.15 cycle a pass. At 8 columns the grp is the limiter too
# (afeed -> grp FIFO full 13,203 of the 15,415 streaming cycles): NOT a few-column effect.
GRP_ITER_CYCLES_2611 = 7
GRP_BLOCK_OVERHEAD_2611 = 2.0
GRP_PASS_OVERHEAD_2611 = 1.0
GRP_PASS_PER_COL_2611 = 1.0
COMPUTE_RATE_2611_BASIS = ("Bambu 2026.11 grp: position loop unpipelined, 7 cycles per 2 positions "
                           "(Bambu's schedule report), (W/2) x 7 + 2 a block, fitted on probed "
                           "composed fixtures (2 cols at W 8/16/32, 8 cols at W 16); on the card "
                           "once: s2n1_b2611 8.628 ms against 8.66 predicted (F256, F257)")
# Afeed streaming rate, 2 positions per 1024-bit word, cycles a position, K positions an
# iteration (the largest even divisor of Q up to 14, stage2.feeder_k): cosim K=14
# 30,758 / (9 x 3,136) (F233), K=28 1.054 (F222). Fitted a + b/K on the two.
# K = 8 (2026-12-17 integration, polar_512/blk B17-B22): the nd composed fixtures on 16,32,16,16,3,3
# (Q 16 -> K 8, 256 positions a pass) are AFEED-paced (the grp waits on its activation FIFO, state S_1;
# w16c4 and w8c4 nd both 15,382 cycles, w16c8 nd 10,028), where the two-point fit gave 292.7 a pass
# (1.1434 a position): FF's fixture prediction was 1.8-3.1% low on all three. AFEED_RATE_K8 is the
# rate that makes fixture_cycles() reproduce them (fitted in afeed_rate_k8_fit(), mean of the three;
# the blk probe read ~306 a pass, +4.5%). The rate is taken piecewise linear in 1/K through the
# measured K (afeed_rate()): K = 14 and the layers that stream at it (56 x 56, 28 x 28) are unchanged.
AFEED_RATE_MEASURED = {14: 30_758 / (9 * 3_136), 28: 1.054}
_B = (AFEED_RATE_MEASURED[14] - AFEED_RATE_MEASURED[28]) / (1 / 14 - 1 / 28)
AFEED_RATE_A, AFEED_RATE_B = AFEED_RATE_MEASURED[28] - _B / 28, _B
AFEED_RATE_K8 = None              # set below the model (afeed_rate_k8_fit), from the blk fixtures
AFEED_K8_FIXTURES = (             # (layer, point, Verilator cycles): blk/pts/*/nd, all bit-exact
    ("16,32,16,16,3,3", dict(groups=2, cols=4, block_W=16), 15_382),
    ("16,32,16,16,3,3", dict(groups=2, cols=4, block_W=8), 15_382),
    ("16,32,16,16,3,3", dict(groups=2, cols=8, block_W=16), 10_028))
AFEED_MAX_K = 14
# The linear stream at Q odd, K = 2Q = 14, cycles a streamed position: module tests of the 50-position pass (3 segments of
# 14 and a remainder of 8; Bambu 2024.10, bit-exact, polar_512b/mt afr_2/afr_6, the slope between 18 and 54 passes):
# 55.44 cycles a pass.
LINEAR_AFEED_RATE = (3_176 - 1_180) / 36 / 50
# ... and the position flow's own afeed (gen_afeed --flow: two pairs an iteration of 4 states, two copies of the buffer):
# 5,840 cycles for 5,400 positions, load included (aflow2): 1 a position
FLOW_AFEED_RATE = 1.0
# Output tail without stream_last: 35,929 cycles on rsp80's 12,544 output beats, fitted
# per output beat (rsp80 + rsl). :124
TAIL_CYCLES_TEMPLATE = 35_929 / 12_544
# It is a RESIDUAL (card cycles minus the modelled main), fitted when the pass head was the
# template's 2 x cols. With the measured head (cols + 1, GRP_PASS_*; 2026-12-17) rsp80 and rsl
# (64-ch, 72 passes, grp-bound) lose 72 x (16 - 9) = 504 cycles of main, which the residual takes
# back: both card runs predict exactly what they did (tests: rsp80 352,110 at 80 MHz).
TAIL_REFIT_CYCLES = 72 * (2 * 8 - (8 + 1))
TAIL_CYCLES_PER_OUTPUT_BEAT = (35_929 + TAIL_REFIT_CYCLES) / 12_544
# XRT's launch and completion, in the host-measured time (BOTTLENECK_LOG #148). :94
XRT_OVERHEAD_US = 101.0
# The wfeed->grp FIFOs are 32 deep (assemble_rowsplit.sh --depth 32): the weight feeder
# runs at most G x 32 beats ahead of the compute stages.
WEIGHT_FIFO_DEPTH = 32
# Each drain's output FIFO is 32 beats deep: when one output-channel group's outputs of a
# column fit (ceil(PQ/16) <= 32 beats) only the final group's writes are exposed.
DRAIN_OUT_FIFO_DEPTH = 32
# Drain throughput: per position of a pass, G-1 tree adds + 1 accumulate. F223: the
# 4-input drain does 0.632 cycles a position with 8 adders = 4/0.632 = 6.33 adds a cycle,
# 79% of 8. The generator builds 8 adders (stage2.py DRAIN_ARGS --adders 8); a drain
# that needs more to keep up with the pass gets them (verifier fix, verify_drain.py).
# The flow drain's extra cycles (gen_drain --body flow): its write site and an M-group's end, each entered from the
# pair loop: dfl4 (4 inputs, 24 passes of 50 in 4 M-groups, 16 output beats): 1,273 cycles = 28 + 24 x 50 + 45.
FLOW_DRAIN_BEAT_CYCLES = 2.0
FLOW_DRAIN_GROUP_CYCLES = 3.0
DRAIN_ADDER_EFFICIENCY = (4 / 0.632) / 8
DRAIN_MIN_ADDERS = 8
# The LEAN drain (point parameter drain_body = lean, gen_drain --body lean; 2026-12-20,
# /scratch/dguarnizo/polar_lean/drain, NOTE.md there): the adder tree pipelined ACROSS iterations, PP
# positions an iteration, the accumulator one PP-position BRAM word read ahead and stored, the beats
# popped at ONE site, stream_last for ANY W on the grid (the last pass's sums shift through 16/PP word
# registers to the output). MEASURED (Bambu 2024.10 module tests 9 passes x 2 M-groups x 64 positions,
# --print-dot STG; exp/ft*, exp/n410ph):
#   W % 4 == 0: PP 4, --slice select (the held beat's slice j), Bambu -C = PP x G adders: it schedules
#     PP x G adds in TWO states (the BRAM read's latency sets two anyway) and binds them to PP x G / 2
#     units (8 at G 4: the shipped count). The pop is 2 states (clang hoists the slices' constant shifts
#     into the pop block, one state after the FIFO read). A beat: (W/PP) x 2 + 2 cycles: W 8 6, W 16 10.
#     (-C = PP x G / 2 instead: 3 states an iteration, fs48 1,191 vs ft48 897 module cycles.)
#   else (W 10, 14, ...): PP 2, --slice shift, PP x G units (1 add a unit), 2 states, the pop 1 state:
#     (W/2) x 2 + 1 = W + 1 a beat -- the nd grp's own block period: no margin (n410ph).
# + 1 cycle a 16-position output beat in a stream_last pass (the write site).
# In-kernel (INTEG 2026-12-20, polar_lean2/ctx agg4.txt: whole-kernel synth_design, 8 drains G4 W8 dump at
# 128,128,8,8,3,3): shipped 3,722 LUT a drain (FF prices DRAIN_LUT_* 4,447), lean 2,162 and 2,375 in two Bambu runs of
# the SAME C and flags (Bambu 2024.10 output differs run to run; FF prices lean 1,961); registers +514 a drain, RAMB36
# 16 -> 8 a drain. Measured saving -1,347..-1,560 a drain against FF's -2,486: FF over-credits lean ~1.6-1.8x at W8.
DRAIN_BODIES = ("shipped", "lean", "flow")
# Offered since 2026-12-20 (INTEG): FF chooses the body. A lean point is "cosim" at best (LEAN_FIXTURES,
# composed fixtures bit-exact) and never "measured" until a routed build is its routing proof. A searched pair:
# where both are legal lean has equal cycles, fewer LUT and BRAM, but up to +128 DSP (76,755 of 160,706 pairs), and
# it is not legal everywhere (narrow links, the chain, linear stream_last, < 3 accumulator words a pass).
DRAIN_BODY_OFFERED = ("shipped", "lean", "flow")
LEAN_ITER_STATES = 2                   # FSM states an iteration (MEASURED, both forms)
LEAN_POP_CYCLES = {"select": 2.0, "shift": 1.0}   # the pop site a beat (MEASURED: STG)
LEAN_WRITE_CYCLES = 1.0                # the write site, once a 16-position output beat of a stream pass
# The grp -> drain link (link_bits, user decision 2026-12-15: the 1,024-MAC 128-ch design's 64
# all-to-all links of 512 bits did not route, F260/F265). 0 = one 32 x W-bit beat a block; L > 0
# = NWB = 32W/L words of L bits. MEASURED on Bambu 2024.10 module tests (the generators' own
# run.sh: Bambu --simulate, Verilator, every FIFO always ready; 4 passes x 64 positions, every
# run bit-exact; /scratch/dguarnizo/polar_narrow/exp, unit.summary + unit2.summary):
#   grp, NWB plain stores after the block (gen_grp --link): +1.0 cycle a block per word beyond
#     the first, whatever the columns: W 8 (NWB 2) 378 -> 411 cycles over 33 blocks = +1.0;
#     W 16 (NWB 4) 338 -> 389 (2 cols) and 362 -> 413 (8 cols) over 17 = +3.0; W 32 (NWB 8)
#     330 -> 393 over 9 = +7.0.
#   drain: the shipped drain C at W' = L/32 positions a beat (one word a beat, --skip NWB; see
#     gen_drain.py's docstring). 9 passes x 2 M-groups x 64 positions, 8 adders: its total is the
#     same whatever the grp's W (1,487 cycles at 4 inputs, 2,063 at 8), so against the 512-bit
#     drains (4 inputs, W 8 / 16 / 32: 913 / 769 / 697; 8 inputs, W 16: 1,345) it costs + a + b x
#     NWB cycles a grp block: 3.99 (NWB 2), 9.97 (NWB 4, 4 AND 8 inputs), 21.94 (NWB 8) -> a =
#     -2.00, b = 2.99, exact at all three. The drain must still finish a pass in the grp's pass
#     time, so core() gives it the adders it needs in what is left.
#   (Tried first and dropped: a word loop into local arrays reassembling the 32W-bit beat,
#   2,075 cycles at 8 inputs -- the same -- but 24,728 LUT against this form's 5,481, see below.)
# The COMPOSED fixtures agree (Verilator, FIFO probes, polar_narrow/fx/*/s2/fixture/probe.txt): at
# W 16 and 128 bits every grp->drain link writes 4 words a block, 3 of them back to back, so the
# block period is 22 cycles against 19 at 512 bits (+3.0 = GRP_LINK_WORD_CYCLES x 3), and no link
# is ever full (the W' drain never backpressures). Compute-bound 64,64,16,16,3,3 4g8c/pw4/dump:
# 30,555 cycles at 128 b vs 27,088 at 512 b = +3,467, against FF's fixture_cycles +3,456 (33,155
# vs 29,699; c16n / c16w). The weight-bound fixtures hide it (LINK_FIXTURES: +23, +33, +49).
# The widths the space offers are the ones GENERATED AND RUN bit-exact in a composed fixture, each with
# the layouts it ran with (LINK_RUN; review 2026-12-17: legal() used to accept any multiple of 32):
# 128 on the grid layout (LINK_FIXTURES), 160 = 5 floats a word, the width that cuts the linear 7x7
# layout's W 10 / 50 blocks into whole words (W' 5: the drain at --w 5 --partial, accumulator word 1).
LINK_BITS = (0, 128, 160)
LINK_RUN = {128: ("grid",), 160: ("linear",)}
GRP_LINK_WORD_CYCLES = 1.0
DRAIN_LINK_CYCLES_A, DRAIN_LINK_CYCLES_B = -2.00, 2.99
# The narrow drain's WORD PERIOD (2026-12-17, the integration's composed fixtures; MEASURED, every run
# bit-exact): a narrow drain pops one word from each of its G inputs an iteration (gen_drain.py, the
# loop is not pipelined on 2024.10), and that iteration has a floor no adder count removes (the pops,
# the tree's depth, the accumulator words' read-modify-write). At 8 groups the drain IS the limiter:
# its grp->drain FIFOs are full 33-37% of the run (probe.txt) and the pass is G-independent words x
# the period, not the grp's W + overhead (which the adders-only sizing above assumed):
#   128 b (W' 4, accumulator word 4 = 1 word an iteration): 128,128,8,8,3,3 8g8c/W16/l2/lw16/m1/pw8/
#     link128/nd/lc1, 2,304 words a link (144 passes x 4 blocks x 4) over cycles 1,674..17,883 ->
#     7.04 a word; 18,192 cycles vs 16,092 priced without it (polar_integ/fx/g8)
#   160 b (W' 5, accumulator word 1 = 5 words an iteration, --partial): 64,128,7,7,3,3 8g8c/W10/l1/
#     lw8/m1/pw8/link160/nd/linear/lc1, 720 words (72 passes x 5 blocks x 2) over 2,367..8,916 -> 9.10
#     a word; 9,299 cycles vs 7,926 priced without it (polar_integ/fx/l7n)
# The tree depth: the module tests above (8 adders, W' 4) give 2,063 cycles at 8 inputs and 1,487 at 4
# over the same 288 words = 7.16 vs 5.16 a word, 2.00 a tree level (ceil(log2 G)). Other group counts
# are priced by that slope ('model'), never below the 4-input depth (no fewer-input narrow drain ran).
# 4 groups at 128 b: 4 x 5.04 = 20.2 a W16 block under the grp's 22 (the c16n fixture, grp-bound, no
# link ever full: consistent). Wide (link_bits 0) drains never backpressured (r1nd, g64s, l7w probes:
# grp->drain full = 0), so the term applies to narrow links only.
DRAIN_WORD_CYCLES_G8 = {128: 7.04, 160: 9.10}
DRAIN_WORD_PER_LEVEL = 2.00
DRAIN_WORD_MIN_DEPTH = 2
DRAIN_WORD_MEASURED = {128: (8,), 160: (8,)}   # (link bits: group counts run in situ)
# CHAIN REDUCTION (reduce = chain, 2026-12-18, gen_grp.py --chain): groups 1..G-1 are the chained grp (grpc),
# which receives the running partial sum of groups 0..g-1 from group g-1 on one FIFO a column and adds it at
# the tree root (two more register levels: a sum emerges 6 positions after its multiply, the write after pair
# 2); group 0 is the plain nd grp; only the last group's cols links reach the drains, so a drain has ONE
# input and only accumulates the passes (gen_drain --nin 1). Links: G-1 neighbour hops of cols FIFOs + the
# last group's cols FIFOs = G x cols FIFOs as before, but no all-to-all: a hop crosses an SLR boundary only
# when its two groups sit on either side. The constants below are MEASURED (CHAIN_* sources); the numerics
# are the chain's left fold in group order (host_data --reduce chain).
REDUCES = ("drain", "chain")
CHAIN_MIN_W = 8                # gen_grp --chain: the write after pair 2 needs W/2 > 3 pairs
CHAIN_ADDERS_PER_COL = 17      # gen_grp --chain's adder units a column (Bambu -C): 16 gave 631 cycles, 17 359
                               # (module test c16, 2026-12-18); the grp keeps cols x 16
CHAIN_LINK_RUN = {0: ("grid", "linear")}         # link widths x layouts the chain ran in a composed fixture
# The chained grp's cycles, Bambu 2024.10 module tests (gen_grp's run.sh: every FIFO always ready, 4 passes,
# bit-exact; /scratch/dguarnizo/polar_chain/chain/ut4 vs the plain nd grp of the same point, 2026-12-18):
# 2 cols W16 345 vs 310 cycles (17 blocks), W8 385 vs 318 (33), W10 347 vs 296 (25), one pass W16 102 vs 91 (5):
# +2.0 a block exactly at every W, +1 once (the zero block's pop), nothing a pass. The cost is the write site's
# pops (without them +0.1: ut3/v2), independent of the columns (8 cols, the unpacked form: +3.0 as at 2).
CHAIN_BLOCK_CYCLES = 2.0
CHAIN_PASS_CYCLES = 0.0
# The chain's skew, composed fixtures (FIFO probes' first/last writes of every hop, CHAIN_FIXTURES,
# /scratch/dguarnizo/polar_chain/chain/fx/<n>/s2/fixture/probe.txt, 2026-12-18): a hop's FIRST write trails the
# previous group's by 20 cycles at W16 and W10 alike (r1c, g8c, l7nc: 1324/1344/.., 1674/1694/.., 2367/2387/..),
# and its LAST write (the flush) by W + 15 = one chained block + 12 (g8c W16: 31 a hop, 14,214 -> 14,400;
# l7nc W10: 25 a hop, 7,848 -> 7,998). Group 1 (the first chained grp, 2 cycles a block slower than group 0's
# plain grp) sets the pace from its first write (g8c: 86.9 cycles a pass measured, pass_t 87.0; l7nc 75.85 vs
# 76.0), so the last group ends CHAIN_START_HOP_CYCLES + (G - 2) end hops after the pace's own end.
CHAIN_START_HOP_CYCLES = 20.0  # group 1's first write after group 0's (r1c, g8c, l7nc)
CHAIN_HOP_CYCLES = 12.0        # an end hop beyond one chained block (g8c 31 - 19, l7nc 25 - 13)
CHAIN_DRAIN_WORD_CYCLES = {}   # MEASURED below: the one-input narrow drain's cycles a word
# The one-input drain's (beat W', accumulator word) pairs that ran bit-exact (module tests, Bambu 2024.10,
# 9 passes x 2 M-groups, 8 adders, /scratch/dguarnizo/polar_chain/chain/du, 2026-12-18): W' 4/8/16 with one
# word a beat (d1w4 1,423, d1w8 737, d1w16a16 465 cycles), linear W' 10 / 5 with 5 words of 2 / 1 positions
# (d1w10p 809, d1w5p 1,579). FAILED (every output wrong, the first pass lost): 2 or 4 words a beat
# (d1w16 accw 8, d1w16a2, d1w32a16, d1w16a4) -- so drain_acc_word() gives a chain's drain one word a beat.
CHAIN_DRAIN_RUN = {(4, 4): "d1w4", (8, 8): "d1w8", (16, 16): "d1w16a16", (10, 2): "d1w10p", (5, 1): "d1w5p"}
# Bit-exact in the composed fixture (FactorFlow pinned -> stage 2 -> Bambu 2024.10, Verilator, latency 21, the golden
# the chain's left fold; /scratch/dguarnizo/polar_chain/chain/fx and mini, 2026-12-18):
CHAIN_FIXTURES = {RELEASE_2410: [
    "R1 64,64,8,8,3,3 4g8c/W16/l1/lw1/m2/pw1/dump/nd/chain 4,096/4,096, 57,920 cycles (drain mode r1nd 57,914, "
    "weight-bound) (fx/r1c)",
    "4,64,4,4,3,3 4g2c/W8/l1/lw1/m2/dump/nd/chain 64/64 in Verilator (3,693 cycles) AND in the shipped form "
    "(mk_deploy: 5 spliced latency-0 cores, fifo_nozero, onehot) in xsim (3,694) (mini/cb/m4; drain mode m4d "
    "3,688)",
    "128,128,8,8,3,3 8g8c/W16/l2/lw16/m1/pw4/dump/nd/lc1/chain 8,192/8,192, 14,490 cycles (the drain-mode g8 of "
    "polar_integ, the same point with 128-bit links and pw8: 18,192) (fx/g8c)",
    "64,128,7,7,3,3 8g8c/W10/l1/lw8/m1/pw8/dump/nd/lin/lc1/chain (with cache_index_fix) 4,096/4,096, 8,092 "
    "cycles (the drain-mode l7n, the same point with 160-bit links: 9,299) (fx/l7nc)"]}
CHAIN_FIXTURE_GROUPS = {RELEASE_2410: (4, 8)}  # the group counts in CHAIN_FIXTURES (evidence: cosim there, model elsewhere)
# Resources, Vivado 2024.2 OOC (xcu55c-fsvh2892-2L-e, 10 ns) of the Bambu 2024.10 modules in the deployed form
# (splice_vendor latency-0 cores as BLACK BOXES, onehot_case), the fixtures' own HLS outputs, 8 columns
# (/scratch/dguarnizo/polar_chain/chain/ooc, 2026-12-18), {W: (grpc LUT, grp LUT)} of the same point:
#   W16 (r1c, 64,64,8,8,3,3): grpc 31,103 LUT / 62,904 FF (136 adder units), grp 16,445 / 41,694 (120)
#   W10 (l7nc, 64,128,7,7,3,3 linear): grpc 26,468 LUT, grp 14,336 (136 / 120 adder units)
# so the chained grp costs CHAIN_GRP_LUT_COL(W) a column beyond the grp, its 17th adder unit apart (priced as
# an operator, OPERATORS). Bambu's report puts it in the muxes (1,467 against 923 2:1-equivalents) and the
# registers (1,718 against 1,136): the root add shares the adder units of an iteration's two positions.
CHAIN_GRP_OOC = {16: (31_103, 16_445), 10: (26_468, 14_336)}
# The one-input drain, the same method (its adder units as black boxes, + their vendor LUT to price it as the
# G-input fit DRAIN_LUT_* is priced: the G = 4 W16 drain of r1nd measures 5,242 + 8 x 237 = 7,138 there, the
# fit says 6,833): {(W', accumulator word): (LUT, block RAM tiles, adder units Bambu allocated)}
#   (16, 16) r1c: 2,258 LUT, 32 tiles (its 512-bit accumulator word; r1nd's 256-bit word: 16), 8 units
#   (10, 2) l7nc (linear, 50 positions): 894 LUT, 2 tiles, 4 units
DRAIN1_OOC = {(16, 16): (2_258, 32, 8), (10, 2): (894, 2, 4)}   # MEASURED below (OOC): one-input drain

# ============================================================================ resources
# grp LUT per column, rsp80 in-kernel synthesis (65,430 for 8 columns at W=16) :131, times
# the one-hot controller rewrite measured on the stage routed alone, 57,119 / 65,402 (F242c).
GRP_LUT_PER_COL = 65_430 / 8
ONEHOT_GRP = 57_119 / 65_402
# grp LUT grows +0.664% per position of W: OOC 57,733 at W=16, 73,072 at W=56. :134
GRP_LUT_W_SLOPE = (73_072 / 57_733 - 1) / 40
# Drain LUT, 4 inputs: OOC 6,995 at W=16, 18,684 at W=56 (:140); the drain's input beats
# are 32 x W bits from each of G groups, so it is ASSUMED linear in G x W (feas.py), times
# the one-hot rewrite routed alone, 6,799 / 6,960 (F242e).
DRAIN_LUT_W = {16: 6_995, 56: 18_684}
ONEHOT_DRAIN = 6_799 / 6_960
# 2026-12-16 (polar_512/padw P13/P21, ooc/): the drain at G = 8 (Vivado 2024.2 OOC, Bambu 2024.10, 8
# adders, one-hot as shipped): W 16 13,636, W 32 22,597, W 50 (linear, --partial, accw 2) 33,371 LUT
# -> 4,228 + 72.6 G W at G = 8: the slope per input position holds (72.6 vs the G = 4 line's 71.4),
# the intercept does not (~2.2K above the G = 4 line at G = 8). One least-squares fit over the five
# measured drains (G 4: DRAIN_LUT_W x ONEHOT_DRAIN; G 8: the three above), LUT = a + g G + b G W,
# every residual within 1.1%: a per-input term (~544 LUT an input) the G = 4 fit folded into its
# intercept. The G = 8 drains had Bambu's adders, the G = 4 ones (template :140) unknown: within
# 8 x (361 - 237) = 992 LUT a drain either way. W is the drain's own beat (a narrow link's L/32).
DRAIN_LUT_POINTS = ((4, 16, DRAIN_LUT_W[16] * ONEHOT_DRAIN), (4, 56, DRAIN_LUT_W[56] * ONEHOT_DRAIN),
                    (8, 16, 13_636), (8, 32, 22_597), (8, 50, 33_371))


def _drain_fit():
    """(a, g, b) of LUT = a + g G + b G W, least squares over DRAIN_LUT_POINTS (normal equations)."""
    rows = [(1.0, g, g * w, v) for g, w, v in DRAIN_LUT_POINTS]
    m = [[sum(r[i] * r[j] for r in rows) for j in range(3)] for i in range(3)]
    y = [sum(r[i] * r[3] for r in rows) for i in range(3)]
    for i in range(3):                          # Gauss-Jordan on the 3 x 3 system
        for k in range(3):
            if k != i:
                f = m[k][i] / m[i][i]
                m[k] = [a - f * b for a, b in zip(m[k], m[i])]
                y[k] -= f * y[i]
    return tuple(y[i] / m[i][i] for i in range(3))


DRAIN_LUT_A, DRAIN_LUT_G, DRAIN_LUT_B = _drain_fit()
DRAIN_BRAM = 16                                    # rsp80/rsn/s2n1 drains :136
# The lean drain (drain_body = lean), Vivado 2024.2 OOC of the Bambu 2024.10 module as deployed (splice ->
# fp_add_l0 black boxes, onehot_case.py), xcu55c-fsvh2892-2L-e, 10 ns; /scratch/dguarnizo/polar_lean/drain/
# exp/ooc.sh, the lean_drain() build. Keys (G, W, stream_last): (LUT, FF, RAMB36), the adders' own LUT
# excluded (priced as the shipped drain's: _parts_2410). The same method on the SHIPPED drain (SHIPPED_DRAIN_OOC)
# gives the W 16 stream drain's controller 6,700 LUT against 6,691 a drain in s2n1's in-kernel synthesis
# (53,529 / 8, polar_lean/util/s2n1_agg.txt) and g8c4free's 13,634 against 13,883, so OOC and in-kernel are on one
# basis; the shipped fit DRAIN_LUT_* is not (W 8 dump: b28d measures 3,068 where it says 4,447; W 16 stream
# 7,531 vs 6,760), which is why the lean price is its own fit, not a difference from DRAIN_LUT_*.
# The DEPLOYED shapes where one exists (the drain the flow built for a composed fixture, fx/<name>/s2/v_drain:
# exp/ooc_b28*, ooc_l28*, ooc_fl_*), the module-test shape (9 passes x 2 M-groups x 64 positions) otherwise.
LEAN_DRAIN_OOC = {(4, 8, True): (1_976, 3_949, 8),      # l28s   f28ls's drain, 128,128,28,28 W 8 stream_last
                  (4, 8, False): (1_988, 3_858, 8),     # fl_f28ld  f28ld's (FF #1's knobs, dump)
                  (4, 16, True): (2_234, 5_868, 8),     # l28s16 s28ls's (s2n1's knobs, W 16 stream_last)
                  (8, 16, True): (4_109, 10_463, 8),    # ft816  module shape (G 8: 16 adder units)
                  (4, 10, False): (1_966, 4_192, 2),    # fl_l512l  512,512,7,7 linear W 10 (PP 2, shift)
                  }
SHIPPED_DRAIN_OOC = {(4, 8, False): (3_068, 3_329, 16),   # b28d   tail's f28d (FF #1's knobs)
                     (4, 16, True): (7_531, 11_064, 16),  # b28s   tail's s16s (s2n1's knobs)
                     (8, 16, True): (14_753, 25_246, 16), # b816s  module shape
                     (4, 10, False): (2_742, 4_570, 2)}   # fl_l512b  512,512,7,7 linear W 10
LEAN_DRAIN_BRAM = {4: 8, 2: 2}         # RAMB36 by PP (the PP-position accumulator word), MEASURED


def _lean_fit():
    """(a, c, b) of LUT = a + c G + b G W over LEAN_DRAIN_OOC (least squares, normal equations; stream_last
    and dump together: 12 LUT apart at W 8). 2026-12-20: a 330, c 343, b 8.1; residuals -28..+59 LUT (the W 10
    shift form +59); c rests on the one G 8 point (ft816)."""
    rows = [((1.0, g, g * w), v[0]) for (g, w, _), v in LEAN_DRAIN_OOC.items()]
    m = [[sum(x[i] * x[j] for x, _ in rows) for j in range(3)] + [sum(x[i] * y for x, y in rows)] for i in range(3)]
    for i in range(3):                      # Gauss-Jordan on the 3 x 4 augmented matrix
        piv = m[i][i]
        m[i] = [v / piv for v in m[i]]
        for k in range(3):
            if k != i:
                f = m[k][i]
                m[k] = [vk - f * vi for vk, vi in zip(m[k], m[i])]
    return m[0][3], m[1][3], m[2][3]


LEAN_LUT_A, LEAN_LUT_G, LEAN_LUT_B = _lean_fit()


def lean_drain_size(p: dict) -> tuple:
    """(LUT without the adders' own, RAMB36) of the lean drain at point p (LEAN_DRAIN_OOC's fit)."""
    G = p["groups"]
    return (LEAN_LUT_A + LEAN_LUT_G * G + LEAN_LUT_B * G * p["block_W"],
            LEAN_DRAIN_BRAM[lean_drain(p)["pp"]])


# Composed fixtures (Verilator, every module built by Bambu 2024.10 from the flow's stage 2, FIFOs that run
# empty and full, bit-exact against the golden; /scratch/dguarnizo/polar_lean/drain/fx, NOTE.md). Key
# (G, W, stream_last, linear): the evidence() string. A lean point off these keys is "unproven".
LEAN_FIXTURES = {
    (4, 8, False, False): "f28ld 128,128,28,28 281,506 cyc (shipped f28d 281,502), c128fl 128,128,8,8",
    (4, 8, True, False): "f28lsf 128,128,28,28 280,645 cyc",
    (4, 16, True, False): "s28ls 128,128,28,28 294,206 cyc (shipped s16s 294,191)",
    (8, 16, True, False): "g8l 128,128,28,28 257,879 cyc",
    (4, 10, False, True): "l512l 512,512,7,7 313,606 cyc (shipped l512b 313,600), l7lp2 64,64,7,7",
}


def lean_fixture_key(p: dict) -> tuple:
    return p["groups"], p["block_W"], bool(p["stream_last"]), bool(knob(p, "linear"))
AFEED_LUT = {1: 6_378, 2: 8_039, 4: 8_039 + 531}   # in-kernel / OOC (F233, 2026-11-06) :143
# The position flow's afeed against the linear K 14 one, the same method (OOC, 2 masters; polar_512b/ooc aflow2_zr 4,052 LUT
# 5,058 FF, af_r 8,195 / 12,810): the in-kernel price scaled by that ratio (LUT, FF of one afeed it saves).
AFEED_FLOW_LUT_LESS = AFEED_LUT[1] * (1 - 4_052 / 8_195)
AFEED_FLOW_FF_LESS = 8_850 * (1 - 5_058 / 12_810)
AFEED_CACHE_BRAM = {1: 0, 2: 32, 4: 64}            # 8 RAMB36 per cache x word slot (F218a) :144
# The flow afeed (grp_ctrl flow) holds its buffer TWICE (two positions a pair) and Bambu/Vivado map each copy
# of a <= 512-word bank to 32 RAMB36, not 8: OOC af 1 copy 32 RAMB36, 2 copies 64 (polar_512b PROGRESS.md),
# and dRP9/p8g7c's kernel synthesis (ulp_panda_1_0) is 512 RAMB36 = 8 afeeds x 64 at nch x hw = 360 words
# (its lc1 feeders and flow drains hold none). Priced 16 a flow afeed until 2026-12-22 (whole 326 vs 712).
AFEED_FLOW_BRAM_PER_BANK = 32
MERGE_LUT, WRITER_LUT = 1_945, 890                # rsp80 in-kernel :145 (merge for 8 cols)
WFEED_CACHE_LUT, WFEED_CACHE_BRAM = 1_675 // 2, 8  # 2026.11 model only (assumed: half an afeed's cache :146)
# A weight feeder with Gf output FIFOs (Gf = G / p_w), MEASURED 2026-11-21: Bambu 2024.10 (the
# flow's flags) + Vivado 2024.2 out-of-context synthesis on xcu55c-fsvh2892-2L-e of the generated
# wfeed, Gf = 1, 2, 4, 8 at wline 1 and 4 (72 passes, 8 columns; /scratch/dguarnizo/polar_pw/res,
# summary.txt): LUT wline 1: 704, 1,274, 2,555, 4,898; wline 4: 1,475, 2,099, 3,312, 6,092; RAMB36
# 0 at wline 1 and 32 at wline 4 whatever Gf (the cache, one per master). Least squares a + b*Gf:
# wline 1 102.5 + 601.4 Gf, wline 4 767.6 + 660.5 Gf (every residual within 98 LUT). So a feeder
# is ~600 LUT an output FIFO and ~100 (wline 1) / ~770 (wline 4) for its master: splitting the G
# outputs over p_w feeders costs p_w - 1 more masters, not more outputs. Lines other than 1 and 4
# were ASSUMED to cost line 4's until 2026-12-15 (measured below). In-kernel synthesis is lower: rsp80's
# 4-output wline-1 wfeed 1,821 (0.71x), g8c8m2l2's 8-output wline-4 one 4,899 (0.80x, its kernel
# synthesis, floorplan.SIZES_2410); OOC is used, and at rso's shape the difference is in
# RESIDUAL_LUT (anchored on rso), so the price is high by at most ~1.2K LUT a feeder elsewhere.
# 2026-12-15 (wpath, /scratch/dguarnizo/polar_512/wpath/ooc/summary.txt): the same method on the feeders of
# FactorFlow's 512-ch picks (2,304 passes; 1 output x 8 cols and 2 x 4) at wline 1, 4, 8, 16, 32. One output x 8
# cols: wline 1 704, 4 1,475, 8 1,997, 16 3,040, 32 5,631 LUT (wline 1 and 4 = the 72-pass runs above to
# the LUT: the pass count does not matter), RAMB36 0, 32, 64, 128, 256 = 8 RAMB36 a word slot of the line
# (the afeed cache's 8 a slot, F218a): the line, not the master, sets the cache, and 8 feeders at wline 32
# (2,048) do not fit the device's 2,016. The feeder term at wline 8, 16, 32 is the measured one-output
# feeder minus line 4's output-FIFO term (which the cache does not touch); wline 2 is not synthesised
# (priced as line 4's).
# line_count 1 (2026-12-16, ooc/summary.txt; gen_small.py --wline-count, NOT a stage-2 parameter yet) keeps the
# one line in registers: 0 RAMB36, ~1,070 FF a beat of line, LUT -16%..+8% of line_count 4, cycle-identical
# (wfx/sweep3.txt, fx/s_lw16lc1). One output x 8 cols: wline 4 1,236 LUT 5,479 FF, 8 1,766 / 9,574,
# 16 3,282 / 17,799, 32 5,937 / 34,237; 2 x 4: wline 8 2,289 / 9,577, 16 3,592 / 17,800, 32 6,247 / 34,238.
# It is the only way 8 feeders fit at wline 32 (BRAM); the model prices line_count 4.
WFEED_OOC_LUT = {1: (102.5, 601.4), 4: (767.6, 660.5),   # wline: (per feeder, per output FIFO)
                 8: (1_997 - 660.5, 660.5), 16: (3_040 - 660.5, 660.5), 32: (5_631 - 660.5, 660.5)}
WFEED_BRAM_PER_LINE_BEAT = 8                            # RAMB36 a word slot of the line (wline 4..32)
WFEED_OOC_BRAM = {1: 0, 4: 32}                          # RAMB36 per feeder (its cache)
# line_count 1 as a point parameter (wline_count, gen_small --wline-count; 2026-12-17 integration): the
# one-output x 8-col OOC above minus the same per-output term; 0 RAMB36. Cycles are line_count 4's
# (wfx/sweep3.txt; composed fx/s_lw16lc1 3,023 / 4,123 cycles at latency 21 / 43 = line_count 4's).
WLINE_COUNTS = (4, 1)
WFEED_OOC_LUT_LC1 = {4: (1_236 - 660.5, 660.5), 8: (1_766 - 660.5, 660.5),
                     16: (3_282 - 660.5, 660.5), 32: (5_937 - 660.5, 660.5)}
WLINE_LC1_COSIM_2410 = "/scratch/dguarnizo/polar_512/wpath/fx/s_lw16lc1 (2g4c 32,32,4,4 wline 16, bit-exact)"


def wfeed_ooc_lut(wline: int, line_count: int = 4) -> tuple:
    """(per feeder, per output FIFO) LUT of a weight feeder at this line (OOC, above): the measured
    line, else the next measured one up (wline 2 -> 4, 64 -> 32 is NOT allowed: raises)."""
    tab = WFEED_OOC_LUT_LC1 if (line_count == 1 and wline > 1) else WFEED_OOC_LUT
    return tab[min(k for k in tab if k >= wline)]


def wfeed_bram(wline: int, line_count: int = 4) -> int:
    """RAMB36 of one feeder: its line cache (8 a word slot), none in registers (line_count 1)."""
    return WFEED_BRAM_PER_LINE_BEAT * wline if (wline > 1 and line_count != 1) else 0
FIFO_LUT_512, FIFO_LUT_1024 = 316, 608             # dataflow_fifo after fifo_nozero (F224) :147
# The narrow link's logic (link_bits > 0) beyond its FIFOs (priced by width above): Vivado 2024.2
# out-of-context synthesis (xcu55c-fsvh2892-2L-e) of the Bambu 2024.10 module-test RTL, W 16, the
# same unit wide (512 b) and narrow (128 b, NWB 4), 2026-12-15 (/scratch/dguarnizo/polar_narrow/ooc/
# summary.txt, RTL in ../exp/u_*):
#   grp, 8 columns (gen_grp --link, NWB plain stores): 70,661 -> 70,775 LUT = +14.25 a column
#     (registers 42,646 -> 42,679, DSP 256 both): the words are fixed slices of the sum registers.
#   drain, 8 inputs (Bambu's own adders, 8): W 16 512-bit beats 13,893 LUT / 18,702 FF / 16
#     RAMB36; the narrow form (the drain C at W' 4) 5,481 / 3,229 / 8. The drain is therefore
#     priced by DRAIN_LUT_A/B at its OWN beat, W' = L/32 positions (the model is linear in
#     inputs x positions a beat): that predicts -6,853 LUT for this change, the OOC says -8,412,
#     so the price is high by ~1.6K a drain. RAMB36 stays DRAIN_BRAM (conservative: the unit
#     halved it, at 64 positions). The word-array form tried first was 24,728 LUT (+10,835).
GRP_LINK_LUT_PER_COL = (70_775 - 70_661) / 8
# nd block control (grp_ctrl = nd): Vivado 2024.2 OOC of the blk grps (fp cores as black boxes):
# W16 c4 9,412 -> 8,749 (-166 a column), W16 c8 17,952 -> 16,673 (-160), W8 c4 7,880 -> 6,974 (-227),
# W8 c8 14,869 -> 13,554 (-164); priced at the smallest saving, -160 a column.
GRP_ND_LUT_PER_COL = -160.0
# grp_coalesce (coalesce_regs.py after HLS, grp1 2026-12-20): Vivado 2024.2 OOC of the nd grp, fp cores as
# black boxes, splice + onehot applied (polar_lean/grp1/ooc/results.txt), Bambu's Verilog against the same
# Verilog merged: W8 c4 7,169 -> 6,223 LUT (-236.5 a column), W16 c8 16,445 -> 14,882 (-195.4), W8 c8
# (FF #1 128 knobs) 13,480 -> 11,767 (-214.1), W10 c8 linear (FF #1 512 knobs) 14,716 -> 12,544 (-271.5);
# registers -1,024 a column at 8 columns (32 merged 32-bit registers), not priced here (the model has no
# register term). Priced at the smallest saving, -195 a column. Only part of the binding-mux LUT goes:
# the merged register's input keeps a 2:1 mux wherever Bambu bound the two copies of an op to different
# units (128 of 256 pairs at c8), so the mux moves from the unit input to the register input there.
GRP_COALESCE_LUT_PER_COL = -195.0
# In-kernel check (INTEG 2026-12-20, polar_lean2/ctx agg4.txt, whole-kernel synth_design 4g8c W8 at 128,128,8,8,3,3):
# the 4 grps 53,956 -> 47,132 LUT = -213.3 a column (priced -195: conservative), registers -1,023.8 a column.
GRP_COALESCE_LUT_PER_GRP = 0.0
# grp_fuse_write (fuse_write.py after HLS, grp1 2026-12-20): the writers' data mux, built only on the beat bits
# whose cone can change between the fused state and its wait state -- half of them in every module test, 16 W
# a column. Same OOC method, coalesce_regs against coalesce_regs + fuse_write: W8 c4 6,223 -> 6,706 LUT (+483
# for 512 muxed bits), W16 c8 14,882 -> 16,907 (+2,025 for 2,048 bits); registers -511 / -2,046 (the beat
# registers' stable bits are no longer read). Priced at 1 LUT a muxed bit: +16 W a column.
GRP_FUSE_LUT_PER_COL_W = 16.0
FUSE_EVIDENCE = ("fuse_write.py on the nd grp (one beat a block, no chain), composed Verilator fixtures bit-exact: "
                 "32,512,7,7,3,3 linear W10 28,480 -> 27,039 cycles (FF -1,440, measured -1,441); 128,128,8,8,3,3 "
                 "FF #1 knobs 87,391 -> 87,375 (weight-stream bound, FF 0); full layer 128,128,28,28,3,3 281,502 "
                 "-> 274,730 (FF -11,120: over-predicted 1.64x, the fused grp drops below FF's afeed price); "
                 "module tests c4w8 659->593, c8w8 691->625, c8w10 559->517, c8w16 675->641 exact; shipped form "
                 "(latency-0 Xilinx cores, onehot) c2w8 exact in xsim 642 -> 576 (polar_lean/grp1)")
# grp_zero_reset (zero_reset.py after HLS, grp1 2026-12-20): every register Bambu feeds through a 2:1 mux with a
# constant-zero leg gets that leg as its synchronous reset (FDRE R), coalesced registers included (c8: 324-372
# registers, 10-12K bits). Same OOC method (polar_lean/grp1/ooc/results.txt), registers unchanged (+-6):
# Bambu's grp 16,445 -> 8,850 LUT at W16 c8 (-949 a column); after coalesce_regs W16 c8 14,882 -> 6,990
# (-986.5), W8 c8 (FF #1 128) 11,767 -> 6,027 (-717.5); after coalesce + fuse W16 c8 16,907 -> 8,988 (-990),
# W8 c8 12,689 -> 6,870 (-727), W10 c8 linear (FF #1 512) 13,694 -> 7,659 (-754). Priced below every measured
# point: -(448 + 30 W) a column (W8 -688, W10 -748, W16 -928). Measured at c8 and W8..W16 only.
GRP_ZR_LUT_PER_COL = -448.0
GRP_ZR_LUT_PER_COL_W = -30.0
# IN-KERNEL (INTEG 2026-12-20, /scratch/dguarnizo/polar_lean2/ctx, agg4.txt): Vivado 2024.2 synth_design of the WHOLE
# kernel as mk_deploy.sh ships it (fp cores black boxes, OOC mode, xcu55c, 10 ns), FF #1 128 knobs 4g8c/W8/l1/lw4/m2/pw1/
# dump/nd/lc1/lean/co at 128,128,8,8,3,3, with and without zero_reset.py on the SAME Bambu outputs (every module
# byte-identical): the 4 grps 47,132 -> 24,664 LUT = -702.1 a column against the OOC -717.5 at the same point (97.9%
# survives), registers -32 in all, control sets 483 -> 523. The price is the OOC fit above scaled by that survival
# (W8 -673, W10 -732, W16 -908 a column: below the in-kernel -702.1 at W8 and below the scaled OOC W10/W16 points).
GRP_ZR_IN_KERNEL = (22_468 / 32) / 717.5
ZR_EVIDENCE = ("zero_reset.py after coalesce_regs + fuse_write, composed Verilator fixture 32,512,7,7,3,3 linear "
               "W10 bit-exact at the fused cycles (27,039); module tests c4w8 593, c8w8 625, c8w16 641 exact; "
               "shipped form c2w8 exact in xsim at 576 (polar_lean/grp1); in-kernel synthesis 4g8c W8 "
               "-702.1 LUT a column, 97.9% of the OOC saving (polar_lean2/ctx); never routed")
COALESCE_EVIDENCE = ("coalesce_regs.py on the nd grp, composed Verilator fixtures bit-exact and cycle-identical "
                     "(128,128,8,8,3,3 FF #1 knobs 87,391; 32,512,7,7,3,3 linear W10 28,480 = Bambu's own grp), "
                     "module tests c4w8/c8w8/c8w10/c8w16/link 128/chain exact at Bambu's cycles, shipped form "
                     "(latency-0 Xilinx cores, onehot) exact in xsim (polar_lean/grp1)")
FIFO_LUTRAM_PER_BIT = 296 / 512                    # 32-deep LUTRAM, any width :148
TOP_LUT = 356                                      # :149
INFRA_LUT = 37_339                                 # routed minus kernel minus shell, rsn :152
# Every AXI bundle beyond the 10 of rsn costs the platform side (hmss_0's master port and the
# ULP's AXI plumbing, outside the kernel): g8c8m2l2 (18 bundles, Bambu 2024.10) placed 854,289 LUT
# whole device (impl_1_full_util_placed.rpt) - shell 107,889 - kernel synthesis 703,633 (F260)
# = 42,767 against rsn's 37,339 -> 678.5 LUT a bundle. Two 10-bundle builds differ by 1,664
# (rsp80 35,675, rsn 37,339), so this is +-~200 a bundle; taken linear on both sides of 10.
INFRA_BUNDLES = 10
BUNDLE_INFRA_LUT = (854_289 - 107_889 - 703_633 - INFRA_LUT) / (18 - INFRA_BUNDLES)
# The position flow (grp_ctrl flow), Vivado 2024.2 OOC of the Bambu 2024.10 modules as deployed (splice -> fp cores as
# black boxes, one-hot decode, post_hls.sh's passes: coalesce_regs, zero_reset, hold_enable), xcu55c, 10 ns;
# /scratch/dguarnizo/polar_512b/ooc/results.txt:
#   grp   14 columns 8,159 LUT 39,488 FF ; 8 columns 4,793 LUT 23,725 FF  (fp cores apart; without hold_enable.py the
#         14-column one is 22,522) -> LUT / FF a column and a grp
#   drain 4 inputs 264 LUT 2,149 FF, 8 inputs 277 / 2,878, 0 BRAM (its adders apart; the delay line is SRLs)
#   wpace 484 LUT 720 FF (14 columns)
FLOW_GRP_LUT_COL, FLOW_GRP_LUT = 561.0, 305.0
FLOW_GRP_FF_COL, FLOW_GRP_FF = 2_627.2, 2_707.7
FLOW_DRAIN_LUT_G, FLOW_DRAIN_LUT = (277 - 264) / 4, 264 - (277 - 264)
FLOW_DRAIN_FF_G, FLOW_DRAIN_FF = (2_878 - 2_149) / 4, 2_149 - (2_878 - 2_149)
WPACE_LUT, WPACE_FF = 484, 720
# The flow points' whole-device LUT (2026-12-22, polar_route/calib/lut_total.py): the two flow kernels built (dRP9/p8g6c,
# p8g7c, 25 bundles, both placed) synthesize 12,917 and 12,141 LUT above this model's kernel (2.6-3.3%) -> 1,566 a group;
# and the platform (placed minus kernel synthesis) is a line in the bundles, not INFRA_LUT + 678 a bundle + RESIDUAL_LUT
# (166,865 at 25; measured 190,474 and 191,694): least squares over the six FactorFlow-floorplanned builds with a
# kernel synthesis report, 120,621 and 122,641 at 10 (g4c8w8free, g4c8w16lean), 159,861 at 18 (g8c4free), 146,686 at 19
# (g8c8n128), 190,474 and 191,694 at 25. (hmss_0's own synthesis grows by 4,842 a bundle.) With both, p8g6c is priced
# 587,034 (placed 591,210, -0.7%) and p8g7c 662,102 (664,282, -0.3%); before, 553,464 and 628,532. The other points
# keep the earlier form, which their routed builds calibrate (+0.4% .. +5.1% at 10 and 19 bundles).
FLOW_KERNEL_LUT_G = (12_917 + 12_141) / 2 / 8
FLOW_PLATFORM_LUT, FLOW_PLATFORM_LUT_PER_BUNDLE = 119_722, 4_546
# The LUT-only fp32 add (C_Mult_Usage No_Usage, latency 0) against the shipped Full_Usage one: routed OOC, 8 copies,
# 398 LUT / 0 DSP / 6.42 ns against 278 / 2 / 7.34 (/scratch/dguarnizo/polar_clk/cores, 2026-12-21; F224 synthesis: 348
# against 237).
ADD_LUT_DELTA = 398 - 278
# fp32 operators (latency 0, OOC): vendor Full/Full mul 87 LUT 2 DSP, add 237 LUT 2 DSP
# (F224) -- the shipped PE; Bambu's own combinational mul 108 LUT 2 DSP, add 361 LUT 0 DSP
# (F197). A grp column is 16 multipliers and 15 adders (62 DSP vendor, :135).
OPERATORS = {"vendor": {"mul": (87, 2), "add": (237, 2)},
             "bambu": {"mul": (108, 2), "add": (361, 0)}}
MULS_PER_COL, ADDS_PER_COL = 16, 15

# ============================================================================ what was built
L64 = (64, 64, 56, 56, 3, 3)
L128 = (128, 128, 28, 28, 3, 3)
SHAPE_KEYS = ("groups", "cols", "block_W", "line", "wline", "masters_per_afeed", "p_w", "pe",
              "stream_last", "link_bits", "reduce")
_RS = dict(groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2, p_w=1, pe="vendor",
           link_bits=0)
BUILT = (
    # name, layer (M,C,P,Q,R,S), shape, clock the routed design runs at [MHz], card cycles
    ("rsp80", L64, dict(_RS, stream_last=False), 80, 352_112,
     "cert_rs_1106_1810, 4.4014 ms x 80 MHz, routed 12.169 ns (F241)"),
    ("rsn", L64, dict(_RS, stream_last=False), 80, 353_056,
     "cert_rs_1106_1810, 4.4132 ms x 80 MHz, routed 12.235 ns, 511,627 LUT (F241)"),
    ("rsl", L64, dict(_RS, line=2, stream_last=False), 70, 335_370,
     "cert_rs_1106_1810, 4.7910 ms x 70 MHz, routed 13.468 ns (F241)"),
    ("rso", L64, dict(_RS, stream_last=True), 100, 336_400,
     "cert_rs_1109_1106, 3.3640 ms x 100 MHz, one-hot, routed WNS +0.058, 487,202 LUT (F243, F244)"),
    ("s2n1", L128, dict(_RS, stream_last=True), 100, 318_020,
     "cert_s2_1109_1103, 3.1802 ms x 100 MHz, one-hot, routed WNS +0.047, 482,418 LUT (F243, F244)"),
)
# Routed AND run correct on the card, but not in BUILT, whose card cycles calibrate the model
# (STREAM_FRACTION, tail()): these are routing and clock EVIDENCE only, never calibration.
ROUTED_ONLY = (
    ("g64ff", L64, dict(_RS, line=2, stream_last=True), 100, None,
     "dRP5/g64_ffpick (FactorFlow's 64-ch efficiency pick, stage 2 from ff_arch.json): routed "
     "491,953 LUT / 710 BRAM / 2,116 DSP, patch100; card 2026-12-15 3.2778 ms, 5/5 correct "
     "(F265, F266)"),
)
ROUTED = BUILT + ROUTED_ONLY
# Requested implementation clock (2026-12-22): Vitis implements at 100 MHz whatever it is asked, so a clock above
# 100 is REQUESTED in the deploy (pre_impl_relax.tcl's set_clock_uncertainty, mk_deploy.sh REQ) and the card runs at it
# (patch_clock.sh). Only quarter-kernel OOC P&R numbers exist (120.0 MHz for a 128-MAC grp + drains at ask 7.5 ns, 121.1
# with coalesce+zero_reset): evidence 'model'. +6.5% LUT = the measured replication a requested clock costs.
CLOCK_OFFERED = (100, 110, 115, 120)
MAX_CLOCK_MHZ = 120
CLOCK_REQ_LUT_FRAC = 0.065
CLOCK_STUDY = ("quarter-kernel OOC P&R, never a whole routed build: 120.0-121.1 MHz at ask 7.5 ns "
               "(/scratch/dguarnizo/polar_clk/RESULTS.md, points L and B); +6.5% LUT assumed from the measured replication")
RSO_ROUTED_LUT = 487_202            # whole device, impl_1_full_util_routed.rpt (F243)
LARGEST_ROUTED = {"lut": 671_350, "bram": 1_382, "dsp": 2_116}   # design A (LUT, BRAM), rso (DSP)
MOST_BUNDLES_BUILT = 10             # rso, s2n1, rsp80: 4 afeeds x 2 + wfeed + writer
MEASURED_W = {16: "measured"} | {w: "cosim" for w in (8, 32, 40, 48)}  # F228/F247, F245, F246
# The toolchain of every piece of evidence (evidence_basis() names it): every card run is a
# Bambu 2024.10 build, the flow's release; s2n1_b2611 is the one 2026.11 build that ran.
CARD_2410 = "card, Bambu 2024.10"
COSIM_2410 = "composed Verilator fixture, Bambu 2024.10"
COSIM_2611 = "composed Verilator fixture, Bambu 2026.11"
COSIM = {RELEASE_2410: COSIM_2410, RELEASE_2611: COSIM_2611}
WLINE_COSIM_2410 = "/scratch/dguarnizo/polar_512/wpath/fx/s_lw{8,16,32}, 2026-12-15"
WLINE_COSIM_LINES_2410 = (8, 16, 32)     # longer weight lines run bit-exact in the composed fixture (2024.10)
# Composed fixtures (bit-exact, Verilator, axi_mem latency 21), the same generated C on both
# releases: R1 = 64-ch 8x8 (4 groups x 8 cols), R2 = 16,32,8,8 (6 groups, taps split, pe bambu),
# R3 = 32,64,8,8 (3 groups, 16 cols, 1 master per afeed, stream_last). All line 1, wline 1, W 16;
# wline 8/16/32 (2026-12-15, Bambu 2024.10): /scratch/dguarnizo/polar_512/wpath/fx/s_lw{8,16,32} (WLINE_COSIM_2410).
# R1 also at wline 4. Bambu 2026.11: /scratch/dguarnizo/polar_a/s2 (2026-11-13) and
# polar_c/wl/r1lw4 (4096/4096, 21,962 cycles). Bambu 2024.10, all re-run 2026-11-18 from
# FactorFlow's own ff_arch.json (/scratch/dguarnizo/polar_e/fx, FIXTURES_2410), all bit-exact.
# The 2024.10 model (fixture_cycles at latency 21) is 0.89-0.97x of every one, INCLUDING the
# 2-column points (k1g4, k1top, p1): the 2.4-2.5x few-column gap was 2026.11's grp only.
FIXTURES_2410 = {   # name: (layer, point, outputs exact, Verilator cycles)
    "R1": ("64,64,8,8,3,3", "4g8c/W16/l1/lw1/m2/dump", "4096/4096", 57_934),   # = ffsim64/r17s
    "R1lw4": ("64,64,8,8,3,3", "4g8c/W16/l1/lw4/m2/dump", "4096/4096", 21_959),
    "R2": ("16,32,8,8,3,3", "6g8c/W16/l1/lw1/m2/dump/bambu", "1024/1024", 7_406),
    "R3": ("32,64,8,8,3,3", "3g16c/W16/l1/lw1/m1/stream", "2048/2048", 37_832),
    "k1g4": ("64,64,8,8,1,1", "4g2c/W16/l1/lw4/m2/stream (1 pass a group)", "4096/4096", 3_410),
    "k1top": ("64,64,8,8,1,1", "2g2c/W16/l1/lw4/m2/stream (2 passes a group)", "4096/4096", 6_769),
    "p1": ("32,64,7,7,3,3", "4g2c/W16/l1/lw1/m2/stream (padded 8x8)", "2048/2048", 29_209),
    "p2": ("32,64,7,7,3,3", "4g8c/W8/l1/lw1/m1/dump (padded 8x8)", "2048/2048", 29_062),
    # p_w > 1 (2026-11-21, /scratch/dguarnizo/polar_pw/fx; P_W_FIXTURES)
    "R1pw2": ("64,64,8,8,3,3", "4g8c/W16/l1/lw1/m2/pw2/dump", "4096/4096", 29_134),
    "R1pw4": ("64,64,8,8,3,3", "4g8c/W16/l1/lw1/m2/pw4/dump", "4096/4096", 15_239),
    "p1pw2": ("32,64,7,7,3,3", "4g2c/W16/l1/lw1/m2/pw2/stream (padded 8x8)", "2048/2048", 14_809),
    "pick512c2": ("16,512,7,7,3,3", "16g2c/W16/l1/lw4/m1/pw8/stream (padded 8x8, 25 bundles)", "1024/1024", 16_639),
}
# p_w > 1 weight feeders, bit-exact in the composed fixture (FactorFlow's own ff_arch.json,
# Verilator, axi_mem latency 21, one slave per bundle, /scratch/dguarnizo/polar_pw/fx, 2026-11-21):
# {release: {p_w: [fixture, ...]}}. Each feeder's one-beat rounds cost what the one feeder's did,
# concurrently: 25.13 cycles a round on each of R1pw2's two weight bundles against R1's 25.06
# (2,304 rounds by cycle 57,744), so the weight path divides by p_w (R1 57,934 -> 29,134 -> 15,239
# cycles at p_w 1, 2, 4; the padded p1 29,209 -> 14,809 at p_w 2), model 0.935 / 0.945 / 0.895x.
P_W_FIXTURES = {RELEASE_2410: {
    2: ["R1pw2 (64,64,8,8,3,3 4g8c lw1 m2: 4096/4096, 29,134 cycles = 1.99x R1)",
        "p1pw2 (32,64,7,7,3,3 padded, 4g2c stream: 2048/2048, 14,809 cycles = 1.97x p1)"],
    4: ["R1pw4 (64,64,8,8,3,3 4g8c, one feeder per group: 4096/4096, 15,239 cycles = 3.80x R1)"],
    8: ["pick512c2 (16,512,7,7,3,3 padded, the 512-ch pick's shape at 2 columns: 16g2c lw4 m1 stream, "
        "25 bundles: 1024/1024, 16,639 cycles, model 0.969x)"]}}
COSIM_GROUPS = {3: "R3", 4: "R1", 6: "R2"}
COSIM_COLS = {8: "R1, R2", 16: "R3"}
# Bambu's own fp units (pe = "bambu"), the best clock measured for each release:
#   2024.10: the 64-ch grp with them (8 cols x 16 rows, no splice, no one-hot) routed alone at
#            8 ns, 11.47 ns = 87.2 MHz (F250, /scratch/dguarnizo/b2611/pnr)
#   2026.11: the routed OOC 16-row column, WNS -2.456 ns at 8 ns, 95.6 MHz
#            (/scratch/dguarnizo/polar_a/pe/pe_options.json, option a, routed)
BAMBU_PE_FMAX = {RELEASE_2410: (87.2, "the 64-ch grp with them routed alone: 11.47 ns at 8 ns (F250)"),
                 RELEASE_2611: (95.6, "the routed OOC column: WNS -2.456 ns at 8 ns")}
BAMBU_PE_FMAX_MHZ = BAMBU_PE_FMAX[RELEASE_2611][0]
# Narrow grp->drain links (link_bits > 0) bit-exact in the composed fixture ({release: {bits: [...]}}),
# filled from /scratch/dguarnizo/polar_narrow/fx (2026-12-15).
LINK_FIXTURES = {RELEASE_2410: {128: [
    "R1 64,64,8,8,3,3 4g8c/W16/l1/lw1/m2/dump 4,096/4,096 outputs, 57,957 cycles (512 b: 57,934, "
    "weight-bound) (fx/r1s)",
    "R2 16,32,8,8,3,3 6g8c taps split, Bambu fp units 1,024/1,024, 7,439 cycles (512 b: 7,406, "
    "weight-bound) (fx/r2n)",
    "128,128,8,8,3,3 8g8c/W16/l2/lw4/m2/dump (the 1,024-MAC shape, 11 drain adders) 8,192/8,192, "
    "85,783 cycles (512 b: 85,734, weight-bound) (fx/g8s, fx/g8d)",
    "64,64,16,16,3,3 4g8c/W16/l1/lw1/m2/pw4/dump COMPUTE-bound 16,384/16,384, 30,555 cycles "
    "(512 b: 27,088; FF +3,456 against +3,467) (fx/c16n, fx/c16w)",
    "128,128,8,8,3,3 8g8c/W16/l2/lw16/m1/pw8/dump/link128/nd/lc1 (FactorFlow pinned -> stage 2) 8,192/8,192, 18,192 cycles, COMPUTE-bound and drain-limited (DRAIN_WORD_*) (polar_integ/fx/g8)"],
    160: ["64,128,7,7,3,3 8g8c/W10/l1/lw8/m1/pw8/dump/link160/nd/linear/lc1 (the 512-ch fastest shape at 7x7) 4,096/4,096, 9,299 cycles, drain-limited (DRAIN_WORD_*) (polar_integ/fx/l7n)"]}}
# grp_ctrl = nd, bit-exact in the composed fixture ({release: [...]}): polar_512/blk (2026-12-17) and the
# integration's own runs (/scratch/dguarnizo/polar_integ/fx, FactorFlow's ff_arch.json -> stage 2).
ND_FIXTURES = {RELEASE_2410: [
    "16,32,16,16,3,3 2g4c/W16 and 2g8c/W16, 2g4c/W8, 2g8c/W8 (lw4 pw2 dump): 15,382 / 10,028 / 15,382 / "
    "10,028 cycles, 4,096/4,096 each (polar_512/blk/pts)",
    "R1 64,64,8,8,3,3 4g8c/W16/l1/lw1/m2/dump nd 4,096/4,096, 57,914 cycles (nested 57,934, weight-"
    "bound; C differs from R1's only in v_grp) (polar_integ/fx/r1nd)",
    "64,64,8,8,3,3 4g8c/W16/l2/lw1/m2/stream nd (g64ff's shape, line 2 + stream_last) 4,096/4,096, "
    "57,860 cycles (polar_integ/fx/g64s)",
    "with the narrow link: 128,128,8,8,3,3 8g8c/W16/l2/lw16/m1/pw8/dump/link128/nd/lc1 (FactorFlow pinned -> stage 2) 8,192/8,192, 18,192 cycles, COMPUTE-bound and drain-limited (DRAIN_WORD_*) (polar_integ/fx/g8)",
    "64,128,7,7,3,3 8g8c/W10/l1/lw8/m1/pw8/dump/link160/nd/linear/lc1 (the 512-ch fastest shape at 7x7) 4,096/4,096, 9,299 cycles, drain-limited (DRAIN_WORD_*) (polar_integ/fx/l7n)",
    "64,64,7,7,3,3 4g8c/W10/l1/lw8/m2/pw4/dump/nd/linear/lc1 (the 512-ch efficiency #1 shape at 7x7) 4,096/4,096, 6,033 cycles, pass 65.8 against FactorFlow's 66.0 (polar_integ/fx/l7w)"]}
# The linear layout (linear = True), bit-exact in the composed fixture: polar_512/padw (2026-12-16/17)
# and the integration's runs.
LINEAR_FIXTURES = {RELEASE_2410: [
    "32,32,7,7,3,3 2g2c/W50 lw4 pw2 stream (one block a pass) 9,339 cycles vs 12,726 padded, 2g8c/W50 "
    "lw16 dump 3,560, 2g2c/W52 9,629; 2,048/2,048 each (polar_512/padw/fx l50, l50c8, l52)",
    "64,128,7,7,3,3 8g8c/W10/l1/lw8/m1/pw8/dump/link160/nd/linear/lc1 (the 512-ch fastest shape at 7x7) 4,096/4,096, 9,299 cycles, drain-limited (DRAIN_WORD_*) (polar_integ/fx/l7n)",
    "64,64,7,7,3,3 4g8c/W10/l1/lw8/m2/pw4/dump/nd/linear/lc1 (the 512-ch efficiency #1 shape at 7x7) 4,096/4,096, 6,033 cycles, pass 65.8 against FactorFlow's 66.0 (polar_integ/fx/l7w)"]}
EVIDENCE_NOTES = {
    "precision": "fp32 is the only generator; every build and fixture is fp32",
    "groups": "4 groups ran on the card (rsp80..s2n1, " + CARD_2410 + "); 3, 4 and 6 in "
              "the composed fixtures R3, R1, R2 (both releases); other counts never built",
    "taps_split": "a group holding part of a chunk's taps: composed fixture R2 (both releases; "
                  "groups by tap row); never on the card",
    "cols": "8 columns on the card (" + CARD_2410 + "); 16 in the composed fixture R3 (both "
            "releases)",
    "block_W": "W=16 on the card (" + CARD_2410 + "); W=8, 32, 40, 48 in full-layer "
               "simulation (Bambu 2024.10, F245-F247; the gain above W=16 was over-credited, "
               "F246); other divisors of P*Q priced by the model",
    "line": "line 1 on the card (" + CARD_2410 + "); line 2 on the card only as rsl (64-ch, "
            "ONE chunk per afeed, 70 MHz, " + CARD_2410 + "); line 2 with two or more chunks "
            "per afeed FAILED: s2n2 (128-ch, 2 chunks) hung in kernel synthesis for 8.5 h, "
            "last messages on the line-2 caches' byte-enable BRAMs (F243); line 4 FAILED to "
            "route (s2rs, F242d)",
    "wline": "wline 1 on the card (" + CARD_2410 + "); the 4-beat weight cache in the "
             "composed fixture (R1 at wline 4, both releases: 4-beat bursts, ~2.6x fewer cycles "
             "than wline 1, bit-exact), never on the card; wline 8, 16, 32 in the composed fixture "
             "on 2024.10 (2g4c 32,32,4,4, bit-exact at latency 21 and 43, the weight bundle at the "
             "isolated feeder's cycles a beat; " + WLINE_COSIM_2410 + "), never on the card",
    "masters_per_afeed": "2 masters on the card (" + CARD_2410 + "); 1 in the composed fixture "
                         "R3 (both releases)",
    "p_w": ("one weight feeder on the card (" + CARD_2410 + "); p_w > 1 = the same wfeed module "
            "with G/p_w outputs, one per feeder, each its own AXI master (composed fixtures: "
            "P_W_FIXTURES); every feeder is priced its own memory round trip, so feeders sharing "
            "an HBM pseudo-channel on the card (bundle i on HBM[i % 8]) are not modelled"),
    "stream_last": "remaining tail fitted on rso (64-ch) and s2n1 (128-ch) at 100 MHz ("
                   + CARD_2410 + "); other shapes: max(0, writes of a group - its last pass) "
                   "per group, which under-predicts the two fitted tails by 3,326 and 6,857 "
                   "cycles",
    "pe": "vendor: the Bambu 2024.10 flow splices LATENCY-0 Xilinx cores (fp_add_l0, fp_mul_l0) "
          "and ran on the card (rsn80, rso, s2n1); the Bambu 2026.11 flow splices LATENCY-1 "
          "cores (fp_add_l1_ce, fp_mul_l1), on the card once (s2n1_b2611, correct, F256). bambu: "
          "Bambu's own units, composed fixture R2 (both releases), never on the card",
    "clock": "100 MHz closed by rso and s2n1 (" + CARD_2410 + " + the one-hot controller "
             "rewrite, F243), and by s2n1_b2611 (Bambu 2026.11, WNS +0.094 at MC 3, F255); 80 MHz "
             "by rsp80/rsn; Bambu's own fp units route at 87.2 MHz (2024.10, F250) / 95.6 MHz "
             "(2026.11, OOC column) at best",
    "drain_adders": "8 adders built; more are priced, never built",
    "bundles": "at most 10 AXI bundles in any built design; stage 4 (mk_deploy.sh, "
               "deploy_bundles.py) deploys 1..32, but only 10 were ever routed",
    "release": "Bambu 2024.10 is the flow's release and every card run's; 2026.11 ran s2n1 on "
               "the card 2.72x slower (F256, F257) and is not offered",
    "routing": "largest routed design: 671,350 LUT, 1,382 BRAM (design A, 60 MHz), 2,116 DSP "
               "(rso); every point's best SLR floorplan (floorplan.py) priced against the routed "
               "envelope (whole design per SLR, kernel + platform: LUT <= 0.7116, DSP <= 0.5167, BRAM "
               "<= 0.6101 of its sites, wire <= 8.87 M CLB lengths, <= 15,734 SLLs a boundary: the largest "
               "ROUTED design's, not a measured failure threshold), outside it = failed (built outside it, did "
               "not route: p8g7c, p8g7c_fp2, p8g6c (wire, 25 bundles), s2rs, g8c8m2l2; F260, F265); inside it = unproven unless the shape routed "
               "(rsp80, rsn, rsl, rso, s2n1, g64ff)",
    "link_bits": "0 (one 32W-bit beat a block) on the card; 128- and 160-bit words in the composed "
                 "fixture (LINK_FIXTURES), never on the card; their cycles from module tests (LINK_*) "
                 "and, at 8 groups, the drain's word period in the composed fixture (DRAIN_WORD_*)",
    "grp_ctrl": "nested (W+3 a block) on the card; nd (W+1 a block) in composed fixtures on Bambu "
                "2024.10 (blk + ND_FIXTURES), never on the card",
    "linear": "grid layout on the card; linear positions (no 7x7 padding) in composed fixtures on "
              "Bambu 2024.10 (padw l50/l50c8/l52 + LINEAR_FIXTURES), never on the card",
    "wline_count": "line_count 4 (8 RAMB36 a word slot) in every built design; line_count 1 (the "
                   "line in registers, 0 RAMB36) in the composed fixture (" + "s_lw16lc1" + "; "
                   "polar_integ/fx g8 lw16, l7n and l7w lw8), never "
                   "on the card",
    "reduce": "drain (the drains sum the G group partials, all-to-all links) in every built design; chain "
              "(group g adds the running sum of groups 0..g-1, neighbour hops, one-input drains) in composed "
              "fixtures on Bambu 2024.10 (CHAIN_FIXTURES), never on the card",
    "afeed_rate": "afeed streaming rate measured at K = 14 and 28 (cosim F233, F222); other "
                  "K fitted a + b/K",
}


def _layer(wl: dict) -> tuple:
    return tuple(wl[k] for k in ("M", "C", "P", "Q", "R", "S"))


def _divisors(n: int) -> list:
    return [d for d in range(1, n + 1) if n % d == 0]


def _ceil_pow2(n: int) -> int:
    return 1 << max(0, (n - 1).bit_length())


# ============================================================================ the space
def params(workload: dict) -> dict:
    """The space for this workload: every group count that divides the (chunk, tap) pairs,
    every column count that divides M up to 16, every even block from 8 to 64."""
    M, C, R, S = (workload[k] for k in ("M", "C", "R", "S"))
    pairs = (C // LANES) * R * S if C % LANES == 0 else 0
    return {
        "precision": ["fp32"],
        "groups": _divisors(pairs) if pairs else [1],
        # every column count up to 16: M is padded to whole M-groups (hw_channels) when cols does not divide it
        "cols": list(range(1, MAX_COLS + 1)),
        "block_W": [2] + list(range(8, 65, 2)),   # 2: the position flow's pair (grp_ctrl flow) only
        "line": [1, 2, 4],
        "wline": [1, 4, 8, 16, 32],
        "masters_per_afeed": [1, 2],
        # every divisor of a group count, up to the board's 32 bundles (a feeder is one; legal()
        # keeps those that divide the point's G, the bundle budget the rest)
        "p_w": sorted({d for g in (_divisors(pairs) if pairs else [1]) for d in _divisors(g)
                       if d <= MAX_P_W}),
        "stream_last": [False, True],
        "pe": ["vendor", "bambu"],
        "clock_mhz": list(CLOCK_OFFERED),
        "release": [RELEASE_FLOW],     # Bambu 2024.10; "2026.11" only by override (RELEASE_CARD)
        "link_bits": list(LINK_BITS),  # grp -> drain words: 0 = one 32W-bit beat a block, 128, 160
        "grp_ctrl": list(GRP_CTRL_OFFERED),   # the grp's block control (GRP_CTRLS)
        # linear positions only where they change something: a padded grid (hw_layer)
        "linear": [False, True] if hw_layer(workload["P"], workload["Q"]) != (workload["P"], workload["Q"])
                  else [False],
        "wline_count": list(WLINE_COUNTS),  # the weight line cache's lines (legal: 1 only with wline > 1)
        "reduce": list(REDUCES),            # the group partials: the drains' tree, or the chain of groups
        "drain_body": list(DRAIN_BODY_OFFERED),  # the drain's C (DRAIN_BODIES)
        "grp_coalesce": list(COALESCE_OFFERED),  # the grp's post-HLS register-pair merge (coalesce_regs.py)
        "grp_fuse_write": list(FUSE_OFFERED),    # the grp's post-HLS beat-write fusion (fuse_write.py): W a block
        "grp_zero_reset": list(ZR_OFFERED),      # the grp's zero-leg register muxes as resets (zero_reset.py)
        "grp_lut_adders": list(LUT_ADDERS_OFFERED),   # tree adders a column built without DSP (add_mix.py)
    }


# The parameters that decide what is built, and those that only size a feeder or pick a core: legal() treats the second
# list one by one (each rule names only its own parameter and one of the first list), so points() asks it once a
# structure, with the values below, and crosses the rest in.
SIZING = {"line": 1, "wline": 1, "wline_count": 4, "masters_per_afeed": 1, "p_w": 1, "grp_lut_adders": 0}


def points(space: dict, wl: dict):
    """The points FactorFlow visits: the product of the space's lists without the combinations legal() refuses for
    their structure (tests/stage1/factorflow checks that no legal point is lost), in the product's order of the lists."""
    names = [n for n in space if n not in SIZING]
    for vals in itertools.product(*(space[n] for n in names)):
        q = dict(zip(names, vals))
        if q["groups"] and legal(dict(q, **SIZING), wl):
            continue
        for line, wline, lc, m, pw, la in itertools.product(*(space[k] for k in SIZING)):
            if q["groups"] % pw or (lc != 4 and wline == 1) or (la and q["pe"] != "vendor"):
                continue
            yield {**{n: None for n in space}, **q, "line": line, "wline": wline, "wline_count": lc,
                   "masters_per_afeed": m, "p_w": pw, "grp_lut_adders": la}


# What the generators (src/design_flow/rowsplit/) build, as LEGALITY rules: a point that
# breaks one is never mapped, so FactorFlow can only choose what stage 2 builds. Each rule
# names the generator line that enforces it (stage2.validate() and the gen_*.py asserts).
AFEED_PACK = 2                 # positions per 1024-bit afeed->grp word (stage2.plan --pack 2)
DRAIN_ACC_WORD = 8             # positions per drain accumulator word (stage2 DRAIN_ARGS --accw 8)
OUTPUT_BEAT_POSITIONS = 16     # positions per 512-bit output beat (drain, merge, writer)
STREAM_LAST_W = 16             # gen_drain --stream_last: one output beat per input beat
PE_KINDS = ("vendor", "bambu")  # stage2.PE_KINDS
MAX_P_W = 32                   # a feeder is an AXI bundle: at most the board's 32 (boards.py)
# The block control the space offers. nd is the flow's default for new points once it is bit-exact on
# R1, the shipped shapes and with the narrow link (ND_FIXTURES); 'nested' stays reachable by override
# (--param grp_ctrl=nested) and is what every point WITHOUT the parameter means (every ff_arch.json
# written before 2026-12-17 builds byte-identically).
GRP_CTRL_OFFERED = ("nd", "flow")
MAX_COLS = 16
# Tree adders of a grp column (of 15) spliced as the LUT-only Xilinx core (add_mix.py): each frees 2 DSP for
# ADD_LUT_DELTA LUT and is the faster core (6.42 ns against 7.34, routed OOC). Steps of 3: 0 to all 15.
LUT_ADDERS_OFFERED = (0, 3, 6, 9, 12, 15)
# The grp's post-HLS register-pair merge (grp_coalesce, coalesce_regs.py via post_hls.sh, grp1 2026-12-20):
# Bambu's own Verilog with every phi / intra-iteration register pair in front of an fp unit merged, proven
# on its controller; same cycles (composed fixtures and module tests, every one bit-exact), fewer LUT and
# registers (GRP_COALESCE_*). A property of every new point, not a choice (2026-12-21): cycles, DSP and BRAM equal
# and LUT lower in all 263,889 pairs FF mapped with both values (128-ch and 512-ch, polar_lean2/ff/dominate.py), so
# the space offers True only (searching the pair doubled it for nothing). A point WITHOUT the parameter still means
# False. Pinning grp_ctrl=nested or release=2026.11 needs grp_coalesce=False and grp_zero_reset=False with it.
COALESCE_OFFERED = (True,)
# The grp's post-HLS beat-write fusion (grp_fuse_write, fuse_write.py via post_hls.sh, grp1 2026-12-20): the
# state that only writes a block's beats is folded into the pair state that computes them, so a block costs
# W cycles instead of W + 1 (nd, one beat a block, no chain: where the write site does nothing else). NOT
# offered: FF over-predicts its full-layer saving 1.64x (composed 128,128,28,28 FF #1: -6,772 measured vs
# -11,120 predicted), so the next limiter's price needs recalibrating first; --param grp_fuse_write=True.
FUSE_OFFERED = (False,)
# The grp's zero-leg register muxes as synchronous resets (grp_zero_reset, zero_reset.py via post_hls.sh, grp1
# 2026-12-20): an RTL identity (if (we) q <= z ? 0 : x  ==  if (we & z) q <= 0; else if (we) q <= x), same cycles.
# 97.9% of its OOC saving survives an in-kernel synthesis (GRP_ZR_IN_KERNEL), and it lowers LUT at equal cycles, DSP
# and BRAM in all 259,890 pairs mapped with both values: True only, as COALESCE_OFFERED.
ZR_OFFERED = (True,)
# New point parameters and the value a point without them has (key(), the spec's point.params and
# stage 2 omit a parameter at this value, so older files stay byte-identical).
KNOB_DEFAULTS = {"grp_ctrl": "nested", "linear": False, "wline_count": 4, "reduce": "drain",
                 "drain_body": "shipped", "grp_coalesce": False, "grp_fuse_write": False, "grp_zero_reset": False,
                 "grp_lut_adders": 0}


def knob(p: dict, k: str):
    """A point's value of one of the 2026-12-17 parameters (KNOB_DEFAULTS when absent)."""
    return p.get(k, KNOB_DEFAULTS[k])


def hw_channels(M: int, cols: int) -> int:
    """The output channels the hardware computes (host_data.hw_channels, the same rule): M rounded up to whole
    M-groups of cols; the added channels have zero weights and the host drops them."""
    return -(-M // cols) * cols


def mapped_layer(p: dict, wl: dict) -> dict:
    """The layer FactorFlow maps for point p: the workload with M padded to whole M-groups, as the hardware runs it
    (FactorFlow's loops then multiply to it: DRAM M n_mb x SACols M cols). The efficiency is still the workload's."""
    return dict(wl, M=hw_channels(wl["M"], p["cols"]))


def is_flow(p: dict) -> bool:
    return knob(p, "grp_ctrl") == "flow"


def lean_drain(p: dict) -> dict:
    """The lean drain's build for point p (gen_drain --body lean; LEAN_* above): positions an iteration
    (pp), --slice, Bambu's -C allowance (bambu_adders), the adder units it binds (units: what is built
    and priced), FSM states an iteration and the cycles a beat (pop included)."""
    W, G = p["block_W"], p["groups"]
    if W % 4 == 0:
        pp, sl, units = 4, "select", 4 * G // 2
    else:
        pp, sl, units = 2, "shift", 2 * G
    return dict(pp=pp, slice=sl, late_store=False, bambu_adders=pp * G, units=units, states=LEAN_ITER_STATES,
                beat_cycles=(W // pp) * LEAN_ITER_STATES + LEAN_POP_CYCLES[sl])


def lin_npos(P: int, Q: int, W: int) -> int:
    """LINEAR positions (host_data.lin_npos, the same rule): P*Q in row-major order, two a 1024-bit
    afeed word ACROSS output-row boundaries, so P*Q rounded up to even, then to whole W blocks."""
    n = P * Q + (P * Q) % AFEED_PACK
    return -(-n // W) * W


def linear_k(Q: int):
    """Positions an afeed iteration in the linear layout (stage2.linear_k): Q even -> the largest even
    divisor up to 14; Q odd -> one 2Q-position segment (two rows, fixed word offsets), Q <= 7. None
    when the generator cannot stream it."""
    if Q % 2 == 0:
        ks = [k for k in range(2, AFEED_MAX_K + 1, 2) if Q % k == 0]
        return max(ks) if ks else None
    return 2 * Q if 2 * Q <= AFEED_MAX_K else None


def positions(p: dict, wl: dict) -> int:
    """Positions the hardware computes a pass: the padded grid (hw_layer) or the linear layout."""
    if knob(p, "linear"):
        return lin_npos(wl["P"], wl["Q"], p["block_W"])
    Ph, Qh = hw_layer(wl["P"], wl["Q"])
    return Ph * Qh


def drain_beat(p: dict) -> int:
    """Positions of the drain's input beat: W, or a narrow link's L/32."""
    lb = link_bits(p)
    return lb // 32 if lb else p["block_W"]


def drain_acc_word(p: dict) -> int:
    """Positions of a drain accumulator word: 8 (gen_drain --accw 8) on the grid (a narrow link:
    gcd(W', 8)); gcd(W', 16) in the linear layout (gen_drain --partial, padw). A chain's one-input drain
    takes ONE word a beat (W') when W' divides 16: at 2 or 4 words a beat its first pass is lost
    (CHAIN_DRAIN_NPW, module tests 2026-12-18)."""
    wd = drain_beat(p)
    if knob(p, "reduce") == "chain" and OUTPUT_BEAT_POSITIONS % wd == 0:
        return wd
    return math.gcd(wd, OUTPUT_BEAT_POSITIONS if knob(p, "linear") else DRAIN_ACC_WORD)


def hw_layer(P: int, Q: int) -> tuple:
    """(P_hw, Q_hw): the output grid the generators compute (host_data.hw_layer, the same rule).
    Q is padded to even (the afeed streams 2 positions per 1024-bit word), then whole zero rows
    are added until P_hw x Q_hw is a multiple of the 16 positions of an output beat. The host
    pads the input with zeros to (P_hw + R - 1) x (Q_hw + S - 1); the padded positions are
    streamed and computed like any other and dropped when the host reads the output
    (host_data.crop): a valid position never reads a padded pixel, so it is bit-exact."""
    Qh = Q + Q % AFEED_PACK
    Ph = P
    while (Ph * Qh) % OUTPUT_BEAT_POSITIONS:
        Ph += 1
    return Ph, Qh


def legal(p: dict, wl: dict):
    """None if the generators build point p for this workload, else why not (the first
    rule broken). Every restriction stage 2 enforces is here."""
    if p["precision"] != "fp32":
        return f"precision {p['precision']}: this family has an fp32 generator only"
    for k, what in (("N", "batch"), ("Pstride", "stride"), ("Qstride", "stride"),
                    ("Rdilation", "dilation"), ("Sdilation", "dilation")):
        if wl.get(k, 1) != 1:
            return f"{what} {k} = {wl[k]}: the generators implement 1 only (stage2.validate)"
    if wl["C"] % LANES:
        return (f"C = {wl['C']} is not a multiple of the {LANES} lanes of a row group (one "
                f"512-bit fp32 word per pixel; stage2.validate)")
    pairs = (wl["C"] // LANES) * wl["R"] * wl["S"]
    if p["groups"] < 1 or pairs % p["groups"]:
        return f"groups must divide the (chunk, tap) pairs (C/16)*R*S = {pairs}"
    if p["cols"] < 1 or p["cols"] > MAX_COLS:
        return "cols: 1 to 16 (stage2.validate; M is padded to whole M-groups, host_data.hw_channels)"
    W = p["block_W"]
    fl = is_flow(p)
    if fl != (knob(p, "drain_body") == "flow") or fl != (W == 2):
        return ("grp_ctrl flow, drain_body flow and block_W 2 go together (gen_grp --ctrl flow: a pair a word; "
                "gen_drain --body flow)")
    if fl:
        if release(p) != RELEASE_2410:
            return "grp_ctrl flow: measured on Bambu 2024.10 only"
        if not knob(p, "linear"):
            return "grp_ctrl flow: linear positions only (gen_afeed --lead; the grid's passes are longer than its drain holds)"
        if not p["stream_last"] or link_bits(p) or knob(p, "reduce") != "drain" or knob(p, "grp_fuse_write"):
            return "grp_ctrl flow: stream_last, link_bits 0, reduce drain and no grp_fuse_write (the only form generated)"
        if lin_npos(wl["P"], wl["Q"], W) > 2 * F_.MAX_PAIRS:
            return f"grp_ctrl flow: at most {2 * F_.MAX_PAIRS} positions a pass (the drain's accumulator is a delay line)"
        if p["cols"] >= lin_npos(wl["P"], wl["Q"], W) // 2:
            return "grp_ctrl flow: fewer columns than position pairs a pass (one weight word a pair)"
        if pairs // p["groups"] < 2:
            return "grp_ctrl flow: two or more passes an M-group (gen_drain --body flow)"
    elif W < 8 or W > 64 or W % 2:
        return "block_W must be even, 8..64 (two positions an iteration: gen_grp --u2)"
    lin = knob(p, "linear")
    if lin not in (False, True):
        return f"linear = {lin!r}: False (the grid) or True (linear positions)"
    if knob(p, "grp_ctrl") not in GRP_CTRLS:
        return f"grp_ctrl = {knob(p, 'grp_ctrl')!r}: one of {list(GRP_CTRLS)} (gen_grp --ctrl)"
    if knob(p, "grp_ctrl") != "nested" and release(p) != RELEASE_2410:
        return f"grp_ctrl = {knob(p, 'grp_ctrl')}: measured on Bambu 2024.10 only"
    if knob(p, "grp_coalesce") not in (False, True):
        return f"grp_coalesce = {knob(p, 'grp_coalesce')!r}: False or True (coalesce_regs.py after HLS)"
    if knob(p, "grp_coalesce") and (knob(p, "grp_ctrl") == "nested" or release(p) != RELEASE_2410):
        return "grp_coalesce: coalesce_regs.py is proven on the nd grp (and the flow grp) of Bambu 2024.10 only"
    if knob(p, "grp_fuse_write") not in (False, True):
        return f"grp_fuse_write = {knob(p, 'grp_fuse_write')!r}: False or True (fuse_write.py after HLS)"
    if knob(p, "grp_fuse_write") and (knob(p, "grp_ctrl") != "nd" or release(p) != RELEASE_2410
                                      or knob(p, "reduce") != "drain" or link_words(p)[1] != 1):
        return ("grp_fuse_write: fuse_write.py is proven on the nd grp of Bambu 2024.10 with one beat a block "
                "and no chain (there the write site only writes)")
    if knob(p, "grp_zero_reset") not in (False, True):
        return f"grp_zero_reset = {knob(p, 'grp_zero_reset')!r}: False or True (zero_reset.py after HLS)"
    if knob(p, "grp_zero_reset") and (knob(p, "grp_ctrl") == "nested" or release(p) != RELEASE_2410):
        return "grp_zero_reset: zero_reset.py is measured on the nd grp (and the flow grp) of Bambu 2024.10 only"
    la = knob(p, "grp_lut_adders")
    if not (isinstance(la, int) and 0 <= la <= ADDS_PER_COL) or (la and (p["pe"] != "vendor" or release(p) != RELEASE_2410)):
        return f"grp_lut_adders: 0..{ADDS_PER_COL} tree adders a column, pe vendor on Bambu 2024.10 (add_mix.py)"
    if la and knob(p, "reduce") == "chain":
        return "grp_lut_adders with reduce chain: add_mix.py is run on the plain grp only"
    if knob(p, "wline_count") not in WLINE_COUNTS:
        return f"wline_count = {knob(p, 'wline_count')!r}: one of {list(WLINE_COUNTS)} (gen_small --wline-count)"
    if knob(p, "wline_count") != 4 and p["wline"] == 1:
        return "wline_count 1 with wline 1: no line cache to size (the same build as wline_count 4)"
    if lin:
        if release(p) != RELEASE_2410:
            return "linear positions: measured on Bambu 2024.10 only"
        if linear_k(wl["Q"]) is None:
            return (f"linear positions: Q = {wl['Q']} is odd and 2Q > {AFEED_MAX_K} (the afeed streams "
                    f"two rows an iteration: stage2.linear_k)")
        n_pos = lin_npos(wl["P"], wl["Q"], W)
        if p["stream_last"] and W != n_pos and not fl:
            return (f"stream_last with linear positions needs one block a pass (W = {n_pos}): the "
                    f"composed fixture ran that (padw l50); gen_drain --partial --stream_last")
    else:
        Ph, Qh = hw_layer(wl["P"], wl["Q"])       # odd Q and P*Q % 16 are padded (hw_layer)
        n_pos = Ph * Qh
        if W % DRAIN_ACC_WORD:
            return (f"block_W = {W} is not a multiple of {DRAIN_ACC_WORD} (the drain's 8-position "
                    f"accumulator words: gen_drain --accw 8, stage2.validate)")
        if n_pos % W:
            return (f"block_W = {W} does not divide P_hw*Q_hw = {n_pos} (no padded blocks: gen_grp, "
                    f"gen_drain, stage2.validate)")
        if p["stream_last"] and W != STREAM_LAST_W and knob(p, "drain_body") != "lean":
            return (f"stream_last needs block_W = {STREAM_LAST_W} (one output beat per input beat: "
                    f"gen_drain --stream_last, stage2.validate)")   # (the lean drain streams any W: exempt above)
    if p["line"] not in LOADER_ROUND_OVER_L:
        return f"loader line {p['line']}: no cost known (lines {sorted(LOADER_ROUND_OVER_L)})"
    if p["wline"] < 1 or p["wline"] & (p["wline"] - 1):
        return "wline must be a power of two"
    if p["wline"] > WFEED_MAX_LINE:
        return (f"wline {p['wline']} > {WFEED_MAX_LINE}: no resource price (WFEED_OOC_LUT); beyond 64 a "
                f"burst would cross the AXI 4 KB boundary")
    if p["masters_per_afeed"] not in (1, 2):
        return "masters_per_afeed must be 1 or 2 (stage2.validate)"
    if p["p_w"] < 1 or p["groups"] % p["p_w"]:
        return (f"p_w = {p['p_w']} weight feeders must divide the {p['groups']} groups (feeder f "
                f"feeds groups f*G/p_w + k: stage2.validate, translate.wfeed_groups)")
    if p["pe"] not in PE_KINDS:
        return f"pe must be one of {list(PE_KINDS)} (stage2.PE_KINDS)"
    if not p["clock_mhz"] > 0:
        return "clock_mhz must be positive"
    if p["clock_mhz"] > MAX_CLOCK_MHZ:
        return (f"clock_mhz {p['clock_mhz']:g} > {MAX_CLOCK_MHZ}: no requested clock above {MAX_CLOCK_MHZ} MHz was "
                f"studied ({CLOCK_STUDY})")
    lb = link_bits(p)
    if lb and lb not in LINK_BITS:
        return (f"link_bits = {lb}: the widths generated and run are {list(LINK_BITS)} (LINK_RUN; "
                f"another width was never in a composed fixture)")
    if lb and ("linear" if lin else "grid") not in LINK_RUN[lb]:
        return (f"link_bits = {lb} with the {'linear' if lin else 'grid'} layout: run only with "
                f"{list(LINK_RUN[lb])} (LINK_FIXTURES)")
    if lb and not (lb < 32 * W and (32 * W) % lb == 0):
        return (f"link_bits = {lb}: must divide 32 x W = {32 * W} into whole words (gen_grp / "
                f"gen_drain --link, stage2.validate)")
    if lb and release(p) != RELEASE_2410:
        return f"link_bits = {lb}: the narrow link's cycles are measured on Bambu 2024.10 only"
    if lb and p["stream_last"]:
        return (f"link_bits = {lb} with stream_last: the drain reads {lb // 32}-position beats and "
                "stream_last needs 16 (one output beat per input beat; gen_drain, stage2.validate)")
    body = knob(p, "drain_body")
    if body not in DRAIN_BODIES:
        return f"drain_body = {body!r}: one of {list(DRAIN_BODIES)} (gen_drain --body)"
    if body == "lean":
        if release(p) != RELEASE_2410:
            return "drain_body lean: measured on Bambu 2024.10 only"
        if lb or knob(p, "reduce") != "drain":
            return "drain_body lean: built for the drain's tree on 32W-bit beats (link_bits 0, reduce drain)"
        if lin and p["stream_last"]:
            return "drain_body lean with stream_last: the grid only (16-position output beats of whole words)"
        if n_pos // lean_drain(p)["pp"] < 3:
            return "drain_body lean: needs 3 accumulator words a pass (the late store)"
    red = knob(p, "reduce")
    if red not in REDUCES:
        return f"reduce = {red!r}: one of {list(REDUCES)} (the drains' tree, or gen_grp --chain)"
    if red == "chain":
        if release(p) != RELEASE_2410:
            return "reduce chain: measured on Bambu 2024.10 only"
        if p["groups"] < 2:
            return "reduce chain with one group: no chain (the same build as reduce drain)"
        if knob(p, "grp_ctrl") != "nd":
            return "reduce chain needs grp_ctrl nd (gen_grp --chain is written for the nd block control)"
        if W < CHAIN_MIN_W:
            return (f"reduce chain needs block_W >= {CHAIN_MIN_W} (the chained grp writes after pair 2 of a "
                    f"block of W/2 pairs: gen_grp --chain)")
        wd, aw = drain_beat(p), drain_acc_word(p)
        if (wd, aw) not in CHAIN_DRAIN_RUN:
            return (f"reduce chain: the one-input drain at {wd}-position beats, {aw}-position accumulator words "
                    f"never ran (CHAIN_DRAIN_RUN; 2 or 4 words a beat FAILED)")
        lay = "linear" if lin else "grid"
        if lay not in CHAIN_LINK_RUN.get(lb, ()):
            return (f"reduce chain with link_bits {lb} on the {lay} layout: never in a composed fixture "
                    f"(CHAIN_LINK_RUN: {CHAIN_LINK_RUN})")
        for k, ok in (("stream_last", (False,)), ("pe", ("vendor",))):
            if p[k] not in ok:
                return f"reduce chain with {k} = {p[k]}: never in a composed fixture (CHAIN_FIXTURES)"
    return None


def link_bits(p: dict) -> int:
    """The point's grp -> drain word width; 0 (one 32W-bit beat a block) for a point without one."""
    return p.get("link_bits", 0)


def link_words(p: dict) -> tuple:
    """(bits of a grp -> drain word, words of a block)."""
    cb = 32 * p["block_W"]
    lb = link_bits(p) or cb
    return lb, cb // lb


def key(p: dict) -> str:
    return (f"{p['groups']}g{p['cols']}c/W{p['block_W']}/l{p['line']}/lw{p['wline']}"
            f"/m{p['masters_per_afeed']}/pw{p['p_w']}/{'stream' if p['stream_last'] else 'dump'}"
            f"/{p['pe']}/{p['clock_mhz']:g}MHz" + ("" if p["precision"] == "fp32"
                                                   else "/" + p["precision"])
            + ("" if release(p) == RELEASE_FLOW else "/b" + release(p))
            + (f"/link{link_bits(p)}" if link_bits(p) else "")
            + (f"/{knob(p, 'grp_ctrl')}" if knob(p, "grp_ctrl") != "nested" else "")
            + ("/lin" if knob(p, "linear") else "")
            + (f"/lc{knob(p, 'wline_count')}" if knob(p, "wline_count") != 4 else "")
            + ("/chain" if knob(p, "reduce") == "chain" else "")
            + ("/lean" if knob(p, "drain_body") == "lean" else "")
            + ("/co" if knob(p, "grp_coalesce") else "")
            + (f"/la{knob(p, 'grp_lut_adders')}" if knob(p, "grp_lut_adders") else "")
            + ("/fw" if knob(p, "grp_fuse_write") else "")
            + ("/zr" if knob(p, "grp_zero_reset") else ""))


def point_params(p: dict) -> dict:
    """The point as ff-arch/1 records it: every parameter, release and link_bits always, the
    2026-12-17 parameters only when not at their default (KNOB_DEFAULTS)."""
    q = dict(p, release=release(p), link_bits=link_bits(p))
    for k, v in KNOB_DEFAULTS.items():
        if q.get(k, v) == v:
            q.pop(k, None)
    return q


def board(name: str):
    return _get_board(name)


# ============================================================================ (chunk, tap) pairs
def rows_split(layer: tuple, G: int) -> tuple:
    """(cg, rg, sg): how the G row groups split the reduction, the SARows factors beyond
    the 16 lanes (C: 16*cg, R: rg, S: sg). C first, as far as G and the chunks allow, then
    R, then S: the largest chunk split gives each group the fewest chunks (nchunk/cg), the
    smallest afeed buffer and load; R against S changes no cost of the model. Always a
    factorisation: gcd(G/g, n/g) = 1 for g = gcd(G, n), so what C leaves divides R*S."""
    M, C, P, Q, R, S = layer
    nchunk = C // LANES
    cg = math.gcd(G, nchunk)
    rg = math.gcd(G // cg, R)
    sg = math.gcd(G // cg // rg, S)
    assert cg * rg * sg == G, (G, nchunk, R, S)
    return cg, rg, sg


@functools.lru_cache(maxsize=None)
def _groups(layer: tuple, G: int) -> tuple:
    """The groups' (chunk, tap) pairs AS FACTORFLOW'S MAPPING SAYS (the levels build()
    pins): the spatial index of SARows is the inner digit of every reduction dimension,
    the temporal index of ABuf the outer one (FactorFlow's tiling: a level's index is
    scaled by the factors of the levels below it), and ABuf's loop order C, R, S
    (outermost first) is the pass order. Group g = (cgi*rg + rgi)*sg + sgi runs, in pass
    j = (ct, rt, st) of every output-channel group, the pair
        chunk = ct*cg + cgi,  r = rt*rg + rgi,  s = st*sg + sgi.
    Returns (group_pairs, pairs per group, chunks per group, (cg, rg, sg))."""
    M, C, P, Q, R, S = layer
    nchunk = C // LANES
    cg, rg, sg = rows_split(layer, G)
    gp = []
    for ci in range(cg):
        for ri in range(rg):
            for si in range(sg):
                gp.append(tuple((ct * cg + ci, rt * rg + ri, st * sg + si)
                                for ct in range(nchunk // cg) for rt in range(R // rg)
                                for st in range(S // sg)))
    ppg = nchunk * R * S // G
    assert all(len(g) == ppg for g in gp)
    return tuple(gp), ppg, nchunk // cg, (cg, rg, sg)


def group_pairs(wl: dict, G: int) -> list:
    """[[[chunk, r, s], ...] for each group], each group's pairs in pass order."""
    return [[list(t) for t in pairs] for pairs in _groups(_layer(wl), G)[0]]


# ============================================================================ the model
def afeed_rate(k: int) -> float:
    """Cycles a streamed position at K positions an iteration: piecewise linear in 1/K through the
    measured K (AFEED_RATE_MEASURED, AFEED_RATE_K8), the end segments extended."""
    pts = sorted(AFEED_RATE_MEASURED.items())
    if AFEED_RATE_K8 is not None:
        pts = sorted({**dict(pts), 8: AFEED_RATE_K8}.items())
    if len(pts) == 2:
        return AFEED_RATE_A + AFEED_RATE_B / k
    i = 0 if k <= pts[1][0] else len(pts) - 2
    for j in range(len(pts) - 1):
        if pts[j][0] <= k <= pts[j + 1][0]:
            i = j
    (k0, r0), (k1, r1) = pts[i], pts[i + 1]
    b = (r0 - r1) / (1 / k0 - 1 / k1)
    return r1 - b / k1 + b / k


def afeed_stream(wl: dict, p: dict = None) -> tuple:
    """(cycles per streamed position, positions streamed per pass, K): K is the largest
    even divisor of Q up to 14 (stage2.feeder_k), on the padded grid (hw_layer); in the linear
    layout linear_k(Q) and the linear positions (stage2.linear_k)."""
    if p is not None and knob(p, "linear"):
        k = linear_k(wl["Q"])
        if wl["Q"] % 2 and k == 14:            # the measured linear stream (two rows an iteration), by copies
            return (FLOW_AFEED_RATE if is_flow(p) else LINEAR_AFEED_RATE), positions(p, wl), k
        return afeed_rate(k), positions(p, wl), k
    P, q = hw_layer(wl["P"], wl["Q"])
    k = max(k for k in range(2, AFEED_MAX_K + 1, 2) if q % k == 0)
    return afeed_rate(k), P * q, k


def weight_beat_cycles(wline: int, nb: int) -> float:
    """b of per_beat = tm / wline + b for a feeder of NB = (G / p_w) * cols beats a pass (above)."""
    if wline == 1:
        return WFEED_BEAT_CYCLES[1]
    return WFEED_HIT_CYCLES + WFEED_PASS_CYCLES / nb + WFEED_LINE_OVER_LOADER / wline


def feeder_beats_per_pass(p: dict) -> int:
    """NB: the beats one weight feeder sends a pass, its G / p_w groups x cols."""
    return p["groups"] // p["p_w"] * p["cols"]


def drain_word_cycles(lb: int, G: int) -> float:
    """A narrow drain's cycles a word (one word from each of its G inputs): DRAIN_WORD_CYCLES_G8 at 8
    inputs, DRAIN_WORD_PER_LEVEL a tree level (ceil(log2 G)) above or below, never below depth 2."""
    depth = max(DRAIN_WORD_MIN_DEPTH, math.ceil(math.log2(G)) if G > 1 else 0)
    return DRAIN_WORD_CYCLES_G8[lb] + DRAIN_WORD_PER_LEVEL * (depth - 3)


def chain_grp_lut_col(W: int) -> float:
    """The chained grp's LUT a column beyond the grp's (CHAIN_GRP_OOC): linear in W through the measured W
    (one W: that value at every W)."""
    pts = sorted((w, (a - b) / 8) for w, (a, b) in CHAIN_GRP_OOC.items())
    if len(pts) == 1:
        return pts[0][1]
    (w0, v0), (w1, v1) = pts[0], pts[-1]
    return v0 + (v1 - v0) * (W - w0) / (w1 - w0)


def drain1_size(wd: int, aw: int) -> tuple:
    """(LUT incl. 8 vendor adders' LUT, RAMB36) of a chain's one-input drain at beat W', accumulator word aw:
    the measured pair, else the measured one of the same accumulator word width class (512 / 256-bit words
    or narrower), else the largest measured (CHAIN_DRAIN_RUN keeps legal points on measured C)."""
    lut, bram, units = DRAIN1_OOC.get((wd, aw)) or max(DRAIN1_OOC.values())
    if (wd, aw) not in DRAIN1_OOC and aw < 16:
        bram = DRAIN_BRAM
    return lut + units * OPERATORS["vendor"]["add"][0], bram


def core(p: dict, wl: dict) -> dict:
    """Every term of the cycle model except the output tail (feas.py's Eq. 1 with no
    double-buffering): FactorFlow's levels carry these, this is their closed form."""
    M, C, P, Q, R, S = _layer(wl)
    G, cols, W = p["groups"], p["cols"], p["block_W"]
    f = p["clock_mhz"]
    _, ppg, nch, split = _groups(_layer(wl), G)
    Ph, Qh = hw_layer(P, Q)
    lin = knob(p, "linear")
    n_pos = positions(p, wl)       # positions the hardware computes (padded grid, or linear)
    n_mb = -(-M // cols)           # whole M-groups: M is padded to hw_channels when cols does not divide it
    n_pass = n_mb * ppg
    blocks = math.ceil(n_pos / W)
    lb, nwb = link_words(p)
    ctrl = knob(p, "grp_ctrl")
    chain = knob(p, "reduce") == "chain"
    if release(p) == RELEASE_2410:
        # the chained grp (groups 1..G-1, reduce chain) sets the pace: its write site also pops the chain
        grp_pass = blocks * (W + BLOCK_OVERHEAD_CTRL[ctrl] - (1 if knob(p, "grp_fuse_write") else 0)
                             + GRP_LINK_WORD_CYCLES * (nwb - 1)
                             + (CHAIN_BLOCK_CYCLES if chain else 0.0))
        c_wl = GRP_PASS_PER_COL * cols + GRP_PASS_CYCLES[ctrl] + (CHAIN_PASS_CYCLES if chain else 0.0)
    else:                          # Bambu 2026.11: the position loop is not pipelined
        grp_pass = blocks * (W // AFEED_PACK * GRP_ITER_CYCLES_2611 + GRP_BLOCK_OVERHEAD_2611)
        c_wl = GRP_PASS_OVERHEAD_2611 + GRP_PASS_PER_COL_2611 * cols
    rate, streamed, k = afeed_stream(wl, p)
    afeed_pass = rate * streamed
    # a narrow drain's word period (DRAIN_WORD_*): blocks x words a block x the period; a chain's drain has
    # one input (CHAIN_DRAIN_WORD_CYCLES)
    drain_pass = (blocks * nwb * (CHAIN_DRAIN_WORD_CYCLES[lb] if chain else drain_word_cycles(lb, G))
                  if nwb > 1 else 0.0)
    flow = ctrl == "flow"
    if flow:                       # no pass head; the drain takes a pair an iteration, its output beats and
        c_wl = 0.0                 # M-group ends cost a state or two each, spread over the M-group's passes
        drain_pass = n_pos + (FLOW_DRAIN_BEAT_CYCLES * -(-n_pos // OUTPUT_BEAT_POSITIONS) + FLOW_DRAIN_GROUP_CYCLES) / ppg
    lean = lean_drain(p) if knob(p, "drain_body") == "lean" else None
    if lean:                       # the lean drain's beat period (LEAN_*): it paces the pass if slower
        # (stream_last: the write site's NBO cycles in an M-group's last pass, spread over its passes)
        drain_pass = (blocks * lean["beat_cycles"]
                      + (LEAN_WRITE_CYCLES * -(-n_pos // OUTPUT_BEAT_POSITIONS) / ppg if p["stream_last"] else 0.0))
    pass_t = max(grp_pass + c_wl, afeed_pass, drain_pass)
    n_comp = n_pass * pass_t
    tm = ROUND_LATENCY_NS * 1e-3 * f
    if lin:                        # the input rows the linear stream touches (host_data.lin_rows)
        hw = (-(-n_pos // Q) + R - 1) * (Q + S - 1)
    else:
        hw = (Ph + R - 1) * (Qh + S - 1)          # pixels loaded: the zero-padded input
    load_rounds = nch * math.ceil(hw / (p["masters_per_afeed"] * p["line"]))
    round_cycles = tm + LOADER_ROUND_OVER_L[p["line"]]
    n_load = load_rounds * round_cycles
    w_beats = n_mb * cols * C * R * S / LANES
    per_beat = weight_beat_cycles(p["wline"], feeder_beats_per_pass(p)) + tm / p["wline"]
    n_w_own = w_beats / p["p_w"] * per_beat
    prefetch = min(w_beats, G * WEIGHT_FIFO_DEPTH) / p["p_w"] * per_beat
    n_w = n_w_own + max(0.0, n_load - prefetch)
    n_main = max(n_comp + n_load, n_w)
    pq_pad = blocks * W
    # the drain's pops of a narrow link take their own cycles: its adders get what is left
    drain_pop = blocks * (DRAIN_LINK_CYCLES_A + DRAIN_LINK_CYCLES_B * nwb) if nwb > 1 else 0.0
    nin = 1 if chain else G        # the drain's inputs: a chain's drain only accumulates
    adders = max(DRAIN_MIN_ADDERS,
                 math.ceil(nin * pq_pad / ((pass_t - drain_pop) * DRAIN_ADDER_EFFICIENCY) - 1e-9))
    if flow:                       # 2 positions x (G - 1 tree adds + 1 accumulate) an iteration, a unit each
        adders = 2 * G
    if lean:                       # the units Bambu binds (priced); spec/-C get lean["bambu_adders"]
        adders = lean["units"]
    # the chain's skew: group g's write site waits for group g-1's beat of the same block, written one
    # block later (after pair 2 of its next block); group 1 (the pace, a chained grp) starts
    # CHAIN_START_HOP_CYCLES after group 0 and every later group ends one chained block plus
    # CHAIN_HOP_CYCLES after its predecessor (the flush write); paid once, after the last pass
    chain_fill = (CHAIN_START_HOP_CYCLES + (G - 2) * (grp_pass / blocks + CHAIN_HOP_CYCLES)) if chain else 0.0
    nbo = -(-n_pos // OUTPUT_BEAT_POSITIONS)   # output beats a column per output-channel group
    return dict(n_pos=n_pos, n_valid=P * Q, P_hw=Ph, Q_hw=Qh, n_mb=n_mb, ppg=ppg, n_pass=n_pass, nch=nch, split=split,
                nbo=nbo, linear=lin, grp_ctrl=ctrl,
                blocks=blocks, pq_pad=pq_pad, grp_pass=grp_pass, c_wl=c_wl, afeed_k=k,
                afeed_pass=afeed_pass, pass_t=pass_t, n_comp=n_comp, tm=tm, hw=hw,
                load_rounds=load_rounds, round_cycles=round_cycles, n_load=n_load,
                w_beats=w_beats, per_beat=per_beat, n_w_own=n_w_own, prefetch=prefetch,
                n_w=n_w, n_main=n_main, drain_adders=adders, t_rt=XRT_OVERHEAD_US * f,
                link_bits=lb, link_words=nwb, drain_pop=drain_pop, drain_pass=drain_pass,
                reduce="chain" if chain else "drain", drain_inputs=nin, chain_fill=chain_fill)


def _matches(p: dict, wl: dict, built, keys) -> bool:
    def val(q, k):
        return (link_bits(q) if k == "link_bits" else q.get(k, KNOB_DEFAULTS[k]) if k in KNOB_DEFAULTS
                else q[k])
    return (all(val(p, k) == val(built[2], k) for k in keys)
            and (wl is None or _layer(wl) == built[1]))


TAIL_KEYS = ("groups", "cols", "block_W", "pe", "stream_last", "link_bits", "reduce")


def _stream_fraction(built) -> float:
    """The remaining fraction of the full tail with stream_last, fitted on a board run:
    (card cycles - main - XRT) / full tail, at the clock it ran at."""
    name, layer, shape, mhz, cycles, _ = built
    wl = dict(zip(("M", "C", "P", "Q", "R", "S"), layer))
    c = core(dict(shape, precision="fp32", clock_mhz=mhz, release=RELEASE_2410), wl)
    return (cycles - c["n_main"] - c["t_rt"]) / full_tail(wl)


def full_tail(wl: dict, p: dict = None) -> float:
    """Without stream_last every output beat costs the fitted 2.864 cycles after its
    group's last pass (Eq. 5); the output beats are the hardware's (padded grid or linear)."""
    if p is not None and knob(p, "linear"):
        n = positions(p, wl)
    else:
        Ph, Qh = hw_layer(wl["P"], wl["Q"])
        n = Ph * Qh
    M = wl["M"] if p is None else hw_channels(wl["M"], p["cols"])
    return M * math.ceil(n / 16) * TAIL_CYCLES_PER_OUTPUT_BEAT


STREAM_FRACTION = {b[0]: _stream_fraction(b) for b in BUILT if b[2]["stream_last"]}


def tail(p: dict, wl: dict, c: dict = None) -> tuple:
    """(output-tail cycles, how they were priced): the output tail, plus a chain's skew (chain_fill)."""
    c = c or core(p, wl)
    n, how = _tail(p, wl, c)
    if c["chain_fill"]:
        return n + c["chain_fill"], how + f"; + chain skew {c['chain_fill']:.1f} (G-1 hops, CHAIN_HOP_CYCLES)"
    return n, how


def _tail(p: dict, wl: dict, c: dict) -> tuple:
    full = full_tail(wl, p)
    if not p["stream_last"]:
        return full, "full tail: every output beat 2.864 cycles (Eq. 5)"
    for b in BUILT:
        if b[2]["stream_last"] and _matches(p, wl, b, TAIL_KEYS):
            frac = STREAM_FRACTION[b[0]]
            return frac * full, f"stream_last, remaining fraction {frac:.4f} fitted on {b[0]}"
    if is_flow(p):                 # the dummy pass and the words after the last one, 2 cycles each; no more: every
        extra = c["n_pos"] + 2 * F_.tail_words(c["n_pos"], p["groups"], c["n_pass"])     # M-group's beats leave during the next
        beats = p["cols"] * math.ceil(c["n_pos"] / 16) * TAIL_CYCLES_PER_OUTPUT_BEAT
        return extra + beats, (f"flow: dummy pass and tail words {extra:.0f}, the last M-group's {beats:.0f} write cycles")
    ob_col = math.ceil(c["n_pos"] / 16)
    write_group = p["cols"] * ob_col * TAIL_CYCLES_PER_OUTPUT_BEAT
    exposed = c["n_mb"] if ob_col > DRAIN_OUT_FIFO_DEPTH else 1
    return (exposed * max(0.0, write_group - c["pass_t"]),
            f"stream_last, structural: {exposed} group(s) x max(0, {write_group:.1f} writes - "
            f"{c['pass_t']:.1f} last pass)")


def predict(p: dict, wl: dict) -> dict:
    """The closed form of the whole prediction: FactorFlow's latency for this point must
    equal n_main, and n_main + fixed_cycles = cycles (the tests check both)."""
    c = core(p, wl)
    n_tail, how = tail(p, wl, c)
    fixed = n_tail + c["t_rt"]
    cycles = c["n_main"] + fixed
    return dict(c, n_tail=n_tail, tail_how=how, fixed_cycles=fixed, cycles=cycles,
                time_ms=cycles / (p["clock_mhz"] * 1e3))


def fixture_cycles(p: dict, wl: dict, latency: int) -> float:
    """The prediction in the composed fixture's convention (run_fixture.sh): every memory round
    pays `latency` cycles (axi_mem LATENCY) instead of ROUND_LATENCY_NS at the clock, and there
    is no XRT launch. The clock enters core() only through those two terms."""
    pr = predict(dict(p, clock_mhz=latency / (ROUND_LATENCY_NS * 1e-3)), wl)
    return pr["n_main"] + pr["n_tail"]


def afeed_rate_k8_fit() -> tuple:
    """(rate, [rate per fixture]): the K = 8 afeed rate at which fixture_cycles() (latency 21)
    reproduces each AFEED_K8_FIXTURES run (afeed-paced, nd), by bisection; the rate is their mean."""
    global AFEED_RATE_K8
    base = dict(precision="fp32", line=1, wline=4, masters_per_afeed=2, p_w=2, stream_last=False,
                pe="vendor", clock_mhz=100, release=RELEASE_2410, link_bits=0, grp_ctrl="nd")
    keep, rates = AFEED_RATE_K8, []
    try:
        for layer, shape, cyc in AFEED_K8_FIXTURES:
            wl = dict(zip(("M", "C", "P", "Q", "R", "S"), map(int, layer.split(","))))
            p = dict(base, **shape)
            lo, hi = 1.0, 1.5
            for _ in range(60):
                AFEED_RATE_K8 = (lo + hi) / 2
                lo, hi = (AFEED_RATE_K8, hi) if fixture_cycles(p, wl, 21) < cyc else (lo, AFEED_RATE_K8)
            rates.append((lo + hi) / 2)
    finally:
        AFEED_RATE_K8 = keep
    return sum(rates) / len(rates), rates


AFEED_RATE_K8 = round(afeed_rate_k8_fit()[0], 6)


# ============================================================================ resources
def _resources_raw(p: dict, wl: dict, bd) -> dict:
    """The module-by-module sum, before the residual, in the point's release."""
    return (_resources_raw_2410 if release(p) == RELEASE_2410 else _resources_raw_2611)(p, wl, bd)


def _parts_2410(p: dict, wl: dict) -> dict:
    """The per-module terms of the 2024.10 price (_resources_raw_2410 sums them; module_sizes()
    gives them per instance for the floorplan)."""
    c = core(p, wl)
    G, cols, W, pe = p["groups"], p["cols"], p["block_W"], p["pe"]
    ops, ven = OPERATORS[pe], OPERATORS["vendor"]
    adders = c["drain_adders"]
    pe_col_lut = (MULS_PER_COL * (ops["mul"][0] - ven["mul"][0])
                  + ADDS_PER_COL * (ops["add"][0] - ven["add"][0]))
    grp_col = GRP_LUT_PER_COL * ONEHOT_GRP * (1 + GRP_LUT_W_SLOPE * (W - 16)) + pe_col_lut
    if knob(p, "grp_ctrl") == "nd":
        grp_col += GRP_ND_LUT_PER_COL
    if knob(p, "grp_coalesce"):        # the merged register pairs (coalesce_regs.py), OOC below
        grp_col += GRP_COALESCE_LUT_PER_COL + GRP_COALESCE_LUT_PER_GRP / cols
    if knob(p, "grp_fuse_write"):      # the writers' data muxes and the fused state (fuse_write.py), OOC below
        grp_col += GRP_FUSE_LUT_PER_COL_W * W
    if knob(p, "grp_zero_reset"):      # the zero-leg muxes as resets (zero_reset.py), OOC below
        grp_col += GRP_ZR_IN_KERNEL * (GRP_ZR_LUT_PER_COL + GRP_ZR_LUT_PER_COL_W * W)
    if is_flow(p):                     # its own OOC (FLOW_GRP_*), the fp cores at the operators' price
        grp_col = (FLOW_GRP_LUT_COL + FLOW_GRP_LUT / cols
                   + MULS_PER_COL * ops["mul"][0] + ADDS_PER_COL * ops["add"][0])
    grp_col += knob(p, "grp_lut_adders") * ADD_LUT_DELTA
    lb, nwb = c["link_bits"], c["link_words"]
    wd = lb // 32                     # the drain's own beat: W positions, or a narrow link's L/32
    chain = c["reduce"] == "chain"
    drain = (drain1_size(wd, drain_acc_word(p))[0] if chain else      # a chain's drain: one input (OOC)
             (DRAIN_LUT_A + DRAIN_LUT_G * G + DRAIN_LUT_B * G * wd)) \
        + DRAIN_MIN_ADDERS * (ops["add"][0] - ven["add"][0]) + (adders - DRAIN_MIN_ADDERS) * ops["add"][0]
    if knob(p, "drain_body") == "lean":   # its own measured fit (LEAN_DRAIN_OOC), the adders as above
        drain = (lean_drain_size(p)[0] + DRAIN_MIN_ADDERS * (ops["add"][0] - ven["add"][0])
                 + (adders - DRAIN_MIN_ADDERS) * ops["add"][0])
    if is_flow(p):
        drain = FLOW_DRAIN_LUT + FLOW_DRAIN_LUT_G * G + adders * ops["add"][0]
    fifo_grp_drain = (FIFO_LUT_512 - 296) + FIFO_LUTRAM_PER_BIT * lb      # 32 x W bits, or the link's
    if nwb > 1:                       # the narrow link's word stores in the grp
        grp_col += GRP_LINK_LUT_PER_COL
    wa, wb = wfeed_ooc_lut(p["wline"], knob(p, "wline_count"))
    afeed_bram = 8 * max(1, _ceil_pow2(c["nch"] * c["hw"]) // 512) + AFEED_CACHE_BRAM[p["line"]]
    # the chained grp (groups 1..G-1): its root logic (OOC, chain_grp_lut_col(W), CHAIN_GRP_OOC) and one more adder a column
    grpc_col = grp_col + chain_grp_lut_col(W) + ops["add"][0] if chain else grp_col
    drain_bram = drain1_size(wd, drain_acc_word(p))[1] if chain else DRAIN_BRAM
    if knob(p, "drain_body") == "lean":
        drain_bram = lean_drain_size(p)[1]
    if is_flow(p):
        drain_bram = 0
    grp_adds_dsp = ADDS_PER_COL - knob(p, "grp_lut_adders")      # tree adders a column that use DSPs
    if is_flow(p):                    # the flow afeed's two buffer copies, AFEED_FLOW_BRAM_PER_BANK each (MEASURED)
        afeed_bram = (2 * AFEED_FLOW_BRAM_PER_BANK * max(1, _ceil_pow2(c["nch"] * c["hw"]) // 512)
                      + AFEED_CACHE_BRAM[p["line"]])
    return dict(grp_adds_dsp=grp_adds_dsp, c=c, ops=ops, adders=adders, grp_col=grp_col, grpc_col=grpc_col, chain=chain, drain=drain,
                drain_bram=drain_bram,
                fifo_grp_drain=fifo_grp_drain, wa=wa, wb=wb, afeed_bram=afeed_bram,
                wfeed_bram=wfeed_bram(p["wline"], knob(p, "wline_count")))


def module_sizes(p: dict, wl: dict) -> dict:
    """{kind: (LUT, DSP, RAMB36) of ONE instance} as this model prices them (Bambu 2024.10),
    FIFOs apart (floorplan.fifo_size prices them by width)."""
    q = _parts_2410(p, wl)
    G, cols, ops = p["groups"], p["cols"], q["ops"]
    chain = {"grpc": (cols * q["grpc_col"], cols * (MULS_PER_COL * ops["mul"][1] + (ADDS_PER_COL + 1) * ops["add"][1]),
                      0)} if q["chain"] else {}
    return {**chain,
            "grp": (cols * q["grp_col"] + (WPACE_LUT + FIFO_LUT_512 if is_flow(p) else 0), cols * (MULS_PER_COL * ops["mul"][1] + q["grp_adds_dsp"] * ops["add"][1]), 0),
            "drain": (q["drain"], q["adders"] * ops["add"][1], q["drain_bram"]),
            "afeed": (AFEED_LUT[p["line"]] - (AFEED_FLOW_LUT_LESS if is_flow(p) else 0), 0, q["afeed_bram"]),
            "wfeed": (q["wa"] + q["wb"] * G / p["p_w"], 0, q["wfeed_bram"]),
            "merge": (MERGE_LUT * cols / 8, 0, 0), "writer": (WRITER_LUT, 0, 0)}


def _platform_lut(p: dict, bundles: int, bd) -> float:
    """The LUT outside the kernel (shell, hmss_0, AXI plumbing); a flow point's also what its kernel synthesizes
    above this model (FLOW_*: measured), and then no RESIDUAL_LUT is added (resources())."""
    if is_flow(p):
        return (FLOW_PLATFORM_LUT + FLOW_PLATFORM_LUT_PER_BUNDLE * (bundles - INFRA_BUNDLES)
                + FLOW_KERNEL_LUT_G * p["groups"])
    return bd.shell["lut"] + INFRA_LUT + BUNDLE_INFRA_LUT * (bundles - INFRA_BUNDLES)


def _resources_raw_2410(p: dict, wl: dict, bd) -> dict:
    q = _parts_2410(p, wl)
    c, ops, adders = q["c"], q["ops"], q["adders"]
    G, cols = p["groups"], p["cols"]
    grp_col, drain, fifo_grp_drain = q["grp_col"], q["drain"], q["fifo_grp_drain"]
    wfeed = p["p_w"] * q["wa"] + q["wb"] * G          # p_w feeders of G / p_w outputs each
    bundles = G * p["masters_per_afeed"] + p["p_w"] + 1
    ngc = G - 1 if q["chain"] else 0                  # chained grps (reduce chain: groups 1..G-1)
    lut = (_platform_lut(p, bundles, bd) + TOP_LUT
           + (G - ngc) * cols * grp_col + ngc * cols * q["grpc_col"]
           + G * (AFEED_LUT[p["line"]] - (AFEED_FLOW_LUT_LESS if is_flow(p) else 0))
           + cols * drain
           + MERGE_LUT * cols / 8 + WRITER_LUT + wfeed
           + G * FIFO_LUT_1024 + (G + cols + 1) * FIFO_LUT_512 + G * cols * fifo_grp_drain
           + (G * (WPACE_LUT + FIFO_LUT_512) if is_flow(p) else 0))     # the weight pacers and their fifos
    dsp = (bd.shell["dsp"]
           + G * cols * (MULS_PER_COL * ops["mul"][1] + q["grp_adds_dsp"] * ops["add"][1])
           + ngc * cols * ops["add"][1]
           + cols * adders * ops["add"][1])
    afeed_bram = q["afeed_bram"]
    bram = (bd.shell["bram"] + G * afeed_bram + cols * q["drain_bram"] + p["p_w"] * q["wfeed_bram"])
    return {"lut": lut, "dsp": dsp, "bram": bram, "bundles": bundles}


# Registers (2026-12-21), whole device, Bambu 2024.10. grp: OOC of the nd grp (polar_lean/grp1/NOTE.md table B, c4 W8 /
# c8 W8 / c8 W10 / c8 W16): 20,174 / 36,568 / 37,851 / 41,694, coalesced 15,787 / 28,378 / 29,659 / 33,502, coalesced and
# fused 15,276 / 27,355 / 28,379 / 31,456 -> a grp + a column + a column and position over 8. Drain: LEAN_DRAIN_OOC's FF
# (least squares by hand: residuals below 5%), the shipped wide drain from the kernel syntheses of s2n1 (11,072 at G 4
# W 16) and g8c4free (25,258 at G 8 W 16), floor 2,962 (g8c8n128's narrow one). The rest from the kernel syntheses of
# s2n1, g8c4free, g8c8n128 and their routed totals (polar_lean/util): the shell's 136,116, routed minus synthesis 72,686
# at 10 bundles and ~4,900 a bundle more, afeed 8,850, feeder 2,055 (+1,070 a line beat with wline_count 1), merge 523 a
# column, writer 3,015. CHECK against routed totals the fit has not seen: g64ff 510,117 (512,896 routed, -0.5%), g4c8free
# 437,162 (430,875, +1.5%).
GRP_FF = {"nested": (3_780.0, 4_098.5, 80.0), "coalesced": (3_196.0, 3_148.0, 80.0), "fused": (3_197.0, 3_020.0, 64.0)}
LEAN_DRAIN_FF = (1_273.0, 165.0, 61.5)          # a, G, G x W
CHAIN_GRP_FF = 62_904 / 41_694                  # the chained grp against the grp (OOC, c8 W16)


def registers(p: dict, wl: dict, c: dict = None) -> float:
    """Flip-flops of the whole device, shell included (Bambu 2024.10; see above)."""
    c = c or core(p, wl)
    G, cols, W = p["groups"], p["cols"], p["block_W"]
    bundles = G * p["masters_per_afeed"] + p["p_w"] + 1
    a, b, w = GRP_FF["fused" if knob(p, "grp_fuse_write") else "coalesced" if knob(p, "grp_coalesce") else "nested"]
    grp = a + cols * (b + w * (W - 8))
    if is_flow(p):
        grp = FLOW_GRP_FF + FLOW_GRP_FF_COL * cols + WPACE_FF
    ngc = G - 1 if c["reduce"] == "chain" else 0
    wd = c["link_bits"] // 32
    if is_flow(p):
        drain = FLOW_DRAIN_FF + FLOW_DRAIN_FF_G * G
    elif knob(p, "drain_body") == "lean":
        drain = LEAN_DRAIN_FF[0] + LEAN_DRAIN_FF[1] * G + LEAN_DRAIN_FF[2] * G * W
    else:
        drain = max(2_962.0, -3_117 + 221.7 * (1 if ngc else G) * wd)
    wfeed = p["p_w"] * (2_055 + (1_070 * p["wline"] if knob(p, "wline_count") == 1 and p["wline"] > 1 else 0))
    return (136_116 + 72_686 + 4_900 * (bundles - INFRA_BUNDLES) + (G - ngc) * grp + ngc * grp * CHAIN_GRP_FF
            + cols * drain + G * (8_850 - (AFEED_FLOW_FF_LESS if is_flow(p) else 0)) + wfeed + 523 * cols + 3_015 + 15 * (2 * G + cols + 1 + G * cols) + 600)


# The LUT the module-by-module sum misses (platform ULP, replication): routed rso minus
# the model at rso's shape (feas.py's residual; s2n1 is then +1.0%, 487,202 vs 482,418).
_RSO = next(b for b in BUILT if b[0] == "rso")
RESIDUAL_LUT = RSO_ROUTED_LUT - _resources_raw(
    dict(_RSO[2], precision="fp32", clock_mhz=100, release=RELEASE_2410),
    dict(zip(("M", "C", "P", "Q", "R", "S"), _RSO[1])), BOARDS["alveo-u55c"])["lut"]


# ---------------------------------------------------------------- resources, Bambu 2026.11
# Per module, the KERNEL SYNTHESIS of the two 2026.11 builds (Vitis' synthesis of ulp_panda_1_0:
# HLS 2026.11, vendor splice with latency-1 cores, one-hot; report_utilization -hierarchical
# -hierarchical_depth 3 on the synthesized checkpoint; LUT each, DSP each, BRAM36 each):
#   s2n1 = dRP3/s2n1_b2611: 128-ch, 4 groups x 8 cols, W16 l1 lw1 m2 stream, 512 MACs.
#          /scratch/dguarnizo/polar_d/d4/s2n1_b2611_hier.rpt (the build's cached synthesis,
#          build/.ipcache/a/1/a13bcd8636712be7/ulp_panda_1_0.dcp). Kernel 504,363 / 2,112 / 370.
#          ROUTED whole device (impl_1_full_util_routed.rpt): 620,335 LUT, 2,116 DSP, 568 BRAM,
#          clk_kernel_00 WNS +0.094 ns at 10 ns (MC 3) -> 100.95 MHz (routed_clock.py).
#          NOT 504,363 placed (F255 read the kernel synthesis as the placed total): the 2026.11
#          s2n1 is +28.6% LUT over the 2024.10 one (482,418 routed), not +4.5%.
#   g8c8 = dRP3/g8c8_b2611: 128-ch, 8 groups x 8 cols, W16 l1 lw1 m1 stream, 1,024 MACs.
#          /scratch/dguarnizo/calib2611/g8c8_b2611_hier.rpt (vpl ulp_panda_1_0_synth_1).
#          Kernel 976,016 / 4,112 / 372. FAILED PLACEMENT: the post-synthesis DRC asked
#          1,039,189 LUT of the dynamic region's 1,146,240 (s2n1 asked 567,536, then routed),
#          place_design 'Unplaced instances found' after 4.8 h (impl_1_runme.log). -> FAILED_2611.
SYNTH_2611 = {
    "s2n1": {"G": 4, "cols": 8, "nch": 2, "hw": 900, "adders": 8,
             "grp": (62_118.0, 496, 0), "drain": (20_650.5, 16, 32), "afeed": (16_175.0, 0, 28.5),
             "merge": (2_480, 0, 0), "wfeed": (2_250, 0, 0), "writer": (2_962, 0, 0),
             "fifo512": (314.2, 0, 0), "fifo1024": (621.5, 0, 0), "glue": (1_449 + 219, 0, 0),
             "kernel": (504_363, 2_112, 370)},
    "g8c8": {"G": 8, "cols": 8, "nch": 1, "hw": 900, "adders": 9,
             "grp": (62_090.8, 496, 0), "drain": (38_506.1, 18, 32), "afeed": (16_040.0, 0, 14.5),
             "merge": (2_470, 0, 0), "wfeed": (4_216, 0, 0), "writer": (2_962, 0, 0),
             "fifo512": (314.5, 0, 0), "fifo1024": (621.2, 0, 0), "glue": (2_140 + 688, 0, 0),
             "kernel": (976_016, 4_112, 372)},
}
S2N1_2611_ROUTED = {"lut": 620_335, "dsp": 2_116, "bram": 568}
_K = SYNTH_2611
# grp: the same 8-column grp in both, 62,118 and 62,091: 7,763 LUT a column (2024.10's model:
# 7,143). Its W dependence is not measured on 2026.11: 2024.10's +0.664%/position is assumed.
GRP_LUT_PER_COL_2611 = (_K["s2n1"]["grp"][0] + _K["g8c8"]["grp"][0]) / (2 * 8)
# PE kind: the routed OOC 16-row column per MAC (/scratch/dguarnizo/polar_a/pe/pe_options.json):
# Bambu 2026.11's own units 491.81 LUT, the vendor splice 259.62 -> +232.19 a MAC, 16 a column.
PE_LUT_PER_MAC_2611 = {"vendor": 259.62, "bambu": 491.81}
# drain: G inputs, W16: 20,650.5 at G 4 (8 adders), 38,506.1 at G 8 (9 adders; the 9th priced
# as an adder below). Taken linear in G x W like 2024.10's (feas.py), so W is ASSUMED.
_d4 = _K["s2n1"]["drain"][0]
_d8 = _K["g8c8"]["drain"][0] - (9 - DRAIN_MIN_ADDERS) * OPERATORS["vendor"]["add"][0]
DRAIN_LUT_B_2611 = (_d8 - _d4) / ((8 - 4) * 16)
DRAIN_LUT_A_2611 = _d4 - DRAIN_LUT_B_2611 * 4 * 16
DRAIN_BRAM_2611 = 32            # both drains (784 positions); 2024.10's were 16
# afeed (line 1): 16,175 holding 2 chunks, 16,040 holding 1: flat (mean); line 2/4 caches ASSUMED
# to add what they added on 2024.10 (AFEED_LUT). BRAM36 = 0.5 + words / 64 (512-bit words =
# chunks x pixels: 1,800 -> 28.5, 900 -> 14.5, exact on both).
AFEED_LUT_2611 = (_K["s2n1"]["afeed"][0] + _K["g8c8"]["afeed"][0]) / 2
AFEED_BRAM_PER_WORD_2611 = (28.5 - 14.5) / (1_800 - 900)
AFEED_BRAM_BASE_2611 = 14.5 - AFEED_BRAM_PER_WORD_2611 * 900
# wfeed: one output FIFO per group: 2,250 at G 4, 4,216 at G 8 -> 284 + 491.5 G (wline 1; the
# wline-4 cache ASSUMED to add 2024.10's WFEED_CACHE_LUT / BRAM)
WFEED_LUT_G_2611 = (_K["g8c8"]["wfeed"][0] - _K["s2n1"]["wfeed"][0]) / 4
WFEED_LUT_A_2611 = _K["s2n1"]["wfeed"][0] - 4 * WFEED_LUT_G_2611
MERGE_LUT_2611 = (_K["s2n1"]["merge"][0] + _K["g8c8"]["merge"][0]) / 2       # 8 columns
WRITER_LUT_2611 = 2_962
FIFO_LUT_512_2611 = (_K["s2n1"]["fifo512"][0] + _K["g8c8"]["fifo512"][0]) / 2
FIFO_LUT_1024_2611 = (_K["s2n1"]["fifo1024"][0] + _K["g8c8"]["fifo1024"][0]) / 2
GLUE_LUT_2611 = (_K["s2n1"]["glue"][0] + _K["g8c8"]["glue"][0]) / 2      # AXI-Lite translator + top
# Synthesis -> routed whole device: s2n1 routed 620,335 = shell 107,889 + kernel synthesis
# 504,363 + 8,083 (the rest of the dynamic region net of what opt_design trimmed). Taken
# ADDITIVE (one routed 2026.11 point): RESIDUAL_LUT_2611 anchors the sum on it.


def _resources_raw_2611(p: dict, wl: dict, bd) -> dict:
    c = core(p, wl)
    G, cols, W, pe = p["groups"], p["cols"], p["block_W"], p["pe"]
    ops, ven = OPERATORS[pe], OPERATORS["vendor"]
    adders = c["drain_adders"]
    grp_col = (GRP_LUT_PER_COL_2611 * (1 + GRP_LUT_W_SLOPE * (W - 16))
               + LANES * (PE_LUT_PER_MAC_2611[pe] - PE_LUT_PER_MAC_2611["vendor"]))
    drain = (DRAIN_LUT_A_2611 + DRAIN_LUT_B_2611 * G * W
             + DRAIN_MIN_ADDERS * (ops["add"][0] - ven["add"][0])
             + (adders - DRAIN_MIN_ADDERS) * ops["add"][0])
    fifo_grp_drain = (FIFO_LUT_512_2611 - 296) + FIFO_LUTRAM_PER_BIT * c["link_bits"]
    # p_w feeders of G / p_w outputs each: the per-output part is G's, the rest per feeder
    wfeed = p["p_w"] * (WFEED_LUT_A_2611 + (WFEED_CACHE_LUT if p["wline"] > 1 else 0)) + WFEED_LUT_G_2611 * G
    bundles = G * p["masters_per_afeed"] + p["p_w"] + 1
    lut = (bd.shell["lut"] + GLUE_LUT_2611 + BUNDLE_INFRA_LUT * (bundles - INFRA_BUNDLES)
           + G * cols * grp_col
           + G * (AFEED_LUT_2611 + AFEED_LUT[p["line"]] - AFEED_LUT[1])
           + cols * drain
           + MERGE_LUT_2611 * cols / 8 + WRITER_LUT_2611 + wfeed
           + G * FIFO_LUT_1024_2611 + (G + cols + 1) * FIFO_LUT_512_2611 + G * cols * fifo_grp_drain)
    dsp = (bd.shell["dsp"]
           + G * cols * (MULS_PER_COL * ops["mul"][1] + ADDS_PER_COL * ops["add"][1])
           + cols * adders * ops["add"][1])
    afeed_bram = (AFEED_BRAM_BASE_2611 + AFEED_BRAM_PER_WORD_2611 * c["nch"] * c["hw"]
                  + AFEED_CACHE_BRAM[p["line"]])
    bram = (bd.shell["bram"] + G * afeed_bram + cols * DRAIN_BRAM_2611
            + (WFEED_CACHE_BRAM * p["wline"] * p["p_w"] if p["wline"] > 1 else 0))
    return {"lut": lut, "dsp": dsp, "bram": bram, "bundles": bundles}


_S2N1_2611 = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
                  p_w=1, stream_last=True, pe="vendor", clock_mhz=100, release=RELEASE_2611, link_bits=0)
_G8C8_2611 = dict(_S2N1_2611, groups=8, masters_per_afeed=1)
RESIDUAL_LUT_2611 = S2N1_2611_ROUTED["lut"] - _resources_raw_2611(
    _S2N1_2611, dict(zip(("M", "C", "P", "Q", "R", "S"), L128)), BOARDS["alveo-u55c"])["lut"]


def resources(p: dict, wl: dict, bd=None) -> dict:
    """{lut, dsp, bram, bundles} on the whole device, shell included, in the point's release.
    A requested clock above 100 MHz adds CLOCK_REQ_LUT_FRAC of the LUTs (timing-driven replication)."""
    r = _resources_raw(p, wl, bd or BOARDS[DEFAULT_BOARD])
    res = 0 if is_flow(p) else RESIDUAL_LUT if release(p) == RELEASE_2410 else RESIDUAL_LUT_2611
    lut_total = r["lut"] + res
    if p["clock_mhz"] > 100:
        lut_total *= 1 + CLOCK_REQ_LUT_FRAC
    return {"lut": round(lut_total), "dsp": round(r["dsp"]),
            "bram": round(r["bram"]), "bundles": r["bundles"],
            # registers are a limited resource since 2026-12-21 (the board's budget); never modelled on 2026.11
            **({"ff": round(registers(p, wl))} if release(p) == RELEASE_2410 else {})}


def spec_resources(p: dict, wl: dict, bd) -> dict:
    """resources() as ff_arch.json records it: without the registers for a point that needs none of the 2026-12-21
    parameters, so every file written before they were modelled is still reproduced field for field."""
    r = resources(p, wl, bd)
    if not (is_flow(p) or knob(p, "grp_lut_adders") or wl["M"] % p["cols"]):
        r.pop("ff", None)
    return r


# A design at least as large as g8c8 does not place (dRP3/g8c8_b2611, 2026-11-15: the DRC asked
# 1,039,189 of the dynamic region's 1,146,240 LUT, place_design left instances unplaced after
# 4.8 h). The bound is the model's own price of that build, so a point is 'failed' when the
# model prices it at least as high as it prices the design that failed.
FAILED_2611 = {"lut": resources(_G8C8_2611, dict(zip(("M", "C", "P", "Q", "R", "S"), L128)))["lut"],
               "basis": "{lut:,} LUT >= the model's price of g8c8_b2611 (128-ch 8 groups x 8 cols, "
                        "Bambu 2026.11), which FAILED placement: unplaced instances after 4.8 h, "
                        "1,039,189 of 1,146,240 dynamic-region LUT asked (F255)"}


# ============================================================================ routability
# The point's best SLR floorplan (src/design_flow/rowsplit/floorplan.py, RowSplitPrice: the same
# cost model as the floorplan stage 4 writes, searched in counts). Module sizes: the in-kernel
# synthesis of g8c8m2l2 per module kind (floorplan.SIZES_2410, Bambu 2024.10, MEASURED), scaled
# per resource by this model's own ratio between the point and g8c8m2l2 (module_sizes()), so at
# the failed build the floorplan sees exactly what Vivado placed; FIFOs by width
# (floorplan.fifo_size). Bambu 2024.10 points only (the sizes are 2024.10's).
FP_ANCHOR = dict(precision="fp32", groups=8, cols=8, block_W=16, line=2, wline=4, masters_per_afeed=2,
                 p_w=1, stream_last=True, pe="vendor", clock_mhz=100, release=RELEASE_2410, link_bits=0)
FP_ANCHOR_LAYER = dict(zip(("M", "C", "P", "Q", "R", "S"), L128))
FP_KINDS = ("grp", "drain", "afeed", "wfeed", "merge", "writer")


@functools.lru_cache(maxsize=None)
def _floorplan_module():
    import importlib.util
    path = os.path.join(_SRC, "design_flow", "rowsplit", "floorplan.py")
    spec_ = importlib.util.spec_from_file_location("rowsplit_floorplan", path)
    mod = importlib.util.module_from_spec(spec_)
    spec_.loader.exec_module(mod)
    return mod


@functools.lru_cache(maxsize=None)
def _anchor_sizes() -> dict:
    return module_sizes(FP_ANCHOR, FP_ANCHOR_LAYER)


def floorplan_sizes(p: dict, wl: dict) -> dict:
    """{kind: (LUT, DSP, RAMB36) of one instance} for the floorplan (see above)."""
    meas, anc, mine = _floorplan_module().SIZES_2410, _anchor_sizes(), module_sizes(p, wl)
    # the chained grp (reduce chain) is scaled from the measured grp, as the grp
    out = {k: tuple(meas[b][r] * mine[k][r] / anc[b][r] if anc[b][r] else mine[k][r] for r in range(3))
           for k, b in [(k, k) for k in FP_KINDS] + ([("grpc", "grp")] if "grpc" in mine else [])}
    if is_flow(p):    # the flow afeed's RAMB36 is measured as such (AFEED_FLOW_BRAM_PER_BANK), not via the anchor's ratio
        out["afeed"] = out["afeed"][:2] + (mine["afeed"][2],)
    return out


def floorplan_price(p: dict, wl: dict):
    """The point's best floorplan against the routed envelope (floorplan.price_rowsplit), or None
    for a release whose module sizes were never measured (2026.11)."""
    if release(p) != RELEASE_2410:
        return None
    lb, _ = link_words(p)
    return _floorplan_module().price_rowsplit(p["groups"], p["cols"], p["p_w"], p["masters_per_afeed"],
                                              lb, floorplan_sizes(p, wl), chain=knob(p, "reduce") == "chain")


def _floorplan_text(fp) -> str:
    F = _floorplan_module()
    env = (f"whole design per SLR: LUT <= {F.ENVELOPE[0]}, DSP <= {F.ENVELOPE[1]}, BRAM <= {F.ENVELOPE[2]} "
           f"of its sites, wire <= {F.WIRE_ENVELOPE / 1e6:.2f} M CLB, SLL <= {round(F.SLL_ENVELOPE * F.SLL_PER_BOUNDARY):,}")
    if fp.get("bound"):
        return (f"kernel + platform need {max(fp['fill_total']):.3f} of the envelope summed over the three "
                f"SLRs, more than 1.0 anywhere ({env})")
    wl_ = fp["whole"]
    return (f"best SLR floorplan: whole-design LUT {'/'.join(f'{w[0]:.3f}' for w in wl_)}, BRAM "
            f"{'/'.join(f'{w[2]:.3f}' for w in wl_)}, wire "
            f"{'/'.join(f'{w:.3f}' for w in fp['wire'])} of its limit (SLR0/1/2), SLL {fp['sll'][0]:,} / {fp['sll'][1]:,} "
            f"(boundary 0|1 / 1|2), pressure {fp['pressure']:.4f} against the routed envelope ({env}: "
            f"the largest routed design's, a necessary condition, not a measured threshold)")


# ============================================================================ evidence
FLOW_EVIDENCE = ("composed fixtures bit-exact (Bambu 2024.10, latency 21, /scratch/dguarnizo/polar_512b/fx): 30,64,7,7 4g8c "
                 "wline 1 (a, Verilator) and wline 32 (e, xsim); 8,64,7,7 2g3c (h) and 48,64,7,7 2g3c (i)")
LUT_ADDERS_EVIDENCE = ("fp_add_l0_nodsp in 27 of the 45 adders of a 2g3c kernel, the shipped form (Xilinx cores, one-hot, "
                       "mk_deploy.sh's top_level.v) bit-exact in xsim (polar_512b/fx/h_ship); routed OOC 6.42 ns alone")
# Output padding (hw_layer): the padded grid is an ordinary larger layer on a zero-padded input.
# Bit-exact on 32,64,7,7,3,3 (8 x 8 grid, odd Q), 2048/2048 each: /scratch/dguarnizo/polar_c/pad/p1
# (4g2c/W16/lw1/stream), pad/p2 (4g8c/W8/m1/dump), c4/pick (FF's pick, 4g2c/W16/lw4/stream).
PADDING_EVIDENCE = {r: ("cosim", "padded output grid (hw_layer): " + COSIM[r]
                        + " on 32,64,7,7,3,3" + (" (p1, p2, FF's pick)" if r == RELEASE_2611 else " (p1, p2)"))
                    for r in RELEASES}


def _evidence(p: dict, wl: dict) -> dict:
    """{feature: (tag, basis)} for point p; legal() has already refused what the
    generators cannot build, so nothing here stands in for a generator limit."""
    c = core(p, wl)
    G, W, cols, f = p["groups"], p["block_W"], p["cols"], p["clock_mhz"]
    taps = wl["R"] * wl["S"]
    rel = release(p)
    cz = COSIM[rel]
    ev = {"precision": ("measured", "fp32: " + CARD_2410),
          "release": ("measured", RELEASE_CARD[rel])}
    if G == 4:
        ev["groups"] = ("measured", "4 groups: " + CARD_2410 + " (rsp80, rsn, rsl, rso, s2n1)")
    elif G in COSIM_GROUPS:
        ev["groups"] = ("cosim", f"{G} groups: {cz} {COSIM_GROUPS[G]}")
    else:
        ev["groups"] = ("unproven", f"{G} groups: never built")
    if c["ppg"] % taps:
        ev["taps_split"] = ("cosim", "taps split across groups: " + cz + " R2")
    if cols == 8:
        ev["cols"] = ("measured", "8 columns: " + CARD_2410)
    elif cols in COSIM_COLS:
        ev["cols"] = ("cosim", f"{cols} columns: {cz} {COSIM_COLS[cols]}")
    else:
        ev["cols"] = ("unproven", f"{cols} columns: never built")
    tag = MEASURED_W.get(W, "model")
    ev["block_W"] = (tag, {"measured": f"W={W}: " + CARD_2410,
                           "cosim": f"W={W}: full-layer simulation, Bambu 2024.10 (F245-F247)",
                           "model": f"W={W}: priced from W=16 and the simulated blocks"}[tag])
    if p["line"] == 1:
        ev["line"] = ("measured", "line 1: " + CARD_2410)
    elif p["line"] == 2 and c["nch"] == 1:
        ev["line"] = ("measured", "line 2 with one chunk per afeed: rsl, 64-ch, 70 MHz, "
                      + CARD_2410)
    elif p["line"] == 2:
        ev["line"] = ("failed", f"line 2 with {c['nch']} chunks per afeed: s2n2 (2 chunks) hung "
                      "in kernel synthesis 8.5 h (F243)")
    else:
        ev["line"] = ("failed", f"line {p['line']}: s2rs (line 4) did not route (F242d)")
    ev["wline"] = {1: ("measured", "wline 1: " + CARD_2410),
                   4: ("cosim", "wline 4: " + cz + " R1 (4-beat bursts, ~2.6x vs "
                       "wline 1)")}.get(
        p["wline"], ("unproven", f"wline {p['wline']}: cycles measured on the 2024.10 feeder only"))
    if rel == RELEASE_2410 and p["wline"] in WLINE_COSIM_LINES_2410:
        ev["wline"] = ("cosim", f"wline {p['wline']}: composed fixture 2g4c, bit-exact, the feeder at "
                       f"the measured cycles a beat (" + WLINE_COSIM_2410 + ")")
    ev["masters_per_afeed"] = (("measured", "2 masters: " + CARD_2410) if p["masters_per_afeed"] == 2
                               else ("cosim", "1 master: " + cz + " R3"))
    pw = p["p_w"]
    if pw == 1:
        ev["p_w"] = ("measured", "one weight port: " + CARD_2410)     # the text of every earlier spec
    elif pw in P_W_FIXTURES.get(rel, {}):
        ev["p_w"] = ("cosim", f"{pw} weight feeders: {cz} " + "; ".join(P_W_FIXTURES[rel][pw]))
    else:
        done = sorted(P_W_FIXTURES.get(rel, {}))
        ev["p_w"] = ("unproven", f"{pw} weight feeders: never built (the same wfeed template with "
                                 f"G/p_w outputs; simulated at p_w {done or 'none'})")
    tail_built = [b for b in BUILT if _matches(p, wl, b, TAIL_KEYS)]
    if p["stream_last"]:
        if tail_built:
            b = tail_built[0]
            ev["stream_last"] = (("measured", f"tail fitted on {b[0]} at {b[3]} MHz, " + CARD_2410)
                                 if f == b[3] else
                                 ("model", f"tail fitted on {b[0]} at {b[3]} MHz, used at {f:g}"))
        else:
            ev["stream_last"] = ("model", "structural tail: max(0, writes of a group - its last "
                                          "pass); not fitted on this shape")
    else:
        ev["stream_last"] = (("measured", "full output tail: " + CARD_2410 + " (rsp80, rsl)")
                             if any(f <= b[3] for b in tail_built) else
                             ("model", "full output tail: 2.864 cycles per output beat (Eq. 5)"))
    if p["pe"] == "vendor":
        ev["pe"] = (("measured", "vendor: LATENCY-0 Xilinx cores (fp_add_l0, fp_mul_l0), "
                     + CARD_2410 + " (rso, s2n1)") if rel == RELEASE_2410 else
                    ("measured", "vendor: LATENCY-1 Xilinx cores (fp_add_l1_ce, fp_mul_l1), "
                     "card, Bambu 2026.11 (s2n1_b2611, correct, F256)"))
    else:
        ev["pe"] = ("cosim", f"Bambu {rel}'s own fp units: {cz} R2")
    fmax, fmax_how = BAMBU_PE_FMAX[rel]
    if p["pe"] == "bambu" and f > fmax:
        ev["clock"] = ("failed", f"{f:g} MHz with Bambu {rel}'s own fp units: {fmax} MHz at best, "
                       + fmax_how)
    elif f > 100:
        ev["clock"] = ("model", f"{f:g} MHz requested: " + CLOCK_STUDY)
    else:
        ran = [b for b in ROUTED if _matches(p, None, b, SHAPE_KEYS) and f <= b[3]]
        ev["clock"] = (("measured", f"{f:g} MHz: {ran[0][0]} closed {ran[0][3]} MHz, " + CARD_2410
                        + " + the one-hot rewrite" + ("" if rel == RELEASE_2410 else
                                                      "; s2n1_b2611 closed 100 MHz on 2026.11 (F255)"))
                       if ran else ("unproven", f"{f:g} MHz: this shape was never routed"))
    if is_flow(p):
        ev["block_W"] = ("cosim", "a position pair a word (grp_ctrl flow): " + FLOW_EVIDENCE)
        ev["grp_ctrl"] = ("cosim", FLOW_EVIDENCE)
    if wl["M"] % cols:
        ev["channels"] = ("cosim", f"M padded {wl['M']} -> {hw_channels(wl['M'], cols)} (zero weights, dropped by the "
                                   "host): " + FLOW_EVIDENCE)
    if knob(p, "grp_lut_adders"):
        ev["grp_lut_adders"] = ("cosim", LUT_ADDERS_EVIDENCE)
    ev["drain_adders"] = (("cosim", f"flow drain, {c['drain_adders']} adders, a unit an add: " + FLOW_EVIDENCE)
                          if is_flow(p) else
                          ("measured", "8 adders per drain: " + CARD_2410)
                          if c["drain_adders"] == DRAIN_MIN_ADDERS and knob(p, "drain_body") == "shipped" else
                          ("unproven", f"{c['drain_adders']} adders per drain: priced, never built")
                          if knob(p, "drain_body") == "shipped" else
                          (("cosim", f"lean drain, {c['drain_adders']} adders: composed fixture "
                                     + LEAN_FIXTURES[lean_fixture_key(p)] + "; never routed")
                           if lean_fixture_key(p) in LEAN_FIXTURES else
                           ("unproven", f"lean drain at (G, W, stream_last, linear) = {lean_fixture_key(p)}: "
                                        "module tests only, never in a composed fixture (LEAN_FIXTURES)")))
    r = resources(p, wl)
    ev["bundles"] = (("measured", f"{r['bundles']} AXI bundles: " + CARD_2410)
                     if r["bundles"] <= MOST_BUNDLES_BUILT else
                     ("unproven", f"{r['bundles']} AXI bundles: at most {MOST_BUNDLES_BUILT} built; "
                                  "stage 4 (mk_deploy.sh) deploys 10 only"))
    # routing: 'measured' only for a shape that routed (ROUTED, any layer, as the clock); any other
    # point is at best 'unproven' -- inside the floorplan envelope is necessary, not proof (the
    # whole-module model is pessimistic for straddled modules and blind to hmss_0, F264, F265)
    routed = [b for b in ROUTED if _matches(p, None, b, SHAPE_KEYS)]
    size = ("within the largest routed design (design A, rso)"
            if all(r[k] <= LARGEST_ROUTED[k] for k in LARGEST_ROUTED) else
            "larger than any routed design: " + ", ".join(
                f"{k} {r[k]:,} > {LARGEST_ROUTED[k]:,}" for k in LARGEST_ROUTED if r[k] > LARGEST_ROUTED[k]))
    ev["routing"] = (("measured", f"this shape routed: {routed[0][0]}, " + routed[0][5]) if routed else
                     ("unproven", "this shape never routed; " + size))
    # the floorplan search is the costly part of a point's price: a point another feature already
    # fails is never mapped, so it is not floorplanned (its routing tag stays the size rule's)
    fp = None if any(v[0] == "failed" for v in ev.values()) else floorplan_price(p, wl)
    if fp is not None and fp["inside"]:
        ev["routing"] = (ev["routing"][0], ev["routing"][1] + "; " + _floorplan_text(fp))
    elif fp is not None:
        ev["routing"] = ("failed", _floorplan_text(fp) + ": OUTSIDE it. The envelope is the largest "
                         "ROUTED design's whole-design fill, wire demand and SLLs, not a measured failure threshold; "
                         "built above it and failed: p8g7c, p8g7c_fp2 (512-ch 8 x 7, 25 bundles, 10.7 and 10.2 M CLB "
                         "of wire in SLR0, 'not routable, congestion level 7'), p8g6c (8 x 6, 25 bundles, 10.2 M, 1,722 "
                         "overlaps), s2rs (SLR1 BRAM 78.9%, "
                         "17,396 overlaps) and g8c8m2l2 (128-ch 8 groups x 8 cols, 512-bit grp->drain "
                         "links, 18 bundles, SLR1 85.4% LUT: 680,435 overlaps unfloorplanned, 523,583 "
                         "with SSI_BalanceSLRs; F260, F265)")
    if r["lut"] >= FAILED_2611["lut"]:
        ev["routing"] = ("failed", FAILED_2611["basis"].format(lut=r["lut"]))
    lb, nwb = c["link_bits"], c["link_words"]
    if nwb > 1:
        done = LINK_FIXTURES.get(rel, {}).get(lb)
        ev["link_bits"] = (("cosim", f"{lb}-bit grp->drain words, {nwb} a block: {cz} " + "; ".join(done))
                           if done else
                           ("unproven", f"{lb}-bit grp->drain words: never in a composed fixture "
                                        "(module tests only, LINK_* constants)"))
        if c["drain_pass"] >= c["grp_pass"] + c["c_wl"]:
            per = drain_word_cycles(lb, p["groups"])
            insitu = p["groups"] in DRAIN_WORD_MEASURED.get(lb, ())
            ev["drain_rate"] = (("cosim" if insitu else "model"),
                                f"drain-limited pass: {c['blocks']} blocks x {nwb} words x {per:.2f} "
                                f"cycles a word = {c['drain_pass']:.1f} (DRAIN_WORD_*: composed fixtures "
                                f"at 8 groups, polar_integ/fx/g8 and l7n" +
                                ("" if insitu else f"; {p['groups']} groups by the module tests' tree-"
                                 "depth slope") + ")")
    if c["reduce"] == "chain":
        done = CHAIN_FIXTURES.get(rel)
        ev["reduce"] = (("cosim", f"chain reduction ({G - 1} hops, one-input drains): " + cz + " " + "; ".join(done))
                        if done and G in CHAIN_FIXTURE_GROUPS.get(rel, ()) else
                        ("model", f"chain reduction with {G} groups: never in a composed fixture; its {G - 1} hops are "
                                  "priced by the per-hop skew and the chained grp's block measured at "
                                  f"{sorted(CHAIN_FIXTURE_GROUPS[rel])} groups (CHAIN_FIXTURES)")
                        if done else ("unproven", "chain reduction: never in a composed fixture"))
    if knob(p, "grp_ctrl") == "nd":
        done = ND_FIXTURES.get(rel)
        ev["grp_ctrl"] = (("cosim", "nd block control (W+1 a block): " + cz + " " + "; ".join(done))
                          if done else ("unproven", "nd block control: never in a composed fixture"))
    if knob(p, "grp_coalesce"):
        ev["grp_coalesce"] = ("cosim", COALESCE_EVIDENCE)
    if knob(p, "grp_fuse_write"):
        ev["grp_fuse_write"] = ("cosim", FUSE_EVIDENCE)
    if knob(p, "grp_zero_reset"):
        ev["grp_zero_reset"] = ("cosim", ZR_EVIDENCE)
    if knob(p, "wline_count") != 4:
        ev["wline_count"] = ("cosim", f"line_count {knob(p, 'wline_count')} (the line in registers, 0 "
                                      f"RAMB36): {cz}, " + WLINE_LC1_COSIM_2410)
    if release(p) == RELEASE_2611:
        ev["compute_rate"] = ("cosim", COMPUTE_RATE_2611_BASIS)
    if c["linear"]:
        done = LINEAR_FIXTURES.get(rel)
        ev["linear"] = (("cosim", "linear positions (no grid padding): " + cz + " " + "; ".join(done))
                        if done else ("unproven", "linear positions: never in a composed fixture"))
    elif c["n_pos"] != c["n_valid"]:
        ev["padding"] = PADDING_EVIDENCE[rel]
    if c["afeed_k"] not in AFEED_RATE_MEASURED:
        ev["afeed_rate"] = ("model", f"K = {c['afeed_k']}: afeed rate fitted a + b/K on K = 14, 28")
    return ev


def evidence(p: dict, wl: dict) -> dict:
    """What every feature of point p rests on: measured, cosim, model, unproven, failed."""
    return {k: t for k, (t, _) in _evidence(p, wl).items()}


def evidence_basis(p: dict, wl: dict) -> dict:
    """{feature: the run and toolchain each tag of evidence() rests on}."""
    return {k: b for k, (_, b) in _evidence(p, wl).items()}


# ============================================================================ FactorFlow
def build(p: dict, wl: dict, bd):
    """Point p as a FactorFlow architecture (see the module docstring for the levels)."""
    from arch import Arch
    from computations import conv_coupling_with_stride_and_batches as coupling
    from levels import ComputeLevel, FanoutLevel, MemLevel

    c = core(p, wl)
    M, C, P, Q, R, S = _layer(wl)
    G, cols = p["groups"], p["cols"]
    cg, rg, sg = c["split"]
    nchunk = C // LANES
    dims = coupling.dims

    def order(first):          # a full loop order: FactorFlow then explores one permutation
        return list(first) + [d for d in dims if d not in first]

    def only(**f):             # every dimension pinned: the generator's loop nest is fixed
        return {d: f.get(d, 1) for d in dims}

    dram = MemLevel(name="DRAM", size=2**64 - 1, value_access_energy=1.0,
                    read_bandwidth=1e9, write_bandwidth=1e9,
                    dataflow_constraints=order(["M"]), factors_constraints=only(M=c["n_mb"]),
                    bypasses=[])
    dram.read_channels = [
        # The input is loaded before the first pass: every round stalls the stream. The
        # busiest afeed loads nch chunks, ceil(hw / (masters x line)) rounds each.
        {"name": "activations", "operands": ["in"], "bandwidth": 1e9,
         "words_per_txn": LANES * p["line"], "ports": G * p["masters_per_afeed"],
         "rounds": c["load_rounds"], "extra_latency": c["round_cycles"],
         "stalls_consumer": True},
        # The weight feeder runs ahead of the compute stages by at most their FIFOs.
        {"name": "weights", "operands": ["w"],
         "bandwidth": p["p_w"] * LANES / weight_beat_cycles(p["wline"], feeder_beats_per_pass(p)),
         "words_per_txn": LANES * p["wline"], "ports": p["p_w"], "extra_latency": c["tm"],
         "stalls_consumer": False, "buffer_words": G * WEIGHT_FIFO_DEPTH * LANES},
    ]
    h, w = P + R - 1, Q + S - 1
    rows_factors = {"C": LANES * cg, "R": rg, "S": sg}
    rows_dims = [d for d in ("C", "R", "S") if d == "C" or rows_factors[d] > 1]
    regs = [MemLevel(name=n, size=1, value_access_energy=1.0, read_bandwidth=2.0,
                     write_bandwidth=2.0, dataflow_constraints=order([]),
                     factors_constraints=only(), bypasses=bp)
            for n, bp in (("InRegister", ["w", "out"]), ("WRegister", ["in", "out"]),
                          ("OutRegister", ["in", "w"]))]
    levels = [
        dram,
        MemLevel(name="ABuf", size=C * h * w, value_access_energy=1.0,
                 read_bandwidth=1e9, write_bandwidth=1e9,
                 dataflow_constraints=order(["C", "R", "S"]),
                 factors_constraints=only(C=nchunk // cg, R=R // rg, S=S // sg),
                 bypasses=["w", "out"], multiple_buffering=1),
        MemLevel(name="Acc", size=cols * c["n_pos"], value_access_energy=1.0,
                 read_bandwidth=2.0 * cols, write_bandwidth=2.0 * cols,
                 dataflow_constraints=order(["P", "Q"]), factors_constraints=only(P=P, Q=Q),
                 bypasses=["in", "w"], multiple_buffering=1),
        FanoutLevel(name="SACols", mesh=cols, dims=["M"], factors_constraints={"M": cols}),
        FanoutLevel(name="SARows", mesh=LANES * G, dims=rows_dims,
                    factors_constraints={d: rows_factors[d] for d in rows_dims}),
        *regs,
        ComputeLevel(name="Compute", mesh=1, compute_energy=1.0,
                     cycles=c["pass_t"] / c["n_valid"]),
    ]
    a = Arch(levels, coupling=coupling, name=key(p))
    n_tail, _ = tail(p, wl, c)
    a.resources = resources(p, wl, bd)
    a.clock_mhz = p["clock_mhz"]
    a.fixed_cycles = n_tail + c["t_rt"]
    a.evidence = evidence(p, wl)
    return a


def choice(p: dict, wl: dict, bd, arch, record: dict) -> dict:
    """What stage 2 reads besides FactorFlow's mapping: the generator's parameters, the
    numbers derived from them, and the prediction path by path."""
    pr = predict(p, wl)
    r = resources(p, wl, bd)
    ch = record["levels"][0].get("read_channel_cycles", {})
    paths = {"compute": pr["n_comp"], "activations_load": pr["n_load"],
             "weights": ch.get("weights", pr["n_w"])}
    by_path = {**{k: round(v, 3) for k, v in paths.items()},
               "factorflow_latency": round(record["latency"], 3),
               "output_tail": round(pr["n_tail"], 3), "runtime": round(pr["t_rt"], 3),
               "binding": ("weights" if paths["weights"] > pr["n_comp"] + pr["n_load"]
                           else "compute + activations_load"),
               "pass_cycles": round(pr["pass_t"], 4), "tail_how": pr["tail_how"]}
    params_out = {"cols": p["cols"], "groups": p["groups"],
                  "group_pairs": group_pairs(wl, p["groups"]), "block_W": p["block_W"],
                  "line": p["line"], "wline": p["wline"],
                  "masters_per_afeed": p["masters_per_afeed"], "p_w": p["p_w"],
                  "stream_last": p["stream_last"], "pe": p["pe"], "link_bits": link_bits(p)}
    if release(p) != RELEASE_FLOW:     # a choice names its release only when it is not the flow's
        params_out["release"] = release(p)
    for k, v in KNOB_DEFAULTS.items():  # the 2026-12-17 parameters, only when not their default
        if knob(p, k) != v:
            params_out[k] = knob(p, k)
    cg, rg, sg = pr["split"]
    derived = {"n_pos": pr["n_pos"], "n_mb": pr["n_mb"], "pairs_per_group": pr["ppg"],
               "n_pass": pr["n_pass"], "bundles": r["bundles"],
               "drain_adders": pr["drain_adders"], "chunks_per_group": pr["nch"],
               "rows_split": {"C": cg, "R": rg, "S": sg}}
    weak = sorted(f for f, t in arch.evidence.items() if t in ("unproven", "model"))
    notes = ["params.group_pairs IS the mapping: SARows C:{}, R:{}, S:{} (16 lanes x {} groups) "
             "are the inner digits, ABuf's C, R, S loops (outermost first) the outer digits "
             "and the pass order; group g = (c*{} + r)*{} + s runs chunk = ct*{} + c, "
             "r = rt*{} + r, s = st*{} + s (ff_arch.json index_map)".format(
                 16 * cg, rg, sg, p["groups"], rg, sg, cg, rg, sg),
             f"derived.drain_adders = {pr['drain_adders']}: adders per drain for it to keep up "
             f"with a {pr['pass_t']:.1f}-cycle pass of {pr['drain_inputs']} input{'s' if pr['drain_inputs'] > 1 else ''} (priced; the "
             "generator built 8)"]
    if weak:
        notes.append("not measured: " + "; ".join(
            f"{f} ({arch.evidence[f]}: {EVIDENCE_NOTES.get(f, '')})".replace(": )", ")")
            for f in weak))
    return {"params": params_out, "derived": derived, "by_path": by_path, "notes": notes}


# ============================================================================ the full specification
SPEC_SCHEMA = "ff-arch/1"
# What stage 2 runs Bambu with, per release (src/design_flow/rowsplit/bambu_target.py and
# stage2.py, which must agree: tests/stage1/factorflow/test_rowsplit_target.py checks it). The
# releases differ only in the device name (2026.11 rejects 2024.10's -VVD).
BAMBU_DEVICE = {RELEASE_2410: "xcu55c-2Lfsvh2892-VVD", RELEASE_2611: "xcu55c-2Lfsvh2892"}
BAMBU_BY_RELEASE = {
    r: {"release": r,
        "device": dev,
        "hls_clock_period_ns": "8.0",
        "flags": ("bambu conv.c --top-fname=top_level --generate-interface=INFER "
                  f"--compiler=I386_CLANG16 --clock-period=8.0 --device-name={dev} -O3 "
                  "--range-analysis-mode=skip --disable-function-proxy"),
        "grp_units": "--pipelining=__float -C=__float_mule8m23b_127nih={nmul},__float_adde8m23b_127nih={nadd}",
        "drain_units": "--pipelining=__float -C=__float_adde8m23b_127nih={adders}"}
    for r, dev in BAMBU_DEVICE.items()}
BAMBU = BAMBU_BY_RELEASE[RELEASE_FLOW]
# The Xilinx cores splice_vendor.py puts in place of Bambu's fp leaves (pe = vendor), per release.
SPLICE_CORES = {RELEASE_2410: "Xilinx floating_point latency 0 (fp_add_l0, fp_mul_l0), spliced after HLS",
                RELEASE_2611: "Xilinx floating_point latency 1 (fp_add_l1_ce, fp_mul_l1), spliced after HLS"}
FIFO_DEPTH = 32                # every FIFO of the assembled design (stage2.plan topology)
BEAT_BITS = 512                # every AXI master and every 16-float word
AXI_CACHE = "line_count=4 line_size={line} bus_size=512 ways=1"
WFEED_CACHE = "line_count={count} line_size={line} bus_size=512 ways=1"   # wline_count: 4, or 1
WRITER_CACHE = "line_count=4 line_size=4 bus_size=512 ways=1 write_policy=wt num_write_outstanding=16"
SPLICE_VENDOR = {"grp": 2, "drain": 1}      # fp leaf modules replaced after HLS (pe = vendor)


def wfeed_names(p_w: int) -> list:
    """The weight feeders' instance names (stage2.wfeed_names, the same rule): `wfeed` when there
    is one (every build before 2026-11-21, its spec unchanged), `wfeed0` .. otherwise."""
    return ["wfeed"] if p_w == 1 else [f"wfeed{f}" for f in range(p_w)]


def _slots(pairs) -> list:
    """The chunks a group's afeed holds, in buffer-slot order (first appearance)."""
    return list(dict.fromkeys(int(c) for c, _, _ in pairs))


def afeed_variants(gp) -> tuple:
    """(local pair tables, group -> table): a table is (slot, r, s) per pass; groups with the
    same table share one generated afeed (the C depends on nothing else)."""
    tables, of = [], []
    for pairs in gp:
        sl = {c: i for i, c in enumerate(_slots(pairs))}
        t = [[sl[int(c)], int(r), int(s)] for c, r, s in pairs]
        if t not in tables:
            tables.append(t)
        of.append(tables.index(t))
    return tables, of


def mapping_levels(p: dict, wl: dict) -> list:
    """The mapping FactorFlow returns for point p, in its record's form (engine.resultRecord:
    per level the loops that iterate, outermost first, factors of 1 omitted). build() pins
    every factor and every order, so it is a function of the point: spec() checks FactorFlow's
    record against it and stage 2 (translate.check_mapping) checks it against the build."""
    c = core(p, wl)
    M, C, P, Q, R, S = _layer(wl)
    cg, rg, sg = c["split"]
    nchunk = C // LANES

    def lv(name, loops):
        f = {d: v for d, v in loops if v > 1}
        return {"name": name, "factors": f, "order": list(f)}
    return [lv("DRAM", [("M", c["n_mb"])]),
            lv("ABuf", [("C", nchunk // cg), ("R", R // rg), ("S", S // sg)]),
            lv("Acc", [("P", P), ("Q", Q)]),
            lv("SACols", [("M", p["cols"])]),
            lv("SARows", [("C", LANES * cg), ("R", rg), ("S", sg)]),
            *[lv(n, []) for n in ("InRegister", "WRegister", "OutRegister", "Compute")]]


def spec(p: dict, wl: dict, bd, arch=None, record: dict = None, entry: dict = None) -> dict:
    """ff-arch/1: the accelerator FactorFlow chose, complete enough to build without a
    decision (src/design_flow/targets/README.md documents every field). Every field is a
    function of the point, the layer and the board, so stage 2 can rebuild the whole file
    from what it builds and refuse any field that disagrees (translate.check_spec); the
    ranking, the baselines and the run's provenance are ff_choice.json's. FactorFlow's
    mapping (record) must be the one build() pins (mapping_levels)."""
    s = build_spec(p, wl, bd)
    if record is not None:
        got = [{"name": lv["name"], "factors": lv.get("factors", {}), "order": lv.get("order", [])}
               for lv in record["levels"]]
        if got != s["mapping"]["levels"]:
            raise ValueError(f"FactorFlow mapped {key(p)} as {got}, not the pinned mapping "
                             f"{s['mapping']['levels']}")
    return s


def build_spec(p: dict, wl: dict, bd) -> dict:
    """spec() without FactorFlow's record: the same file, from the point alone."""
    M, C, P, Q, R, S = _layer(wl)
    G, cols, W = p["groups"], p["cols"], p["block_W"]
    masters, line, wline = p["masters_per_afeed"], p["line"], p["wline"]
    pr = predict(p, wl)
    cg, rg, sg = pr["split"]
    nchunk = C // LANES
    n_pos, n_mb, ppg, n_pass = pr["n_pos"], pr["n_mb"], pr["ppg"], pr["n_pass"]
    lin, nd, lc = pr["linear"], pr["grp_ctrl"] == "nd", knob(p, "wline_count")
    fl = is_flow(p)
    Mh = hw_channels(M, cols)                # the output channels the hardware computes
    la = knob(p, "grp_lut_adders")
    # zero positions after the afeed's stream: the grp's pipeline-drain block, or the flow's tail words
    tail_pos = 2 * F_.tail_words(n_pos, G, n_pass) if fl else W + 2
    Ph, Qh = pr["P_hw"], pr["Q_hw"]          # the padded grid the hardware computes (hw_layer)
    if lin:                                  # linear positions: the valid grid, rows the stream touches
        Ph, Qh = P, Q
        H, WD = -(-n_pos // Q) + R - 1, Q + S - 1
    else:
        H, WD = Ph + R - 1, Qh + S - 1
    K = pr["afeed_k"]
    nb = n_pos // W
    nbo = pr["nbo"]
    nout = Mh * nbo
    unr = next(u for u in (8, 4, 2, 1) if nout % u == 0)
    gp = group_pairs(wl, G)
    tables, var_of = afeed_variants(gp)
    module_of = (lambda k: "afeed") if len(tables) == 1 else (lambda k: f"afeed{k}")
    nmul = nadd = cols * LANES
    adders = pr["drain_adders"]
    raw = nchunk // cg * H * WD                          # raw beats of a group's chunks
    raw_pad = -(-raw // masters) * masters
    r = spec_resources(p, wl, bd)
    # ---- the weight feeders: p_w of them, each one AXI master and host buffer, feeder f feeding
    # the gf = G / p_w groups f*gf .. (f+1)*gf - 1 (legal(): p_w divides G). One feeder keeps the
    # name and every field it had before p_w > 1 was generated (2026-11-21).
    p_w = p["p_w"]
    gf = G // p_w
    wname = wfeed_names(p_w)
    ob = masters * G + p_w                   # the output bundle: after the afeeds and the feeders
    # ---- topology: instance order fixes the AXI numbering (afeeds, wfeeds, writer)
    instances = [[f"afeed{g}", "v_" + module_of(var_of[g])] for g in range(G)]
    instances += [[n, "v_wfeed"] for n in wname] + [["writer", "v_writer"], ["merge", "v_merge"]]
    links, fifos = [], []

    def link(a, b, bits):
        links.append([a, b])
        fifos.append({"from": a, "to": b, "width_bits": bits, "depth": FIFO_DEPTH})
    chain = pr["reduce"] == "chain"           # reduce chain: groups 1..G-1 are the chained grp (grpc)
    lb, nwb = link_words(p)                   # the grp -> drain words: 32 x W bits, or link_bits
    for g in range(G):
        if fl:                                # the weights through the group's pacer (one word a position pair)
            instances.append([f"wpace{g}", "v_wpace"])
        instances.append([f"grp{g}", "v_grpc" if chain and g else "v_grp"])
        link(f"afeed{g}.o", f"grp{g}.a", AFEED_PACK * BEAT_BITS)
        link(f"{wname[g // gf]}.o{g % gf}", f"wpace{g}.w" if fl else f"grp{g}.w", BEAT_BITS)
        if fl:
            link(f"wpace{g}.o", f"grp{g}.w", BEAT_BITS)
        if chain and g:                       # the hop: group g-1's running sums into group g
            for c in range(cols):
                link(f"grp{g - 1}.o{c}", f"grp{g}.ci{c}", lb)
    for c in range(cols):
        instances.append([f"drain{c}", "v_drain"])
        for g in ([G - 1] if chain else range(G)):
            link(f"grp{g}.o{c}", f"drain{c}.s{0 if chain else g}", lb)
        link(f"drain{c}.sout", f"merge.i{c}", BEAT_BITS)
    link("merge.o", "writer.i0", BEAT_BITS)
    bundles = ([{"bundle": masters * g + i, "instance": f"afeed{g}", "role": "input",
                 "what": f"afeed {g} master {i}: chunks {_slots(gp[g])}"}
                for g in range(G) for i in range(masters)]
               + [{"bundle": masters * G + fd, "instance": wname[fd], "role": "input",
                   "what": ("weights, pass-major" if p_w == 1 else
                            f"weights of groups {fd * gf}..{(fd + 1) * gf - 1}, pass-major")}
                  for fd in range(p_w)]
               + [{"bundle": ob, "instance": "writer", "role": "output",
                   "what": "outputs, the writer's order"}])
    axi = []
    for g in range(G):
        for i in range(masters):
            axi.append({"bundle": masters * g + i, "instance": f"afeed{g}", "port": f"d{i}",
                        "bundle_name": f"gmem{i}", "width_bits": BEAT_BITS, "direction": "read",
                        "cache": AXI_CACHE.format(line=line) if line > 1 else None,
                        "buffer": f"dram_{masters * g + i}"})
    for fd in range(p_w):
        axi.append({"bundle": masters * G + fd, "instance": wname[fd], "port": "dw",
                    "bundle_name": "gmemw", "width_bits": BEAT_BITS, "direction": "read",
                    "cache": WFEED_CACHE.format(count=lc, line=wline) if wline > 1 else None,
                    "buffer": f"dram_{masters * G + fd}"})
    axi.append({"bundle": ob, "instance": "writer", "port": "dout",
                "bundle_name": "gmemo", "width_bits": BEAT_BITS, "direction": "write",
                "cache": WRITER_CACHE, "buffer": f"dram_{ob}"})
    host = [{"name": f"dram_{masters * g + i}", "bundle": masters * g + i, "direction": "in",
             "bytes": raw_pad // masters * 64,
             "layout": (f"afeed {g} master {i}: raw beat b = slot*{H*WD} + h*{WD} + w of the "
                        f"chunks {_slots(gp[g])} (slot order) holds channels 16c..16c+15 of pixel "
                        f"(h, w), channel 16c+i in bytes 4i..4i+3; zero-padded to {raw_pad} beats; "
                        f"beat b on master b % {masters} at index b // {masters}")}
            for g in range(G) for i in range(masters)]
    for fd in range(p_w):
        host.append({"name": f"dram_{masters * G + fd}", "bundle": masters * G + fd, "direction": "in",
                     "bytes": n_pass * gf * cols * 64,
                     "layout": ((f"weights, pass-major: pass ps = mb*{ppg} + j, group g, column c -> beat "
                                 f"(ps*{G} + g)*{cols} + c = 16 floats w[mb*{cols} + c][16*chunk + i][r][s], "
                                 f"i = 0..15, (chunk, r, s) = group_pairs[g][j]") if p_w == 1 else
                                (f"weight feeder {fd} of {p_w}, groups g = {fd * gf} + k, k < {gf}, "
                                 f"pass-major: pass ps = mb*{ppg} + j, column c -> beat (ps*{gf} + k)*{cols} "
                                 f"+ c = 16 floats w[mb*{cols} + c][16*chunk + i][r][s], i = 0..15, "
                                 f"(chunk, r, s) = group_pairs[g][j]"))})
    host.append({"name": f"dram_{ob}", "bundle": ob, "direction": "out",
                 "bytes": nout * 64,
                 "layout": ((f"outputs in the writer's order: beat (mb*{nbo} + k)*{cols} + c = "
                             f"out[mb*{cols} + c][linear positions 16k..16k+15], n = p*{Q} + q; the "
                             f"host keeps n < {P * Q} (host_data.crop_lin)"
                             + (f"; the last beat's slots past {n_pos} hold the next output-channel group's first "
                                "pass values (host_data --flow)" if fl and n_pos % 16 else "")) if lin else
                            (f"outputs in the writer's order: beat (mb*{nbo} + k)*{cols} + c = "
                             f"out[mb*{cols} + c][positions 16k..16k+15], position n = p*{Qh} + q"
                             + (f"; the host keeps p < {P}, q < {Q} (host_data.crop)"
                                if (Ph, Qh) != (P, Q) else "")))
                            + (f"; channels {M}..{Mh - 1} are padding (zero weights), dropped" if Mh != M else "")})
    afeed_params = {"P": Ph, "Q": Qh, "R": R, "S": S, "H": H, "WD": WD, "n_mb": n_mb,
                    "masters": masters, "line": line, "K": K, "pack": AFEED_PACK,
                    "tail_positions": tail_pos, "chunks_per_group": nchunk // cg,
                    "buffer_words": raw_pad, "buffer_word_bits": BEAT_BITS,
                    "raw_beats_per_master": raw_pad // masters,
                    "stream_words": n_pass * n_pos // AFEED_PACK + tail_pos // AFEED_PACK
                                    + (n_pos // AFEED_PACK if fl else 0),
                    **({"lead_words": n_pos // AFEED_PACK, "pairs_per_iteration": 2, "buffer_copies": 2,
                        "zero_reset": bool(knob(p, "grp_zero_reset"))} if fl else {})}
    if lin:     # gen_afeed --linear: segments of SL positions with fixed word offsets (padw)
        SL = Q if Q % 2 == 0 else 2 * Q
        afeed_params.update(linear_positions=n_pos, segment_positions=SL, segments=n_pos // SL,
                            remainder_positions=n_pos % SL)
        stream_loops = ([{"var": "mb", "bound": n_mb}, {"var": "j", "bound": ppg}]
                        + ([{"var": "sg", "bound": n_pos // SL}] if n_pos // SL else [])
                        + ([{"var": "q", "bound": SL, "step": K}] if n_pos // SL and K < SL else []))
        stream_body = (f"(slot, r, s) = local_pairs[j]; linear position n = p*{Q} + q (row-major, "
                       f"{n_pos} a pass, two per 1024-bit word across row boundaries): segment sg of "
                       f"{SL} positions ({SL // Q} row(s)) at word offset (n // {Q})*{WD} + n % {Q}, "
                       f"{K} positions an iteration" + (f", then one iteration of the last "
                                                        f"{n_pos % SL}" if n_pos % SL else "")
                       + "; a regular table is emitted as (slot, r, s) loops in the same order")
        if fl:  # gen_afeed --flow: one loop, two pairs an iteration
            stream_loops = [{"var": "t", "bound": ((n_pass + 1) * n_pos + tail_pos) // 4}]
            stream_body = (f"a dummy pass (its data are never used), then every pass of every M-group, (slot, r, s) = local_pairs[j]: linear position n = p*{Q} + q "
                           f"({n_pos} a pass, two per 1024-bit word) at word offset (n // {Q})*{WD} + n % {Q} of the "
                           "pair's window, two words an iteration, the walk running on for the tail; the even position "
                           "of a word from one copy of the buffer, the odd from the other")
    else:
        stream_loops = [{"var": "mb", "bound": n_mb}, {"var": "j", "bound": ppg},
                        {"var": "p", "bound": Ph}, {"var": "q", "bound": Qh, "step": K}]
        stream_body = (f"(slot, r, s) = local_pairs[j]; {K} positions t: buf[slot*{H*WD} "
                       f"+ (p + r)*{WD} + q + s + t], two per 1024-bit word (the "
                       "first in the low 512 bits); a regular table is emitted as "
                       "(slot, r, s) loops in the same order")
    modules = [
        {"kind": "afeed", "count": G, "generator": "gen_afeed.py",
         "instances": [{"name": f"afeed{g}", "group": g, "module": module_of(var_of[g]),
                        "chunks": _slots(gp[g]), "pairs": gp[g]} for g in range(G)],
         "variants": [{"module": module_of(k), "local_pairs": t,
                       "regular": t == [[sl, rr, ss] for sl in range(nchunk // cg)
                                        for rr in range(R) for ss in range(S)]}
                      for k, t in enumerate(tables)],
         "params": afeed_params,
         "loops": {"load": [{"var": "k", "bound": raw_pad // masters}],
                   "load_body": f"for each master i: buf[k*{masters} + i] = d_i[k]",
                   "stream": stream_loops,
                   "stream_body": stream_body,
                   "tail": (f"{tail_pos // AFEED_PACK} zero words after the stream (the grp's "
                            "pipeline-drain block)" if not fl else
                            f"{tail_pos // AFEED_PACK} words after the stream (rowsplit/flow.py tail_words; the grp's "
                            "weights are zero there)")}},
        {"kind": "grp", "count": G, "generator": "gen_grp.py",
         "instances": [{"name": f"grp{g}", "group": g, **({"module": "grpc" if g else "grp"} if chain else {})}
                       for g in range(G)],
         **({"variants": [{"module": "grp", "chain_input": False, "tree_delay_positions": 4,
                           "write_after_pair": 1, "adders": nadd},
                          {"module": "grpc", "chain_input": True, "tree_delay_positions": 6,
                           "write_after_pair": 2, "adders": cols * CHAIN_ADDERS_PER_COL,
                           "weight_port": "volatile (its cols pops stay in order)",
                           "generator_args": "--chain"}]} if chain else {}),
         "params": {"cols": cols, "lanes": LANES, "n_pos": n_pos, "n_pass": n_pass, "W": W,
                    "blocks_per_pass": nb, "multipliers": nmul, "adders": nadd,
                    "positions_per_iteration": AFEED_PACK, "tree": "balanced 16-way, one level "
                    "per iteration (pipelined across iterations), sum emerges W iterations after "
                    "its multiply", "output_beat_bits": lb, "output_beats_per_block": nwb,
                    "leading_zero_blocks": 0 if fl else 1, **({"control": "nd"} if nd else {}),
                    **({"control": "flow", "leading_words": F_.lead(n_pos), "flush_pairs": F_.flush(n_pos, G, n_pass),
                        "hold_enable": bool(knob(p, "grp_zero_reset"))} if fl else {}),
                    **({"lut_adders": la * cols} if la else {}),
                    **({"reduce": "chain"} if chain else {}),
                    **({"coalesce": True} if knob(p, "grp_coalesce") else {}),
                    **({"fuse_write": True} if knob(p, "grp_fuse_write") else {}),
                    **({"zero_reset": True} if knob(p, "grp_zero_reset") else {})},
         "loops": ({"pairs": [{"var": "gp", "bound": (n_pass + 1) * (n_pos // 2) + 3 + F_.flush(n_pos, G, n_pass)}],
                    "pass_pairs": [{"var": "k", "bound": n_pos // 2}],
                    "body": (f"one loop of position pairs (gen_grp --ctrl flow), no block and no pass head: push the "
                             f"pair's two sums of each of the {cols} columns (one 64-bit word), pop one activation "
                             f"word (2 positions) and one weight word (pair c < {cols} of a pass: column c's weights "
                             "of the next pass, into shadow registers that the pass's last pair makes current); per "
                             "position and column 16 multiplies and one level of every in-flight tree"),
                    "ends": (f"the first pass is a dummy; {F_.lead(n_pos)} words lead every output, "
                             f"{F_.flush(n_pos, G, n_pass)} pairs run after the last real one, then the weight word popped is 0")}
                   if fl else {"pass": [{"var": "ps", "bound": n_pass}],
                    "pairs": [{"var": "k", "bound": nb * W // AFEED_PACK, "extra_on_last_pass": W // AFEED_PACK}],
                    "block_pairs": [{"var": "jj", "bound": W // AFEED_PACK}],
                    **({"chain": ("module grpc (groups 1..G-1, gen_grp --chain): the tree's output is "
                                  "registered twice and the slot (position - 6) mod W gets it + the chain value "
                                  "X of that position; the write site follows pair 2 (jj == 2) and pops the next "
                                  f"block's chain words ({nwb} a column) from ci_c into X, except the flush "
                                  "block's write; before the loop it pops the previous group's zero block")}
                       if chain else {}),
                    "pass_head": f"weights: for c < {cols}: 16 floats of beat w[ps*{cols} + c]",
                    "body": ("one loop of position pairs (gen_grp --ctrl nd): one 1024-bit word = 2 "
                             "positions; per position and column 16 multiplies lane x weight and one "
                             "level of every in-flight tree, the tree's output straight into slot "
                             f"(position - 4) mod {W}"),
                    "block_tail": (f"after pair 1 of every block (jj == 1), ONE write site: for "
                                   + (f"c < {cols}: o_c[beat] = the {W} slots (block b-1; beat 0 a "
                                      "zero block)" if nwb == 1 else
                                      f"q < {nwb}, c < {cols}: o_c[beat*{nwb} + q] = slots "
                                      f"{lb // 32}q..{lb // 32}q+{lb // 32 - 1} (block b-1; block 0 a "
                                      "zero block)"))} if nd else
                   {"pass": [{"var": "ps", "bound": n_pass}],
                   "pass_head": f"weights: for c < {cols}: 16 floats of beat w[ps*{cols} + c]",
                   "blocks": [{"var": "blk", "bound": nb, "extra_on_last_pass": 1},
                              {"var": "j", "bound": W // AFEED_PACK}],
                   "body": ("one 1024-bit word = 2 positions; per position and column 16 "
                            "multiplies lane x weight and one level of every in-flight tree"),
                   "block_tail": (f"for c < {cols}: o_c[ps*{nb} + blk] = the column sums of "
                                  "the previous block (beat 0 is a zero block)" if nwb == 1 else
                                  f"for q < {nwb}, c < {cols}: o_c[(ps*{nb} + blk)*{nwb} + q] = the "
                                  f"column sums of positions {lb // 32}q..{lb // 32}q+{lb // 32 - 1} of "
                                  "the previous block, the lowest position in the low bits, stored "
                                  "in q order (block 0 is a zero block)")})},
        {"kind": "wfeed", "count": p_w, "generator": "gen_small.py",
         "instances": ([{"name": "wfeed"}] if p_w == 1 else
                       [{"name": wname[fd], "groups": list(range(fd * gf, (fd + 1) * gf))}
                        for fd in range(p_w)]),
         "params": {"outputs": gf, "beats_per_pass": gf * cols, "n_pass": n_pass, "wline": wline,
                    **({"line_count": lc} if lc != 4 else {})},
         "loops": {"pass": [{"var": "ps", "bound": n_pass}],
                   "body": f"for g < {gf}, c < {cols}: o_g[ps*{cols} + c] = dw[ps*{gf * cols} + "
                           f"g*{cols} + c]" + ("" if p_w == 1 else
                                               f" (port o_k of feeder f feeds group f*{gf} + k)")}},
        *([{"kind": "wpace", "count": G, "generator": "gen_small.py",
            "instances": [{"name": f"wpace{g}", "group": g} for g in range(G)],
            "params": {"cols": cols, "words_per_pass": n_pos // 2, "n_pass": n_pass,
                       "tail_words": F_.tail_words(n_pos, G, n_pass)},
            "loops": {"main": [{"var": "ps", "bound": n_pass},
                               {"var": "t", "bound": n_pos // 2 + F_.tail_words(n_pos, G, n_pass)}],
                      "body": f"{cols} weight words, then {n_pos // 2 - cols} zero words a pass; then the zero words "
                              "of the tail"}}] if fl else []),
        {"kind": "drain", "count": cols, "generator": "gen_drain.py",
         "instances": [{"name": f"drain{c}", "column": c} for c in range(cols)],
         # the drain's beat is the link's word: W positions, or lb/32 on a narrow link (gen_drain
         # at --w lb/32, its docstring), so a grp block is nwb beats and the zero block nwb too
         "params": {"inputs": 1 if chain else G,
                    "adders": lean_drain(p)["bambu_adders"] if knob(p, "drain_body") == "lean" else adders,
                    "W": lb // 32,
                    **({"body": "lean", "positions_per_iteration": lean_drain(p)["pp"],
                        "late_store": lean_drain(p)["late_store"], "slice": lean_drain(p)["slice"]}
                       if knob(p, "drain_body") == "lean" else {}),
                    **({"body": "flow", "positions_per_iteration": 2, "flush_words": F_.words_after(n_pos, G),
                        "zero_reset": bool(knob(p, "grp_zero_reset"))} if fl else {}),
                    "accumulator_word": 2 if fl else drain_acc_word(p),
                    "input_beat_bits": lb, "input_beats_per_block": nwb,
                    "n_pos": n_pos, "passes_per_group": ppg, "n_mb": n_mb, "skip_beats": F_.lead(n_pos) if fl else nwb,
                    "stream_last": p["stream_last"], "unswitch": not fl, "wide_accumulator": not fl,
                    # --partial (linear): the last output beat of a column holds n_pos % 16 positions
                    "accumulator_words": n_pos // 2 - 1 if fl else
                                         (nbo * OUTPUT_BEAT_POSITIONS if lin else n_pos) // drain_acc_word(p),
                    "output_beats_per_group": nbo, **({"partial": True} if lin else {})},
         "loops": {"skip": (f"the first {F_.lead(n_pos)} words of every input run through the pipeline and are dropped"
                            if fl else "pop and discard beat 0 of every input" if nwb == 1 else
                            f"pop and discard beats 0..{nwb - 1} (the zero block) of every input"),
                   "main": [{"var": "mb", "bound": n_mb}, {"var": "ps", "bound": ppg},
                            {"var": "k", "bound": nb * nwb}],
                   "body": (("pop one beat from the last group (the chain's sum of every group); per "
                             "position acc = v when ps == 0, else acc + v") if chain else
                            (f"pop one beat from each of the {G} inputs; per position v = "
                             "tree(group partials); acc = v when ps == 0, else acc + v")),
                   "write": (f"{nbo} output beats per output-channel group: "
                             + ("written during its last pass (stream_last)" if p["stream_last"]
                                else "after its last pass"))}},
        {"kind": "merge", "count": 1, "generator": "gen_small.py",
         "instances": [{"name": "merge"}],
         "params": {"inputs": cols, "beats": n_mb * nbo * cols},
         "loops": {"main": [{"var": "k", "bound": n_mb * nbo}],
                   "body": f"o <- i_0[k], ..., i_{cols - 1}[k]"}},
        {"kind": "writer", "count": 1, "generator": "gen_small.py",
         "instances": [{"name": "writer"}],
         "params": {"beats": nout, "beats_per_iteration": unr, "cache": WRITER_CACHE},
         "loops": {"main": [{"var": "k", "bound": nout // unr}],
                   "body": f"dout[k*{unr} + t] = i0[k*{unr} + t], t < {unr}"}},
    ]
    levels = mapping_levels(p, wl)
    return {
        "schema": SPEC_SCHEMA,
        "family": NAME,
        "generator": "src/design_flow/rowsplit (stage 2)",
        "board": {"name": bd.name, "part": bd.part},
        "workload": {**{k: wl[k] for k in ("M", "C", "P", "Q", "R", "S")},
                     **{k: wl.get(k, 1) for k in ("N", "Pstride", "Qstride", "Rdilation",
                                                  "Sdilation")},
                     "macs": M * C * P * Q * R * S * wl.get("N", 1)},
        "precision": p["precision"],
        "datatype": {"bits": 32, "format": "IEEE-754 binary32, round to nearest even"},
        "pe": {"kind": p["pe"],
               "splice": (dict(SPLICE_VENDOR, **({"grpc": 2} if chain else {})) if p["pe"] == "vendor" else {}),
               "splice_cores": (SPLICE_CORES[release(p)] + (f"; {la} of the {ADDS_PER_COL} adders of every grp column "
                                                            "without DSP (fp_add_l0_nodsp, add_mix.py)" if la else "")
                                if p["pe"] == "vendor" else None)},
        "clock": {"kernel_mhz": p["clock_mhz"], "bambu": dict(BAMBU_BY_RELEASE[release(p)])},
        "array": {"groups": G, "cols": cols, "lanes": LANES, "macs": G * cols * LANES,
                  "rows_split": {"C": LANES * cg, "R": rg, "S": sg}, "chunk_split": cg,
                  "block_W": W},
        "schedule": {"n_pos": n_pos, "n_mb": n_mb, "pairs_per_group": ppg, "n_pass": n_pass,
                     "pass_order": "(mb, j): output-channel group mb outer, the group's pair j "
                                   "inner; every group runs its pair j in the same pass",
                     "afeed_K": K},
        "index_map": {
            "group": f"g = (c_g*{rg} + r_g)*{sg} + s_g, c_g < {cg}, r_g < {rg}, s_g < {sg}",
            "pair": (f"pass j of group g: (ct, rt, st) = unravel(j, ({nchunk // cg}, {R // rg}, "
                     f"{S // sg})), chunk = ct*{cg} + c_g, r = rt*{rg} + r_g, s = st*{sg} + s_g"),
            "lane": "lane i of a group computes input channel 16*chunk + i",
            "column": f"column c of output-channel group mb computes output channel mb*{cols} + c",
            "position": (f"n = p*{Q} + q, linear (row-major, two a word across rows; {n_pos} a pass, "
                         f"{n_pos - P * Q} zero slots at the end); block b = n // {W}; output beat "
                         f"k = n // 16" if lin else
                         f"n = p*{Qh} + q; block b = n // {W}; output beat k = n // 16")},
        "modules": modules,
        "fifos": fifos,
        "axi": axi,
        "host_buffers": host,
        "topology": {"instances": instances, "links": links, "bundles": bundles,
                     "output_bundle": ob, "fifo_depth": FIFO_DEPTH},
        "accumulation": {
            "group_partial": "balanced 16-way tree of the lane products (the grp's adder tree)",
            "pass_value": (("left fold over the G group partials IN GROUP ORDER along the chain of groups: "
                            "group g adds its partial to the running sum of groups 0..g-1 it receives from "
                            "group g-1; the drain has one input") if chain else
                           ("balanced pairwise tree over the G group partials IN GROUP ORDER, "
                            "an odd element at the end of a level carried up (the drain)")),
            "output": "the pass values accumulated in pass order, the first pass initialising"},
        "padding": {"input_halo": (f"none: a valid convolution reads H x WD = {H} x {WD} pixels"
                                   + (f", of which rows >= {P + R - 1} and columns >= {Q + S - 1} "
                                      "are zeros the host adds" if (H, WD) != (P + R - 1, Q + S - 1) else "")),
                    "output_positions": n_pos - P * Q, "P": Ph - P, "Q": Qh - Q, "blocks": 0,
                    "afeed_raw_beats": raw_pad - raw,
                    "afeed_stream_tail_positions": tail_pos, "grp_leading_zero_blocks": 0 if fl else 1,
                    **({"output_channels": Mh - M} if Mh != M else {}),
                    **({"linear": {"positions": n_pos, "input_rows": H, "output_beats_per_group": nbo,
                                   "rule": "P*Q rounded up to even, then to whole W blocks "
                                           "(host_data.lin_npos)"}} if lin else {})},
        "mapping": {"levels": levels,
                    "agreement": ("SARows C:{}, R:{}, S:{} x ABuf C:{}, R:{}, S:{} is exactly "
                                  "index_map: every group's pairs (modules.afeed.instances[].pairs, "
                                  "= ff_choice params.group_pairs) follow from these factors".format(
                                      LANES * cg, rg, sg, nchunk // cg, R // rg, S // sg))},
        # the model's prediction for this point (FactorFlow's latency is n_main: the tests
        # check it); stage 2 refuses a file whose prediction is not the model's for what it
        # builds. Ranking, efficiency and baselines: ff_choice.json.
        "predicted": {"cycles": round(pr["cycles"], 3), "time_ms": round(pr["time_ms"], 6),
                      "clock_mhz": p["clock_mhz"], "factorflow_latency": round(pr["n_main"], 3),
                      "fixed_cycles": round(pr["fixed_cycles"], 3),
                      "by_path": {k: (round(v, 3) if isinstance(v, float) else v)
                                  for k, v in (("compute", pr["n_comp"]),
                                               ("activations_load", pr["n_load"]),
                                               ("weights", pr["n_w"]),
                                               ("output_tail", pr["n_tail"]),
                                               ("runtime", pr["t_rt"]),
                                               ("pass_cycles", pr["pass_t"]),
                                               ("tail_how", pr["tail_how"]))},
                      "resources": r,
                      **({"floorplan": _floorplan_record(floorplan_price(p, wl))}
                         if release(p) == RELEASE_2410 else {}),
                      "evidence": evidence(p, wl), "evidence_basis": evidence_basis(p, wl)},
        "point": {"key": key(p), "params": point_params(p)},
    }


def _floorplan_record(fp) -> dict:
    F = _floorplan_module()
    env = {"basis": "whole design per SLR (kernel + platform) / the SLR's sites",
           "lut": F.ENVELOPE[0], "dsp": F.ENVELOPE[1], "bram": F.ENVELOPE[2],
           "sll": round(F.SLL_ENVELOPE * F.SLL_PER_BOUNDARY), "wire": F.WIRE_ENVELOPE}
    if fp.get("bound"):
        return {"inside_envelope": False, "pressure_lower_bound": fp["pressure"],
                "fill_whole_region": fp["fill_total"], "envelope": env}
    A, y, Fd, m, w = fp["state"][:5]
    return {"inside_envelope": fp["inside"], "pressure": fp["pressure"], "slr_fill": fp["fill"],
            "slr_whole_fill_lut_dsp_bram": fp["whole"], "slr_wire_demand": fp["wire"], "boundary_sll": fp["sll"],
            "envelope": env,
            "counts": {"groups_afeed_slr_by_grp_slr": A, "drains": y, "weight_feeders": Fd,
                       "merge": m, "writer": w,
                       **({"chain_direction": "down" if fp["state"][5] else "up"}
                          if len(fp["state"]) > 5 else {})},
            "tool": "src/design_flow/rowsplit/floorplan.py RowSplitPrice (sizes: floorplan_sizes())"}


def baselines(workload: dict) -> list:
    """AutoSA's measured accelerator for this layer (src/design_flow/baselines.py), if any."""
    from design_flow.baselines import autosa_for
    b = autosa_for(workload)
    if not b:
        return []
    return [{"name": b["name"], "time_ms": b["time_ms"], "clock_mhz": b.get("clock_mhz"),
             "resources": {"lut": b["lut"], "dsp": b["dsp"], "bram": b["bram"]},
             "source": b.get("source", "")}]
