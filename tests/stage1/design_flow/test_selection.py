"""Stage 1, end to end: three inputs in, FactorFlow's choice and the bundle out."""
import json

import pytest

from .common import DATAFLOW, S1, WORKLOADS, request, run_stage1

# workload, precision -> (rows, cols, line, binding path)
EXPECTED = {
    ("medium", "fp32"): (16, 32, 16, "activations"),   # design A
    ("small", "fp32"): (16, 32, 16, "activations"),
    ("large", "fp32"): (16, 32, 8, "weights"),         # design B's configuration
    ("medium", "int8"): (16, 64, 1, "activations"),
}


@pytest.mark.slow
@pytest.mark.parametrize("key", sorted(EXPECTED))
def test_chosen_configuration(tmp_path, key):
    wl, prec = key
    rc, m, _ = run_stage1(tmp_path, WORKLOADS[wl], prec, templates=DATAFLOW)
    assert rc == S1.EXIT_OK
    rows, cols, line, binding = EXPECTED[key]
    assert (m["rows"], m["cols"], m["interface"]["cache_line_beats"]) == (rows, cols, line)
    assert m["predicted"]["binding"] == binding
    assert m["macs"] == 115_605_504                    # every paper workload
    assert m["n_pass"] * m["n_pos"] * rows * cols == m["macs"]


@pytest.mark.slow
def test_bundle_holds_factorflow_s_inputs_and_outputs(tmp_path):
    rc, m, _ = run_stage1(tmp_path, WORKLOADS["medium"])
    out = tmp_path / "all_fp32"
    for f in ("config.json", "arch_space.py", "comp.py", "FF_output.txt",
              "ff_result.json", "candidates.json", "mapping.json"):
        assert (out / f).exists(), f
    argv = m["factorflow"]["command"]["argv"]
    assert argv[1] == "main_cli.py" and "--threads" in argv and "--json" in argv
    assert not (out / "__pycache__").exists()


@pytest.mark.slow
def test_factorflow_s_choice_is_the_fastest_that_fits(tmp_path):
    rc, m, cands = run_stage1(tmp_path, WORKLOADS["medium"], templates=DATAFLOW)
    mapped = [e for e in cands.values() if e["status"] == "mapped"]
    assert min(e["time_ms"] for e in mapped) == m["predicted"]["time_ms"]
    assert {e["status"] for e in cands.values()} == {"mapped", "over budget"}
    for e in cands.values():
        if e["status"] == "over budget":
            assert e["over"] and e["macs"] > 512


@pytest.mark.slow
def test_ties_go_to_the_measured_configuration(tmp_path):
    """8x64 ties 16x32 on medium; 16x32 is the shape whose costs were measured,
    so stage 1 lists it first and FactorFlow keeps the earlier on a tie."""
    rc, m, _ = run_stage1(tmp_path, WORKLOADS["medium"], templates=DATAFLOW)
    assert "8x64/line16" in m["ties"] and m["extrapolations"] == []


@pytest.mark.slow
def test_precision_alone_changes_the_array(tmp_path):
    """G14: the same layer gets a different array in int8 than in fp32."""
    _, fp32, _ = run_stage1(tmp_path, WORKLOADS["medium"], "fp32", templates=DATAFLOW)
    _, int8, _ = run_stage1(tmp_path, WORKLOADS["medium"], "int8", templates=DATAFLOW)
    assert (fp32["rows"], fp32["cols"]) == (16, 32) and (int8["rows"], int8["cols"]) == (16, 64)


@pytest.mark.slow
def test_budget_alone_changes_the_array(tmp_path, template, board):
    """G14: with half the routable LUTs, FactorFlow returns a smaller array for
    the same layer. Only the budget line of FactorFlow's input changes."""
    wl = WORKLOADS["medium"]
    configs, _ = S1.ordered_configs(template, wl, "fp32", board)
    out = tmp_path / "half"
    out.mkdir()
    space, comp = S1.write_inputs(str(out), wl, board, template, configs)
    half = template.budget(board)
    half["lut"] = board.shell["lut"] + (half["lut"] - board.shell["lut"]) // 2
    text = (out / "arch_space.py").read_text()
    (out / "arch_space.py").write_text(
        text.replace("resource_budget = template.budget(board)", f"resource_budget = {half!r}"))
    full = S1.run_factorflow(str(tmp_path), *S1.write_inputs(str(tmp_path), wl, board,
                                                             template, configs))
    smaller = S1.run_factorflow(str(out), space, comp)
    macs = lambda ff: next(c.macs for c in configs
                           if template.name_of(c) == ff["chosen"])
    assert macs(smaller) < macs(full) == 512
