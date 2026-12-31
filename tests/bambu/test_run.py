"""A small design through the generator, Bambu and both simulators."""
import json

import pytest

from tests.common import spec

import machine
import steps
from bambu import run
from generator import run as generator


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
