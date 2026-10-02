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


# ---------------------------------------------------------------------------
# The mesh must be LEGAL for the workload, not merely close to square. Rows
# carry the flattened (C,R,S) reduction and cols carry M, so rows must divide
# Crs and cols must divide M -- gen_run_config refuses anything else, and
# violating it gave the 12x8 design n_mb = 64//12 = 5 so the drain wrote only
# channels 0..39 (BOTTLENECK_LOG #75).
# ---------------------------------------------------------------------------
WL = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}


def test_derived_mesh_divides_the_workload():
    from codegen.gen_ff_arch import choose_mesh
    crs = WL["C"] * WL["R"] * WL["S"]
    for budget in (24, 48, 96, 112, 128, 203, 357, 894):
        rows, cols = choose_mesh(budget, WL)
        assert rows * cols <= budget, f"{rows}x{cols} exceeds budget {budget}"
        assert crs % rows == 0, f"rows {rows} does not divide Crs={crs}"
        assert WL["M"] % cols == 0, f"cols {cols} does not divide M={WL['M']}"


def test_the_budget_that_matches_the_built_design_derives_it():
    """The rule must reproduce the mesh we validated bit-exact on hardware.

    At the current generation's measured per-PE LUT cost the fp32 budget is ~112
    PEs, and the largest legal mesh within that is exactly the 12x8 we built.
    """
    from codegen.gen_ff_arch import choose_mesh
    assert choose_mesh(112, WL) == (12, 8)


def test_a_square_mesh_that_divides_nothing_is_rejected():
    """14x14 is what the old chooser returned for a budget of 203."""
    from codegen.gen_ff_arch import generate
    import tempfile, os
    tmpl = os.path.join(os.path.dirname(__file__), "..", "src", "codegen",
                        "ff_archs", "u55c_routable14.py")
    with tempfile.NamedTemporaryFile(suffix=".py") as out:
        try:
            generate(tmpl, out.name, rows=14, cols=14, workload=WL, drop_bram=True)
        except ValueError as e:
            assert "divide" in str(e), f"wrong rejection reason: {e}"
        else:
            raise AssertionError("14x14 must be rejected: 14 divides neither 576 nor 64")


def test_unmeasured_precision_is_refused_without_an_explicit_opt_in():
    from codegen.gen_ff_arch import max_pes
    import pytest
    with pytest.raises(ValueError, match="inferred"):
        max_pes(precision="int8")
    assert max_pes(precision="int8", allow_unmeasured=True) > 0


def test_extrapolation_beyond_the_largest_routed_design_is_flagged():
    from codegen.feasibility import extrapolation_note, LARGEST_ROUTED_PES
    assert extrapolation_note(LARGEST_ROUTED_PES) == ""
    note = extrapolation_note(LARGEST_ROUTED_PES * 2)
    assert "EXTRAPOLATION" in note and "Refit CALIB" in note


def test_calibration_is_checked_against_the_one_design_we_measured():
    """Records the gap rather than hiding it.

    CALIB is fitted from 16->64 PE designs of the previous generation; the current
    one measures 182,813 LUT at 96 PEs. The fit under-predicts by ~17%. This test
    pins that number so a refit (plan step B1) visibly changes it, and so the gap
    cannot quietly grow.
    """
    from codegen.feasibility import CALIB, MEASURED_ROUTED
    pes = 96
    predicted = CALIB["lut_fixed"] + pes * CALIB["lut_per_pe"]
    measured = MEASURED_ROUTED[pes]["lut"]
    err = (measured - predicted) / measured
    assert 0.10 < err < 0.25, (
        f"calibration error vs the measured design is now {100*err:.0f}%, not ~17%. "
        "If B1 refit it, tighten this bound; if it grew, the fit is drifting.")
    assert MEASURED_ROUTED[pes]["bram"] == 0 and MEASURED_ROUTED[pes]["uram"] == 0


def test_a_committed_architecture_describes_the_validated_hardware():
    """The bit-exact result must be reproducible from a clean checkout.

    Before this, no committed architecture matched the hardware: architectures.py
    said 64x64 with a 54,432-word BRAM level, and every ff_archs/*.py said 14x14
    or larger -- while the design that ran bit-exact is 12x8 with zero BRAM and
    zero URAM (measured). The mapping behind that result came from a file not in
    the repo.
    """
    import os
    import re
    from codegen.feasibility import MEASURED_ROUTED
    path = os.path.join(os.path.dirname(__file__), "..", "src", "codegen",
                        "ff_archs", "u55c_12x8_fp32_nobram.py")
    src = open(path).read()

    rows = int(re.search(r'name = "SARows".*?mesh = (\d+)', src, re.S).group(1))
    cols = int(re.search(r'name = "SACols".*?mesh = (\d+)', src, re.S).group(1))
    assert (rows, cols) == (12, 8), f"declared {rows}x{cols}, hardware is 12x8"
    assert rows * cols in MEASURED_ROUTED, "no measurement for this mesh"

    # the accelerator has no on-chip staging level, so the model must not claim one
    assert 'name = "BRAM"' not in src, "declares a BRAM level the hardware lacks"

    m = MEASURED_ROUTED[rows * cols]
    assert m["bram"] == 0 and m["uram"] == 0

    # generated, not hand-written: the banner records device, precision and cost
    assert "AUTO-GENERATED by src/codegen/gen_ff_arch.py" in src
