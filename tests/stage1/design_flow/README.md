# Stage 1 tests: src/design_flow

Stage 1 takes three inputs (workload, precision, board) and returns FactorFlow's
mapping, array shape included. One concern per file:

| file | checks | speed |
|---|---|---|
| `test_inputs.py` | exactly three inputs; every refusal names its reason | fast |
| `test_legality.py` | only configurations the generator can emit | fast |
| `test_resources.py` | the resource model reproduces every built design's report | fast |
| `test_mapping.py` | FactorFlow returns the loop nest the generator builds | seconds |
| `test_calibration.py` | FactorFlow's latency against cycles measured on the card | seconds |
| `test_selection.py` | end to end through FactorFlow's CLI: the choice, the bundle, and that precision alone or the board budget alone changes the array | ~2 min (`slow`) |
| `test_determinism.py` | the same inputs give the same outputs | ~30 s (`slow`) |

The FactorFlow features stage 1 relies on are tested on their own in
`../factorflow/` (read channels; the CLI's objective, JSON output and
architecture spaces).

    python -m pytest tests/stage1                       # stage 1, everything
    python -m pytest tests/stage1 -m "not slow"         # seconds
