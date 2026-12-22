"""Stage 4: the SLR floorplan's WHOLE-DESIGN basis (src/design_flow/rowsplit/floorplan.py, 2026-12-22).

FactorFlow prices every point's best SLR floorplan; until 2026-12-22 it divided the KERNEL alone by the dynamic
region's room (CAPACITY_U55C) and compared that against an envelope read off whole-design reports. p8g7c (512-ch
8 groups x 7 cols, 25 bundles) priced at 0.60 / 0.65 / 0.16 that way and did not route: its SLR0 was 72.3% LUT and
85.1% BRAM of the whole SLR. The pricing now adds the platform's own per-SLR footprint (platform(bundles),
PLATFORM_SLL) and divides by the SLR's sites, the basis of report_utilization -slr. These tests pin:
  * the platform model reproduces the placed reports of the five FactorFlow-floorplanned builds from FactorFlow's
    own priced kernel (floorplan.json slr_use of each deploy): SLLs within 1.5%, DSP exactly, LUT within 0.05 of an
    SLR; BRAM: placed minus the platform's is the kernel synthesis within 2 tiles;
  * the envelope holds every routed build's priced floorplan and none of the failed ones'; what separates
    g8c8n128 (19 bundles, routed) from the three 25-bundle builds that failed is the WIRE demand (WIRE_*), not
    LUT, DSP or SLLs, which p8g7c_fp2 had inside g8c8n128's;
  * the wire model against the wirelength measured on the two failed builds' placed checkpoints
    (polar_route/diag/wire.py): within 15%, a ranking, not a prediction;
  * the flow afeed's measured BRAM (64 RAMB36 at p8g7c's 360 words) reaches FactorFlow's sizes;
  * the counted price (RowSplitPrice) and floorplan.evaluate() agree on the same basis at p8g7c.
Data: impl_1_slr_util_placed.rpt (placed), ulp_panda_1_0 synthesis (kernel BRAM), <deploy>/floorplan.json (FF's
kernel per SLR and SLLs) of /scratch/dguarnizo/dRP{6,7,8,9}; table and scripts: polar_fp2/calib/CALIBRATION.txt,
polar_route/calib/CALIBRATION.txt.
"""
import json
import pathlib
import sys

import pytest

SRC = pathlib.Path(__file__).resolve().parents[2] / "src"
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "design_flow" / "rowsplit"))
import floorplan as F  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

# per build: FF's priced kernel per SLR [LUT, DSP, BRAM] and its kernel SLLs (the deploy's floorplan.json, the
# assignment floorplan.tcl applied), and the placed whole design (fractions of the SLR's sites, SLLs)
BUILDS = {
    "g4c8w8free": dict(grp_lut=53474, counts=dict(afeed=(4, 0, 0), grp=(1, 2, 1), drain=(0, 7, 1), wfeed=(0, 1, 0), merge=(0, 1, 0), writer=(1, 0, 0)),
                       routed=True, bundles=10, kernel=[[80354, 496, 171], [159865, 1104, 112], [60656, 512, 16]],
                       kernel_sll=[6752, 4634], kernel_bram_synth=256,
                       placed=dict(lut=[0.3173, 0.4709, 0.1807], dsp=[0.1722, 0.3594, 0.1680],
                                   bram=[0.2768, 0.3006, 0.0982], sll=[12143, 9756])),
    "g4c8w16lean": dict(grp_lut=47614, counts=dict(afeed=(1, 3, 0), grp=(0, 3, 1), drain=(1, 6, 1), wfeed=(0, 1, 0), merge=(0, 1, 0), writer=(1, 0, 0)),
                        routed=True, bundles=10, kernel=[[11432, 16, 51], [195990, 1584, 176], [52623, 512, 8]],
                        kernel_sll=[8184, 7194], kernel_bram_synth=192,
                        placed=dict(lut=[0.1789, 0.5584, 0.1654], dsp=[0.0056, 0.5156, 0.1680],
                                    bram=[0.1458, 0.3482, 0.0863], sll=[13478, 12313])),
    "g8c4free": dict(grp_lut=28922, counts=dict(afeed=(6, 0, 2), grp=(0, 6, 2), wfeed=(0, 1, 0), drain=(0, 3, 1), merge=(0, 1, 0), writer=(1, 0, 0)),
                     routed=True, bundles=18, kernel=[[38307, 0, 129], [244827, 1542, 48], [91861, 514, 59]],
                     kernel_sll=[9580, 10038], kernel_bram_synth=320,
                     placed=dict(lut=[0.3120, 0.6695, 0.2639], dsp=[0.0, 0.5020, 0.1686],
                                 bram=[0.3750, 0.2054, 0.1935], sll=[14956, 15162])),
    "g8c8n128": dict(grp_lut=57958, counts=dict(afeed=(4, 2, 2), grp=(3, 2, 3), wfeed=(1, 0, 1), drain=(0, 8, 0), merge=(0, 1, 0), writer=(1, 0, 0)),
                     routed=True, bundles=19, kernel=[[211125, 1488, 256], [215193, 1216, 256], [194344, 1488, 128]],
                     kernel_sll=[10412, 7570], kernel_bram_synth=576,
                     placed=dict(lut=[0.6775, 0.5410, 0.4861], dsp=[0.5167, 0.3958, 0.4857],
                                 bram=[0.4702, 0.4196, 0.2649], sll=[15600, 12708])),
    # did NOT route ('not routable, congestion level 7'); its BRAM as FF priced it then (171, flow afeed at 16)
    "p8g7c": dict(grp_lut=47799, counts=dict(afeed=(8, 0, 0), grp=(3, 4, 1), drain=(0, 5, 2), wfeed=(8, 0, 0), merge=(0, 1, 0), writer=(1, 0, 0)),
                  routed=False, bundles=25, kernel=[[184314, 924, 171], [228419, 1392, 0], [60252, 372, 0]],
                  kernel_sll=[9600, 3822], kernel_bram_synth=512,
                  placed=dict(lut=[0.7233, 0.6170, 0.1845], dsp=[0.3208, 0.4531, 0.1224],
                              bram=[0.8512, 0.1339, 0.0744], sll=[14960, 8966])),
    # the same C as p8g7c with the whole-design floorplan (BRAM balanced): did NOT route, congestion level 7
    "p8g7c_fp2": dict(grp_lut=47799, counts=dict(afeed=(5, 3, 0), grp=(3, 4, 1), drain=(0, 7, 0), wfeed=(8, 0, 0), merge=(0, 1, 0), writer=(1, 0, 0)),
                      routed=False, bundles=25, kernel=[[175137, 924, 320], [248775, 1456, 192], [49073, 308, 0]],
                      kernel_sll=[10014, 2002], kernel_bram_synth=512,
                      placed=dict(lut=[0.6844, 0.6747, 0.1647], dsp=[0.3208, 0.4740, 0.1016],
                                  bram=[0.5655, 0.4196, 0.0744], sll=[15370, 7127])),
    # did NOT route: 1,722 node overlaps, first in a grp's float_add
    "p8g6c": dict(grp_lut=38944, counts=dict(afeed=(4, 4, 0), grp=(4, 4, 0), drain=(0, 6, 0), wfeed=(8, 0, 0), merge=(0, 1, 0), writer=(1, 0, 0)),
                  routed=False, bundles=25, kernel=[[185730, 1200, 85], [210227, 1392, 85], [0, 0, 0]],
                  kernel_sll=[8810, 0], kernel_bram_synth=512,
                  placed=dict(lut=[0.6925, 0.6049, 0.0588], dsp=[0.4167, 0.4531, 0.0013],
                              bram=[0.4702, 0.5149, 0.0744], sll=[14220, 5105])),
}
P8G7C = dict(precision="fp32", groups=8, cols=7, block_W=2, line=1, wline=8, masters_per_afeed=2, p_w=8,
             stream_last=True, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0, grp_ctrl="flow",
             linear=True, wline_count=1, reduce="drain", drain_body="flow", grp_coalesce=True, grp_fuse_write=False,
             grp_zero_reset=True, grp_lut_adders=9)
L512 = dict(M=512, C=512, P=7, Q=7, R=3, S=3)


# the SLR0 wirelength wire.py measured on the placed checkpoint, M CLB lengths
MEASURED_WIRE_SLR0 = {"p8g7c_fp2": 11.83e6, "p8g6c": 9.54e6}


def _wire(b):
    """The wire demand per SLR over WIRE_ENVELOPE at the assignment the build was placed with."""
    use = [sum(n[s] * F.module_wire(k, (b["grp_lut"], 0, 0)) for k, n in b["counts"].items()) for s in range(3)]
    return F.wire_demand(use, b["bundles"])


def _whole(b):
    return F.whole_fill(b["kernel"], F.platform(b["bundles"]))


@pytest.mark.parametrize("name", list(BUILDS))
def test_platform_model_reproduces_the_placed_reports(name):
    b = BUILDS[name]
    w = _whole(b)
    sll = [k + p for k, p in zip(b["kernel_sll"], F.PLATFORM_SLL)]
    for s in range(3):
        assert w[s][0] == pytest.approx(b["placed"]["lut"][s], abs=0.05), (s, "LUT")   # g8c8n128 SLR1 +0.045
        assert w[s][1] == pytest.approx(b["placed"]["dsp"][s], abs=0.0015), (s, "DSP")
    assert sll == pytest.approx(b["placed"]["sll"], rel=0.015)


@pytest.mark.parametrize("name", list(BUILDS))
def test_placed_bram_minus_the_platforms_is_the_kernel_synthesis(name):
    b = BUILDS[name]
    tiles = [round(f * F.SITES_U55C[s][2]) for s, f in enumerate(b["placed"]["bram"])]
    kern = [t - F.PLATFORM_U55C[s][2] for s, t in enumerate(tiles)]
    assert min(kern) >= -1 and abs(sum(kern) - b["kernel_bram_synth"]) <= 2


def test_platform_lut_grows_in_slr0_with_the_bundles():
    assert F.platform(25)[0][0] - F.platform(10)[0][0] == 15 * F.PLATFORM_LUT_PER_BUNDLE
    assert F.platform(25)[1] == F.platform(10)[1] and F.platform(25)[2] == F.platform(10)[2]
    assert sum(F.SITES_U55C[s][0] for s in range(3)) == 1_303_680


def _other_limits(name, b):
    """LUT, DSP, BRAM and SLLs inside the envelope?"""
    env, sll_env, w = F.ENVELOPE, F.SLL_ENVELOPE * F.SLL_PER_BOUNDARY, _whole(b)
    kern_bram = b["kernel"]
    if name == "p8g7c":     # its afeeds' measured BRAM (8 x 64, all in SLR0 by its floorplan)
        kern_bram = [[k[0], k[1], v] for k, v in zip(b["kernel"], (512, 0, 0))]
    w = [[w[s][0], w[s][1], F.whole_fill(kern_bram, F.platform(b["bundles"]))[s][2]] for s in range(3)]
    sll = [k + p for k, p in zip(b["kernel_sll"], F.PLATFORM_SLL)]
    return all(w[s][r] <= env[r] + 1e-4 for s in range(3) for r in range(3)) and max(sll) <= sll_env + 0.5


@pytest.mark.parametrize("name", list(BUILDS))
def test_the_envelope_holds_the_routed_builds_and_not_the_failed_ones(name):
    b = BUILDS[name]
    inside = _other_limits(name, b) and max(_wire(b)) <= 1.0
    assert inside == b["routed"], (name, _whole(b), _wire(b))


def test_the_largest_routed_design_defines_the_limits():
    g8 = BUILDS["g8c8n128"]
    assert _whole(g8)[0][0] == pytest.approx(F.ENVELOPE[0], abs=1e-4)
    assert g8["kernel_sll"][0] + F.PLATFORM_SLL[0] == round(F.SLL_ENVELOPE * F.SLL_PER_BOUNDARY)
    assert _wire(g8)[0] == pytest.approx(1.0, abs=1e-4)


def test_only_the_wire_demand_separates_the_25_bundle_failures_from_g8c8n128():
    """p8g7c_fp2 failed with every other quantity inside what g8c8n128 routed with; the wire demand is 15% above."""
    assert _other_limits("p8g7c_fp2", BUILDS["p8g7c_fp2"])
    g8, f2 = BUILDS["g8c8n128"]["placed"], BUILDS["p8g7c_fp2"]["placed"]
    assert abs(f2["lut"][0] - g8["lut"][0]) < 0.01 and f2["sll"][0] < g8["sll"][0]
    failed = [max(_wire(b)) for b in BUILDS.values() if not b["routed"]]
    routed = [max(_wire(b)) for b in BUILDS.values() if b["routed"]]
    assert max(routed) <= 1.0001 and min(failed) > 1.15 and len(failed) == 3


@pytest.mark.parametrize("name", list(MEASURED_WIRE_SLR0))
def test_the_wire_model_against_the_placed_checkpoint(name):
    # its coefficients are the mean of the two: -14% and +7%, the spread the placer puts on hmss_0's wire
    assert _wire(BUILDS[name])[0] * F.WIRE_ENVELOPE == pytest.approx(MEASURED_WIRE_SLR0[name], rel=0.15)


def test_factorflow_rejects_the_failed_shapes_and_keeps_the_routed_ones():
    p6 = dict(P8G7C, cols=6, grp_lut_adders=6)
    for p in (P8G7C, p6):                                   # their best floorplan, not only the one built
        fp = T.floorplan_price(p, L512)
        assert not fp["inside"] and fp["pressure"] > 1.04
        assert T.evidence(p, L512)["routing"] == "failed"
    m1 = T.floorplan_price(dict(P8G7C, masters_per_afeed=1), L512)      # 17 bundles instead of 25
    assert m1["inside"] and m1["wire"][0] < 0.86 and m1["whole"][0][0] < 0.5


def test_the_flow_points_whole_device_lut_is_the_placed_one():
    """8 fewer bundles are 36 K LUT of platform; until 2026-12-22 the price said 5 K (678 a bundle)."""
    for p, placed in ((P8G7C, 664_282), (dict(P8G7C, cols=6, grp_lut_adders=6), 591_210)):
        assert T.resources(p, L512)["lut"] == pytest.approx(placed, rel=0.01)
    d = T.resources(P8G7C, L512)["lut"] - T.resources(dict(P8G7C, masters_per_afeed=1), L512)["lut"]
    assert d == pytest.approx(8 * T.FLOW_PLATFORM_LUT_PER_BUNDLE, abs=2)


def test_the_flow_afeeds_measured_bram_reaches_factorflow():
    c = T.core(P8G7C, L512)
    assert c["nch"] * c["hw"] == 360
    assert T.module_sizes(P8G7C, L512)["afeed"][2] == 2 * T.AFEED_FLOW_BRAM_PER_BANK == 64
    assert T.floorplan_sizes(P8G7C, L512)["afeed"][2] == 64        # measured, not scaled by the anchor's ratio
    r = T.resources(P8G7C, L512)
    assert r["bram"] == pytest.approx(712, abs=4)                   # placed whole design: 572 + 90 + 50


def test_p8g7c_counted_price_is_evaluate_on_the_whole_design_basis(tmp_path):
    spec = json.loads(json.dumps(T.build_spec(P8G7C, L512, T.board("alveo-u55c"))))
    (tmp_path / "ff_arch.json").write_text(json.dumps(spec))
    kind, links, axi, size, _, asg = F.load(tmp_path, None)
    assert len(axi) == 25 and asg is not None
    fp = T.floorplan_price(P8G7C, L512)
    bnd, use, fill = F.evaluate(asg, list(kind), links, axi, size)
    assert bnd == fp["sll"]
    assert F.wire_demand([u[3] for u in use], len(axi)) == fp["wire"]
    w = F.whole_fill(use, F.platform(len(axi)))
    for s in range(3):                 # the instance view adds the wpace FIFOs the counted view folds into the grp
        assert w[s] == pytest.approx(fp["whole"][s], abs=0.006)
    rec = spec["predicted"]["floorplan"]
    assert rec["slr_whole_fill_lut_dsp_bram"] == fp["whole"] and rec["envelope"]["sll"] == 15_734
    assert rec["slr_wire_demand"] == fp["wire"] and rec["envelope"]["wire"] == F.WIRE_ENVELOPE
