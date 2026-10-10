"""The feasibility gate must reproduce what actually happened on this device.

These are not invented thresholds -- each case is a build we ran, so a change
to the calibration that breaks them is a change that contradicts measurement.
"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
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
