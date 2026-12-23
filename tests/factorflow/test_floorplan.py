"""The SLR floorplan model (FactorFlow/targets/rowsplit/floorplan.py): its whole-design basis, its envelope against the builds
that routed and failed, and the counted search against the same cost instance by instance.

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

import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
from boards import alveo_u55c as U
from targets.rowsplit import floorplan as F
from targets.rowsplit import target as T

BOARD = T.board("alveo-u55c")


def instances(spec, p, wl):
    """What floorplan.evaluate() takes, read off a specification: ({instance: size kind}, links, axi, {instance: size})."""
    kind = {i["name"]: (i.get("module", "grp") if m["kind"] == "grp" else m["kind"]) for m in spec["modules"] for i in m["instances"]}
    links = [(f["from"].split(".")[0], f["to"].split(".")[0], f["width_bits"]) for f in spec["fifos"]]
    axi = [(b["instance"], b["width_bits"] + F.AXI_CTRL[b["direction"]]) for b in spec["axi"]]
    table = dict(T.floorplan_sizes(p, wl), wpace=(0, 0, 0))       # a pacer is priced in its group
    return kind, links, axi, {n: tuple(table[k]) for n, k in kind.items()}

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
    return F.whole_fill(b["kernel"], U.platform(b["bundles"]))


@pytest.mark.parametrize("name", list(BUILDS))
def test_platform_model_reproduces_the_placed_reports(name):
    b = BUILDS[name]
    w = _whole(b)
    sll = [k + p for k, p in zip(b["kernel_sll"], U.PLATFORM_SLL)]
    for s in range(3):
        assert w[s][0] == pytest.approx(b["placed"]["lut"][s], abs=0.05), (s, "LUT")   # g8c8n128 SLR1 +0.045
        assert w[s][1] == pytest.approx(b["placed"]["dsp"][s], abs=0.0015), (s, "DSP")
    assert sll == pytest.approx(b["placed"]["sll"], rel=0.015)


@pytest.mark.parametrize("name", list(BUILDS))
def test_placed_bram_minus_the_platforms_is_the_kernel_synthesis(name):
    b = BUILDS[name]
    tiles = [round(f * U.SITES_U55C[s][2]) for s, f in enumerate(b["placed"]["bram"])]
    kern = [t - U.PLATFORM_U55C[s][2] for s, t in enumerate(tiles)]
    assert min(kern) >= -1 and abs(sum(kern) - b["kernel_bram_synth"]) <= 2


def test_platform_lut_grows_in_slr0_with_the_bundles():
    assert U.platform(25)[0][0] - U.platform(10)[0][0] == 15 * U.PLATFORM_LUT_PER_BUNDLE
    assert U.platform(25)[1] == U.platform(10)[1] and U.platform(25)[2] == U.platform(10)[2]
    assert sum(U.SITES_U55C[s][0] for s in range(3)) == 1_303_680


def _other_limits(name, b):
    """LUT, DSP, BRAM and SLLs inside the envelope?"""
    env, sll_env, w = F.ENVELOPE, F.SLL_ENVELOPE * U.SLL_PER_BOUNDARY, _whole(b)
    kern_bram = b["kernel"]
    if name == "p8g7c":     # its afeeds' measured BRAM (8 x 64, all in SLR0 by its floorplan)
        kern_bram = [[k[0], k[1], v] for k, v in zip(b["kernel"], (512, 0, 0))]
    w = [[w[s][0], w[s][1], F.whole_fill(kern_bram, U.platform(b["bundles"]))[s][2]] for s in range(3)]
    sll = [k + p for k, p in zip(b["kernel_sll"], U.PLATFORM_SLL)]
    return all(w[s][r] <= env[r] + 1e-4 for s in range(3) for r in range(3)) and max(sll) <= sll_env + 0.5


@pytest.mark.parametrize("name", list(BUILDS))
def test_the_envelope_holds_the_routed_builds_and_not_the_failed_ones(name):
    b = BUILDS[name]
    inside = _other_limits(name, b) and max(_wire(b)) <= 1.0
    assert inside == b["routed"], (name, _whole(b), _wire(b))


def test_the_largest_routed_design_defines_the_limits():
    g8 = BUILDS["g8c8n128"]
    assert _whole(g8)[0][0] == pytest.approx(F.ENVELOPE[0], abs=1e-4)
    assert g8["kernel_sll"][0] + U.PLATFORM_SLL[0] == round(F.SLL_ENVELOPE * U.SLL_PER_BOUNDARY)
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
        assert not fp["inside"] and fp["pressure"] > 1.0
        # beyond what routed, but these builds were asked for 150 MHz: that does not forbid the design at 100
        tag, why = T._evidence(p, L512)["routing"]
        assert tag == "unproven" and "beyond every design that routed" in why and "asked for 150 MHz" in why
    m1 = T.floorplan_price(dict(P8G7C, masters_per_afeed=1), L512)      # 17 bundles instead of 25
    assert m1["inside"] and m1["wire"][0] < 0.86 and m1["whole"][0][0] < 0.5


def test_the_flow_points_whole_device_lut_is_the_placed_one():
    """8 fewer bundles are 24 K LUT of platform."""
    for p, placed in ((P8G7C, 664_282), (dict(P8G7C, cols=6, grp_lut_adders=6), 591_210)):
        # as built, asked for more than 100 MHz: the kernel's replication is in the placed count
        assert T.resources(dict(p, clock_mhz=120), L512)["lut"] == pytest.approx(placed, rel=0.025)
    d = T.resources(P8G7C, L512)["lut"] - T.resources(dict(P8G7C, masters_per_afeed=1), L512)["lut"]
    assert d == pytest.approx(8 * (T.PLATFORM_LUT_PER_BUNDLE + T.TOP_LUT_PER_BUNDLE), abs=2)


def test_the_flow_afeeds_measured_bram_reaches_factorflow():
    c = T.core(P8G7C, L512)
    assert c["nch"] * c["hw"] == 360
    assert T.module_sizes(P8G7C, L512)["afeed"][2] == 2 * T.AFEED_FLOW_BRAM_PER_BANK == 64
    assert T.floorplan_sizes(P8G7C, L512)["afeed"][2] == 64        # measured, not scaled by the anchor's ratio
    r = T.resources(P8G7C, L512)
    assert r["bram"] == pytest.approx(712, abs=4)                   # placed whole design: 572 + 90 + 50


def test_p8g7c_counted_price_is_evaluate_on_the_whole_design_basis():
    spec = json.loads(json.dumps(T.build_spec(P8G7C, L512, BOARD)))
    kind, links, axi, size = instances(spec, P8G7C, L512)
    asg = spec["predicted"]["floorplan"]["assignment"]
    assert len(axi) == 25 and set(asg) == set(kind)
    fp = T.floorplan_price(P8G7C, L512)
    bnd, use, fill = F.evaluate(asg, list(kind), links, axi, size)
    assert bnd == fp["sll"]
    assert F.wire_demand([u[3] for u in use], len(axi)) == fp["wire"]
    w = F.whole_fill(use, U.platform(len(axi)))
    for s in range(3):                 # the instance view adds the wpace FIFOs the counted view folds into the grp
        assert w[s] == pytest.approx(fp["whole"][s], abs=0.006)
    rec = spec["predicted"]["floorplan"]
    assert rec["slr_whole_fill_lut_dsp_bram"] == fp["whole"] and rec["envelope"]["sll"] == 15_734
    assert rec["slr_wire_demand"] == fp["wire"] and rec["envelope"]["wire"] == F.WIRE_ENVELOPE

R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
L128 = dict(M=128, C=128, P=28, Q=28, R=3, S=3)
L7 = dict(M=64, C=128, P=7, Q=7, R=3, S=3)
G8 = dict(M=128, C=128, P=8, Q=8, R=3, S=3)
R1P = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0)
R1C = dict(R1P, grp_ctrl="nd", reduce="chain")
L7C = dict(R1C, groups=8, block_W=10, wline=8, masters_per_afeed=1, p_w=8, linear=True, wline_count=1)
G8C = dict(R1C, groups=8, line=2, wline=16, masters_per_afeed=1, p_w=4, wline_count=1)


# ------------------------------------------------------------------ the floorplan FactorFlow prices
COUNTED = [("drain", dict(R1P), R1), ("drain", dict(R1P, stream_last=True), L128),
           ("drain", dict(R1P, cols=4, block_W=8, wline=16, grp_ctrl="nd"), dict(M=128, C=128, P=8, Q=8, R=3, S=3)),
           ("chain", R1C, R1), ("chain", L7C, L7), ("chain", G8C, G8)]


@pytest.mark.parametrize("reduce, p, wl", COUNTED)
def test_the_counted_search_scores_what_evaluate_scores(reduce, p, wl):
    """RowSplitPrice's cost of a counted state = F.evaluate() of the instance assignment it stands for, on the
    specification's own links, FIFOs and AXI wires; a chain in both directions."""
    s = json.loads(json.dumps(T.build_spec(p, wl, BOARD)))
    kind, links, axi, size = instances(s, p, wl)
    P = F.RowSplitPrice(p["groups"], p["cols"], p["p_w"], p["masters_per_afeed"], T.link_words(p)[0],
                        T.floorplan_sizes(p, wl), chain=reduce == "chain")
    best = P.best()
    assert not best["bound"]
    for d in ((0,), (1,)) if reduce == "chain" else ((),):
        st = tuple(best["state"][:5]) + d
        fill, sll = P.cost(*st)
        bnd, _, fl = F.evaluate(P.expand(st), list(kind), links, axi, size)
        assert bnd == sll and [round(f, 4) for f in fl] == [round(f, 4) for f in fill]
    assert s["predicted"]["floorplan"]["assignment"] == P.expand(T.floorplan_price(p, wl)["state"])


def test_the_failed_build_is_outside_the_envelope_and_the_routed_ones_inside():
    S = {k: F.SIZES_2410[k] for k in T.FP_KINDS}
    g8 = F.RowSplitPrice(8, 8, 1, 2, 512, S).best()       # g8c8m2l2: did not route, twice
    assert not g8["inside"] and g8["pressure"] > 1.3              # whole-design basis (2026-12-22): 1.395
    s2 = F.RowSplitPrice(4, 8, 1, 2, 512, S).best()       # rso / s2n1: routed at 100 MHz
    assert s2["inside"]
    n = F.RowSplitPrice(8, 8, 1, 2, 128, S).best()        # the same 8 x 8 at 128-bit links
    # the kernel's SLLs plus the platform's on each boundary (whole-design basis, 2026-12-22); the kernel's
    # alone were [10_636, 9_834] on the kernel-only basis (= F.py's local search, FF_NOTE what-if)
    assert all(v > p_ for v, p_ in zip(n["sll"], U.PLATFORM_SLL))


def test_factorflows_floorplan_sizes_are_the_measured_ones_at_the_failed_build():
    s = T.floorplan_sizes(T.FP_ANCHOR, T.FP_ANCHOR_LAYER)
    for k in T.FP_KINDS:
        assert s[k] == pytest.approx(F.SIZES_2410[k])


def test_routing_evidence_follows_the_floorplan():
    ev = T.evidence(T.FP_ANCHOR, T.FP_ANCHOR_LAYER)
    assert ev["routing"] == "failed"
    assert "g8c8m2l2" in T.evidence_basis(T.FP_ANCHOR, T.FP_ANCHOR_LAYER)["routing"]
    rso = dict(R1P, stream_last=True)
    assert T.evidence(rso, dict(M=64, C=64, P=56, Q=56, R=3, S=3))["routing"] == "measured"
    assert T.evidence(rso, L128)["routing"] == "measured"
    # g8c8n128 as BUILT (dRP6, routed, ran on the card): p_w 2, wline 1 -- it defines the LUT and SLL
    # envelope as FactorFlow prices it (pressure 1.0). The p_w 1 / wline 4 variant was never built and is outside
    # on the whole-design basis (SLL 16,096, SLR1 DSP 0.525; 2026-12-22).
    g8n = dict(T.FP_ANCHOR, link_bits=128, stream_last=False, p_w=2, wline=1)
    assert T.evidence(g8n, T.FP_ANCHOR_LAYER)["routing"] != "failed"
    assert T.evidence(dict(g8n, p_w=1, wline=4), T.FP_ANCHOR_LAYER)["routing"] == "unproven"
    sp = T.build_spec(dict(R1P, link_bits=128), R1, BOARD)
    assert sp["predicted"]["floorplan"]["inside_envelope"] is True


def test_the_chain_crosses_a_boundary_once_not_g_times_cols():
    sz = T.floorplan_sizes(dict(G8C, reduce="drain", link_bits=128), G8)
    st = ([[1, 0, 0], [0, 4, 0], [0, 0, 3]], [8, 0, 0], [0, 0, 0, 0], 0, 0)
    dr = F.RowSplitPrice(8, 8, 4, 1, 512, sz).cost(*st)[1]
    ch = F.RowSplitPrice(8, 8, 4, 1, 512, dict(sz, grpc=sz["grp"]), chain=True).cost(*st, 1)[1]
    # all-to-all: 7 grps above boundary 0|1 x 8 drains below it; the chain: one hop, the last grp beside the drains
    assert dr[0] - ch[0] == 514 * (7 * 8 - 8)
