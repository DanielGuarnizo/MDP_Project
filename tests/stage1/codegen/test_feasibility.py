"""The feasibility gate must reproduce what actually happened on this device.

These are not invented thresholds -- each case is a build we ran, so a change
to the calibration that breaks them is a change that contradicts measurement.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[3] / "src"))
from codegen.feasibility import check, max_square_mesh


def test_meshes_that_routed_are_feasible():
    # 4x4 routed in ~2 h and ran bit-exact on hardware; 8x8 routed in ~2.5 h.
    assert check(4, 4).feasible
    assert check(8, 8).feasible


def test_meshes_that_failed_to_route_are_rejected():
    # 16x16 is the arch named "routable": v6 ground for 32 h and produced
    # nothing, and an earlier attempt ended with 89 node overlaps. The gate has
    # to call this out, or it would have waved that build through.
    assert not check(16, 16).feasible
    # The shipped arch_alveo_u55c_conv asks for 64x64 = 4,096 PEs.
    #
    # This used to assert `factor > 10`. That pinned an EXTRAPOLATION 21x beyond
    # the largest design ever routed, so it was really asserting a property of
    # the fitted slope rather than of the device: refitting on the two designs
    # that actually routed (833.9 LUT/PE marginal, 2026-10-10) moved it to 9.27x
    # while every measured outcome in this file stayed reproduced. What the gate
    # must guarantee is a DECISIVE refusal with the right binding resource, so
    # that is what is asserted.
    v = check(64, 64)
    assert not v.feasible
    assert v.worst == "lut", f"the 4,096-lane design failed on WIRES, not DSP: {v.worst}"
    assert v.factor > 5, f"refusal must be decisive, got {v.factor:.2f}x"


def test_capacity_alone_is_not_enough():
    # 32x32 fits the raw LUT count (98.8%) but no router would close it. The
    # routability ceiling is the whole point of the gate.
    assert check(32, 32, routability=False).feasible
    assert not check(32, 32, routability=True).feasible


def test_largest_routable_square_mesh():
    n = max_square_mesh()
    assert 8 <= n < 16, f"expected between the 8x8 that routed and the 16x16 that did not, got {n}"


# ── calibration provenance ─────────────────────────────────────────────────
# Migrated from tests/test_gen_ff_arch.py on 2026-10-16, when the regex-based
# generator it tested was replaced by src/codegen/ff_arch_build.py. These three
# test the CALIBRATION, not the generator, so they belong here.

def test_bandwidth_must_match_the_size_that_provides_it():
    """The deleted arch_alveo_u55c_conv declared a bandwidth its own size could
    not deliver: 54,432 words is ~47 RAMB36 tiles, good for ~94 words/cycle, yet
    it asked for 1,512 -- 16x over. An AREA-based gate cannot see this, because
    213 KB fits the device comfortably (BOTTLENECK_LOG #68).
    """
    from codegen.feasibility import check_level_consistency, bram_bandwidth_limit
    problems = check_level_consistency(54432, 1512)
    assert problems and "16x over" in problems[0]
    assert check_level_consistency(1512 / 2 * 1152, 1512) == []
    assert abs(bram_bandwidth_limit(2 * 54432) - 2 * bram_bandwidth_limit(54432)) < 1e-6


def test_extrapolation_beyond_the_largest_routed_design_is_flagged():
    from codegen.feasibility import extrapolation_note, LARGEST_ROUTED_PES
    assert extrapolation_note(LARGEST_ROUTED_PES) == ""
    note = extrapolation_note(LARGEST_ROUTED_PES * 2)
    assert "EXTRAPOLATION" in note and "Refit CALIB" in note


def test_calibration_is_checked_against_every_design_we_measured():
    """A fit that cannot reproduce its own evidence is not a model.

    CALIB was refitted on 2026-10-10 (#128) on the two designs of the current
    generation that actually routed -- 96 and 192 PEs -- so it reproduces both.
    If a new point is added, refit rather than widening this bound.

    The LUT formula gained a per-COLUMN term on 2026-10-17 (E4), so the check
    uses the full expression. It must still be EXACT on both anchors: the split
    was constructed to leave them untouched, taking only the drain/mesh ratio
    from the out-of-context sweep and the absolute level from these two designs.
    Both anchors are 12-row, which is why one per-PE slope could carry the
    drain's per-column cost for so long without anyone noticing.
    """
    from codegen.feasibility import CALIB, MEASURED_ROUTED, estimate
    for pes, m in MEASURED_ROUTED.items():
        predicted = (CALIB["lut_fixed"] + pes * CALIB["lut_per_pe"]
                     + m["cols"] * CALIB["lut_per_col"])
        err = abs(m["lut"] - predicted) / m["lut"]
        assert err < 0.0001, (
            f"{pes} PEs ({m['design']}): CALIB predicts {predicted:,.0f} LUT against "
            f"{m['lut']:,} measured, {100*err:.3f}% off.")
        # and estimate() must agree with the formula it is built from
        assert abs(estimate(pes, m["cols"], n_pos=3136)["lut"] - predicted) < 1.0
    # The per-column term is what prices a wide-shallow mesh. Without it 1x192
    # read as 67.2% of the routable ceiling; with it, 102.2% -- refused.
    assert CALIB["lut_per_col"] > 700, CALIB["lut_per_col"]
    wide = estimate(192, 192, n_pos=3136)["lut"]
    square = estimate(192, 16, n_pos=3136)["lut"]
    assert wide - square > 100_000, (wide, square)
    # The 96-PE design's accumulators were LUTRAM, the 192-PE design's are BRAM.
    # A per-PE BRAM fit cannot describe both, which is why the gate models the
    # arrays the generator emits instead (feasibility.drain_bram_tiles).
    assert MEASURED_ROUTED[96]["bram"] == 0 and MEASURED_ROUTED[96]["uram"] == 0
    assert MEASURED_ROUTED[192]["bram"] == 326
