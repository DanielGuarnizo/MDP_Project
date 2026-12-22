# Tests, by design-flow stage

Each stage of the design flow has its own folder, so working on one stage runs
only that stage's tests:

    python -m pytest tests/stage1/design_flow        # one stage (or part of one)
    python -m pytest tests -m "not slow"             # everything quick
    python -m pytest tests                           # everything (~30 min; the
                                                     # simulations need Vivado xsim)

| folder | stage | what it covers |
|---|---|---|
| `stage1/design_flow/` | 1 | **`src/design_flow`**: three inputs -> FactorFlow's mapping and array shape for the dataflow Bambu generator (see its README) |
| `stage1/factorflow/` | 1 | the FactorFlow features stage 1 relies on: read channels; the CLI's objective, JSON output and architecture spaces |
| `stage1/codegen/` | 1 | `src/codegen`'s stage 1: the structural baseline's mesh choice, feasibility gate and FactorFlow output parser |
| `stage2/bambu/` | 2 | mapping -> C for Bambu |
| `stage2/structural/` | 2 | the structural baseline's generator (Python-emitted RTL: feeder, drain, mesh, host data layout) and its simulations |
| `stage3/` | 3 | checks on the generated Verilog, and the routability measurement |
| `stage45/` | 4, 5 | packaging, build and board run; deploy reproducibility |
| `alveo_u55c/` | -- | example workloads and recorded outputs used as fixtures |

Tests marked `slow` run an external tool (a FactorFlow search over every
configuration, Vivado xsim) and take seconds to minutes; tests that need a tool
which is not installed are skipped, never failed.
