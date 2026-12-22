#!/usr/bin/env python3
"""grp stage with the adder tree pipelined ACROSS ITERATIONS of a one-position loop.

(Design flow copy of /scratch/dguarnizo/gen_stage_pipe.py; with --nmul 0 its output is
byte-identical. --nmul only changes the Bambu unit limit in run.sh, never the C.)

WHY. Every stage so far issues W positions per iteration onto 128 mul + 120 add units, and
Bambu's binder moves tree nodes between adders from one position to the next: a W:1 mux in
front of every operator input (F221: ~45% of the stage's LUT, and the critical path). Here an
inner-loop iteration handles ONE position: its 128 multiplies plus one tree level for each of
the four positions still in flight (carried registers), 248 independent operations. If Bambu
puts the body in one state, no two operations can share a unit -- the binding is 1:1 BY
CONSTRUCTION and the operator inputs need no mux at all. Column sums emerge DELAY=8
iterations after their position's multiply (4 tree levels + 4 plain register stages), so the
column beat written after block b is exactly block b-1: aligned, beat 0 is a zero block (the
drain discards it), and one extra block of dummy positions flushes the last real one.
Numerics identical to gen_stage.py (same products, same balanced pairing).

NARROW LINK (--link L, 2026-12-15, user decision: the 1,024-MAC 128-ch design's 64 all-to-all
grp->drain links of 512 bits did not route, F260/F265). With L < 32 x W the column's block
leaves as NWB = 32W/L words of L bits instead of one 32W-bit beat: word q holds the column sums
of positions q*L/32 .. (q+1)*L/32 - 1 (the lowest position in the low bits), written in q order
after the block's iterations. The sums, and so the summation order, are unchanged. The words
are NWB SEQUENTIAL stores to the column's port, each a fixed slice of the S registers (no mux,
no shift). MEASURED on Bambu 2024.10 module tests (polar_narrow/exp, 2026-12-15, 4 passes of
64 positions, every run bit-exact but one), W 16, 128-bit words (NWB 4):
                      2 columns         8 columns
  one 32W-bit beat    338 cycles        362              (the shipped form)
  NWB plain stores    389 (+3.0/block)  413 (+3.0/block)  <- this form: 1 cycle a word
  NWB volatile stores 457 (+7.0)        889 (+31.0)      volatile orders ALL ports' stores
  nounroll loop over a local array 542 (+12.0) / 566 (+12.0); a store inside the position
  loop every other iteration 525 (+11.0: the branch breaks its 2-state schedule); a loop
  shifting a 512-bit register FAILED (0/512: clang turns it into a variable shift, F72/F92).
Stores to ONE port leave in program order in every run (W 8, 16, 32; 2 and 8 columns; the
composed fixtures), unlike pops of one port, which DO reorder (F37/F52): the read side is
gen_drain.py run at --w L/32 (one word = one beat of L/32 positions, its docstring), not a pop loop.
With L = 32 x W (default) the C is byte-identical to the shipped one.

BLOCK CONTROL (--ctrl, Bambu 2024.10). Bambu gives every basic block at least one FSM state, and
a FIFO operation never shares a state with its block's branch. The default nested loops
(--ctrl nested) therefore cost W/2 x 2 body states + 3 per block: the inner loop's entry (its
preheader: phi copies of the carried registers), the block's beat (the write state) and the
block loop's latch -- W + 3 cycles a block (state probe on the composed fixture: 3 states
entered once per block). --ctrl nd (needs --u2 --vread, W >= 6) keeps the nested shape but
moves the block boundary: no delay line, the tree's output goes straight into its slot
(position mod W, enabled by the pair index jj), and the inner loop leaves after pair 1 of every
block -- by then the slots hold exactly block b-1 -- to ONE write site that jumps straight back
into the body (a pass end leaves to its own dispatch: return, or the next pass's weights). Per
block: the body + one write state, W + 1 cycles. Same beats, same leading zero beat (drain
--skip 1), same FIFO traffic, same numerics as nested. MEASURED (polar_512/blk, 2026-12-17, composed
Verilator fixture, Bambu 2024.10, latency 21, every run bit-exact; grp OOC Vivado 2024.2, fp cores
as black boxes), 2 groups, 256 positions a pass:
  W16 c4 15,528 -> 15,382 cycles, grp 9,412 -> 8,749 LUT    W16 c8 10,182 -> 10,028, 17,952 -> 16,673
  W8  c4 17,247 -> 15,382,        7,880 -> 6,974            W8  c8 11,037 -> 10,028, 14,869 -> 13,554
(the grp's 3 block states entered once a block -> 1; W16 gains little because the afeed then sets
the pace). Per pass the grp owns blocks x (W+1) + cols + 3 states (nested: blocks x (W+3) + cols + 1).
With --link the write site stores the NWB words of every column in the nested form's order (word q
outer, column c inner); integrated 2026-12-17 (polar_integ), its fixtures are in targets/rowsplit.py.
W STATES A BLOCK (one position a state, no write state) is NOT reachable on Bambu 2024.10 -- measured
2026-12-20 (polar_lean/grp1/exp, 2 cols W8, HLS + fsm2.py state probe; the C of these forms is kept in
grp1/exp/gen_grp_with_p1_w1_w2.py). The write state costs 1 because a FIFO op never shares a state with
its block's branch (a loop whose one state pops a FIFO cannot exit: grp1/exp/st/t1sdc, also with
--speculative-sdc-scheduling) and the stores are conditional. Moving them into a state that also runs
positions needs a second copy of the step that writes the carried registers, and Bambu then pays more
than the state it saves: the write site doing the pop + step a of pair 2 (w1) scheduled a pair in 5
states (152 fp-input muxes against nd's 92); the write site running all of pair 2 (w2) adds a phi-copy
state to EVERY pair (3 states a pair, 276 muxes, 3-way); one position a state with three copies (p1,
2026-12-19) 5 states a pair, 152 muxes. In the C, nd's W + 1 stays; after HLS fuse_write.py folds the
write state into the pair state that packs the beat (W a block; post_hls.sh, its docstring has the proof).
REGISTER PAIRS (2026-12-20, grp1). Every fp-unit input of the nd grp carries a 2:1 MUX_GATE between two
registers: the loop-carried value (a phi, written in the branch state) and the step-a value step b reads
(written in the pop state) -- 2 cols W8: 92 muxes = 60 adder inputs + 32 multiplier activation inputs
(16 per-lane pairs, one mux PER COLUMN); no --register-allocation / --module-binding /
--shared-input-registers option or C shape merges them (grp1/exp/ra_*, mb_*, sir, v1, ty1).
coalesce_regs.py merges each pair after HLS, proven on Bambu's own controller (post_hls.sh runs it when
stage2.json "post_hls" names it); its docstring has the check and the numbers.

POSITION FLOW (--ctrl flow, 2026-12-21, FactorFlow's grp_ctrl = flow; needs --u2 --vread --wpack 2, no --link or
--chain). The grp without blocks or pass heads: every 2-state iteration takes one pair of positions, and nothing
else ever costs a state -- N cycles a pass of N positions, the multipliers busy in every one of them.
  * outputs: the pair's two column sums leave EVERY iteration as one 64-bit word a column (no slot registers, no
    beat, no write state); the drain (gen_drain.py --body flow) pops one a column and group an iteration.
  * weights: the w port is popped EVERY iteration too. The word of pair c < cols of a pass is column c's weights
    of the NEXT pass (the wpace stage, gen_small.py, sends cols weights and N/2 - cols dummies a pass) and goes to
    the shadow registers SH; the pass's last pair moves SH to WB. No pop ever sits outside the iteration.
  * the first pass is a dummy (N/2 zero activation words, which the afeed sends before it loads its buffer, so it
    overlaps the load): it brings the first real pass's weights. The outputs lead by N/2 + 3 words (that pass, the
    tree's 2 pairs, the output registers): the drain skips them. --flush F more pairs run at the end.
  * the one exit is taken after the last pair and leaves only if the word popped there is zero (wpace's last): to
    the compiler the stage may run on, so the carried registers stay live and clang keeps their update in the pair's
    own block. MEASURED: a plain return sank it into the latch, 4 states a pair instead of 2.
  * the ports are plain (not volatile) and restrict, the pushes before the pops: Bambu 2024.10 then runs all of a
    pair's fifo operations in one state. Any volatile port, or the pushes after the pops, costs a third state;
    weights in the upper bits of a 1,536-bit activation word are silently dropped (Bambu keeps 1,024 bits).
MEASURED (Bambu 2024.10 module tests, fifos always ready, bit-exact, 8 passes of 50): 2 cols 462 cycles, 8 cols
the same 50.0 a pass (nd W 10: 60 a pass at 2 cols, 66 at 8, 72 at 14). OOC and the composed fixture:
targets/rowsplit.py (FLOW_*). post_hls.sh runs hold_enable.py for WB and SH.

CHAIN REDUCTION (--chain, 2026-12-18, FactorFlow's knob reduce = chain; needs --ctrl nd, W >= 8, no --link).
The module of row groups 1..G-1: group g receives on ci0..ci{cols-1} the running partial sum of groups
0..g-1 (the previous group's own output, in the SAME beats: a leading zero block, then one 32W-bit beat a
block) and adds it at the tree root: the 4-level tree's output s3 is registered twice (E1, E2) and the slot
gets E2 + X, X the chain value of that position (a fixed 32-bit slice of the carried beat XB, selected by
the pair index: a W/2-way mux per parity), so a sum emerges 6 positions after its multiply (the plain nd
grp: 4) and the ONE write site moves from after pair 1 to after pair 2 of every block (needs W/2 > 3 pairs).
That write site also pops the NEXT block's chain beat into XB (the slots of block b are added from pair 3
of block b to pair 2 of block b+1, exactly between two writes); the previous group's zero block is popped
before the loop (into XB: zeros); the last write (the flush block's) pops nothing, through its own write
site (wlast), so a group pops exactly the 1 + NPASS x NB beats its predecessor wrote. One fp add more per
column and position: CHAIN_ADDERS_PER_COL = 17 adder units a column (the two positions of an iteration
share them, as the tree's). Its weight port is volatile (the cols pops of w in one block must stay in order).
MEASURED (Bambu 2024.10 module tests, every FIFO always ready, 4 passes, /scratch/dguarnizo/polar_chain/
chain/ut2, ut3, 2026-12-18; plain nd = the same point without --chain):
  2 cols W16 c16 361 -> 345 cycles with the carried beat (plain 310): +2.0 a block (17 blocks); unpacking
  into W float registers +3.0 (c16 361, c8 W8 417 vs 318, c10 W10 371 vs 296, 8 cols c16c8 385 vs 334:
  +3.0 a block at every W and column count); without the pops at the write site +0.1 (v2 312): the cost is
  the write site's pops. 16 adder units a column: 631 cycles (the schedule stretched), 17: 359.
  Measured WORSE and dropped: one store site entered through the pops or straight (no wlast) +4.0 a block
  (ut5: c16 379, c10 397, c8 451); XB zero-initialised with the zero block consumed through E1 +3.0 (ut6:
  c16 361, c10 371) and more of Bambu's muxes. OOC (Vivado 2024.2, fp cores as black boxes, 8 cols W16,
  /scratch/dguarnizo/polar_chain/chain/ooc): this grpc 31,103 LUT / 62,904 FF against the grp's 16,445 /
  41,694 (136 against 120 adder units); -C 32 adders a column changes nothing (Bambu allocates 17, x1).
  FAILED: from the second pass on, column 0 used column 1's weights (c16 before the volatile w: Bambu
  swapped two pops of the w port, found by brute force on the emulated tb data); --link 160 at W10
  (two ci pops of one port a block) 460/480 exact: the pops reorder, so the hops are whole beats.
Numerics: group g's beat = ((t_0 + t_1) + ...) + t_g, t the group's 16-lane tree -- a left fold IN
GROUP ORDER (host_data.py --reduce chain); group 0 is the plain nd grp (no --chain), and only the last
group's links reach the drains (one input each).
"""
import argparse, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from bambu_target import FLAGS, run_sh
ap = argparse.ArgumentParser()
ap.add_argument("--cg", type=int, default=8)
ap.add_argument("--npos", type=int, default=3136)
ap.add_argument("--npass", type=int, default=72)
ap.add_argument("--wpack", type=int, default=8)       # positions per output beat (= block)
ap.add_argument("--vread", action="store_true")   # volatile activation port read at a[0]: no address state
ap.add_argument("--rpipe", action="store_true")   # read the NEXT position's beat each iteration (Bambu's
                                                  # fifo data arrives one state after the read)
ap.add_argument("--u2", action="store_true")   # TWO positions per inner iteration from one 1024b word
ap.add_argument("--ds2", action="store_true")  # with --u2: shift the delay line and output slots ONCE per
                                               # iteration (by 2) instead of once per position, so every
                                               # delay/slot register has a single source (no 2:1 input mux)
ap.add_argument("--nmul", type=int, default=0)  # multiplier units Bambu may allocate (-C); 0 = cg x 16
                                               # (each shared by the 2 positions of an iteration);
                                               # 2 x cg x 16 = one per position: no operand mux
ap.add_argument("--link", type=int, default=0)   # bits per grp->drain word; 0 = 32 x W (one beat a block)
ap.add_argument("--ctrl", choices=("nested", "nd", "flow"), default="nested")  # block control, see the docstring
ap.add_argument("--chain", action="store_true")  # chain input ci<c>, added at the tree root (docstring)
ap.add_argument("--flush", type=int, default=0)  # --ctrl flow: pairs run after the last output (the drain's depth)
ap.add_argument("--out", required=True)
a = ap.parse_args()
CG, ROWS, N, NPASS, W = a.cg, 16, a.npos, a.npass, a.wpack
FLOW = a.ctrl == "flow"
assert N % W == 0 and (W >= 5 or FLOW and W == 2)
ND_CTRL = a.ctrl == "nd"
assert not ND_CTRL or (a.u2 and a.vread and not (a.ds2 or a.rpipe) and W >= 6), \
    "--ctrl nd needs --u2 --vread (no --ds2/--rpipe) and W >= 6: the beat leaves after pair 1"
CHAIN = a.chain
assert not FLOW or (a.u2 and a.vread and W == 2 and not (a.ds2 or a.rpipe or a.link or CHAIN)), \
    "--ctrl flow needs --u2 --vread --wpack 2 (no --ds2/--rpipe/--link/--chain)"
NP = N // 2                 # pairs a pass
assert not FLOW or CG < NP, f"--ctrl flow: {CG} columns' weights arrive with the {NP} pairs of a pass"
LEAD = NP + 3 if FLOW else 1   # beats before the first real one
assert not CHAIN or (ND_CTRL and W >= 8), "--chain needs --ctrl nd and W >= 8 (the write after pair 2)"
assert not (CHAIN and a.link), ("--chain with --link: two or more pops of one ci port a block REORDER (module "
                                "test c10l, W 10 / 160 b: 460/480 exact, 2026-12-18); the chain hops are whole beats")
WPJ = 2 if CHAIN else 1   # the pair after which the block's beat leaves (the tree's delay 6 or 4, in pairs)
DLY = 6 if CHAIN else 4   # positions from a multiply to its slot
# adder units a column (Bambu -C): 15 tree adds + the root's chain add a position, two positions an iteration
# sharing the units; at exactly 16 a column the c16 module test took 631 cycles against 359 at 17 (= 32)
CHAIN_ADDERS_PER_COL = 17
ND = W - 4          # plain delay stages after the 4 tree levels: the sum emerges W iterations later
NB = N // W; AB, CB = 32 * ROWS, 32 * W
LB = a.link or CB                   # bits of one word on the grp->drain link
assert CB % LB == 0 and LB % 32 == 0, f"--link {LB}: must divide 32 x W = {CB} in whole floats"
NWB, PER = CB // LB, LB // 32       # words a block, sums a word
d = pathlib.Path(a.out); d.mkdir(parents=True, exist_ok=True)
K = [f"/* grp stage, one position per inner iteration, tree pipelined across iterations. */",
     f"#define N {N}", f"#define NPASS {NPASS}", f"#define NB {NB}",
     f"typedef unsigned _BitInt({AB}) beat_t;", f"typedef unsigned _BitInt({CB}) cbeat_t;",
     f"typedef unsigned _BitInt({2*AB}) aword_t;"] + ([f"typedef unsigned _BitInt({LB}) lbeat_t;"] if NWB > 1 else []) + ["",
     f"#pragma HLS interface port = w mode = fifo depth = {32 if FLOW else 8}",
     "#pragma HLS interface port = a mode = fifo depth = 32"]
K += [f"#pragma HLS interface port = o{c} mode = fifo depth = 32" for c in range(CG)]
OT = "lbeat_t" if NWB > 1 else "cbeat_t"      # the column port's word
oa = ", ".join(f"{OT} *o{c}" for c in range(CG))
if CHAIN:       # the previous group's beats (or link words), the same type as this group's outputs
    K += [f"#pragma HLS interface port = ci{c} mode = fifo depth = 32" for c in range(CG)]
    oa += ", " + ", ".join(f"{OT} *ci{c}" for c in range(CG))
AP = ("volatile aword_t *a" if a.u2 else "volatile beat_t *a") if a.vread else "beat_t *a"
# the chained grp's weight port is volatile: its cols pops of one port in one block MUST stay in program order
# (MEASURED 2026-12-18, module test c16: without it Bambu 2024.10 swapped two columns' weights from the second
# pass on -- the F37 hazard; the plain grp's schedule keeps the order, its C is unchanged)
WPT = "volatile beat_t *w" if CHAIN else "beat_t *w"
if FLOW:        # plain restrict ports: the docstring's one state for every fifo operation of a pair
    AP, WPT, oa = "aword_t *restrict a", "beat_t *restrict w", oa.replace("*o", "*restrict o")
SIG = f"void top_level({WPT}, {AP}, {oa})"
K += [SIG, "{", "    union { float f; unsigned u; } q;"]
# carried pipeline registers, zero-initialised
for c in range(CG):
    K.append("    " + " ".join(f"float P{c}_{i} = 0;" for i in range(16)))
    K.append("    " + " ".join(f"float A{c}_{k} = 0;" for k in range(8)) + " " +
             " ".join(f"float B{c}_{k} = 0;" for k in range(4)) + " " +
             " ".join(f"float C{c}_{k} = 0;" for k in range(2)) + " " +
             ("" if ND_CTRL or FLOW else " ".join(f"float D{c}_{t} = 0;" for t in range(ND)) + " ") +
             " ".join(f"unsigned S{c}_{t} = 0;" for t in range(W)))
for c in range(CG):
    K.append("    " + (f"beat_t WB{c}, SH{c};   /* the pass's weights, the next pass's */" if FLOW else
                       " ".join(f"float W{c}_{i};" for i in range(16))))
if CHAIN:       # the root's two registers and the chain beat of the block being added (XB, popped whole)
    for c in range(CG):
        K.append(f"    float E1{c} = 0, E2{c} = 0; cbeat_t XB{c};")
def xload(K, ind, idx):
    """the chain values of one block: one beat of every column's ci port into XB{c} (slot t in bits
    32t..; MEASURED 2026-12-18, module test c16: popping straight into the carried beat costs 2 cycles a
    block, unpacking it into W float registers 3)"""
    K.append(ind + " ".join(f"XB{c} = ci{c}[{idx}0];" for c in range(CG)))
def xslot(c, t):
    """slot t of column c's chain beat, as a float (a fixed slice: no shift logic)"""
    sh = "" if t == 0 else f" >> {32*t}"
    return f"((union {{ unsigned u; float f; }}){{ .u = (unsigned)(XB{c}{sh}) }}).f"
if CHAIN:       # the previous group's leading zero block: popped (it is zeros) into XB
    xload(K, "    ", "")
if a.u2:
    assert a.vread and W % 2 == 0
    K += ["    aword_t nw = a[0];   /* prologue: first word (positions 0, 1) */"]
elif a.rpipe:
    assert a.vread
    K += ["    beat_t nb = a[0];   /* prologue: first position's beat */"]
def wload(K, ind, idx):
    """one pass's weights: CG beats of the w fifo (the index is ignored by the fifo, distinct for the compiler)"""
    for c in range(CG):
        K.append(f"{ind}{{ beat_t wb = w[{idx}{c}];")
        for i in range(16):
            sh = "" if i == 0 else f" >> {32*i}"
            K.append(f"{ind}  q.u = (unsigned)(wb{sh}); W{c}_{i} = q.f;")
        K.append(f"{ind}}}")
def beat(c):
    """column c's beat: the W slots, slot t in bits 32t..32t+31"""
    return " | ".join([f"(cbeat_t)S{c}_0"] + [f"((cbeat_t)S{c}_{t} << {32*t})" for t in range(1, W)])
def word(c, q):
    """column c's narrow-link word q: slots q*PER .. q*PER + PER - 1, the lowest in the low bits"""
    return " | ".join([f"(lbeat_t)S{c}_{q * PER}"] + [f"((lbeat_t)S{c}_{q * PER + t} << {32*t})" for t in range(1, PER)])
if FLOW:
    K += [f"    int k = 0, gp = 0; unsigned tot = {(NPASS + 1) * NP + 2 + a.flush};   /* pair of the pass, pairs run, the last pair */",
          "    #pragma GCC nounroll", "    for (;;) {",
          "        #pragma GCC nounroll", "        for (;;) {   /* a pair of positions */", ""]
elif ND_CTRL:
    K += ["    int jj = 0, k = 0, ps = 0, ob = 0;   /* pair of the block, pair of the pass, pass, beats written */"]
    wload(K, "    ", "")
    K += ["    #pragma GCC nounroll", "    for (;;) {   /* from pair 2 of a block to pair 1 of the next (or a pass end) */",
          "        #pragma GCC nounroll", "        for (;;) {   /* a pair of positions */", ""]
else:
    K += ["    #pragma GCC nounroll",
          "    for (int ps = 0; ps < NPASS; ps++) {"]
    wload(K, "        ", f"ps * {CG} + ")
    K += ["        #pragma GCC nounroll",
          "        for (int blk = 0; blk < NB + (ps == NPASS - 1); blk++) {",
          "            #pragma GCC nounroll",
          (f"            for (int j = 0; j < {W // 2}; j++) {{" if a.u2 else f"            for (int j = 0; j < {W}; j++) {{"),
          ("                beat_t bb = nb; nb = a[0];   /* use the beat read last iteration, read the next */"
           if a.rpipe else
           "                beat_t bb = a[0];   /* fifo: the index is ignored; volatile keeps one pop per iteration */"
           if a.vread else f"                beat_t bb = a[(ps * NB + blk) * {W} + j];")]
if a.u2:
    K[-1] = "                aword_t aw = nw; nw = a[0];   /* 2 positions per word; read the next word */"
    if FLOW:    # the sums of the pair before last leave from registers; then the pops
        K[-1:] = [f"                o{c}[gp] = (cbeat_t)S{c}_0 | ((cbeat_t)S{c}_1 << 32);" for c in range(CG)] + [
            "                aword_t aw = nw; nw = a[gp + 1];   /* 2 positions per word; read the next word */",
            "                beat_t wn = w[gp];        /* one weight word a pair: column k's of the next pass */"]
def step(K, src, sfx):
  for i in range(16):
    sh = "" if i == 0 else f" >> {32*i}"
    K.append(f"                q.u = (unsigned)({src}{sh}); float y{sfx}{i} = q.f;")
  for c in range(CG):
    # one tree level per in-flight position, all reading the carried registers
    K.append(f"                float s3{c}{sfx} = C{c}_0 + C{c}_1;")
    K.extend(f"                float nC{c}_{k}{sfx} = B{c}_{2*k} + B{c}_{2*k+1};" for k in range(2))
    K.extend(f"                float nB{c}_{k}{sfx} = A{c}_{2*k} + A{c}_{2*k+1};" for k in range(4))
    K.extend(f"                float nA{c}_{k}{sfx} = P{c}_{2*k} + P{c}_{2*k+1};" for k in range(8))
    if FLOW:
        for i in range(16):
            sh = "" if i == 0 else f" >> {32*i}"
            K.append(f"                q.u = (unsigned)(WB{c}{sh}); float nP{c}_{i}{sfx} = y{sfx}{i} * q.f;")
    else:
        K.extend(f"                float nP{c}_{i}{sfx} = y{sfx}{i} * W{c}_{i};" for i in range(16))
    # plain delay stages so the sum emerges W iterations after its multiply
    if ND_CTRL and CHAIN:
        # the chain: the tree's output registered twice (E1, E2), then E2 + X goes to slot (p - 6) mod W
        # (slots 0..W-7 fill in pairs 3.. of block b, the last 6 in pairs 0, 1, 2 of b+1), X the
        # chain value of that slot, selected by the pair index (one adder: s3 and this add per step)
        par = 0 if sfx == "a" else 1
        ts = list(range(par, W, 2))
        J = {t: ((t + DLY - par) % W) // 2 for t in ts}
        xs = xslot(c, ts[-1])
        for t in reversed(ts[:-1]):
            xs = f"(jj == {J[t]}) ? {xslot(c, t)} : ({xs})"
        K.append(f"                q.f = E2{c} + ({xs});")
        for t in ts:
            K.append(f"                S{c}_{t} = (jj == {J[t]}) ? q.u : S{c}_{t};")
        K.append(f"                E2{c} = E1{c}; E1{c} = s3{c}{sfx};")
    elif FLOW:
        K.append(f"                q.f = s3{c}{sfx}; S{c}_{0 if sfx == 'a' else 1} = q.u;")
    elif ND_CTRL:
        # no delay line: the tree's output is the sum of the position 4 earlier, slot (p - 4) mod W,
        # enabled by the pair index (slots 0..W-5 fill in block b, the last 4 in pairs 0, 1 of b+1)
        K.append(f"                q.f = s3{c}{sfx};")
        par = 0 if sfx == "a" else 1
        for t in range(par, W, 2):
            J = ((t + 4 - par) % W) // 2
            K.append(f"                S{c}_{t} = (jj == {J}) ? q.u : S{c}_{t};")
    elif not (a.u2 and a.ds2):
        K.append("                " + " ".join(f"S{c}_{t} = S{c}_{t+1};" for t in range(W - 1)) +
                 f" q.f = D{c}_{ND-1}; S{c}_{W-1} = q.u;")
        K.append("                " + " ".join(f"D{c}_{t} = D{c}_{t-1};" for t in range(ND - 1, 0, -1)) + f" D{c}_0 = s3{c}{sfx};")
    K.extend(f"                C{c}_{k} = nC{c}_{k}{sfx};" for k in range(2))
    K.extend(f"                B{c}_{k} = nB{c}_{k}{sfx};" for k in range(4))
    K.extend(f"                A{c}_{k} = nA{c}_{k}{sfx};" for k in range(8))
    K.extend(f"                P{c}_{i} = nP{c}_{i}{sfx};" for i in range(16))
if a.u2:
    step(K, "(beat_t)aw", "a")
    step(K, "(beat_t)(aw >> 512)", "b")
    if a.ds2:
        assert ND >= 2
        for c in range(CG):
            # equal to two single shifts: S <- [S2..S(W-1), D(ND-1), D(ND-2)], D <- [s3b, s3a, D0..D(ND-3)]
            K.append("                " + " ".join(f"S{c}_{t} = S{c}_{t+2};" for t in range(W - 2)) +
                     f" q.f = D{c}_{ND-1}; S{c}_{W-2} = q.u; q.f = D{c}_{ND-2}; S{c}_{W-1} = q.u;")
            K.append("                " + " ".join(f"D{c}_{t} = D{c}_{t-2};" for t in range(ND - 1, 1, -1)) +
                     f" D{c}_1 = s3{c}a; D{c}_0 = s3{c}b;")
else:
    step(K, "bb", "")
if FLOW:
    K += [f"                int lq = k == {NP - 1}, wz = gp == tot;"]
    K += [f"                WB{c} = lq ? SH{c} : WB{c}; SH{c} = (k == {c}) ? wn : SH{c};" for c in range(CG)]
    K += ["                k = lq ? 0 : k + 1; gp++;", "                if (wz) break;", "            }",
          "        beat_t z = w[gp]; tot = (unsigned)z; if (tot == 0) break;   /* wpace's last word: zero */",
          "        }", "}"]
elif ND_CTRL:
    # exits: the beat after pair 1 (one write site, then the loop's entry again), a pass end (its own
    # dispatch: return after the last pass, else the next pass's weights, then the loop's entry again).
    # The last pass has one more block (the flush); its pair 1 writes the last real block.
    stores = (" ".join(f"o{c}[ob] = {beat(c)};" for c in range(CG)) if NWB == 1 else
              # the narrow link: NWB words a column, word q then column c (as nested)
              " ".join(f"o{c}[ob * {NWB} + {q}] = {word(c, q)};" for q in range(NWB) for c in range(CG)))
    if not CHAIN:
        K += ["                int wr = jj == 1, lq = k == (NB + (ps == NPASS - 1)) * " + str(W // 2) + " - 1;",
              f"                k = lq ? 0 : k + 1; jj = (jj == {W // 2 - 1}) ? 0 : jj + 1; ob += wr; ps += lq;",
              "                if (wr) goto wblk;",
              "                if (lq) goto pend;",
              "            }",
              "          wblk: " + stores + " continue;",
              "          pend: if (ps == NPASS) break;"]
    else:
        # the chain: the beat leaves after pair 2; that write site pops the next block's chain words
        # into X, except the last write (the flush block's, ob == NPASS * NB before it): wlast
        K += [f"                int wr = jj == {WPJ}, lq = k == (NB + (ps == NPASS - 1)) * " + str(W // 2) + " - 1;",
              "                int wz = wr & (ob == NPASS * NB);",
              f"                k = lq ? 0 : k + 1; jj = (jj == {W // 2 - 1}) ? 0 : jj + 1; ob += wr; ps += lq;",
              "                if (wz) goto wlast;",
              "                if (wr) goto wblk;",
              "                if (lq) goto pend;",
              "            }",
              "          wblk: " + stores]
        xload(K, "            ", f"ob * {NWB} + ")
        K += ["            continue;",
              "          wlast: " + stores + " continue;",
              "          pend: if (ps == NPASS) break;"]
    wload(K, "            ", f"ps * {CG} + ")
    K += ["        }", "}"]
else:
    K += ["            }"]
    if NWB == 1:
        K += [f"            o{c}[ps * NB + blk] = {beat(c)};" for c in range(CG)]
    else:       # NWB words of PER sums, word q = positions q*PER .. q*PER + PER - 1, stored in q order
        for q in range(NWB):
            K += [f"            o{c}[(ps * NB + blk) * {NWB} + {q}] = {word(c, q)};" for c in range(CG)]
    K += ["        }", "    }", "}"]
(d / "conv.c").write_text("\n".join(K) + "\n")
T = ["#include <stdio.h>", "#include <stdlib.h>",
     f"#define N {N}", f"#define NPASS {NPASS}", f"#define R 16", f"#define CG {CG}", f"#define W {W}",
     "#define NB (N / W)", f"typedef unsigned _BitInt({AB}) beat_t;", f"typedef unsigned _BitInt({CB}) cbeat_t;",
     f"typedef unsigned _BitInt({2*AB}) aword_t;"] + ([f"typedef unsigned _BitInt({LB}) lbeat_t;"] if NWB > 1 else []) + [
     SIG + ";",
     "int main(void){",
     "  static float xv[NPASS*N][R], wv[NPASS][CG][R], gold[NPASS][N][CG];",
     (f"  static aword_t av[{(NPASS + 1) * NP + 4 + a.flush}]; static beat_t wq[{(NPASS + 1) * NP + 4 + a.flush}];" if FLOW else
      f"  static aword_t av[(NPASS*N + W + 2) / 2]; static beat_t wq[NPASS*CG];" if a.u2 else
      f"  static beat_t av[NPASS*N + W + {1 if a.rpipe else 0}], wq[NPASS*CG];")]
T += ([f"  static cbeat_t o{c}[NPASS*NB + {LEAD + a.flush}];" for c in range(CG)] if NWB == 1 else
      [f"  static lbeat_t o{c}[(NPASS*NB + 1)*{NWB}];" for c in range(CG)])
if CHAIN:   # the previous group's beats: a zero block, then the chain value of every position
    T += ([f"  static cbeat_t ci{c}[NPASS*NB + 1];" for c in range(CG)] if NWB == 1 else
          [f"  static lbeat_t ci{c}[(NPASS*NB + 1)*{NWB}];" for c in range(CG)])
    T += ["  static float xc[NPASS][N][CG];"]
T += ["  union { float f; unsigned u; } cv;", "  srand(53);",
      "  for(int i=0;i<NPASS*N;i++) for(int r=0;r<R;r++) xv[i][r]=0.125f*(float)(1+rand()%8);",
      "  for(int s=0;s<NPASS;s++) for(int c=0;c<CG;c++) for(int r=0;r<R;r++) wv[s][c][r]=0.125f*(float)(1+rand()%8);",
      ("  for(int i=0;i<NPASS*N;i++){ beat_t b=0; for(int r=0;r<R;r++){ cv.f=xv[i][r]; b|=((beat_t)cv.u)<<(32*r); } av[i/2" + (f" + {NP}" if FLOW else "") + "] |= ((aword_t)b) << (512*(i%2)); }"
       if a.u2 else
       "  for(int i=0;i<NPASS*N;i++){ beat_t b=0; for(int r=0;r<R;r++){ cv.f=xv[i][r]; b|=((beat_t)cv.u)<<(32*r); } av[i]=b; }"),
      "  for(int s=0;s<NPASS;s++) for(int c=0;c<CG;c++){ beat_t b=0; for(int r=0;r<R;r++){ cv.f=wv[s][c][r]; b|=((beat_t)cv.u)<<(32*r); } wq[" + (f"s*{NP} + c" if FLOW else "s*CG+c") + "]=b; }",
      "  for(int s=0;s<NPASS;s++) for(int p=0;p<N;p++) for(int c=0;c<CG;c++){",
      "    float t[16]; for(int r=0;r<R;r++) t[r]=xv[s*N+p][r]*wv[s][c][r];",
      "    for(int m=16;m>1;m/=2) for(int k=0;k<m/2;k++) t[k]=t[2*k]+t[2*k+1];",
      ("    xc[s][p][c]=0.125f*(float)(1+rand()%64); gold[s][p][c]=t[0]+xc[s][p][c]; }" if CHAIN else
       "    gold[s][p][c]=t[0]; }")]
if CHAIN:   # beat k + 1 (word q of it on a narrow link) holds block k's chain values, slot j in bits 32j..
    for c in range(CG):
        T += [f"  for(int s=0;s<NPASS;s++) for(int p=0;p<N;p++){{ int k=(s*N+p)/W, j=(s*N+p)%W; cv.f=xc[s][p][{c}];"
              + (f" ci{c}[k + 1] |= ((cbeat_t)cv.u)<<(32*j); }}" if NWB == 1 else
                 f" ci{c}[(k + 1)*{NWB} + j/{PER}] |= ((lbeat_t)cv.u)<<(32*(j%{PER})); }}")]
T += ["  top_level(wq, av, " + ", ".join([f"o{c}" for c in range(CG)] + ([f"ci{c}" for c in range(CG)] if CHAIN else [])) + ");",
      "  int bad=0;",
      "  for(int s=0;s<NPASS;s++) for(int p=0;p<N;p++) for(int c=0;c<CG;c++){",
      "    int k=(s*N+p)/W, j=(s*N+p)%W; cbeat_t ob=0;", "    switch(c){"]
T += ([f"      case {c}: ob=o{c}[k + {LEAD}]; break;" for c in range(CG)] if NWB == 1 else
      [f"      case {c}: for(int q=0;q<{NWB};q++) ob|=((cbeat_t)o{c}[(k + 1)*{NWB} + q])<<({LB}*q); break;"
       for c in range(CG)])
T += ["      default: ob=0; }", "    cv.u=(unsigned)(ob>>(32*j));", "    if(cv.f!=gold[s][p][c]) bad++; }",
      "  int tot=NPASS*N*CG;", '  printf("%s  %d/%d exact\\n", bad?"FAIL":"PASS", tot-bad, tot);', "  return bad!=0;}"]
(d / "tb.c").write_text("\n".join(T) + "\n")
NMUL = CG * 16
NMUL_C = a.nmul or NMUL
NADD = CG * (CHAIN_ADDERS_PER_COL if CHAIN else 16)
asz = ((NPASS + 1) * NP + 4 + a.flush if FLOW else (NPASS*N + W + 2) // 2) * (2*AB//8) if a.u2 else (NPASS*N + W + (1 if a.rpipe else 0))*(AB//8)
sz = (f"--tb-param-size=w:{((NPASS + 1) * NP + 4 + a.flush if FLOW else NPASS*CG)*(AB//8)} --tb-param-size=a:{asz} "
      + " ".join(f"--tb-param-size=o{c}:{(NPASS*NB + LEAD + a.flush)*(CB//8)}" for c in range(CG))
      + "".join(f" --tb-param-size=ci{c}:{(NPASS*NB + 1)*(CB//8)}" for c in range(CG) if CHAIN))
(d / "run.sh").write_text(run_sh(d, f"timeout 28800 nice -n 10 {FLAGS} \\\n"
                                    f"  --pipelining=__float -C=__float_mule8m23b_127nih={NMUL_C},__float_adde8m23b_127nih={NADD} \\\n"
                                    f"  --generate-tb=tb.c {sz} --simulate --simulator=VERILATOR > df.log 2>&1\n", jobs=6))
print(f"{d}: pipe stage {CG}x16, W={W}, NB={NB}, {a.ctrl}" + (f", link {LB} b ({NWB} words a block)" if NWB > 1 else "")
      + (", chain input" if CHAIN else "")
      + f"; conv.c {len(K)} lines")
