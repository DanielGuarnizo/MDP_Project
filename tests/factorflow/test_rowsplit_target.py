"""The row-split pipe target (FactorFlow/targets/rowsplit/target.py) under FactorFlow.

What must hold:
  * the regressions: at 80 MHz the target gives the recorded cycles and loops, and the
    measured-only search on the 64-channel layer returns rsp80's configuration
    (352,110 cycles); at 100 MHz the measured-only search returns rso and s2n1 as
    they ran (336,400 and 318,020 cycles);
  * FactorFlow's latency for any point equals the target's closed form (feas.py's
    Eq. 1), so the general read-channel model carries the whole cycle model;
  * ff_arch.json (ff-arch/1) states the point completely and consistently;
  * LEGALITY: what no generator can build is refused by legal();
  * group_pairs ARE the mapping's levels (s2n1's pairs are the shipped ones);
  * the drain adders, the evidence (with its toolchain basis) and the resources as
    documented.
"""
import contextlib
import io
import json

import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
from boards import get_board                                    # noqa: E402
from targets.rowsplit import target as RS                       # noqa: E402

TARGET = "rowsplit"
EXTRA = {"N": 1, "Pstride": 1, "Qstride": 1, "Rdilation": 1, "Sdilation": 1}
L64 = dict(M=64, C=64, P=56, Q=56, R=3, S=3, **EXTRA)
L128 = dict(M=128, C=128, P=28, Q=28, R=3, S=3, **EXTRA)
L512 = dict(M=512, C=512, P=7, Q=7, R=3, S=3, **EXTRA)
LR2 = dict(M=16, C=32, P=8, Q=8, R=3, S=3, **EXTRA)            # stage 2's R2 fixture layer
LR3 = dict(M=32, C=64, P=8, Q=8, R=3, S=3, **EXTRA)            # stage 2's R3 fixture layer
LW = dict(M=512, C=512, P=8, Q=8, R=3, S=3, **EXTRA)            # weight-heavy, legal
BOARD = get_board("alveo-u55c")
RSP80 = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1,
             masters_per_afeed=2, p_w=1, stream_last=False, pe="vendor", clock_mhz=100)
OLD_BUDGET = {"lut": 671_350, "dsp": 9_024, "bram": 1_382}
# Every card run (rsp80, rsn, rsl, rso, s2n1) is a Bambu 2024.10 build: the regressions name it.
B2410 = {"release": [RS.RELEASE_2410]}


@pytest.fixture
def FF():
    """FactorFlow's design_space module, with every Setting restored afterwards."""
    import design_space
    from settings import Settings
    saved = {k: getattr(Settings, k) for k in dir(Settings)
             if not k.startswith("__") and not callable(getattr(Settings, k))}
    yield design_space
    with contextlib.redirect_stdout(io.StringIO()):
        for k, v in saved.items():
            setattr(Settings, k, v)


def ff_map(FF, p, wl):
    """FactorFlow's record for one point (the same path the CLI takes)."""
    from computations import Shape, conv_coupling_with_stride_and_batches
    arch = RS.build(p, wl, BOARD)
    with FF.quiet_settings(MULTITHREADED=False, VERBOSE=False, OBJECTIVE="latency"):
        rec, _ = FF.map_point(arch, Shape(**wl), conv_coupling_with_stride_and_batches, False, {})
    return arch, rec


# The space these searches were written for (before 2026-12-17): the later parameters at their default, wline 1 / 4,
# links 0 / 128, columns that divide M. The later values have their own tests (test_rowsplit_knobs.py).
OLD_SPACE = {"grp_ctrl": ["nested"], "linear": [False], "wline_count": [4], "wline": [1, 4], "link_bits": [0, 128],
             "drain_body": ["shipped"], "grp_coalesce": [False], "grp_fuse_write": [False], "grp_zero_reset": [False],
             "cols": [1, 2, 4, 8, 16], "grp_lut_adders": [0], "clock_mhz": [100]}


def search(FF, wl, budget=None, evidence_min="unproven", overrides=None):
    """The reference search (explore) of the old space, by time."""
    target = FF.load_target(TARGET)
    space = {**FF.target_params(target, wl), **OLD_SPACE, **(overrides or {})}
    return FF.explore(target, dict(wl), BOARD, FF.budget_from_board(BOARD, budget), evidence_min, space, "time")


# ------------------------------------------------------------------ regressions
# Recorded 2026-12-22: FactorFlow's latency, its fixed cycles, the loops it chose and the words it moves to
# and from DRAM, for rsp80's configuration at 80 MHz.
RECORDED_80MHZ = {
    "64ch": dict(latency=307_596.56, fixed=44_513.0, reads={"in": 215_296, "w": 36_864, "out": 0}, writes={"in": 0, "w": 0, "out": 200_704},
                 loops=dict(DRAM={"M": 8}, ABuf={"R": 3, "S": 3}, Acc={"P": 56, "Q": 56})),
    "128ch": dict(latency=291_492.0, fixed=26_296.5, reads={"in": 115_200, "w": 147_456, "out": 0}, writes={"in": 0, "w": 0, "out": 100_352},
                  loops=dict(DRAM={"M": 16}, ABuf={"C": 2, "R": 3, "S": 3}, Acc={"P": 28, "Q": 28})),
}


@pytest.mark.parametrize("wl,name", [(L64, "64ch"), (L128, "128ch")], ids=["64ch", "128ch"])
def test_80mhz_points_are_the_recorded_ones(FF, wl, name):
    want = RECORDED_80MHZ[name]
    arch, new = ff_map(FF, dict(RSP80, clock_mhz=80, release=RS.RELEASE_2410), wl)
    assert new["latency"] == pytest.approx(want["latency"], rel=1e-12)
    assert arch.fixed_cycles == pytest.approx(want["fixed"], rel=1e-12)
    loops = {lv["name"]: lv["factors"] for lv in new["levels"] if lv.get("factors")}
    assert loops == {**want["loops"], "SACols": {"M": 8}, "SARows": {"C": 64}}
    dram = new["levels"][0]
    assert (dram["reads"], dram["writes"]) == (want["reads"], want["writes"])


def test_measured_only_with_the_old_budget_returns_rsp80(FF):
    r = search(FF, L64, OLD_BUDGET, "measured", {"clock_mhz": [80], **B2410})
    assert r["counts"]["mapped"] == 1
    best = r["ranking"][0]
    assert best["key"] == "4g8c/W16/l1/lw1/m2/pw1/dump/vendor/80MHz"   # 2024.10: no suffix
    assert round(best["cycles"]) == 352_110
    assert abs(best["cycles"] / 352_112 - 1) < 1e-4          # rsp80 on the card


@pytest.mark.parametrize("wl,cycles,line2", [(L64, 336_400, True), (L128, 318_020, False)],
                         ids=["rso", "s2n1"])
def test_measured_only_at_100mhz_returns_what_ran(FF, wl, cycles, line2):
    """Every fully measured 100 MHz point is a shape that ran: rso / s2n1 (line 1), and at 64-ch
    also g64ff (line 2, FactorFlow's own efficiency pick, card 2026-12-15, F266)."""
    r = search(FF, wl, None, "measured", B2410)
    assert r["counts"]["mapped"] == 1 + line2
    ran = next(x for x in r["ranking"] if x["params"]["line"] == 1)
    # the 2026-12-17 parameters at their defaults (OLD_SPACE pins them): the shape that ran
    assert ran["params"] == dict(RSP80, stream_last=True, release=RS.RELEASE_2410, link_bits=0, **RS.KNOB_DEFAULTS)
    assert ran["cycles"] == pytest.approx(cycles, abs=1e-6)
    if line2:
        assert {x["params"]["line"] for x in r["ranking"]} == {1, 2}


# ------------------------------------------------------------------ FactorFlow = closed form
POINTS = [
    (L64, dict(RSP80)),
    (L64, dict(RSP80, groups=3, cols=16, block_W=32, line=2, wline=4)),       # taps split
    (L128, dict(RSP80, groups=6, block_W=16, wline=4)),
    (L128, dict(RSP80, groups=24, cols=4, block_W=8, masters_per_afeed=1)),
    (L128, dict(RSP80, groups=8, cols=16, block_W=8, line=2, wline=4)),     # weight-bound
    (L128, dict(RSP80, groups=72, cols=1, block_W=56, pe="bambu")),         # afeed-bound pass
    (LW, dict(RSP80, groups=1, cols=16, block_W=16)),                       # serial weights
    (LR2, dict(RSP80, groups=6, stream_last=True)),
    (LR3, dict(RSP80, groups=3, cols=16, masters_per_afeed=1, stream_last=True)),
]


@pytest.mark.parametrize("wl,p", POINTS)
def test_factorflow_latency_is_the_closed_form(FF, wl, p):
    assert RS.legal(p, wl) is None
    arch, rec = ff_map(FF, p, wl)
    pr = RS.predict(p, wl)
    assert rec["latency"] == pytest.approx(pr["n_main"], rel=1e-9)
    assert rec["latency"] + arch.fixed_cycles == pytest.approx(pr["cycles"], rel=1e-9)
    dram = rec["levels"][0]
    M, C, R, S = (wl[k] for k in ("M", "C", "R", "S"))
    assert dram["reads"]["in"] == C * (wl["P"] + R - 1) * (wl["Q"] + S - 1)   # input once
    assert dram["reads"]["w"] == M * C * R * S                               # weights once
    assert dram["writes"]["out"] == M * wl["P"] * wl["Q"]                     # outputs once
    f = {lv["name"]: lv["factors"] for lv in rec["levels"]}
    assert f["SACols"] == ({"M": p["cols"]} if p["cols"] > 1 else {})
    rows = 1
    for v in f["SARows"].values():
        rows *= v
    assert rows == 16 * p["groups"]
    passes = 1
    for lv in ("DRAM", "ABuf"):
        for v in f[lv].values():
            passes *= v
    assert passes == pr["n_pass"]


def test_bounded_weight_prefetch_matters_only_when_weights_bind():
    # rsp80: weights hidden; the serial term changes nothing
    pr = RS.predict(dict(RSP80, clock_mhz=80), L64)
    assert pr["n_w"] > pr["n_w_own"] and pr["n_main"] == pr["n_comp"] + pr["n_load"]
    # 512-ch, one group: the 32 weight beats it can prefetch cover none of the 32-chunk load
    pr = RS.predict(dict(RSP80, groups=1, cols=16, block_W=16), LW)
    assert pr["n_main"] == pytest.approx(pr["n_w_own"] + pr["n_load"] - pr["prefetch"])


# ------------------------------------------------------------------ group_pairs = the mapping
@pytest.mark.parametrize("wl", [L64, L128, L512, LR2, LR3], ids=["64ch", "128ch", "512ch", "R2", "R3"])
def test_group_pairs_cover_every_chunk_and_tap_once(wl):
    pairs = (wl["C"] // 16) * wl["R"] * wl["S"]
    flat = {(c, r, s) for c in range(wl["C"] // 16) for r in range(wl["R"]) for s in range(wl["S"])}
    for G in RS.params(wl)["groups"]:
        gp = RS.group_pairs(wl, G)
        assert len(gp) == G and all(len(g) == pairs // G for g in gp)
        seen = [tuple(t) for g in gp for t in g]
        assert len(seen) == len(set(seen)) and set(seen) == flat
        cg = RS.rows_split(RS._layer(wl), G)[0]
        nch = RS._groups(RS._layer(wl), G)[2]
        assert nch == wl["C"] // 16 // cg == max(len({t[0] for t in g}) for g in gp)


def _pairs_from_levels(rec, wl, G):
    """Rebuild every group's pairs from FactorFlow's mapping alone: SARows the inner digit
    of each reduction dimension, ABuf the outer one, ABuf's loop order the pass order."""
    import itertools
    f = {lv["name"]: lv for lv in rec["levels"]}
    rows, abuf = f["SARows"]["factors"], f["ABuf"]
    sp = {"C": rows.get("C", 1) // 16, "R": rows.get("R", 1), "S": rows.get("S", 1)}
    tm = {d: abuf["factors"].get(d, 1) for d in "CRS"}
    order = [d for d in abuf["order"] if d in "CRS" and tm[d] > 1]
    assert sp["C"] * sp["R"] * sp["S"] == G
    out = []
    for ci, ri, si in itertools.product(range(sp["C"]), range(sp["R"]), range(sp["S"])):
        spatial = {"C": ci, "R": ri, "S": si}
        g = []
        for t in itertools.product(*(range(tm[d]) for d in order)):
            tv = {"C": 0, "R": 0, "S": 0, **dict(zip(order, t))}
            g.append([tv[d] * sp[d] + spatial[d] for d in "CRS"])
        out.append(g)
    return out


@pytest.mark.parametrize("wl,G", [(L64, 4), (L128, 4), (L128, 6), (L128, 9), (L128, 24),
                                  (LR2, 6), (LR3, 3)])
def test_the_mapping_levels_are_the_group_pairs(FF, wl, G):
    """The mapping FactorFlow writes must be what is built from group_pairs."""
    _, rec = ff_map(FF, dict(RSP80, groups=G), wl)
    assert _pairs_from_levels(rec, wl, G) == RS.group_pairs(wl, G)


def test_s2n1s_pairs_are_the_shipped_ones():
    """s2n1 was built with group st holding the chunks st, st + 4, each with every tap in (r, s) order."""
    for wl, chunks in ((L64, 1), (L128, 2)):
        assert RS.group_pairs(wl, 4) == [[[st + 4 * k, r, s] for k in range(chunks) for r in range(3) for s in range(3)]
                                         for st in range(4)]


def test_group_split_is_a_per_dimension_factorisation():
    for wl in (L64, L128, L512):
        for G in RS.params(wl)["groups"]:
            cg, rg, sg = RS._groups(RS._layer(wl), G)[3]
            assert cg * rg * sg == G and (wl["C"] // 16) % cg == 0
            assert wl["R"] % rg == 0 and wl["S"] % sg == 0


# ------------------------------------------------------------------ drains, evidence, resources
def test_drain_adders_keep_up_with_the_pass():
    assert RS.core(RSP80, L64)["drain_adders"] == 8                  # built: 8 adders
    p = dict(RSP80, groups=72, cols=1, block_W=16)
    c = RS.core(p, L128)
    need = 72 * c["pq_pad"] / (c["pass_t"] * RS.DRAIN_ADDER_EFFICIENCY)
    assert c["drain_adders"] == int(-(-need // 1)) > 8
    extra = c["drain_adders"] - 8
    base = RS.resources(dict(p, groups=4), L128)
    assert RS.evidence(p, L128)["drain_adders"] == "unproven"
    # the extra adders are priced: 2 DSP each (vendor) on top of the grp's 62 per column
    assert RS.resources(p, L128)["dsp"] - base["dsp"] == (72 - 4) * 62 + extra * 2


def test_line_4_and_multi_chunk_line_2_are_failed_and_never_mapped(FF):
    assert RS.evidence(dict(RSP80, line=4), L128)["line"] == "failed"
    assert RS.evidence(dict(RSP80, line=2), L128)["line"] == "failed"     # s2n2: 2 chunks
    assert RS.evidence(dict(RSP80, line=2), L64)["line"] == "measured"    # rsl: 1 chunk
    assert RS.evidence(dict(RSP80, groups=8, line=2), L128)["line"] == "measured"
    r = search(FF, L128, None, "unproven", {"groups": [4], "cols": [8], "block_W": [16], "p_w": [1],
                                            "link_bits": [0], "clock_mhz": [100]})
    assert all(e["params"]["line"] == 1 and e["params"]["pe"] == "vendor" for e in r["ranking"])
    failed = r["excluded"]["failed"]
    # lines 2 and 4 x (wline, masters, stream_last) x pe; Bambu's own units fail 100 MHz
    # (OLD_SPACE pins wline to 1, 4: the full 1, 4, 8, 16, 32 since 2026-12-16 gives 2.5x these counts)
    # and s2rs is one of them: that design itself did not route
    assert failed == {"failed: line": 15, "failed: line, routing": 1, "failed: clock, line": 16, "failed: clock": 8}


def test_evidence_of_unbuilt_shapes():
    ev = RS.evidence(dict(RSP80, groups=9, cols=2, block_W=56, pe="bambu"), L128)
    assert (ev["groups"], ev["cols"], ev["block_W"], ev["pe"], ev["clock"]) == \
        ("unproven", "unproven", "model", "cosim", "failed")
    assert ev["taps_split"] == "cosim"                       # 72 / 9 = 8 pairs a group
    ev = RS.evidence(dict(RSP80, block_W=8), L128)
    assert ev["block_W"] == "measured" and ev["clock"] == ev["routing"] == "unproven"     # W 8 ran in another design
    ev = RS.evidence(dict(RSP80, groups=3, cols=16, masters_per_afeed=1, stream_last=True), LR3)
    assert (ev["groups"], ev["cols"], ev["masters_per_afeed"]) == ("cosim", "cosim", "cosim")


def test_measured_evidence_names_its_toolchain():
    """'measured' rests on Bambu 2024.10 builds (the flow's release); the basis must say so.
    The vendor PE is latency-0 cores on 2024.10 and latency-1 on 2026.11, whose one card run
    (s2n1_b2611) was 2.72x slower; every point names its release's card evidence."""
    for wl, p in ((L64, dict(RSP80, stream_last=True)), (L128, dict(RSP80, groups=8, line=2))):
        for rel in RS.RELEASES:
            q = dict(p, release=rel)
            ev, basis = RS.evidence(q, wl), RS.evidence_basis(q, wl)
            assert set(ev) == set(basis)
            for f, tag in ev.items():
                if tag == "measured" and f != "routing":
                    assert "2024.10" in basis[f] or "2026.11" in basis[f], (f, basis[f])
            assert ev["release"] == "measured" and rel in basis["release"]
        b10 = RS.evidence_basis(p, wl)            # no release: the flow's, 2024.10
        b11 = RS.evidence_basis(dict(p, release=RS.RELEASE_2611), wl)
        assert "latency 0" in b10["pe"] and "latency 1" in b11["pe"]
        assert "8.6280 ms" in b11["release"] and "2.72x slower" in b11["release"]
        assert "NOT the flow's release" in b11["release"]


def test_the_flow_release_is_2024_10():
    """User decision 2026-11-18: the space offers Bambu 2024.10 only; 2026.11 is an override
    whose key says so; a point without a release is priced as 2024.10."""
    assert RS.RELEASE_FLOW == "2024.10" and RS.params(L64)["release"] == ["2024.10"]
    assert RS.release(RSP80) == "2024.10" and RS.key(RSP80).endswith("/100MHz")
    assert RS.key(dict(RSP80, release="2026.11")).endswith("/b2026.11")
    assert RS.predict(RSP80, L128) == RS.predict(dict(RSP80, release="2024.10"), L128)
    sp = RS.build_spec(dict(RSP80, stream_last=True), L128, BOARD)
    assert sp["clock"]["bambu"]["release"] == "2024.10"
    assert sp["clock"]["bambu"]["device"] == "xcu55c-2Lfsvh2892-VVD"
    assert "fp_add_l0" in sp["pe"]["splice_cores"]
    sp11 = RS.build_spec(dict(RSP80, stream_last=True, release="2026.11"), L128, BOARD)
    assert sp11["clock"]["bambu"]["device"] == "xcu55c-2Lfsvh2892" and "fp_add_l1_ce" in sp11["pe"]["splice_cores"]


# ------------------------------------------------------------------ legality
REFUSED = [
    (L512, dict(RSP80, block_W=24), "does not divide P_hw*Q_hw = 64"),      # 7x7 padded to 8x8
    (dict(L64, Q=15, P=16), dict(RSP80, block_W=48), "does not divide P_hw*Q_hw = 256"),
    (L128, dict(RSP80, block_W=14), "is not a multiple of 8"),
    (L128, dict(RSP80, block_W=24), "does not divide P_hw*Q_hw = 784"),
    (L128, dict(RSP80, block_W=8, stream_last=True), "stream_last needs block_W = 16"),
    (L128, dict(RSP80, p_w=3), "weight feeders must divide the 4 groups"),
    (L128, dict(RSP80, masters_per_afeed=4), "masters_per_afeed"),
    (L128, dict(RSP80, groups=5), "groups must divide"),
    (L128, dict(RSP80, cols=32), "cols: 1 to 16"),        # cols need not divide M since 2026-12-21 (M padded)
    (dict(L128, C=40), RSP80, "not a multiple of the 16 lanes"),
    (dict(L128, Pstride=2), RSP80, "stride"),
    (L128, dict(RSP80, pe="hls"), "pe must be one of"),
]


@pytest.mark.parametrize("wl,p,why", REFUSED)
def test_what_cannot_be_built_is_illegal(wl, p, why):
    reason = RS.legal(p, wl)
    assert reason and why in reason, reason


def test_512_channel_layer_has_legal_points_through_output_padding(FF):
    """7x7 outputs (P*Q = 49, Q odd) are computed on the padded 8x8 grid (hw_layer): the
    512-channel layer had no legal point before (2026-11-14 Phase B review)."""
    r = search(FF, L512, None, "unproven", {"groups": [4, 8], "cols": [8]})
    assert r["counts"]["mapped"] > 0


@pytest.mark.parametrize("P,Q,hw", [(7, 7, (8, 8)), (6, 10, (8, 10)), (16, 15, (16, 16)),
                                    (56, 56, (56, 56)), (28, 28, (28, 28)), (5, 3, (8, 4)),
                                    (1, 1, (8, 2))])
def test_the_padded_grid(P, Q, hw):
    """Q rounded up to even, then whole rows until the grid fills whole 16-position output beats."""
    assert RS.hw_layer(P, Q) == hw


# ------------------------------------------------------------------ ff-arch/1
SPEC_POINTS = [(L64, dict(RSP80, stream_last=True)), (L128, dict(RSP80, stream_last=True)),
               (L128, dict(RSP80, groups=6, cols=16, block_W=8, line=2, wline=4)),
               (L128, dict(RSP80, groups=24, cols=4, masters_per_afeed=1, pe="bambu")),
               (LR2, dict(RSP80, groups=6, pe="bambu")),
               (LR3, dict(RSP80, groups=3, cols=16, masters_per_afeed=1, stream_last=True))]


@pytest.mark.parametrize("wl,p", SPEC_POINTS)
def test_the_spec_states_the_point_completely(FF, wl, p):
    arch, rec = ff_map(FF, p, wl)
    spec = RS.spec(p, wl, BOARD, arch, rec)
    assert json.loads(json.dumps(spec)) == json.loads(json.dumps(RS.build_spec(p, wl, BOARD)))
    assert spec["schema"] == "ff-arch/1" and not any("generator" in x for x in (spec, *spec["modules"]))
    mods = {m["kind"]: m for m in spec["modules"]}
    names = [n for n, _ in spec["topology"]["instances"]]
    assert sorted(names) == sorted(i["name"] for m in mods.values() for i in m["instances"])
    # every link joins two instances, and is one fifo; every AXI bundle has its host buffer
    ends = {x.split(".")[0] for ab in spec["topology"]["links"] for x in ab}
    assert ends == set(names) and len(spec["fifos"]) == len(spec["topology"]["links"])
    assert ({b["buffer"] for b in spec["axi"]} == {h["name"] for h in spec["host_buffers"]}
            == {f"dram_{i}" for i in range(spec["topology"]["output_bundle"] + 1)})
    assert [i["pairs"] for i in mods["afeed"]["instances"]] == RS.group_pairs(wl, p["groups"])
    assert spec["array"]["macs"] == p["groups"] * p["cols"] * 16
    assert spec["mapping"]["levels"] == [{k: lv.get(k, {}) for k in ("name", "factors", "order")} if "factors" in lv
                                         else {"name": lv["name"], "factors": {}, "order": []} for lv in rec["levels"]]
    # the generator's sizes agree between a module and its neighbours
    g, d, w = mods["grp"]["params"], mods["drain"]["params"], mods["writer"]["params"]
    assert d["inputs"] == mods["grp"]["count"] and g["cols"] == mods["drain"]["count"]
    assert g["output_beat_bits"] == d["input_beat_bits"] and w["beats"] == mods["merge"]["params"]["beats"]
    assert spec["host_buffers"][-1]["bytes"] == 64 * w["beats"]


def test_the_spec_places_every_instance(FF):
    """predicted.floorplan.assignment is the priced floorplan: every instance has its region, a flow group's weight
    pacer its group's, and the counts are the priced state's."""
    flow = dict(precision="fp32", groups=8, cols=7, block_W=2, line=1, wline=8, masters_per_afeed=2, p_w=8, stream_last=True,
                pe="vendor", clock_mhz=100, link_bits=0, grp_ctrl="flow", drain_body="flow", linear=True, wline_count=1,
                grp_coalesce=True, grp_zero_reset=True, grp_lut_adders=9)
    chain = dict(RSP80, grp_ctrl="nd", reduce="chain")
    for wl, p in ((L512, flow), (L64, chain), (L128, dict(RSP80, stream_last=True))):
        assert RS.legal(p, wl) is None
        spec = RS.build_spec(p, wl, BOARD)
        f = spec["predicted"]["floorplan"]
        asg = f["assignment"]
        assert list(asg) == [n for n, _ in spec["topology"]["instances"]] and set(asg.values()) <= {0, 1, 2}
        assert [sum(v == s for n, v in asg.items() if n.startswith("drain")) for s in range(3)] == f["counts"]["drains"]
        assert (asg["merge"], asg["writer"]) == (f["counts"]["merge"], f["counts"]["writer"])
        assert all(asg[n] == asg["grp" + n[5:]] for n in asg if n.startswith("wpace"))
        assert sum(n.startswith("wpace") for n in asg) == (8 if p is flow else 0)


def test_resources_reproduce_rso_and_s2n1():
    b = RS.RELEASE_2410
    rso = RS.resources(dict(RSP80, stream_last=True, release=b), L64)
    assert {k: v for k, v in rso.items() if k not in ("lut", "ff")} == {"dsp": 2_116, "bram": 582, "bundles": 10}
    assert rso["lut"] == pytest.approx(487_202, rel=0.012)            # every build: test_rowsplit_evidence.py
    assert abs(rso["ff"] / 512_896 - 1) < 0.01            # registers (2026-12-21): g64ff, this shape at line 2, routed
    s2n1 = RS.resources(dict(RSP80, stream_last=True, release=b), L128)
    assert (s2n1["dsp"], s2n1["bram"], s2n1["bundles"]) == (2_116, 454, 10)
    assert abs(s2n1["lut"] / 482_418 - 1) < 0.011                 # routed s2n1
    rsl = RS.resources(dict(RSP80, line=2, release=b), L64)
    assert rsl["bram"] == 710                                      # rsl placed: 710


def test_the_weight_feeder_price_is_its_measurement():
    """The wfeed is priced from its OOC synthesis (2026-11-21, /scratch/dguarnizo/polar_pw/res):
    a + b*Gf per feeder reproduces every measured Gf = 1, 2, 4, 8 at wline 1 and 4 within 100 LUT,
    and p_w feeders of G/p_w outputs cost p_w - 1 more masters (and AXI bundles), not more outputs.
    An earlier price (1,821 in-kernel at G = 4) is no longer used: it was one point and
    did not move with G (g8c8m2l2's 8-output feeder synthesised to 4,899 in-kernel)."""
    ooc = {1: {1: 704, 2: 1_274, 4: 2_555, 8: 4_898}, 4: {1: 1_475, 2: 2_099, 4: 3_312, 8: 6_092}}
    for wl, pts in ooc.items():
        a, b = RS.WFEED_OOC_LUT[wl]
        assert all(abs(a + b * g - v) < 100 for g, v in pts.items()), wl
    # 2026-12-15 (/scratch/dguarnizo/polar_512/wpath/ooc/summary.txt): one output x 8 cols, 2,304 passes
    for wl, lut, bram in ((1, 704, 0), (4, 1_475, 32), (8, 1_997, 64), (16, 3_040, 128), (32, 5_631, 256)):
        a, b = RS.wfeed_ooc_lut(wl)
        assert abs(a + b - lut) < 50, wl                  # wline 4: the Gf fit's residual, 47
        assert (RS.WFEED_BRAM_PER_LINE_BEAT * wl if wl > 1 else 0) == bram, wl
    base = dict(RSP80, release="2024.10")
    one, four = RS.resources(base, L128), RS.resources(dict(base, p_w=4), L128)
    a, _ = RS.WFEED_OOC_LUT[1]
    bundle = RS.PLATFORM_LUT_PER_BUNDLE + RS.TOP_LUT_PER_BUNDLE
    assert four["lut"] - one["lut"] == pytest.approx(3 * (RS.WFEED_IN_KERNEL * a + bundle), abs=1)
    assert four["bundles"] == one["bundles"] + 3 and four["bram"] == one["bram"]
    lw4 = dict(base, wline=4)
    assert RS.resources(dict(lw4, p_w=2), L128)["bram"] - RS.resources(lw4, L128)["bram"] == 32


def test_stream_fractions_are_the_fitted_ones():
    # 2026-12-17: the measured pass head (cols + 1, not 2 x cols) shortens the main by 7 cycles a pass,
    # so the remaining tail fitted on each card run is larger (was 0.260 / 0.538); each point still
    # predicts its card cycles exactly (test_rowsplit_knobs.py)
    assert round(RS.STREAM_FRACTION["rso"], 3) == 0.270
    assert round(RS.STREAM_FRACTION["s2n1"], 3) == 0.641


def test_board_budget_is_the_whole_device(FF):
    b = BOARD.budget()
    assert (b["lut"], b["dsp"], b["bram"], b["bundles"]) == (1_238_496, 8_572, 1_915, 32)
    assert FF.budget_from_board(BOARD) == b
    assert (BOARD.routed_lut_limit, BOARD.routed_bram_limit) == (671_350, 1_382)


def test_wfeed_beats_are_the_r1_fixture():
    """WFEED_BEAT_CYCLES from the composed fixture (Bambu 2026.11, axi_mem LATENCY 21) of R1
    = 64,64,8,8,3,3 4g8c at wline 1 and 4, both bit-exact (/scratch/dguarnizo/polar_c/wl/
    r1lw{1,4}/s2/fixture/axi.txt): the weight bundle's last beat, its AR count, and the
    loader's 50 one-beat rounds by cycle 1,252 in the same runs. b is taken relative to the
    loader, whose 2.0 a round is the convention ROUND_LATENCY_NS was fitted in."""
    w1, w4, loader = 57_602 / 2_304, 21_573 / 576, 1_252 / 50
    assert abs(w1 - loader) < 0.05                        # the wfeed round IS a loader round
    assert RS.WFEED_BEAT_CYCLES[1] == RS.LOADER_ROUND_OVER_L[1] == 2.0
    lat = loader - RS.LOADER_ROUND_OVER_L[1]               # the fixture's latency, model units
    nb = 32                                                # R1's one feeder: 4 groups x 8 cols
    for wline, beats, last in ((1, 2_304, 57_602), (4, 2_304, 21_573)):
        model = beats * (RS.weight_beat_cycles(wline, nb) + lat / wline)
        assert abs(model / last - 1) < 0.005, (wline, model, last)


# The flow's wfeed ALONE (Bambu 2024.10, the fixture's axi_mem, consumers never full, every beat checked;
# /scratch/dguarnizo/polar_512/wpath/wfx/sweep.txt): steady cycles a beat (beat N/4 .. 3N/4) per
# (NB beats a pass, wline, latency). Every run, wline 1..64, NB 8/16/32, latency 21/43.
WFX_SWEEP = {(8, 1, 21): 25.25, (8, 1, 43): 47.25, (8, 2, 21): 15.75, (8, 2, 43): 26.75,
             (8, 4, 21): 9.5, (8, 4, 43): 15.0, (8, 8, 21): 6.375, (8, 8, 43): 9.125,
             (8, 16, 21): 4.8125, (8, 16, 43): 6.1875, (8, 32, 21): 4.0312, (8, 32, 43): 4.7188,
             (8, 64, 21): 3.6406, (8, 64, 43): 3.9844,
             (16, 1, 21): 25.125, (16, 1, 43): 47.125, (16, 4, 21): 9.375, (16, 4, 43): 14.875,
             (16, 8, 21): 6.25, (16, 8, 43): 9.0, (16, 16, 21): 4.6875, (16, 16, 43): 6.0625,
             (32, 4, 21): 9.3125, (32, 4, 43): 14.8125}


def test_wfeed_beats_are_the_isolated_sweep():
    """One line in flight: a line costs L + 4 + wline * (3 + 2/NB) in the fixture (wline 1: a beat
    L + 4 + 2/NB), to the printed digit on every run; in the loader's convention (fixture L + 4 = card
    tm + 2.0, as test_wfeed_beats_are_the_r1_fixture) that is per_beat = tm/wline + b(wline, NB)."""
    for (nb, wline, lat), steady in WFX_SWEEP.items():
        fit = (lat + 4 + 2 / nb) if wline == 1 else (lat + 4) / wline + 3 + 2 / nb
        assert abs(fit - steady) < 1e-4, (nb, wline, lat, fit, steady)
        if wline > 1:
            assert abs(RS.weight_beat_cycles(wline, nb) + (lat + 2) / wline - steady) < 1e-4

