# Tests

One folder for each part of the flow, with the same name:

```bash
python -m pytest tests/generator           # one part
python -m pytest tests -m "not slow"       # everything quick
python -m pytest tests                     # everything
```

| Folder | What it checks |
|---|---|
| `factorflow/` | the search, the models and the legality rules, that FactorFlow works alone, and the error of its predictions against `results/` |
| `results/` | not tests: every design that was built, simulated or run, and where the numbers in FactorFlow's models come from |
| `generator/` | the C of earlier designs, byte for byte; that the C has the specified loops, links and AXI masters; that the groups compute what the mapping says; the order of the additions and the layout of the data; the sum that rounds once, against the same arithmetic in Python, and its error; whole designs, chosen ones and random ones, run in software (compiled with `clang` of `machine.json`) |
| `bambu/` | the rewrites on Bambu's own output, the assembly, our FIFOs and links in a simulator, the floating-point cores; `slow`: a small design through Bambu and both simulators |
| `vitis/` | the packaged project, the floorplan, the clock, how a build ends, with stand-ins for Vivado and Vitis, and the host programs, with a stand-in for the card |
| `card/` | the runs, with a stand-in for the card |
| `compare/` | the verdict beside AutoSA's design |
| `test_rules.py` | no step reads FactorFlow's code or AutoSA's numbers, and no file holds a path of this machine |

`generator/specs/` holds one FactorFlow output for each form of the modules, and `generator/c_md5.json` the checksums of
their C. When a template changes on purpose, build the design again before changing a checksum.
