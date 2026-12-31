"""The floating-point units of three and of five cycles, on Bambu's output for a flow group of 2 columns and a flow drain of 4 inputs.
src/bambu/run.py simulates whole kernels with them."""
import re

import pytest

from tests.bambu.common import bambu, controller

from bambu import pipeline_units, xilinx_cores
from steps import Refused

GROUP, DRAIN = bambu("compute_group_flow_2x2"), bambu("drain_flow_4_inputs")
UNIT = r"__float_(?:adde|mule)8m23b_127nih"


def _kinds(verilog) -> dict:
    """{unit and case: how many the datapath has}."""
    t = verilog[verilog.index("module datapath_top_level("):]
    found = re.findall(rf"^\s*({UNIT}\w*)\s+(?:#\([^;]*?\)\s*)?\w+\s*\(", t[:t.index("endmodule")], re.M)
    return {k: found.count(k) for k in found}


@pytest.mark.parametrize("cycles", pipeline_units.CYCLES)
@pytest.mark.parametrize("module, before, after", [
    pytest.param(GROUP, {"__float_mule8m23b_127nih": 32, "__float_adde8m23b_127nih": 30},
     {"__float_mule8m23b_127nih_late3": 32, "__float_adde8m23b_127nih_late3": 30}, id="group"),
    pytest.param(DRAIN, {"__float_adde8m23b_127nih": 8}, {"__float_adde8m23b_127nih_late3": 4, "__float_adde8m23b_127nih_held": 4}, id="drain")])
def test_every_unit_gets_its_case_and_nothing_else_changes(module, before, after, cycles):
    after = {k.replace("late3", f"late{cycles}"): n for k, n in after.items()}
    out, _ = pipeline_units.rewrite(module, cycles)
    assert _kinds(module) == before and _kinds(out) == after
    assert controller(out) == controller(module)
    old = re.sub(r"_(?:late\d|held)\b", "", out)
    assert old.startswith(module.rstrip())          # but for the names, only the wrappers' modules were added
    assert set(re.findall(r"^module (\w+)", out, re.M)) - set(re.findall(r"^module (\w+)", module, re.M)) == set(after)


def test_a_late_result_moves_only_when_its_unit_starts():
    text = pipeline_units.behind("late", "unit", 3)
    assert "if (start_port) begin late0 <= sum; late1 <= late0; end" in text and "assign return_port = late1;" in text
    text = pipeline_units.behind("late", "unit", 5)
    assert text.count("<=") == 4 and "assign return_port = late3;" in text         # four registers: the result comes in the fifth cycle
    assert "reg " not in pipeline_units.behind("held", "unit", 3)


def test_an_accumulation_whose_operands_do_not_hold_is_refused():
    """The drain of one input before its C held that input: its sums, later than the C counts, went to the wrong positions."""
    with pytest.raises(Refused, match="adds to its own earlier result"):
        pipeline_units.rewrite(bambu("drain_flow_1_input_not_held"), 5)


@pytest.mark.parametrize("module", [GROUP, DRAIN], ids=["group", "drain"])
def test_a_result_that_is_not_stored_on_every_path_is_refused(module):
    """In one state the unit works in, its result is no longer stored."""
    i, (a, b) = pipeline_units.block(module, "module datapath_top_level("), pipeline_units.block(module, "module controller_top_level(")
    m = pipeline_units._Module(module[slice(*i)], pipeline_units.parse_controller(module[a:b]))
    unit = next(it for it in m.data.insts.values() if it["typ"] in pipeline_units.UNITS)
    enable = m.enables(sorted(m.results(unit["ports"]["return_port"]))[0])[0]
    (state,) = m.when([enable])                     # of the loop: the state before it stores the first zeros
    assert re.findall(rf"\n +(S_\d+) :(?:(?!\n +S_\d+ :).)*?{enable} = 1'b1;", module[a:b], re.S)[-1] == state
    at = module.rindex(f"{enable} = 1'b1;", a, b)
    broken = module[:at] + f"{enable} = 1'b0;" + module[at + len(f"{enable} = 1'b1;"):]
    pipeline_units.rewrite(module, 3)
    with pytest.raises(Refused, match="not stored in every state"):
        pipeline_units.rewrite(broken, 3)


@pytest.mark.parametrize("cycles, add, mul", [(3, 2, 2), (5, 4, 3)])
def test_the_cores_take_the_registers_inside(cycles, add, mul):
    """A multiplier of five cycles has one of its registers in front of the core."""
    names = lambda v: sorted(set(re.findall(r"^  (fp_\w+) u \(", v, re.M)))          # noqa: E731
    out, cores = xilinx_cores.insert(pipeline_units.rewrite(DRAIN, cycles)[0], 1)
    assert names(out) == sorted(cores) == ["fp_add_l0", f"fp_add_l{add}"]
    assert len(re.findall(r"\.aclken\(start_port\)", out)) == 1
    out, cores = xilinx_cores.insert(pipeline_units.rewrite(GROUP, cycles)[0], 2)
    assert names(out) == sorted(cores) == [f"fp_add_l{add}", f"fp_mul_l{mul}"]
    tcl = xilinx_cores.create_tcl(cores)
    assert f"fp_add_l{add} Add_Subtract {add}" in tcl and f"fp_mul_l{mul} Multiply {mul}" in tcl
