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


def test_bandwidth_must_match_the_size_that_provides_it():
    """FF's shipped BRAM level declares a bandwidth its own size cannot deliver.

    54,432 words is ~47 RAMB36 tiles, good for ~94 words/cycle, yet
    read_bandwidth = 1512 is declared -- 16x over. An AREA-based gate cannot see
    this: 213 KB fits the device comfortably (BOTTLENECK_LOG #68).
    """
    from codegen.feasibility import check_level_consistency, bram_bandwidth_limit
    problems = check_level_consistency(54432, 1512)
    assert problems and "16x over" in problems[0]
    # and a level sized for that bandwidth is accepted
    assert check_level_consistency(1512 / 2 * 1152, 1512) == []
    # the limit scales linearly with capacity
    assert abs(bram_bandwidth_limit(2 * 54432) - 2 * bram_bandwidth_limit(54432)) < 1e-6


def test_generator_refuses_to_emit_an_inconsistent_level():
    import tempfile
    from codegen import gen_ff_arch as g
    # Ask for a staging buffer and the generator derives bandwidth FROM size,
    # so an inconsistent pair cannot be produced in the first place.
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as f:
        m = g.generate(TPL, f.name, bram_tiles=256, axi_bundles=3)
    from codegen.feasibility import check_level_consistency
    assert check_level_consistency(m["bram_words"], m["bram_bandwidth"]) == []


def test_dram_bandwidth_follows_the_interface_we_build():
    import tempfile
    from codegen import gen_ff_arch as g
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as f:
        three = g.generate(TPL, f.name, axi_bundles=3)
    with tempfile.NamedTemporaryFile(suffix=".py", delete=False) as f:
        eight = g.generate(TPL, f.name, axi_bundles=8)
    # The shipped arch was calibrated for 8 bundles; this kernel has 3.
    assert abs(three["dram_read_bw"] / eight["dram_read_bw"] - 3 / 8) < 1e-6
