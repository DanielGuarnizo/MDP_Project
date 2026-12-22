"""Stage 1, the choice ACROSS templates: by time on the card, set against AutoSA.

Templates do not share a clock (dataflow designs 60-75 MHz, row-split 80 MHz), so
stage 1 ranks every mapped candidate by cycles on the card over its template's clock.
These pin today's verdicts for the paper's three layers; a new template or a
recalibration that changes one must change this file deliberately.
"""
import pytest

from .common import LAYERS, S1, run_stage1


@pytest.mark.slow
@pytest.mark.parametrize("layer, template, beats", [
    ("stage1", "row-split-pipe", True),     # rsp80's family; AutoSA-stage1 5.874 ms
    ("stage2", "row-split-pipe", False),    # predicted 3.434 ms vs AutoSA-stage2 3.175 ms
    ("stage4", "dataflow-bambu", False),    # row-split refused (49 positions); weight-bound
])
def test_verdict(tmp_path, layer, template, beats):
    rc, m, cands = run_stage1(tmp_path, LAYERS[layer])
    assert rc == S1.EXIT_OK and m["template"] == template
    assert m["baseline"]["beats_autosa_time"] is beats
    mapped = [e for e in cands.values() if e["status"] == "mapped"]
    assert min(e["time_ms"] for e in mapped) == m["predicted"]["time_ms"]


@pytest.mark.slow
@pytest.mark.parametrize("layer, key", [
    ("stage1", "8c4s/W16/line2/wline1"),     # = rsl, the build that ran on 2026-11-06
    ("stage2", "8c4s/W16/line4/wline4"),     # = s2rs, launched 2026-11-06 12:56
])
def test_autosa_budget_reproduces_the_builds(tmp_path, layer, key):
    """With no more of any resource than AutoSA's accelerator for the layer, the configuration
    that was built is stage 1's choice or tied with it (s2rs's 4-beat weight cache ties the
    uncached feeder since the 2026-11-06 recalibration: both hide behind compute)."""
    out = tmp_path / layer
    rc = S1.run({"workload": dict(LAYERS[layer]), "precision": "fp32", "board": "alveo-u55c"},
                str(out), budget="autosa")
    assert rc == S1.EXIT_OK
    import json
    m = json.loads((out / "mapping.json").read_text())
    assert m["template"] == "row-split-pipe"
    assert key == m["per_template_best"]["row-split-pipe"]["key"] or key in m["ties"]
    need, lim = m["resources"]["need"], m["resources"]["limit"]
    assert all(need[k] <= lim[k] for k in need)
