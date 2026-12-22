# Stage 1 of the design flow: FactorFlow chooses the mapping and the array

Stage 1 turns a convolution layer into the mapping the rest of the design flow
builds: the array shape, the memory interface and the loop nest. The decision
is FactorFlow's. Stage 1 describes the hardware to it, runs it through its
command line, and hands its result to stage 2.

## Run it

```bash
cat > my_layer.json <<'JSON'
{"workload":  {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3},
 "precision": "fp32",
 "board":     "alveo-u55c"}
JSON
python src/design_flow/stage1.py --config my_layer.json --out runs/my_layer
```

`M` output channels, `C` input channels, `P x Q` output positions, `R x S`
filter. Precisions: `fp32`, `int8`. Boards: `alveo-u55c`. It takes about
15 seconds and prints the decision:

```
array       16 rows x 32 cols = 512 MACs (fp32)
feeder      8 masters, cache line 16 beat(s)
passes      72 = 2 channel groups x 36 reduction chunks, 3136 positions each
predicted   402,194 cycles on the card, bound by activations (...)
resources   LUT 671,350  DSP 2,052  BRAM 1,382 (limits 671,350 / 9,024 / 1,382)
```

Exit code 0 means a mapping was written; 2 means the request was refused and
`failure.json` says why (a stride, dilation or batch the generator cannot
build, an unknown precision or board, nothing fits the board); 3 means a defect
in stage 1 itself; 4 means FactorFlow failed.

## What it does

1. **Describe the hardware** (`templates.py`, `boards.py`). Every array the
   hardware generator can emit for the workload becomes one candidate
   architecture: `rows` divides `C*R*S`, `cols` divides `M`, the activation
   beat is a legal AXI width no wider than the board's bus, and the feeder's
   cache line is one that has been built. Each candidate states the LUT, DSP
   and BRAM it needs. The board's budget is the largest design that has
   *routed* on it (capacity is not routability). Excluded shapes are recorded
   with their reason.
2. **Run FactorFlow, once, through its command line**, on that architecture
   space (`arch_space.py`) and the layer (`comp.py`):

   ```bash
   cd FactorFlow
   python main_cli.py <out>/arch_space.py <out>/comp.py --threads 1 \
          --objective latency --json <out>/ff_result.json
   ```

   FactorFlow drops the candidates over budget, searches the loop nest of
   every other one, and keeps the fastest. On a tie it keeps the earlier
   candidate; stage 1 lists measured configurations first, then fewer LUTs,
   then fewer BRAM tiles. One thread makes the result reproducible: with
   several, tied mappings come back in thread-completion order.
3. **Check and hand over.** Every mapping FactorFlow returned must be one the
   generator builds (columns carry M, rows carry the reduction, the drains hold
   every output position). A violation is a defect of the hardware
   description and stops the stage; nothing is silently repaired. The chosen
   mapping is written for stage 2.

## What it writes (`--out`)

| file | content |
|---|---|
| `mapping.json` | the decision: array, interface parameters for the generator, the loop nest per level, predicted cycles per path, resources, and every extrapolation the prediction relies on |
| `candidates.json` | every configuration: excluded (why), over budget (which resource), or mapped (latency, traffic, loop nest) |
| `arch_space.py`, `comp.py` | FactorFlow's two inputs, exactly as given to it |
| `FF_output.txt`, `ff_result.json` | FactorFlow's output, as printed and as JSON |
| `config.json` | the three inputs, as given |

## Check it by hand

* **Rerun FactorFlow** with the command above (it is also printed at the top of
  `arch_space.py`, and recorded in `mapping.json`).
* **One configuration**: `--only 16x32/line16` gives FactorFlow that candidate alone.
* **The numbers**: every constant in `templates.py` and `boards.py` names the
  design and report it was measured on (`provenance`), and the tests reproduce
  each of them:

```bash
python -m pytest tests/stage1/design_flow tests/stage1/factorflow   # ~3 minutes
```

## How good is the prediction

FactorFlow's latency on these architectures against cycles measured on the
Alveo U55C (wall time times the card's clock):

| design | FactorFlow | measured | error |
|---|---|---|---|
| D, fp32, no cache, 65 / 70 / 75 MHz | 1,270,080 | 1,232,335 / 1,256,780 / 1,263,225 | +3.1 / +1.1 / +0.5 % |
| B, fp32, 8-beat cache, 60 MHz | 465,698 | 470,640 | -1.1 % |
| i8c32ww8, int8, no cache, 100 MHz (not used to fit) | 547,506 | 534,400 | +2.5 % |

One constant is fitted, on D and B: the part of the card's memory round trip
that co-simulation already includes (`COSIM_TXN_LATENCY`). Every other number
is a measurement. Configurations other than these are extrapolations and say
so in `mapping.json`.

## What FactorFlow gained for this

FactorFlow stays a separate framework; these additions are general:

| where | what |
|---|---|
| `main_cli.py` | `--objective wart\|latency`, `--json PATH`, and architecture spaces: a file may define `arch_space` (a list of architectures, each with optional `resources`) and `resource_budget` |
| `engine.py` | `run_engine_on_space`, the search over a space; `resultRecord`, a mapped architecture as JSON |
| `model.py` | `read_channels`: operands that reach the array over separate interfaces, each with its own bandwidth and memory round trip |
| `settings.py` | `OBJECTIVE` |
