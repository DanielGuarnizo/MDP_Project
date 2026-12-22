# Targets: the design flow's generators, described for FactorFlow

Stage 1 of the design flow is FactorFlow itself: given a layer, a precision and a
board, FactorFlow enumerates a **target**'s parameter space, maps every point the
generator can build within the board's budget, ranks the points by the objective and
writes two files for stage 2: `ff_arch.json`, the **full specification** of the chosen
accelerator (schema `ff-arch/1`, below), and `ff_choice.json` (schema `ff-choice/1`),
which stage 2 reads today. FactorFlow's side is general (`FactorFlow/targets.py`,
documented in FactorFlow's README); everything specific to a generator lives here, as
data with its provenance.

| target | generator | stage 2 |
|---|---|---|
| `rowsplit.py` | the row-split pipe family (rsp80, rsn, rsl, rso, s2n1) | `../rowsplit/` |

## Run it

```bash
# the most efficient design (our objective, 2026-11-14), whole-device budget
python FactorFlow/main_cli.py --target src/design_flow/targets/rowsplit.py \
    --layer 128,128,28,28,3,3 --precision fp32 --board alveo-u55c \
    --objective efficiency --out runs/L128

# the fastest design instead
... --objective time --out runs/L128_time

# the most efficient design that fits in AutoSA's resources (the budget is any limit)
... --objective efficiency --budget lut=526922,dsp=4484,bram=840 --out runs/L128_asa

# only what ran on the card: returns s2n1 (318,020 cycles at 100 MHz); 64-ch: g64ff, FactorFlow's own
# free pick (card 3.2778 ms, F266). The space offers the nd grp with its post-HLS passes only (cosim), so name
# the grp that ran:
... --objective time --evidence measured --param grp_ctrl=nested --param grp_coalesce=False \
    --param grp_zero_reset=False --out runs/L128_measured

# stage1.py's old setting (80 MHz model, the largest routed design as the budget):
# returns rsp80's configuration at 352,110 cycles, as stage1.py --only does
python FactorFlow/main_cli.py --target src/design_flow/targets/rowsplit.py \
    --layer 64,64,56,56,3,3 --board alveo-u55c --evidence measured \
    --budget lut=671350,dsp=9024,bram=1382 --param clock_mhz=80 --out runs/L64_reg

# one point (the equivalent of stage1.py --only): pin every parameter with --param
```

`--layer` is `M,C,P,Q,R,S`. The whole space is 50.1 M points for the 128-ch layer (one
process: 19 minutes) and 180.4 M for the 512-ch one. To split it, run one process per `--param groups=<g>`: the
union of their `ranking.json` is the whole search (30 processes, 12 at a time: both layers in 13 minutes).

## Objectives

Every mapped point carries both measures, whatever the objective:

* **time** = (FactorFlow latency + fixed cycles) / clock.
* **efficiency** E = (MACs / time) / A, A = max over LUT, DSP, BRAM of
  (design - shell) / device, the shell being the platform's fixed overhead
  (`boards.py`: 107,889 LUT, 4 DSP, 198 BRAM of 1,303,680 / 9,024 / 2,016). E is the
  throughput the design would give per whole device of its binding resource, reported
  in GMAC/s per device. Ties within 1% go to the faster design.

`ff_choice.json` reports the chosen point's E, the **fastest** and the **most efficient**
point, and each baseline (AutoSA, `../baselines.py`) with its E, the chosen point's
speedup over it, and the first point of the ranking that is faster than it while using
at most its LUT, DSP and BRAM (`faster_within_its_resources`).

FactorFlow's original objective, `wart` = FLOPs / (weighted memory operations x
latency) x spatial utilisation, rewards filling the PE array and knows nothing about
the FPGA: it is how a 4,096-PE mapping was once chosen. E replaces its utilisation
term with the fraction of the device the design occupies.

## Legality: FactorFlow chooses only what stage 2 builds

`legal()` refuses, with the reason, every point a generator cannot build; each rule
names the check it mirrors:

| rule | where stage 2 enforces it |
|---|---|
| precision fp32; batch, stride, dilation 1 | `stage2.validate` |
| C a multiple of 16 (one 512-bit word per pixel) | `stage2.validate` |
| groups divide the (chunk, tap) pairs (C/16)xRxS; cols divide M, up to 16 | `stage2.validate`, `host_data` |
| (padding, not a refusal) the output grid is padded: Q to even (the afeed streams 2 positions per 1024-bit word), then whole rows until 16 divides P_hw x Q_hw (one output beat); the host zero-pads the input and drops the padded positions (`host_data.crop`) | `hw_layer` here = `host_data.hw_layer` (tested equal) |
| block_W even, 8..64, a multiple of 8, dividing P_hw x Q_hw (no padded block) | `gen_grp --u2`, `gen_drain --accw 8`, `stage2.validate` |
| stream_last only at block_W = 16 | `gen_drain --stream_last` |
| masters_per_afeed 1 or 2; `p_w` weight feeders divide G (feeder f feeds groups f*G/p_w + k) | `stage2.validate`, `translate.wfeed_groups` |
| pe vendor or bambu | `stage2.PE_KINDS` |
| at most 32 AXI bundles | the board's `fixed_limits` (a budget) |

`tests/stage1/factorflow/test_rowsplit_target.py` runs `stage2.validate()` and
`stage2.plan()` on **every** point FactorFlow maps for the 64- and 128-channel layers and
the R2/R3 fixture layers. The 512-channel layer (7x7 outputs, P x Q = 49, Q odd) is computed on
the padded 8x8 grid (64 positions: 49 kept, 15 streamed and dropped by the host); the padding is
bit-exact in the composed fixture on 32,64,7,7,3,3, 2048/2048 on three points
(`/scratch/dguarnizo/polar_c/pad/p1`, `pad/p2`, and FactorFlow's own pick `c4/pick`), so the
`padding` evidence tag is "cosim". Padded positions are priced as computed work: E counts the
layer's MACs only.

## The row-split space

| parameter | values | evidence (the basis of every tag is in `evidence_basis`) |
|---|---|---|
| `groups` G | every divisor of (C/16)xRxS | 4 measured (card, 2024.10); 3, 6 cosim (fixtures R3, R2 on both releases); else unproven |
| `cols` | every divisor of M up to 16 | 8 measured; 16 cosim (R3); else unproven |
| `block_W` | even, 8..64 (legal: see above) | 16 measured; 8, 32, 40, 48 cosim (2024.10 simulation); else model |
| `line` (input loader) | 1, 2, 4 | 1 measured; 2 measured with ONE chunk per afeed (rsl), **failed** with two or more (s2n2 hung in synthesis); **4 failed** (s2rs did not route) |
| `wline` (weight feeder) | 1, 4, 8, 16, 32 | 1 measured; 4 cosim (R1 at wline 4); 8, 16, 32 cosim on 2024.10 (polar_512/wpath composed fixtures). Per beat `tm/wline + 3 + 2/NB + 2/wline` (wline >= 2; NB = (G/p_w) x cols beats a pass; wline 1: 2.00), MEASURED to the cycle in 46+ isolated and every composed run: one line in flight, 3 cycles a cached beat, 2 a pass |
| `wline_count` (the weight line cache's lines) | 4, 1 | 4 = every build (8 RAMB36 a word slot of the line); 1 = the line in registers, 0 RAMB36, the same cycles (cosim, wpath fx/s_lw16lc1); priced from OOC synthesis (`WFEED_OOC_LUT_LC1`); 1 only with wline > 1 |
| `masters_per_afeed` | 1, 2 | 2 measured; 1 cosim (R3) |
| `p_w` (weight feeders) | every divisor of G (the space lists every divisor of a group count up to 32; a feeder is one AXI bundle, so G x masters + p_w + 1 <= 32 is the board's bundle budget) | 1 measured; P_W_FIXTURES cosim (the composed fixtures with p_w > 1, below); else unproven |
| `stream_last` | false, true | as built on rsp80/rsl (false) and rso/s2n1 (true); else model |
| `pe` | vendor, bambu | vendor measured on 2024.10 (latency-0 cores; 2026.11 splices latency-1 cores, on the card once: s2n1_b2611). bambu cosim (R2), and its clock **failed** above 87.2 MHz on 2024.10 (F250; 95.6 on 2026.11) |
| `clock_mhz` | 100 | measured for rso/s2n1's shape only (2024.10 + one-hot); every other shape unproven |
| `link_bits` (grp -> drain words) | 0, 128, 160 | 0 = one 32 x W-bit beat a block, every build before 2026-12-15 (measured); 128 = W/4 words of 128 bits a block (user decision 2026-12-15) on the grid layout, 160 = W/5 words (5 floats) on the linear layout: each only with the layout it was generated and RUN with (`LINK_RUN`, cosim in `LINK_FIXTURES`); any other width is refused (review 2026-12-17: legal() used to accept every multiple of 32); Bambu 2024.10 only, and not with `stream_last` |
| `grp_ctrl` (the grp's block control) | nd (nested by `--param`) | nested = W+3 cycles a block, every build before 2026-12-17 (measured; the default of a point without the parameter); nd = W+1 (`gen_grp --ctrl nd`: one write site after pair 1 of the next block), cosim (`ND_FIXTURES`); the space offers nd only, the flow's default since it was bit-exact on R1, the shipped shapes and with the narrow link |
| `reduce` (how the G group partials meet) | drain, chain | drain = every grp -> every drain (G x cols all-to-all links), the drain's balanced tree, every build (measured); chain = group g adds the running sum of groups 0..g-1 it receives from group g-1 at its tree root (`gen_grp --chain`: two root registers, the write after pair 2, the next block's beat popped there: +2.0 cycles a block, module tests) and forwards it, only the last group reaches the drains, which take one input (`gen_drain --nin 1`), the golden the left fold in group order (`host_data --reduce chain`); G-1 neighbour hops, each crossing an SLR boundary only when its two groups sit on either side (floorplan.py `chain`); legal only as run: nd, vendor, dump, whole-beat hops (`link_bits` 0: a narrow hop's pops of one port reorder, module test c10l), W >= 8, the one-input drain at one accumulator word a beat or the linear W10/W5 forms (`CHAIN_DRAIN_RUN`: 2 or 4 words a beat FAILED), cosim (`CHAIN_FIXTURES`) |
| `linear` (position layout) | false, true (true only on a padded grid) | false = the padded grid (`hw_layer`); true = positions in row-major order two a word across output rows, a pass P*Q rounded to even then to whole W blocks (7x7: 50 slots at W 10 or 50, not 64), any even W (`gen_afeed --linear`, `gen_drain --partial`, `host_data --linear`; the grp is unchanged); `stream_last` only with one block a pass; cosim (`LINEAR_FIXTURES`) |
| `drain_body` (the drain's C) | shipped, lean | shipped = every build (measured; the default of a point without the parameter); lean = the adder tree pipelined across iterations (`gen_drain --body lean`), cosim (`LEAN_FIXTURES`), refused with narrow links, the chain, linear `stream_last` and fewer than 3 accumulator words a pass. At equal cycles it has fewer LUT and BRAM (in a whole-kernel synthesis 3,722 -> 2,162..2,375 LUT and 16 -> 8 RAMB36 a drain at G4 W8, registers +514), sometimes more DSP, so both are searched. Built from ff_arch.json only |
| `grp_coalesce` (post-HLS, `coalesce_regs.py`) | true (false by `--param`; the meaning of a point without it) | merges the grp's phi/register pairs in front of each fp unit, proven on the module's own controller; same cycles, fewer LUT and registers; cosim. nd grp of Bambu 2024.10 only, so `grp_ctrl=nested` needs it pinned false |
| `grp_zero_reset` (post-HLS, `zero_reset.py`) | true (false by `--param`; the meaning of a point without it) | a register's 2:1 mux with zero becomes a synchronous reset, same cycles; cosim. -702 LUT a grp column in a whole-kernel synthesis at W8 (97.9% of the module synthesis' saving, `GRP_ZR_IN_KERNEL`). Same restriction as `grp_coalesce` |
| `grp_fuse_write` (post-HLS, `fuse_write.py`) | false (true by `--param`) | a block costs W cycles, not W + 1; cosim, NOT offered: the model over-predicts its full-layer saving 1.64x |

**Chain reduction (`reduce`, CHAIN 2026-12-18, `/scratch/dguarnizo/polar_chain/chain`).** Priced from its
own measurements: the chained grp's cycles from module tests (+2.0 a block at W 8, 10, 16, +1 once; nothing a
pass: `CHAIN_BLOCK_CYCLES`; in situ the first chained group paces at exactly that: g8c 86.9 cycles a pass
against 87.0 priced, l7nc 75.85 against 76.0), the chain's skew from the composed fixtures' FIFO probes (paid
once, in the tail: group 1 starts `CHAIN_START_HOP_CYCLES` = 20 after group 0 at W16 and W10, every later group
ends one chained block + `CHAIN_HOP_CYCLES` = 12 after its predecessor: g8c 31 a hop, l7nc 25), the chained grp's LUT from OOC synthesis against the grp of the same point (+1,832 a column at W16,
+1,517 at W10, linear in W, its 17th adder unit priced as an operator: `CHAIN_GRP_OOC`), the one-input drain
from OOC (`DRAIN1_OOC`: 2,258 LUT / 32 block RAM tiles at W16 with its 512-bit accumulator word, 894 / 2 at the
linear W10), the hops' SLLs by floorplan.py's chain topology (a hop crosses a boundary only between two
groups on either side of it; the chain runs up or down the SLRs, whichever FactorFlow's search prices lower).
Composed fixtures, bit-exact (`CHAIN_FIXTURES`): R1 4g8c W16 57,920 cycles, 128,128,8,8 8g8c W16 14,490 (the
drain-mode g8 with 128-bit links: 18,192), 64,128,7,7 8g8c W10 linear lc1 8,092 (l7n, 160-bit links: 9,299), and
a 4g2c mini in Verilator and in the shipped form in xsim. The `reduce` evidence is `cosim` at the group
counts that ran (`CHAIN_FIXTURE_GROUPS`: 4, 8) and `model` at any other.

**Every "measured" tag is Bambu 2024.10 evidence, the flow's release** (user decision 2026-11-18).
The one Bambu 2026.11 design on the card (s2n1_b2611) was correct but 2.72x slower (F256).
"cosim" names the release of its fixture: on 2024.10, R1-R3, R1 at wline 4, the streaming drain
at 1 and 2 passes a group and the padded grid, all bit-exact from FactorFlow's own ff_arch.json
(`/scratch/dguarnizo/polar_e/fx`, `FIXTURES_2410`; model 0.89-0.97x of each, 2 columns included);
on 2026.11, `/scratch/dguarnizo/polar_a/s2` and `polar_c`.

**Weight feeders (`p_w`, 2026-11-21, `/scratch/dguarnizo/polar_pw`).** p_w feeders are p_w instances
of one wfeed module with G/p_w output FIFOs, each its own AXI master and host buffer; the PE array
does not change. Bit-exact on 2024.10 from FactorFlow's own ff_arch.json (`P_W_FIXTURES`): R1 at
p_w 1, 2, 4 = 57,934, 29,134, 15,239 cycles (model 0.927, 0.935, 0.945x), the padded 32,64,7,7,3,3
at p_w 2 14,809 (p_w 1: 29,209), and the 512-channel pick's shape at 2 columns (16,512,7,7,3,3,
16 groups, 8 feeders of 2 groups, wline 4, 1 master, stream, 25 bundles) 16,639 (model 0.969x). Each feeder's one-beat round costs the single feeder's (25.13 vs
25.06 cycles), concurrently: the weight path divides by p_w, as the model prices it. Resources: a
feeder is `WFEED_OOC_LUT` (OOC synthesis at Gf = 1, 2, 4, 8 outputs, wline 1 and 4: ~600 LUT an
output, ~100 / ~770 LUT and 0 / 32 RAMB36 a master), and every AXI bundle beyond 10 costs
`BUNDLE_INFRA_LUT` = 678.5 LUT outside the kernel (g8c8m2l2 placed against rsn). p_w > 1 is
'cosim' at the simulated counts, 'unproven' elsewhere; feeders sharing an HBM pseudo-channel on
the card (deploy_bundles: bundle i on HBM[i % 8]) are not modelled.

**The grp -> drain link (`link_bits`, 2026-12-15, `/scratch/dguarnizo/polar_narrow`).** We
narrowed the partial-sum links because the 1,024-MAC 128-ch design (8 groups x 8 cols, all-to-all
grp -> drain = 64 links x 512 bits) failed routing twice (F260, F265). At `link_bits` = L the grp
stores a block as 32W/L words (word q = positions qL/32 .. , q order: `gen_grp --link`, plain
sequential stores, one cycle a word) and the drain is the shipped drain C reading one word as
one beat of L/32 positions (`gen_drain --w L/32 --skip NWB`; no new C, so no `stream_last`, which
needs 16-position beats): the sums, their order, the host buffers and the golden are the 512-bit
design's. Priced from Bambu 2024.10 module tests (every run bit-exact, `LINK_*` constants): the
grp **+1 cycle a block per word beyond the first** (W 8/16/32, 2 and 8 columns), the drain
**-2.00 + 2.99 x words cycles a grp block** (W 8/16/32 at 4 inputs, W 16 at 8), which core()
takes out of the time its adders have (so a narrow drain gets more adders), **and a narrow drain's
word period** (2026-12-17, `DRAIN_WORD_*`): it pops one word from each of its G inputs an
iteration and that iteration has a floor no adder removes, so at 8 groups the DRAIN limits the pass
(composed fixtures, grp->drain links full 33-37% of the run: 7.04 cycles a word at 128 b, 9.10 at
160 b; 2.00 a tree level by the module tests) and the pass is max(grp, afeed, blocks x words x
period); the FIFOs by width,
the grp's word stores from OOC synthesis (`GRP_LINK_LUT_PER_COL`), the drain at its own
4-position beat (OOC: 8-input drain 13,893 -> 5,481 LUT; a first form that reassembled the
512-bit beat from local word arrays cost 24,728 and was dropped).

**The 512-ch prototypes, integrated 2026-12-17 (`/scratch/dguarnizo/polar_512`, F267).** wpath: the
weight feeder's per-beat law and OOC prices at wline 1..32, and `wline_count`; blk: `grp_ctrl` nd
(-160 LUT a column, OOC; W+1 a block, the probe); padw: `linear`, the measured pass head
(`cols + 1`), and the drain LUT fit `a + g G + b G W` over the five measured drains (G 4: the
template's two; G 8: W 16/32/50, padw OOC; every residual within 1.1%, `DRAIN_LUT_POINTS`). NOT
integrated, and why: weight double buffering ('wdb': no pop in the position loop hides the load on
Bambu 2024.10, padw P2/P24), the one-wide-word weight load ('wide': its 4096-bit FIFO was never
synthesised OOC), the padw `--wmode` study code. Every knob's default builds every older point byte
for byte (R1's C and host data = `/scratch/dguarnizo/polar_e/fx/r1/s2`, 57,934 cycles).

**Routability (2026-12-15).** Every point that no other feature fails gets its best SLR
floorplan priced (`floorplan_price()`: `rowsplit/floorplan.py` `RowSplitPrice`, the cost model
of the floorplan stage 4 writes -- whole modules per SLR, the measured usable capacity per SLR,
the wires of every FIFO link and AXI bundle across each boundary -- searched in counts, since
the topology is symmetric). Module sizes are g8c8m2l2's in-kernel synthesis per kind scaled by
this model's own ratio between the point and g8c8m2l2 (`floorplan_sizes()`), so at the failed
build the floorplan sees what Vivado placed. A point whose best floorplan leaves the **routed
envelope** is tagged routing **failed**. Since 2026-12-22 the basis is the WHOLE design, as
`report_utilization -slr` counts it: per SLR the kernel's use PLUS the platform's own footprint
(shell, hmss_0 growing 4,842 LUT a bundle in SLR0; `floorplan.platform()`, `PLATFORM_SLL`) over
the SLR's sites, against LUT <= 0.7116, DSP <= 0.5167, BRAM <= 0.6101, and <= 15,734 SLLs a
boundary (platform included); plus the net wirelength an SLR has to route (`floorplan.py`
`WIRE_*`, the mean of the placed checkpoints of p8g7c_fp2 and p8g6c: per AXI bundle 214 K CLB lengths
in SLR0, a grp 14 a LUT, the other modules per instance), at most 8.87 M CLB lengths. The envelope
is the largest ROUTED design's numbers (g8c8n128's SLR0 LUT, wire and SLLs as FactorFlow prices
them, rsn's BRAM, placed), not a measured failure threshold. The wire limit is the one that separates
the three 25-bundle 512-ch builds that did not route (p8g7c, p8g7c_fp2, p8g6c: 10.2-10.7 M CLB in
SLR0) from g8c8n128 (19 bundles, 8.87 M), which had as many SLLs and, against the last two, SLR0 LUT
within 0.015: hmss_0, which grows with the bundles, owned 50% and 37% of SLR0's wire in the two measured
(63% and 47% where the router gave up). It is a ranking, not a prediction: the model reads 10.2 M where
11.8 and 9.5 M were measured, and g8c8n128's own checkpoint was never measured. Built
above the other limits and failed: s2rs (SLR1
BRAM 78.9%), g8c8m2l2 (SLR1 85.4% LUT; 680,435 overlaps, g8c8m2l2_fp 523,583 with
SSI_BalanceSLRs). The kernel-only basis before (fill 0.73 of the dynamic region, 10,624 SLLs)
priced p8g7c inside. Calibration: /scratch/dguarnizo/polar_route/calib/CALIBRATION.txt; inside it a
point is **unproven** (the envelope is necessary, not sufficient) unless its shape routed
(`ROUTED` = `BUILT` plus `ROUTED_ONLY`: g64ff, FactorFlow's 64-ch pick, routed and run correct
on 2026-12-15, F266 -- evidence for routing and clock only, its cycles calibrate nothing),
which is **measured**; the size rule is kept in the basis text. The spec
records the floorplan (`predicted.floorplan`), and stage 4 applies it: `floorplan.py`'s defaults are
FactorFlow's own sizes (`floorplan_sizes()`, so a 128-bit-link drain is its own size), its envelope
(`--fill 0.73 --sll 0.461`) and its counted assignment (`RowSplitPrice.expand` of the state FF
priced), with no hand flag; `--sizes` (a measured report) or `--search` runs the instance search
instead. The model is whole-module: Vivado can straddle
a module across a boundary (g8c8m2l2 unconstrained used 12.5K/13.8K SLLs where the model says
>= 16K), so near the envelope the verdict is a model's, not a measurement.

**The groups' pairs ARE the mapping.** The G groups split the reduction per dimension,
(cg, rg, sg) with cg x rg x sg = G (`rows_split`: as many chunks as G allows, then R, then
S, which gives each group the fewest chunks). FactorFlow's `SARows` (C: 16cg, R: rg, S: sg)
is the inner digit of each reduction dimension, `ABuf` (C: nchunk/cg, R: R/rg, S: S/sg)
the outer one, and ABuf's loop order C, R, S (outermost first) the pass order:

    group g = (c_g*rg + r_g)*sg + s_g runs, in pass j = (ct, rt, st),
    chunk = ct*cg + c_g,  r = rt*rg + r_g,  s = st*sg + s_g

For s2n1 (128-ch, G = 4) that is group g holding chunks g and g + 4: the pairs it was
built with. A contiguous split that cuts a chunk's taps across groups is not a
per-dimension tiling, so FactorFlow cannot express it and does not choose it.

The cycle model is `/scratch/dguarnizo/polar_scope/feas/feas.py` restricted to what
the generator builds in this phase, expressed as FactorFlow levels:
`time = (max(passes x pass + load, weights) + tail + XRT) / clock`, where a pass is
`max(ceil(PQ/W)(W+3) + cols + 1, afeed streaming)` (nd: `(W+1)` and `cols + 3`; the pass head was
`2 cols` until the module cosims of 2026-12-16 measured one cycle a column plus one), the afeed's
rate is piecewise linear in 1/K through K = 8 (the blk fixtures, 2026-12-17: +4.3% over the old
fit), 14 and 28, the load is the busiest afeed's
rounds, and the weights can run at most G x 32 beats ahead of the load. The output
tail is the fitted fraction on rso/s2n1 and the structural
`max(0, writes of a group - its last pass)` elsewhere. Each drain gets
`max(8, needed)` adders to keep up with its G inputs; the extra ones are priced.

## `ff_arch.json`: the full specification (schema `ff-arch/1`)

Everything a translator needs to emit the generators' C, the Bambu runs, the assembly
and the host data **without a decision**: every field is a value, a list or a formula
already evaluated for this point, and **the file determines the build**: every field either
drives a generator or is checked against what is built. Stage 2 (`translate.check_spec`) runs
the ff-arch/1 writer (`build_spec`) on the point its plan builds and refuses, by field name,
any field that differs; `translate.check_mapping` checks `mapping.levels` against the modules
(SACols M = columns, DRAM M = output-channel groups, SARows x ABuf = every afeed's pairs).
`tests/stage2/rowsplit/test_spec_edits.py` edits every leaf, list and key of seven files (R1-R3, rso, s128, s2n1, a padded 7x7) one
at a time: each edit changes the build or is refused. What cannot be honoured is not in the
file: operator costs, the shell and device capacities, efficiency, ranking, baselines and the
run's provenance are FactorFlow's report (`ff_choice.json`). `clock.kernel_mhz` reaches the
card: `mk_deploy.sh` writes it to `kernel_clock.json` and `patch_clock.sh` patches the built
xclbin to it (refused off XRT's 5 MHz grid or above the routed fmax). `tests/stage1/factorflow/test_rowsplit_target.py`
(`translate()`) rebuilds every argument of `stage2.plan()` by reading fields, and checks
the topology, generator arguments, Bambu flags, splice and host buffers are stage 2's.

| field | contents |
|---|---|
| `schema`, `family`, `generator` | `"ff-arch/1"`, `"row-split-pipe"`, the stage 2 directory |
| `board` | name, part |
| `workload` | M, C, P, Q, R, S, N, strides, dilations, `macs` |
| `precision`, `datatype` | fp32, IEEE-754 binary32 round to nearest even |
| `pe` | `kind` (vendor/bambu), `splice` (fp leaf modules replaced after HLS per module: grp 2, drain 1), `splice_cores` |
| `clock` | `kernel_mhz`; `bambu`: `release`, `device`, `hls_clock_period_ns`, common `flags`, `grp_units` and `drain_units` (the `-C` unit limits, formatted with the module's counts) |
| `array` | `groups`, `cols`, `lanes` (16), `macs`, `rows_split` {C, R, S} (the SARows factors), `chunk_split`, `block_W` |
| `schedule` | `n_pos`, `n_mb`, `pairs_per_group`, `n_pass`, `pass_order`, `afeed_K` |
| `index_map` | the formulas above, with this point's numbers: group, pair, lane, column, position |
| `modules[]` | one entry per module kind: `kind`, `count`, `generator`, `instances` (names; afeeds with `group`, `module` (the shared generated module), `chunks`, `pairs`), `params`, `loops` (each nest outermost first, `{var, bound, step}`, with its body). afeed: `variants` (the local (slot, r, s) tables, `regular`), buffer size in 512-bit words, raw beats per master, K, pack, tail. grp: cols, lanes, W, blocks per pass, multiplier and adder units, tree, output beat width (`output_beat_bits`: 32 x W, or `link_bits`) and beats a block, leading zero block. wfeed: `count` = p_w, `outputs` (G/p_w per feeder), beats per pass, wline; with p_w > 1 the instances are `wfeed0..` and each names its `groups` (f*G/p_w + k; the one feeder of p_w = 1 is `wfeed` with no list, every earlier spec unchanged). drain: `inputs` (= G), `adders`, W, input beat width and beats a block (the grp's), accumulator word (8; gcd(W', 16) with `linear`) and words, passes per group, skip beats, stream_last, `partial` (with `linear`: the last output beat holds n_pos % 16 positions). Since 2026-12-17, only when not the default: grp `control` "nd" (its loops are the counters `pass`, `pairs` (k, one extra block of pairs in the last pass) and `block_pairs` (jj), read back from the C), wfeed `line_count` 1 (and the wfeed's AXI cache `line_count=1`), afeed `linear_positions` / `segment_positions` / `segments` / `remainder_positions` (its stream loops `mb, j, sg[, q]`). merge: inputs. writer: beats, beats per iteration, cache |
| `fifos[]` | every link: `from`, `to`, `width_bits` (afeed->grp 1024, wfeed->grp 512, grp->drain 32 x W or `link_bits`, drain->merge and merge->writer 512), `depth` (32) |
| `axi[]` | every AXI master: `bundle` number, `instance`, `port`, `bundle_name`, 512 bits, direction, `cache` pragma (null without one), host `buffer` |
| `host_buffers[]` | `dram_i`: bundle, direction, bytes, layout (the beat-by-beat order of inputs, weights and outputs). Bundles: afeed g master i = masters*g + i, weight feeder f = masters*G + f (its groups' weights only), the writer last (masters*G + p_w) |
| `topology` | `instances`, `links`, `bundles`, `output_bundle`, `fifo_depth`, in stage 2's own form (`stage2.plan()["topology"]`) |
| `accumulation` | group partial (balanced 16-way tree), pass value (balanced pairwise tree over groups in group order, odd element carried up), output (passes in pass order, the first initialises) |
| `padding` | input halo (none: a valid convolution; the padded rows/columns are host zeros), `P`, `Q` and `output_positions` padded by `hw_layer` (0 when 16 divides P x Q and Q is even), blocks (0), afeed raw pad beats, afeed stream tail, grp leading zero block; with `linear`: `P` = `Q` = 0, `output_positions` = the zero slots at the end of a pass, and `linear` {positions, input_rows, output_beats_per_group, rule} |
| `mapping` | FactorFlow's levels (factors and loop order), and the sentence that ties them to `index_map` |
| `predicted` | the model's prediction for the point: cycles, time, FactorFlow latency (= n_main), fixed cycles, cycles by path, resources, the best SLR floorplan (`floorplan`: inside the routed envelope or not, pressure, per-SLR fill, per-boundary SLLs, the counted assignment; Bambu 2024.10 points), evidence and its basis (checked by stage 2 against the model; efficiency, ranking and baselines are `ff_choice.json`'s) |
| `point` | the target's parameters and key (checked: the point the modules build). `params.release` is the Bambu release the point is priced for and built with: the space offers only the flow's, **2024.10** (`bambu_target.FLOW_RELEASE`; user decision 2026-11-18); `release=2026.11` (`--param release=2026.11`, key suffix `/b2026.11`) is kept and stage 2 builds it too (`clock.bambu` names its device), tagged with its card evidence (s2n1_b2611 correct but 8.628 ms against 2024.10's 3.167, F256) |

What is **not** in it yet, and why: HBM bank assignment (stage 4's `mk_deploy.sh`
decides it, and deploys 10 bundles only today); the per-module C text itself (the
generators' templates, one per module kind, are the code; the spec gives every number
they take).
