"""Architectures generated from measured limits must be buildable by construction."""
import sys, tempfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from codegen.gen_ff_arch import max_pes, choose_mesh, generate
from codegen.feasibility import check, in_mesh_pe_cost

TPL = str(Path(__file__).parents[1] / "src/codegen/ff_archs/u55c_routable14.py")


def test_one_cost_definition_shared_by_sizing_and_checking():
    # Sizing with the lone-PE figure (950 LUT) while checking with the in-mesh
    # figure (1,224.6) produced a budget the gate then rejected.
    lut, dsp = in_mesh_pe_cost("fp32")
    budget = max_pes()
    v = check(*choose_mesh(budget))
    assert v.feasible, v
    assert abs(lut - 1224.6) < 1.0


def test_generated_mesh_always_passes_the_gate():
    for aspect in (0.5, 1.0, 2.0):
        with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as f:
            m = generate(TPL, f.name, aspect=aspect)
        assert check(m["rows"], m["cols"]).feasible, m
        assert m["rows"] * m["cols"] <= m["budget"]


def test_shape_is_usable_not_merely_maximal():
    # Maximising the product gave 7x29 for a budget of 203; 29 divides nothing
    # in a workload whose M is a power of two.
    r, c = choose_mesh(203)
    assert abs(r - c) <= 2, f"{r}x{c} is not balanced"


def test_precision_changes_the_budget_by_an_order_of_magnitude():
    fp32 = max_pes(precision="fp32")
    int8 = max_pes(precision="int8", allow_unmeasured=True)
    assert int8 > 5 * fp32, (fp32, int8)
