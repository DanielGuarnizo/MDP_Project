# From a convolution layer to an FPGA accelerator

This project turns a convolution layer into a spatial accelerator running on an FPGA card. **The
mapping guides and drives the generation of the accelerator.** There is one method:

```
FactorFlow → C → Bambu → Vitis → card
```

FactorFlow, our extended version of the analytical mapper, reads the layer and decides the whole
accelerator: the mapping and the architecture together. Every later step only builds what
FactorFlow decided.

**The rules of the project are in the project notes**: the goal, how the code must be organised,
and a list of what does not follow the rules yet. Read it before changing anything.

## Set up

```bash
git clone --recurse-submodules <repo-url>       # FactorFlow and PandA-bambu are submodules
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

FactorFlow needs only Python. The later steps need Bambu 2024.10, Vitis and Vivado 2024.2, Verilator, and
XRT on the card's host. Copy `machine.example.json` to `machine.json` and fill in where they are on your
machine; it is the only file that holds such paths.

## Run it

Write the layer into `designs/<name>/config.json`, then run the steps. Each one takes the folder the step
before it wrote:

```bash
python FactorFlow/main_cli.py designs/L128/config.json     # seconds: decides the whole accelerator
python src/generator/run.py   designs/L128/1_factorflow    # its C, input data and expected output
python src/bambu/run.py       designs/L128/2_c             # its Verilog, simulated bit by bit (hours)
python src/vitis/run.py       designs/L128/3_verilog       # the bitstream (8 to 16 hours)
python src/card/run.py        designs/L128/4_bitstream     # runs it on the card and checks every output
python src/compare/run.py     designs/L128/5_results       # only now: beside AutoSA
```

`designs/<name>/1_factorflow/SUMMARY.txt` explains in words what FactorFlow chose and why.
[`src/README.md`](src/README.md) describes the steps.

## Where things are

| Path | What |
|---|---|
| `FactorFlow/` | everything that decides: the search, the hardware description, the boards, the models |
| `src/generator/` | FactorFlow's output → C |
| `src/bambu/` | C → Verilog, and the simulation |
| `src/vitis/` | Verilog → bitstream |
| `src/card/` | running a bitstream on the card |
| `src/compare/` | comparing a finished design with AutoSA, after FactorFlow has chosen |
| `designs/` | one folder per design |
| `tests/` | the tests, by step ([README](tests/README.md)) |

## Test

```bash
.venv/bin/python -m pytest tests -m "not slow"
.venv/bin/python -m pytest tests                 # also the ones that run a search or a simulator
```
