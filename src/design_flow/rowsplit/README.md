# The row-split pipe family, stage by stage

The generator family of the design flow's best bitstreams so far (rsp80 4.402 ms, rsn
4.412 ms on the 64-channel ResNet-18 layer; AutoSA 5.874 ms in the same session).
**FactorFlow's mapping drives the generation** (POLAR STAR): FactorFlow writes the FULL
specification of the accelerator, `ff_arch.json` (schema `ff-arch/1`, every field documented in
`../targets/README.md`), and stage 2 is a **translator** of it (`translate.py`): every module
instance, FIFO link, AXI bundle, generator argument, Bambu flag and loop bound is read from the
file, and stage 2 decides nothing. What stage 2 owns is one code template per module kind
(the `gen_*.py` below); a spec no template builds is refused by name (exit 2). The older
`ff_choice.json` (schema `ff-choice/1`, THE CONTRACT) still builds, and gives the same kernel
for the same point.

```bash
# stage 2: FactorFlow's spec -> every module's C, host buffers + golden, topology (stage2.json)
python src/design_flow/rowsplit/stage2.py --arch ff_arch.json --out S2
python src/design_flow/rowsplit/stage2.py --stage1 S1 --out S2   # S1/ff_arch.json, else S1/ff_choice.json,
                                                                 # else a legacy S1/mapping.json
python src/design_flow/rowsplit/stage2.py --choice ff_choice.json --out S2
# check before any build: the whole kernel, Bambu (the record's release: 2024.10) + Verilator, bit-exact vs the golden
bash src/design_flow/rowsplit/run_fixture.sh S2_SMALL [latency]   # SIM=xsim for xsim; REUSE_HLS=1
# stage 3: Bambu on every module with stage 2's flags; stage 4 inputs
bash src/design_flow/rowsplit/stage3_hls.sh S2
bash src/design_flow/rowsplit/mk_deploy.sh S2 DEPLOY 3      # assemble, splice (pe=vendor), package; 1..32 AXI bundles
cd DEPLOY && bash build_all.sh                              # stage 4 (Vitis, ~13 h)
# build_all.sh's last step: patch_clock.sh DEPLOY -> DEPLOY/patch<MHz>/panda.xclbin at FactorFlow's
# clock (ff_arch.json clock.kernel_mhz -> stage2.json -> DEPLOY/kernel_clock.json); refused off XRT's
# 5 MHz grid or above the routed fmax = 1000 / (3.333 ns x MC - WNS) (routed_clock.py; MC = the third
# argument above). Stage 5 (python -m codegen.stage5 --deploy DEPLOY --host H) runs THAT xclbin by
# default and refuses xo/panda.xclbin, which declares the platform default 300 MHz.
```

## Stage 2 as a translator (`--arch`, 2026-11-14)

`translate.plan(spec)`, before any C is written, reads:

| stage 2 needs | from the spec |
|---|---|
| afeed module files and their arguments | `modules[afeed].variants` (one file each), its first instance's `pairs`, `params` (P, Q, R, S, n_mb, K, pack, tail_positions, masters, line) |
| grp, drain arguments | `modules[grp].params`, `modules[drain].params` (n_pass, W, inputs, adders, accumulator_word, unswitch, wide_accumulator, skip_beats, stream_last) |
| wfeed, merge, writer arguments | `modules[wfeed/merge/writer].params` (one `gen_small.py` command line) |
| host buffers + golden | `workload`, the afeed instances' `pairs` in group order, their masters |
| Bambu command of every module file | `clock.bambu` (`flags`, `grp_units` / `drain_units` filled with the modules' counts) |
| instances (order = AXI numbering), FIFO links and depths, bundles | `topology.instances`, `fifos[]`, `axi[]` |
| vendor splice | `pe.splice` |

and refuses, naming the field: a module kind with no template or a missing one; another
generator; a Bambu release that is not installed or a device that is not that release's (`bambu_target.py`); a PE
kind other than vendor/bambu; an accumulation order other than the one the templates and the
golden implement; any padding; stride, dilation or batch != 1; a grp that does not read two
positions per word; fields of the spec that disagree with each other (topology vs fifos/axi,
variant tables vs instance pairs, merge inputs vs columns, ...).

After generation `translate.check_built()` READS THE C BACK and checks it is the spec: every
FIFO port of every instance linked exactly once with the spec's `width_bits` (from the C
types); every AXI master numbered as the wrapper will number it (instance order, then C
parameter order), with the spec's bundle name and cache pragma; every loop nest's bounds,
steps and last-pass extras equal to `modules[].loops`. `check_host()` checks the host
buffers' names and byte sizes against `host_buffers[]`. A refusal leaves no `stage2.json`.
FIFOs with different depths reach the wrapper per link (`topology.link_depth`,
`gen_wrapper.py --link a=b@depth`).

Stage 4 (`mk_deploy.sh`) deploys any bundle count 1..32: `deploy_bundles.py` regenerates the
five files that depend on it (the Vitis wrapper and AXI-Lite translator with
`HACC/hacc_gen`, the register map in `script_to_xo.tcl`, one `--connectivity.sp` per bundle on
HBM[i % 8] in `xo_to_xclbin.sh`, `accel_config.json`) from the kernel's own top; for the
10-bundle skeleton's top they are its files byte for byte.

## The family THE CONTRACT describes

* `cols` output channels per pass on the columns (one drain each), `M / cols` output-channel groups;
* `groups` row groups of 16 lanes; group g computes, in pass j of every output-channel group,
  the pair `group_pairs[g][j] = (chunk, r, s)`: input channels 16*chunk .. 16*chunk+15 at
  filter tap (r, s). Every group has the same number of pairs and together they cover every
  (chunk, r, s) once -- so C and the taps R, S can each be on the rows, in time, or split;
* `n_pass = (M / cols) x pairs_per_group`, pass order (output-channel group, j);
* accumulation order (hardware = golden): the 16-lane balanced tree in a group; the G group
  partials of a pass summed by a balanced pairwise tree in group order, an odd element carried
  up; the passes accumulated in order, the first initialising.
* FactorFlow's two extensions (accepted 2026-11-13): `derived.drain_adders`, the fp adder units
  of each drain (FactorFlow prices max(8, G*pq_pad / (pass * 0.79)); stage 2 passes it to Bambu
  as `-C=__float_adde8m23b_127nih=N`, notes it if it is below ceil(W*G / (W+3)), and the drain
  C does not depend on it), and `derived.chunks_per_group`, checked against `group_pairs`.
  Without them (a legacy mapping.json) the drain gets 2 x ceil(W*G / (W+3)) adders, 8 as shipped.

| file | what |
|---|---|
| `stage2.py` | ff_arch.json, ff_choice.json (or legacy mapping.json) -> all of the below; `stage2.json` records every argument, the Bambu flags, the topology, the checks |
| `translate.py` | ff_arch.json -> stage 2's plan with no decision; the generated C read back against the spec |
| `gen_afeed.py` | one per row group: loads the chunks its pairs name once, streams each pass's tap window, 2 positions a word. Groups whose slot tables match share a module; "all taps of each chunk in order" keeps the shipped loop nest byte for byte, any other list a pass table `BASE[j]` |
| `gen_grp.py` | compute group: cols x 16 MACs, tree pipelined across iterations, W-position blocks; `--link L` (ff_arch `output_beat_bits`) sends a block as 32W/L words of L bits, plain sequential stores in position order (+1 cycle a block per extra word, measured) |
| `gen_drain.py` | per column: sums the G groups' partials (any G, the contract's tree), accumulates the passes; a narrow link (L-bit words) is read by this same C at `--w L/32 --accw gcd(L/32, 8) --skip NWB`, one word a beat (same arithmetic, same order; no new C, see its docstring) |
| `floorplan.py` | stage 4's SLR floorplan of a deploy (`floorplan.json` + the `floorplan.tcl` place hook, `mk_deploy.sh FLOORPLAN=1`), and `RowSplitPrice` / `price_rowsplit()`: the same cost model searched in module counts, which FactorFlow's target calls on every point (the routed envelope: fill <= 0.73, <= 10,624 SLLs a boundary) |
| `gen_small.py` | weight feeder (G/p_w fifos, optional burst cache; p_w instances of it, each its own AXI master and host buffer), merge (any cols), writer |
| `host_data.py` | host buffers (afeed masters, pass-major weights) + golden in the contract's order |
| `bambu_target.py`, `bambu_2410_env.sh` | the Bambu releases in one place: **2024.10 is the flow's** (vendored clang16 build, device `xcu55c-2Lfsvh2892-VVD`; user decision 2026-11-18: on the card s2n1 ran 3.167 ms on 2024.10 and 8.628 ms on 2026.11, F256), 2026.11 (settings.sh, device `xcu55c-2Lfsvh2892`) kept for its records; `stage3_hls.sh` / `run_fixture.sh` re-run a stage-2 dir with the release its `stage2.json` names (`BAMBU_RELEASE` overrides) |
| `fixture.py`, `run_fixture.sh` | the composed fixture: Bambu modules + FIFOs + one AXI slave per bundle, Verilator (`/scratch/dguarnizo/ffsim64/vl/build_run.sh`) or xsim |
| `stage3_hls.sh`, `mk_deploy.sh` | Bambu per module; assembly, vendor splice (pe = vendor: latency-0 cores for 2024.10, latency-1 for 2026.11, read from each unit's RTL), FIFO patch where needed, the one-line cache's index (`cache_index_fix.py`), one-hot controller decode (`onehot_case.py`, `_present_state` on 2024.10 / `present_state` on 2026.11), packaging |
| `deploy_bundles.py` | fits the deploy skeleton's wrapper, translator, register map, connectivity and accel_config.json to the kernel's bundle count |

Assembly: `/scratch/dguarnizo/polar/assemble_rowsplit.sh` reads `stage2.json` "topology"
(instances, FIFO links; AXI bundles numbered afeeds, wfeeds, writer) and namespaces each module
file's `.mem` init files with it -- two afeed variants emit the same `array_<id>.mem` name with
different pass tables. `fifo_nozero.py` runs only where the dataflow FIFO still has the
zero-on-empty line. The modules are separate (non-dataflow) Bambu runs, which emit no FIFO, so
the assembly takes `dataflow_fifo` from a 2024.10 dataflow run (`/scratch/dguarnizo/ms12`):
that copy HAS the line, and the patch still applies on 2026.11 (fixture.log says so).
`cache_index_fix.py` runs on the assembled `verilog1/top_level.v` before anything reads it
(`mk_deploy.sh`, `run_fixture.sh`): Bambu 2024.10's ONE-LINE AXI cache (`line_count=1`, the
wfeed at wline_count 1) leaves its line index undriven and its tag RAM with a zero-width address.
Verilator reads the floating net as 0, so every composed fixture passed; xsim reads X and the
shipped form of FactorFlow's free 512-ch #1 hung (the wfeed pushed zeros without one AXI read and
stopped a pass short; HANG 2026-12-18, `/scratch/dguarnizo/polar_chain/hang`). The fix drives the
index to 0 and sizes the tag address by `INDEX_W`, only in module files whose cache has
`.LINE_OFF_W(0)`: a kernel without one is byte-identical (every design built before wline_count 1).
`tests/stage2/rowsplit/test_one_line_cache.py` pins it, with Bambu's own wfeed Verilog.

**Chain reduction** (`params.reduce = "chain"`, FactorFlow's knob, 2026-12-18, CHAIN): groups 1..G-1 are
the module `v_grpc` (`gen_grp.py --chain`), group 0 the plain nd `v_grp`; hop FIFOs `grp{g-1}.o{c} ->
grp{g}.ci{c}` carry the running partial sum (whole 32W-bit beats, the same beats a grp sends a drain), and
only `grp{G-1}` reaches the drains, generated with `--nin 1` and one accumulator word a beat. The
splice then replaces five fp leaf modules (grp add + mul, grpc add + mul, drain add: `stage2.json`
"splice"), and `host_data.py --reduce chain` / `fixture.py` compute the golden as the chain's left fold
in group order. Three Bambu 2024.10 hazards were found by the module tests and are designed out (the
docstrings of `gen_grp.py` and `targets/rowsplit.py` CHAIN_* have the numbers): two pops of one FIFO port
in one block reorder (the chained grp's weight port is volatile; narrow hops, two pops of one `ci` port a
block, are refused), and the one-input drain loses its first pass at two or four accumulator words a beat.
`tests/stage2/rowsplit/test_chain.py` pins the C, the spec <-> translator <-> choice agreement, the
legality and the counted floorplan.

**Regressions that hold the flow to what was built** (tests: `tests/stage2/rowsplit`, checked
2026-11-13 with these generators): the 64-channel 8x8 layer's choice regenerates the C of all
six modules and all 20 host buffers byte for byte against the Bambu 2026.11 regression
(`/scratch/dguarnizo/ffsim64/r17s/s2`, bit-exact, 57,983 Verilator cycles in
`/scratch/dguarnizo/b2611/r17s`), from ff_choice.json and from the legacy mapping.json; rsl's
stage-1 mapping regenerates rsl's six modules (`/scratch/dguarnizo/rslsrc`) and rsn's
regenerates rsp80's six C sources and its 20 shipped host buffers
(`/scratch/dguarnizo/REF_rsp80/2_c_sources`, `0_deploy_dir/input_data`), byte for byte.

**The translator, verified 2026-11-14** (`/scratch/dguarnizo/polar_b/s2/{r1,r2,r3,s128}`, each built
from FactorFlow's own `ff_arch.json` in `ff/`, composed fixture, Bambu 2026.11 + Verilator,
memory latency 21). Every output matched the hardware-order golden, mismatches 0. These are
SIMULATION cycles, never to be compared with a board number:

| design | from ff_arch.json | outputs | Verilator cycles | vs Phase A (ff_choice.json, 2026-11-13) |
|---|---|---|---|---|
| R1 64,64,8,8,3,3 | 4g8c, vendor, 10 bundles | 4,096 | 57,983 | all C + host buffers byte-identical, same cycles |
| R2 16,32,8,8,3,3 | 6g8c, bambu at 90 MHz, 14 bundles | 1,024 | 7,587 | all C + host buffers byte-identical, same cycles |
| R3 32,64,8,8,3,3 | 3g16c, stream_last, 5 bundles | 2,048 | 37,556 | NEW pairs: FF now splits the groups by tap row (SARows R:3, 4 chunks each); Phase A's contiguous split ran 32,556 |
| s128 128,128,8,8,3,3 | 4g2c/lw4, FF's free `--objective efficiency` pick | 8,192 | 273,314 | new (the first FF free pick built) |

`mk_deploy.sh` ran end to end on R2 (14 bundles, pe=bambu) and R3 (5 bundles, vendor splice):
wrapper, translator, register map, connectivity and accel_config.json all carry the kernel's
bundle count (`polar_b/s2/dep`). Neither has been built into a bitstream.
