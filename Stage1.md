# Stage 1 — workload → a mapping that is feasible on the real device

Stage 1 answers one question: **given a convolution, what mapping should this
accelerator use, and can it actually be built?** It produces either a complete
mapping bundle or an explicit refusal naming what failed. There is no third
outcome.

```bash
python -m codegen.stage1 --workload 64,64,56,56,3,3 --precision fp32 --out runs/ex12
```

---

## 1. Usage

```
python -m codegen.stage1 --workload M,C,P,Q,R,S [options] --out DIR
```

| option | meaning |
|---|---|
| `--workload M,C,P,Q,R,S` | required. Output channels, input channels, output height/width, kernel height/width |
| `--precision fp32\|fp16\|int8` | default `fp32`. All three have a **measured** per-PE cost; only fp32 can be *built* |
| `--rows N --cols N` | pin the mesh instead of letting stage 1 choose. Marks the bundle provisional |
| `--Pstride`, `--Qstride`, `--Rdilation`, `--Sdilation` | default 1 |
| `--N` | batch, default 1 |
| `--out DIR` | where the bundle is written |

**Exit codes:** `0` = a mapping bundle in `DIR`. `2` = refused; `DIR/failure.json`
names the violated predicate and no `mapping.json` is written.

### What the bundle contains

| file | contents |
|---|---|
| `spec.json` | the validated request |
| `candidates.json` | every legal mesh, its predicted cycles and feasibility, which was chosen and why |
| `arch.py` | the FactorFlow architecture, generated for this workload, precision and mesh |
| `arch_meta.json` | every derived quantity (PE budget, BRAM positions, bandwidths) with its provenance |
| `comp.py` | the computation, as a FactorFlow computation file |
| `FF_output.txt` | FactorFlow's complete output, unedited |
| `ff_run.json` | the exact command, FactorFlow's commit, its diff hash, the return code, whether the search was deterministic |
| `mapping.json` | the parsed mapping: levels, loop order, rows/cols, spatial assignment, input extent, `n_chunk`, `n_mb`, buildability |

### Then stage 2

```bash
STAGE1=runs/ex12 DUAL_GATHER=1 WT_PIPELINE=1 DBL_BUFFER=1 \
  W_EDGE_DEPTH=32 BATCH_GUARD=1 COUNTERS=1 ~/bin/mk_deploy.sh my_deploy 8 16
```

or, entirely inside the repository:

```bash
python -m codegen.mapping_to_hw runs/ex12/FF_output.txt --workload 64,64,56,56,3,3 \
    --out rtl/ --K 8 --dual-gather --dbl-buffer --batch-guard \
    --w-edge-depth 32 --wt-pipeline --counters
```

Both produce byte-identical RTL from the bundle alone.

Add `BAMBU_PE=1` and every arithmetic unit — the 192 PE MACs and the drain's
per-column adders — comes from Bambu-generated C instead of the Xilinx `fp_mac`
IP, with no vendor IP left in the datapath.

### Then stage 3

```bash
python -m codegen.stage3 --deploy deploy/my_deploy              # measure
python -m codegen.stage3 --deploy deploy/my_deploy --bitstream  # measure, then build
```

Stage 1 and stage 2 *predict* resources with `feasibility.estimate()`. Stage 3
synthesises the generated RTL out of context and reports what it actually
costs, then starts the build only if the measurement clears the routable
ceiling. Exit 2 and a named refusal otherwise. This matters most for a Bambu
design: the model is calibrated on `fp_mac` RTL and over-prices the Bambu
datapath by 1.291x, i.e. it is biased towards refusing designs that would
route.

---

## 2. How it works

Four functions. Each one either passes or raises a refusal carrying a predicate
ID from the specification.

### F1 — validate the request → `spec.json`

* every dimension present, known and positive (**S1.P1**);
* the precision is one whose per-PE cost has been **measured by out-of-context
  synthesis**, not inferred (**S1.P3**).

### F2 — choose a mesh → `candidates.json`

Enumerate every `(rows, cols)` the generator can emit and the device can hold.
Three structural rules, all enforced here rather than three layers later:

| rule | why |
|---|---|
| `cols` divides `M` | columns carry output channels |
| `rows` divides `C·R·S` | rows carry the flattened reduction |
| `rows ≤ 16` | a column's weights are fetched as **one** 512-bit beat, so `gen_feeder_struct` raises above `dw/width` |

Each surviving mesh is priced by `codegen/feasibility.py` and ranked by the
board model in `codegen/plan.py`. `plan.choose` picks one and records *why*; a
mesh outside the measured evidence marks the bundle **provisional**.

### F3 — build the architecture and run FactorFlow

`codegen/ff_arch_build.py` constructs the architecture as objects — not a
template substitution — from the precision, the workload and the chosen mesh:

```
DRAM  →  BRAM  →  SACols  →  SARows  →  In/W/OutRegister  →  Compute
```

* **DRAM** — `read_bandwidth` and `write_bandwidth` always explicit, never
  `bandwidth=` (FactorFlow splits that N/2 each way).
* **BRAM** — the drain's partial-sum store: `size = 2·cols·n_pos`,
  `multiple_buffering = 2`, read/write bandwidth explicit. Sized by the
  **device**, not the workload.
* **SACols** carries `M`; **SARows** carries `S`, `C`, `R`. This is the family
  rule, in the one place it belongs.
* No staging buffer — the accelerator has none, and declaring one that does not
  exist cost two bitstreams (#68, #69).

FactorFlow is then run **by file**, and `ff_run.json` records the command, the
commit, the diff hash and the return code.

### F4 — intake → `mapping.json`, or exit 2

Parse the block FactorFlow itself labels `Mapping:` (never by position), then
check six postconditions:

| | check |
|---|---|
| **S1.Q1** | round trip — `parse(print(m)) == m`, including the `Computation:` and `Coupling:` lines |
| **S1.Q2** | the chosen mapping's feasibility, recomputed, is 1 |
| **S1.Q3** | rows reduce over `C/R/S`, columns carry `M` only |
| **S1.Q4** | only levels the architecture declares appear — and every declared level does |
| **S1.Q5** | every emitted candidate is feasible; an extrapolated one marks the bundle provisional |
| **S1.Q6** | a refusal is exit 2 plus `failure.json`, and never an infeasible mapping |

Finally `mapping_check.unbuildable_features` reports what way-2 RTL cannot build
from this otherwise-valid mapping, so the mapping is still written and the
*generator* gap is named rather than disguised.

---

## 3. The refusal catalogue

Everything stage 1 can say no to, and what it means:

| predicate | refused because |
|---|---|
| **S1.P1** | a dimension is missing, unknown or not positive |
| **S1.P3** | the precision has no measured per-PE cost |
| **S1.Q1** | FactorFlow's output could not be read, or the mapping is not self-consistent |
| **S1.Q2** | the chosen mapping is infeasible on this device |
| **S1.Q3** | the mapping does not fit the mesh derived for it, or breaks the family rule |
| **S1.Q4** | the mapping uses a level the architecture does not declare, or ignores one it does |
| **S1.Q5** | FactorFlow under-filled the mesh (reported with the utilisation and a remedy) |
| **S1.Q6** | no legal mesh exists, or every legal mesh is infeasible |

And separately, as `unbuildable_features` on a mapping that is otherwise valid:
stride ≠ 1, dilation ≠ 1, batch > 1, a tiled output, a mesh above 16 rows, or a
precision other than fp32. Each is a **gap in the RTL generator, not in the
mapping** — FactorFlow expresses all of them correctly.

---

## 4. What stage 1 guarantees, and what it does not

### It guarantees

* **Never a silent wrong answer.** Measured across 14 workloads — ResNet layers,
  a 1×1, prime shapes, stride-2, dilated, batched, int8 — every one ended in a
  mapping passing all six postconditions or a named refusal. 8 buildable, 5
  mapped-then-refused-by-name, 1 refused upstream.
* **Feasibility means "this routed".** `feasibility.py` is calibrated on three
  designs that actually routed on the U55C (12×8, 12×16, 6×32), not on datasheet
  capacity. `ROUTABLE_LUT_FRACTION = 0.30` is measured.
* **The architecture describes the real device.** With the `BRAM` level declared,
  FactorFlow's DRAM traffic matches hardware **exactly** on all three operands,
  verified against the board on three workloads.
* **Reproducibility.** `ff_run.json` pins FactorFlow by commit *and* diff hash,
  because its working tree is permanently modified here.

### It does not guarantee

* **Cycle predictions.** `plan.predict` is a ~5 % model **only where the output
  tile meets the per-pass floor** (`n_pos ≳ 3,200`). Below that it is 2.6×
  optimistic — measured: a 28×28 layer came in at 2,701,067 cycles against a
  prediction of 1,022,678. Treat the ranking between two *feasible* meshes as a
  hint, not a verdict.
* **The achieved clock.** Doubling the columns cost 4.5 % of clock (110 → 105
  MHz) and the model has no term for it.
* **FactorFlow filling a wide mesh.** Asked for more rows than it chooses to
  allocate, FactorFlow under-fills a multi-dimension fanout — 3×64 of a 12×64
  mesh, 25 % utilisation. Stage 1 refuses this as S1.Q5 rather than silently
  shrinking the design, but the limit is upstream.

### The one design rule worth remembering

**A pass must carry roughly 3,200 output positions or the design is
latency-bound.** `n_pos = P·Q` of the output tile, so a 28×28 layer is below the
floor at *any* mesh — no mesh choice rescues it. Confirmed on the board at
1.00×, 1.01× and 4.20× the ideal for `n_pos` = 3,136, 3,136 and 784.

---

## 5. Where the numbers come from

Nothing in stage 1's device model is inferred. The per-PE costs are
out-of-context synthesis on `xcu55c-fsvh2892-2L-e`; the LUT/DSP calibration is
fitted on three routed designs; the DRAM traffic is confirmed against hardware
AXI beat counters on three board runs.

| quantity | value | source |
|---|---|---|
| PE cost fp32 / fp16 / int8 | 950 / 578 / 159 LUT, 4 / 3 / 1 DSP | OOC synthesis, `codegen/systolic/pe_probe.py` |
| PE budget fp32 / fp16 / int8 | 220 / 349 / 1,017 | derived, drain charged at its minimum column count |
| LUT (kernel) | `87,970 + 777.4·pes + 677.9·cols + 1,232.2·rows` | three routed designs, exact on all three |
| DSP | `4·pes + 4·cols + 9` | exact on eight OOC geometries, zero residual |
| drain BRAM | `8·cols` tiles at `n_pos = 3,136` | `feasibility.drain_bram_tiles` |
| DRAM traffic | `In_R = M·Crs·n_pos/cols`, `W_R = n_pass·cols·rows`, `Out_W = M·n_pos` | matches FactorFlow exactly on three workloads |
| AXI beats | `rd = n_pass·n_groups·P·(⌈(Q+S−1)/16⌉+1)`, `w = n_pass·cols·2`, `wr = Out_W/16` | measured on the board, exact on three runs |

Run `python -m pytest tests/stage1/codegen/test_stage1.py tests/stage2/structural/test_stage2.py
tests/stage1/codegen/test_feasibility.py tests/stage1/codegen/test_ff_intake.py -v` to check all of it.
