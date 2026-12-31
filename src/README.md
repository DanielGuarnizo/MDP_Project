# From FactorFlow's output to a measured design

FactorFlow decides the accelerator (`FactorFlow/`). The five steps here build what it decided, run it on the card, and
compare it. They decide nothing: each reads the folder the step before it wrote, has no options, and writes the next
folder beside it.

```bash
python FactorFlow/main_cli.py designs/L128/config.json     # writes designs/L128/1_factorflow
python src/generator/run.py   designs/L128/1_factorflow    # writes designs/L128/2_c
python src/bambu/run.py       designs/L128/2_c             # writes designs/L128/3_verilog
python src/vitis/run.py       designs/L128/3_verilog       # writes designs/L128/4_bitstream
python src/card/run.py        designs/L128/4_bitstream     # writes designs/L128/5_results
python src/compare/run.py     designs/L128/5_results       # writes designs/L128/5_results/comparison.txt
```

| Step | What it does | It stops when |
|---|---|---|
| `generator/` | writes the C of every module, the layer's data, and the exact output the hardware must give. It does the same for a small layer with the same architecture (`check/`) | FactorFlow asks for something no template builds, or the C's ports are not the specified links |
| `bambu/` | compiles every module with Bambu 2024.10, applies the rewrites of its Verilog, joins the modules with FIFOs, inserts the Xilinx floating-point cores, and simulates the small kernel in Verilator and in xsim | Bambu fails, or one output bit is wrong |
| `vitis/` | packages the kernel and builds the bitstream with FactorFlow's clock and floorplan (8 to 16 hours). `STATUS` says what it is doing | the build fails. A kernel that reaches less than FactorFlow's clock runs at what it reaches |
| `card/` | runs the bitstream five times, after a warm-up run, and compares the whole memory after each | the card is unreachable, or one byte is wrong |
| `compare/` | runs the design and AutoSA's on the card in turns, and compares the time and the four routed resources. No other step may read this folder | there is no AutoSA design for the layer, or a run on the card fails |

Every folder ends with a `design.json`: what the next step needs, and what was measured so far. It is written last, so a
folder without one is unfinished and the next step refuses it. A step ends with code 0 when it succeeded, 2 when it
refused (it prints the reason), and 1 when it crashed. The comparison ends with 1 when the design isn't better overall.

A design with parameters pinned by hand (`FactorFlow/diagnose.py`) goes through the same steps. It stays marked as a
`diagnostic` up to the comparison.

## This machine

Copy `machine.example.json` to `machine.json` and fill in where the tools are, how many jobs may run, and the card's
host, and the folder with AutoSA's designs. No other file holds a path. The tools are Bambu 2024.10, Verilator 4, Vivado and Vitis 2024.2, and XRT.

The Vitis step runs for hours. It survives a closed terminal, but it stops with the machine:

```bash
nohup python src/vitis/run.py designs/L128/3_verilog &
tail -f designs/L128/4_bitstream/STATUS
```

## Where to look

- A module's C is wrong or slow: its template in `generator/` (`activation_feeder.py`, `weight_feeder.py`,
  `compute_group.py`, `drain.py`, `output.py`). `read_spec.py` maps FactorFlow's fields to their arguments.
- The expected output or a buffer's layout: `generator/layer_data.py`.
- A rewrite of Bambu's Verilog: `bambu/`, one file each. Each file says what it changes and why the result is the same.
- The Vitis project: `vitis/package.py` and the files in `vitis/project/`.

The tests mirror these folders: `python -m pytest tests/generator`, and so on.
