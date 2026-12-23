"""The builds as evidence (builds.py): what they say about a point, by which rule, and how well the models match them."""
import dataclasses
import json

import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
from targets.rowsplit import floorplan as F, target as T
from targets.rowsplit.builds import BUILDS, MC3

BOARD = T.board("alveo-u55c")
BY_NAME = {b.name: b for b in BUILDS}


def layer(b):
    return dict(zip("MCPQRS", b.layer))


def point(name, **kw):
    b = BY_NAME[name]
    return dict(b.point, clock_mhz=100, **kw), layer(b)


# ------------------------------------------------------------------ the table
def test_the_table_is_consistent():
    assert len(BY_NAME) == len(BUILDS)
    for b in BUILDS:
        assert T.legal(dict(b.point, clock_mhz=100), layer(b)) is None, b.name
        assert b.routed == (b.routed_mhz is not None), b.name
        assert not b.card or (b.routed and b.card[0] <= b.routed_mhz * 1.001), b.name
        assert b.routed or b.note, b.name                      # a failure says what happened
        if b.lut and b.kernel:
            assert b.lut > b.kernel[0] and b.dsp - b.kernel[3] == 4, b.name


# LUT %, registers % and BRAM tiles the model may be off by, on every one-hot Bambu 2024.10 build with a report
@pytest.mark.parametrize("name", [b.name for b in BUILDS if b.lut and b.one_hot and b.point["release"] == "2024.10"])
def test_the_resource_model_against_the_reports(name):
    b = BY_NAME[name]
    r = T.resources(dict(b.point, clock_mhz=100 if b.asked_ns >= MC3 else 120), layer(b), BOARD)
    assert r["lut"] == pytest.approx(b.lut, rel=0.026)
    assert r["ff"] == pytest.approx(b.ff, rel=0.015)
    assert abs(r["bram"] - b.bram) <= 2
    assert r["dsp"] == (b.dsp - 80 if name == "g8c8n128" else b.dsp)       # built with 14 adders a drain, 9 today


# ------------------------------------------------------------------ whose evidence a point may use
def test_a_design_inherits_a_build_only_when_every_parameter_is_the_same():
    p, wl = point("g4c8w16lean")
    assert T.evidence(p, wl)["clock"] == T.evidence(p, wl)["routing"] == "measured"
    for change in (dict(drain_body="shipped"), dict(grp_coalesce=False, grp_zero_reset=False), dict(grp_ctrl="nested", grp_coalesce=False,
                   grp_zero_reset=False), dict(grp_lut_adders=6), dict(wline=8), dict(wline_count=4), dict(p_w=2)):
        ev = T.evidence(dict(p, **change), wl)
        assert ev["routing"] == "unproven" and ev["clock"] != "measured", change
    # its parameters ran on the card in other designs, except the three that only this build has
    ev = T.evidence(p, wl)
    assert {k for k, t in ev.items() if t == "cosim"} >= {"grp_coalesce", "grp_zero_reset", "drain_adders"}
    assert ev["grp_ctrl"] == ev["wline_count"] == "measured"
    assert "g4c8w16lean, not on the card yet" in T.evidence_basis(p, wl)["grp_coalesce"]


def test_a_combination_that_was_never_simulated_says_so():
    p, wl = point("g4c8w8free")
    assert T.evidence(p, wl)["combination"] == "measured"
    assert T.evidence(dict(p, wline=8), wl)["combination"] == "cosim"
    ev = T.evidence_basis(dict(p, cols=7), wl)["combination"]
    assert T.evidence(dict(p, cols=7), wl)["combination"] == "unproven" and "never ran together in a simulation" in ev


# ------------------------------------------------------------------ the clock
def test_the_clock_a_kind_of_kernel_may_ask_for():
    """nested and nd: what whole builds met; flow: its quarter kernel, slowed by the most a whole one was."""
    flow, _ = point("p8g7c")
    assert T.CONTEXT_FACTOR == pytest.approx(8.76 / 7.541)
    for (p, _), mhz in ((point("rso"), 100), (point("g4c8w8free"), 100), (point("g4c8w16lean"), 100), ((flow, 0), 110)):
        ok = [f for f in T.CLOCK_OFFERED if not T.clock_failed(dict(p, clock_mhz=f))]
        assert max(ok) == mhz, T.key(p)
        assert T.kind_clock(p)[0] < mhz + 5
    assert T.clock_failed(dict(point("rso")[0], pe="bambu")) and not T.clock_failed(dict(point("rso")[0], pe="bambu", clock_mhz=85))


def test_the_bits_a_drain_gets_from_other_regions_limit_the_clock():
    met = [b for b in BUILDS if b.one_hot and b.cut_bits and b.asked_ns >= MC3 and b.routed_mhz and b.routed_mhz >= 100]
    missed = [b for b in BUILDS if b.one_hot and b.cut_bits and b.asked_ns >= MC3 and b not in met]
    assert len(met) == 6 and max(b.cut_bits for b in met) == 2_048
    assert {b.name for b in missed} == {"g8c4free", "g8c8m2l2"} and min(b.cut_bits for b in missed) == 3_072
    assert T.crossing_clock(448) == float("inf") and T.crossing_clock(2_048) == pytest.approx(100.0, abs=0.02)
    assert T.crossing_clock(3_072) == pytest.approx(86.7) and T.crossing_clock(4_096) < 80
    # g8c4free itself failed at 100 and is measured at the 85 it ran at; a design never built is judged by the cause
    p, wl = point("g8c4free")
    assert T.evidence(p, wl)["clock"] == "failed" and T.evidence(dict(p, clock_mhz=85), wl)["clock"] == "measured"
    q = dict(p, grp_ctrl="nd")
    bits = T.floorplan_price(q, wl)["cut_bits"]
    assert bits == 3_072
    tag, why = T._evidence(q, wl)["clock"]
    assert tag == "failed" and "3,072 bits from other regions" in why
    assert T.evidence(dict(q, clock_mhz=85), wl)["clock"] != "failed"


def test_cut_bits_counts_the_links_that_cross():
    sizes = {k: F.SIZES_2410[k] for k in T.FP_KINDS}
    P = F.RowSplitPrice(8, 4, 1, 2, 512, sizes)
    A = [[0, 0, 0], [0, 6, 0], [0, 0, 2]]                       # g8c4free's floorplan: 6 groups in SLR1, 2 in SLR2
    assert P.cut_bits((A, [0, 3, 1], [1], 1, 0)) == 6 * 512 == BY_NAME["g8c4free"].cut_bits


# ------------------------------------------------------------------ the routing
def test_only_failures_at_a_clock_the_family_meets_limit_the_routing():
    assert F.FAILED_AT == (0.8029, 0.6042, 0.7887)
    late = [b for b in BUILDS if b.outcome == "not routed" and b.asked_ns < MC3]
    assert {b.name for b in late} == {"p8g7c", "p8g6c", "p8g7c_fp2"} and all(b.asked_mhz == 150 for b in late)
    for b in late:
        assert T.evidence(dict(b.point, clock_mhz=100), layer(b))["routing"] == "unproven"
    for n in ("g8c8m2l2", "s2rs"):
        assert T.evidence(*point(n))["routing"] == "failed"
    # a design nobody built that needs as much of a region as g8c8m2l2 fails for the same cause
    p, wl = point("g8c8m2l2")
    tag, why = T._routing(dict(p, wline=1), wl, T.floorplan_price(dict(p, wline=1), wl))
    assert tag == "failed" and "as a build that did not route" in why


@pytest.mark.parametrize("outcome, tag", [("routed", "unproven"), ("not routed", "failed")])
def test_a_new_build_is_a_new_row_and_the_rules_follow(monkeypatch, outcome, tag):
    """p8g7c_fp2's kernel asked for 100 MHz (dRP11/p8g7c_mc3, running on 2026-12-22): whichever way it ends, one row in
    builds.py decides what a wider design of the same family, which needs as much wire and as many SLLs, may claim."""
    b = BY_NAME["p8g7c_fp2"]
    row = dataclasses.replace(b, name="p8g7c_mc3", asked_ns=MC3, outcome=outcome, routed_mhz=100.0 if outcome == "routed" else None)
    p, wl = dict(b.point, cols=9, grp_lut_adders=3, clock_mhz=110), layer(b)
    assert T.evidence(p, wl)["routing"] == "unproven" and "wire 1" in T.evidence_basis(p, wl)["routing"]
    for m in (T, F):
        monkeypatch.setattr(m, "BUILDS", BUILDS + (row,))
    monkeypatch.setattr(F, "FAILED_AT", F._failed_at())
    T.known_demands.cache_clear()
    try:
        assert T.evidence(p, wl)["routing"] == tag
        assert T.evidence(dict(b.point, clock_mhz=100), wl)["routing"] == ("measured" if outcome == "routed" else "failed")
    finally:
        T.known_demands.cache_clear()


# ------------------------------------------------------------------ the memory banks
def test_every_bundle_has_its_memory_bank():
    p, wl = point("g8c8n128")
    s = json.loads(json.dumps(T.build_spec(p, wl, BOARD)))
    assert [a["hbm_bank"] for a in s["axi"]] == [a["bundle"] % 8 for a in s["axi"]] and len(s["axi"]) == 19
