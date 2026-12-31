"""A small design through the generator, Bambu and both simulators."""
import json

import pytest

from tests.common import spec

import machine
import steps
from bambu import run
from generator import run as generator


@pytest.mark.parametrize("states", [3, 4])
def test_a_module_of_one_state_whose_loop_takes_two_is_refused(tmp_path, monkeypatch, states):
    source, module = tmp_path / "2_c", tmp_path / "grp"
    source.mkdir()
    (source / "conv.c").write_text(f"{run.ONE_STATE}mode = none\nvoid top_level() {{}}\n")

    def bambu(command, folder, log, **k):
        log.write_text(f"    Number of states: 1\n    Number of states: {states}\n")      # a function's, then the module's
        (folder / "top_level.v").write_text("module top_level; endmodule\n")
        return 0
    monkeypatch.setattr(machine, "run", bambu)
    monkeypatch.setattr(machine, "fact", lambda *k: "")
    if states == 3:
        run.compile_module(source, module, {"bambu": "bambu", "rewrites": []})
        assert (module / "top_level.v").is_file()
    else:
        with pytest.raises(steps.Refused, match="takes 2 states"):
            run.compile_module(source, module, {"bambu": "bambu", "rewrites": []})


@pytest.mark.slow
@pytest.mark.parametrize("name", ["flow_small", "flow_slow_units", "flow_one_group_slow_units", "flow_sets_slow_units", "flow_positions_on_columns",
                                  "one_group_padded_beats"])
def test_a_small_design_is_exact_in_both_simulators(tmp_path, name):
    try:
        machine.fact("bambu_bin")
    except steps.Refused as e:
        pytest.skip(str(e))
    d = tmp_path / "L" / "1_factorflow"
    (d / "check").mkdir(parents=True)
    for f in (d, d / "check"):
        (f / "ff_arch.json").write_text(json.dumps(spec(name)))
    generator.step(d, d.parent / "2_c")
    run.step(d.parent / "2_c", d.parent / "3_verilog")
    results = steps.read(d.parent / "3_verilog" / "design.json")["simulations_of_check"]
    assert [(r["simulator"], r["memory_latency"], r["wrong"]) for r in results] == [("Verilator", 21, 0), ("Verilator", 100, 0), ("xsim", 21, 0)]
