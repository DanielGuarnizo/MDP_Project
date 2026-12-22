"""The row-split pipe target (src/design_flow/targets/rowsplit.py) under FactorFlow.

What must hold:
  * the regressions: at stage 1's 80 MHz model the target reproduces stage1.py's
    template (template_rowsplit.py) cycle for cycle and loop for loop, and the
    measured-only search on the 64-channel layer returns rsp80's configuration
    (352,110 cycles); at 100 MHz the measured-only search returns rso and s2n1 as
    they ran (336,400 and 318,020 cycles);
  * FactorFlow's latency for any point equals the target's closed form (feas.py's
    Eq. 1), so the general read-channel model carries the whole cycle model;
  * the choice file is THE CONTRACT stage 2 reads, and ff_arch.json (ff-arch/1) the full
    specification: what it says is what stage 2 plans, field for field;
  * LEGALITY: every restriction stage 2 enforces is refused by legal(), so every point
    FactorFlow can rank passes stage2.validate();
  * group_pairs ARE the mapping's levels (s2n1's pairs are the shipped ones);
  * the drain adders, the evidence (with its toolchain basis) and the resources as
    documented.
"""
import contextlib
import io
import json
import os
import subprocess
import sys

import pytest

from .common import FF_DIR, REPO

SRC = os.path.join(REPO, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

from design_flow.boards import get_board                       # noqa: E402
from design_flow.targets import rowsplit as RS                  # noqa: E402
from design_flow.template_rowsplit import RowSplitPipe          # noqa: E402

TARGET = os.path.join(SRC, "design_flow", "targets", "rowsplit.py")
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
    """FactorFlow's targets module, with every Setting restored afterwards."""
    import targets
    from settings import Settings
    saved = {k: getattr(Settings, k) for k in dir(Settings)
             if not k.startswith("__") and not callable(getattr(Settings, k))}
    yield targets
    with contextlib.redirect_stdout(io.StringIO()):
        for k, v in saved.items():
            setattr(Settings, k, v)


def ff_map(FF, p, wl):
    """FactorFlow's record for one point (the same path the CLI takes)."""
    from computations import Shape, conv_coupling_with_stride_and_batches
    arch = RS.build(p, wl, BOARD)
    with FF.quiet_settings(MULTITHREADED=False, VERBOSE=False, OBJECTIVE="time"):
        rec, _ = FF.map_point(arch, Shape(**wl), conv_coupling_with_stride_and_batches, False, {})
    return arch, rec


# The space these searches were written for (before 2026-12-17): the new parameters at their default
# (grp_ctrl nested, the grid, line_count 4), wline 1/4 and links 0/128. The new values have their own
# tests (test_rowsplit_knobs.py; tests/stage2/rowsplit ff_every_point.py maps the whole space).
# (2026-12-20: the lean drain and the grp's post-HLS passes, offered since, are pinned at their default too;
# their own tests are tests/stage2/rowsplit/test_lean_drain.py, test_coalesce.py, test_zero_reset.py.)
OLD_SPACE = {"grp_ctrl": ["nested"], "linear": ["False"], "wline_count": ["4"], "wline": ["1", "4"],
             "link_bits": ["0", "128"], "drain_body": ["shipped"], "grp_coalesce": ["False"],
             "grp_fuse_write": ["False"], "grp_zero_reset": ["False"],
             # (2026-12-21: columns that divide M, every adder with DSPs; padded M, the LUT adders and the position
             # flow have their own tests, test_rowsplit_flow.py and tests/stage2/rowsplit/test_flow.py)
             "cols": ["1", "2", "4", "8", "16"], "grp_lut_adders": ["0"]}


def search(FF, wl, budget=None, evidence_min="unproven", overrides=None):
    budget = FF.budget_from_board(BOARD, budget)
    target = FF.load_target(TARGET)
    return FF.explore(target, dict(wl), BOARD, budget, evidence_min, {**OLD_SPACE, **(overrides or {})})


# ------------------------------------------------------------------ regressions
@pytest.mark.parametrize("wl", [L64, L128], ids=["64ch", "128ch"])
def test_80mhz_model_reproduces_stage1_template(FF, wl):
    """stage1.py --only 8c4s/W16/line1/wline1: same latency, fixed cycles and loops."""
    from design_flow.templates import TEMPLATES
    sys.path.insert(0, os.path.join(REPO, "tests"))
    from stage1.design_flow.common import ff_map as stage1_map
    tmpl = TEMPLATES["row-split-pipe"]
    workload = {k: wl[k] for k in ("M", "C", "P", "Q", "R", "S")}
    configs, _ = tmpl.legal_configs(workload, "fp32", BOARD)
    c = next(c for c in configs if c.key == "8c4s/W16/line1/wline1")
    _, old = stage1_map(tmpl, BOARD, workload, c)
    old_fixed = tmpl.fixed_cycles(c, workload, BOARD)
    arch, new = ff_map(FF, dict(RSP80, clock_mhz=80, release=RS.RELEASE_2410), wl)
    # 2026-12-17: the pass head is the measured cols + 1, not the template's 2 x cols (7 cycles a pass
    # at 8 cols, both layers grp-bound), and the residual tail took the 504 cycles back at rsp80's shape
    c = RS.core(dict(RSP80, clock_mhz=80, release=RS.RELEASE_2410), wl)
    assert new["latency"] == pytest.approx(old["latency"] - 7 * c["n_pass"], rel=1e-12)
    beats = wl["M"] * wl["P"] * wl["Q"] // 16
    assert arch.fixed_cycles == pytest.approx(old_fixed + beats * RS.TAIL_REFIT_CYCLES / 12_544, rel=1e-12)
    loops = lambda rec: {lv["name"]: lv.get("factors", {}) for lv in rec["levels"]}
    assert loops(new) == loops(old)
    dram_old, dram_new = old["levels"][0], new["levels"][0]
    assert (dram_new["reads"], dram_new["writes"]) == (dram_old["reads"], dram_old["writes"])


def test_measured_only_with_the_old_budget_returns_rsp80(FF):
    r = search(FF, L64, OLD_BUDGET, "measured", {"clock_mhz": ["80"], **B2410})
    assert r["counts"]["mapped"] == 1
    best = r["ranking"][0]
    assert best["key"] == "4g8c/W16/l1/lw1/m2/pw1/dump/vendor/80MHz"   # 2024.10: no suffix
    assert round(best["cycles"]) == 352_110
    assert abs(best["cycles"] / 352_112 - 1) < 1e-4          # rsp80 on the card


@pytest.mark.parametrize("wl,cycles,line2", [(L64, 336_400, True), (L128, 318_020, False)],
                         ids=["rso", "s2n1"])
def test_measured_only_at_100mhz_returns_what_ran(FF, wl, cycles, line2):
    """Every fully measured 100 MHz point is a shape that ran: rso / s2n1 (line 1), and at 64-ch
    also g64ff (line 2, FactorFlow's own efficiency pick, card 2026-12-15, F266: ROUTED_ONLY)."""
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


# ------------------------------------------------------------------ the contract
CONTRACT = {"schema", "workload", "precision", "board", "family", "params", "derived",
            "mapping", "predicted", "resources", "evidence", "ranking", "objective",
            "efficiency", "fastest", "most_efficient", "evidence_basis", "baselines"}
PARAMS = {"cols", "groups", "group_pairs", "block_W", "line", "wline", "masters_per_afeed",
          "p_w", "stream_last", "pe", "link_bits"}
DERIVED = {"n_pos", "n_mb", "pairs_per_group", "n_pass", "bundles"}


@pytest.mark.slow
def test_cli_writes_the_contract(tmp_path):
    out = tmp_path / "c"
    r = subprocess.run([sys.executable, "-B", "main_cli.py", "--target", TARGET, "--layer",
                        "128,128,28,28,3,3", "--precision", "fp32", "--board", "alveo-u55c",
                        "--objective", "time", "--param", "groups=3,4", "--param", "cols=8,16",
                        "--param", "block_W=16", "--out", str(out)],
                       cwd=FF_DIR, capture_output=True, text=True, timeout=900)
    assert r.returncode == 0, r.stdout[-3000:] + r.stderr[-3000:]
    ch = json.loads((out / "ff_choice.json").read_text())
    assert CONTRACT <= set(ch) and ch["schema"] == "ff-choice/1"
    assert ch["family"] == "row-split-pipe" and ch["precision"] == "fp32"
    assert ch["board"] == "alveo-u55c" and ch["workload"] == L128
    # the 2026-12-17 parameters appear only away from their defaults (KNOB_DEFAULTS: older files unchanged)
    assert PARAMS <= set(ch["params"]) <= PARAMS | set(RS.KNOB_DEFAULTS) and DERIVED <= set(ch["derived"])
    assert all(ch["params"][k] != v for k, v in RS.KNOB_DEFAULTS.items() if k in ch["params"])
    p, d = ch["params"], ch["derived"]
    assert d["n_mb"] == 128 // p["cols"] and d["n_pass"] == d["n_mb"] * d["pairs_per_group"]
    assert len(p["group_pairs"]) == p["groups"]
    assert all(len(g) == d["pairs_per_group"] for g in p["group_pairs"])
    assert set(ch["predicted"]) == {"cycles", "fixed_cycles", "clock_mhz", "time_ms", "by_path"}
    assert set(ch["resources"]) == {"lut", "dsp", "bram", "bundles", "ff"}      # registers priced since 2026-12-21
    assert d["bundles"] == ch["resources"]["bundles"]
    for lv in ch["mapping"]["levels"]:
        assert set(lv) == {"name", "factors", "order"} and list(lv["factors"]) == lv["order"]
    assert 1 <= len(ch["ranking"]) <= 20
    for e in ch["ranking"]:
        assert set(e) == {"key", "time_ms", "cycles", "efficiency_gmacs_per_device",
                          "binding_resource", "resources", "evidence"}
        assert set(e["evidence"].values()) <= {"measured", "cosim", "model", "unproven"}
    times = [e["time_ms"] for e in ch["ranking"]]
    assert times == sorted(times) and ch["ranking"][0]["time_ms"] == ch["predicted"]["time_ms"]
    assert set(ch["evidence_basis"]) == set(ch["evidence"])
    assert ch["baselines"][0]["name"] == "AutoSA-stage2"
    spec = json.loads((out / "ff_arch.json").read_text())
    assert spec["schema"] == "ff-arch/1" and spec["point"]["params"]["groups"] == p["groups"]
    assert [i["pairs"] for i in spec["modules"][0]["instances"]] == p["group_pairs"]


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
    """The review's finding: the mapping FactorFlow writes must be what stage 2 builds."""
    _, rec = ff_map(FF, dict(RSP80, groups=G), wl)
    assert _pairs_from_levels(rec, wl, G) == RS.group_pairs(wl, G)


def test_s2n1s_pairs_are_the_shipped_ones():
    """s2n1 was built from host_data.legacy_pairs (group st holds chunks st, st + 4)."""
    sys.path.insert(0, os.path.join(SRC, "design_flow", "rowsplit"))
    from host_data import legacy_pairs
    for wl in (L64, L128):
        assert RS.group_pairs(wl, 4) == [[list(t) for t in g] for g in
                                         legacy_pairs(wl["C"], wl["R"], wl["S"], 4)]
    assert [sorted({t[0] for t in g}) for g in RS.group_pairs(L128, 4)] == [[0, 4], [1, 5], [2, 6], [3, 7]]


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
    r = search(FF, L128, None, "unproven", {"groups": ["4"], "cols": ["8"], "block_W": ["16"], "p_w": ["1"],
                                            "link_bits": ["0"], "clock_mhz": ["100"]})   # 2026-12-22: the clock knob (4 values) is not under test here
    assert all(e["params"]["line"] == 1 and e["params"]["pe"] == "vendor" for e in r["ranking"])
    failed = {k: v["count"] for k, v in r["excluded"]["failed"].items()}
    # lines 2 and 4 x (wline, masters, stream_last) x pe; Bambu's own units fail 100 MHz
    # (OLD_SPACE pins wline to 1, 4: the full 1, 4, 8, 16, 32 since 2026-12-16 gives 2.5x these counts)
    assert failed == {"failed: line": 16, "failed: clock, line": 16, "failed: clock": 8}


def test_evidence_of_unbuilt_shapes():
    ev = RS.evidence(dict(RSP80, groups=9, cols=2, block_W=56, pe="bambu"), L128)
    assert (ev["groups"], ev["cols"], ev["block_W"], ev["pe"], ev["clock"]) == \
        ("unproven", "unproven", "model", "cosim", "failed")
    assert ev["taps_split"] == "cosim"                       # 72 / 9 = 8 pairs a group
    ev = RS.evidence(dict(RSP80, block_W=8), L128)
    assert ev["block_W"] == "cosim" and ev["clock"] == "unproven"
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
        assert "LATENCY-0" in b10["pe"] and "LATENCY-1" in b11["pe"]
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


# ------------------------------------------------------------------ legality = what stage 2 builds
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
def test_what_stage_2_refuses_is_illegal(wl, p, why):
    reason = RS.legal(p, wl)
    assert reason and why in reason, reason


def _choice(FF, entry, wl):
    target = FF.load_target(TARGET)
    return FF.choice_record(target, wl, BOARD, entry, [entry])


def _stage2():
    sys.path.insert(0, os.path.join(SRC, "design_flow", "rowsplit"))
    import stage2
    return stage2


@pytest.mark.parametrize("wl", [L64, L128, LR2, LR3], ids=["64ch", "128ch", "R2", "R3"])
def test_every_point_factorflow_can_rank_passes_stage2(FF, wl):
    """The review's blocker: FactorFlow's picks were refused by stage 2. Every mapped point
    of the whole space must now pass stage2.validate() and plan()."""
    s2 = _stage2()
    r = search(FF, wl)
    assert r["ranking"]
    for e in r["ranking"]:
        ch = _choice(FF, e, wl)
        s2.validate(ch)
        s2.plan(ch)


def test_512_channel_layer_has_legal_points_through_output_padding(FF):
    """7x7 outputs (P*Q = 49, Q odd) are computed on the padded 8x8 grid (hw_layer): the
    512-channel layer had no legal point before (2026-11-14 Phase B review)."""
    r = search(FF, L512)
    assert r["counts"]["mapped"] > 0
    assert not any("P*Q = 49" in why for why in r["excluded"]["illegal"])


@pytest.mark.parametrize("P,Q,hw", [(7, 7, (8, 8)), (6, 10, (8, 10)), (16, 15, (16, 16)),
                                    (56, 56, (56, 56)), (28, 28, (28, 28)), (5, 3, (8, 4)),
                                    (1, 1, (8, 2))])
def test_the_padding_rule_is_stage_2s(P, Q, hw):
    """FactorFlow prices the grid stage 2 builds: targets.rowsplit.hw_layer == host_data.hw_layer."""
    sys.path.insert(0, os.path.join(SRC, "design_flow", "rowsplit"))
    import host_data
    assert RS.hw_layer(P, Q) == host_data.hw_layer(P, Q) == hw


# ------------------------------------------------------------------ ff-arch/1 = what stage 2 plans
def translate(spec):
    """A translator with no decisions: every stage-2 generator argument read off ff_arch.json."""
    mods = {m["kind"]: m for m in spec["modules"]}
    af, gr, dr, wf = mods["afeed"], mods["grp"], mods["drain"], mods["wfeed"]
    a, wl = af["params"], spec["workload"]
    afeeds = {}
    for v in af["variants"]:
        g0 = next(i for i in af["instances"] if i["module"] == v["module"])
        args = ["--P", a["P"], "--Q", a["Q"], "--R", a["R"], "--S", a["S"], "--nmb", a["n_mb"],
                "--k", a["K"], "--pack", a["pack"], "--tail", a["tail_positions"]]
        args += (["--masters", a["masters"]] if a["masters"] != 2 else [])
        args += (["--line", a["line"]] if a["line"] > 1 else [])
        afeeds[v["module"]] = args + ["--pairs", json.dumps(g0["pairs"], separators=(",", ":"))]
    g, d = gr["params"], dr["params"]
    grp = ["--cg", g["cols"], "--npos", g["n_pos"], "--npass", g["n_pass"], "--wpack", g["W"],
           "--vread", "--u2"]
    drain = (["--npos", d["n_pos"], "--nchunk", d["passes_per_group"], "--nmb", d["n_mb"],
              "--nin", d["inputs"], "--w", d["W"], "--unswitch", "--wideacc", "--accw",
              str(d["accumulator_word"]), "--adders", str(d["adders"]), "--skip", str(d["skip_beats"])]
             + (["--stream_last"] if d["stream_last"] else []))
    small = ["--npass", wf["params"]["n_pass"], "--stages", wf["params"]["outputs"], "--cols",
             g["cols"], "--nmb", d["n_mb"], "--npos", d["n_pos"], "--nout",
             mods["writer"]["params"]["beats"], "--wline", wf["params"]["wline"]]
    host = ["--M", wl["M"], "--C", wl["C"], "--P", wl["P"], "--Q", wl["Q"], "--R", wl["R"],
            "--S", wl["S"], "--cols", g["cols"],
            "--group-pairs", json.dumps([i["pairs"] for i in af["instances"]], separators=(",", ":")),
            "--masters", a["masters"], "--seed", 1]
    b = spec["clock"]["bambu"]
    bambu = {**{v: b["flags"] for v in afeeds}, "wfeed": b["flags"], "merge": b["flags"],
             "writer": b["flags"],
             "grp": b["flags"] + " " + b["grp_units"].format(nmul=g["multipliers"], nadd=g["adders"]),
             "drain": b["flags"] + " " + b["drain_units"].format(adders=d["adders"])}
    return {**afeeds, "grp": grp, "drain": drain, "small": small, "host": host}, bambu


SPEC_POINTS = [(L64, dict(RSP80, stream_last=True)), (L128, dict(RSP80, stream_last=True)),
               (L128, dict(RSP80, groups=6, cols=16, block_W=8, line=2, wline=4)),
               (L128, dict(RSP80, groups=24, cols=4, masters_per_afeed=1, pe="bambu")),
               (LR2, dict(RSP80, groups=6, pe="bambu")),
               (LR3, dict(RSP80, groups=3, cols=16, masters_per_afeed=1, stream_last=True))]


@pytest.mark.parametrize("wl,p", SPEC_POINTS)
def test_the_spec_is_what_stage_2_plans(FF, wl, p):
    s2 = _stage2()
    arch, rec = ff_map(FF, p, wl)
    entry = {"key": RS.key(p), "params": p, "time_ms": 1.0, "cycles": 1.0, "latency_cycles": 1.0,
             "fixed_cycles": 0.0, "clock_mhz": p["clock_mhz"], "resources": dict(arch.resources),
             "evidence": dict(arch.evidence), "weakest_evidence": "unproven", "record": rec,
             "efficiency": 1e9, "area_fraction": 0.5, "binding_resource": "lut",
             "fractions": {"lut": 0.5}, "work_per_s": 5e8, "rank": 1}
    ch = _choice(FF, entry, wl)
    spec = RS.spec(p, wl, BOARD, arch, rec, FF.ranking_row(entry))
    json.dumps(spec)                                          # serialisable as written
    plan = s2.plan(ch)
    assert spec["topology"] == plan["topology"]
    gens, bambu = translate(spec)
    assert gens == plan["generators"] and bambu == plan["bambu"]
    assert spec["pe"]["splice"] == plan["splice"]
    assert spec["clock"]["bambu"]["release"] == plan["bambu_release"]
    # every group's pairs, its chunks and the variant it shares are stage 2's
    d = plan["derived"]
    af = spec["modules"][0]
    assert [i["chunks"] for i in af["instances"]] == d["afeed_chunks_of_group"]
    assert len(af["variants"]) == d["afeed_variants"]
    assert spec["array"]["macs"] == p["groups"] * p["cols"] * 16
    assert spec["schedule"]["n_pass"] == d["n_pass"]
    names = {b["buffer"] for b in spec["axi"]} | {h["name"] for h in spec["host_buffers"]}
    assert names == {f"dram_{i}" for i in range(plan["topology"]["output_bundle"] + 1)}
    assert len(spec["fifos"]) == len(plan["topology"]["links"])
    if wl["M"] * wl["C"] <= 4096:              # host buffers: the sizes host_data writes
        import numpy as np
        from host_data import buffers
        rng = np.random.default_rng(3)
        x = rng.uniform(-1, 1, (wl["C"], wl["P"] + 2, wl["Q"] + 2)).astype(np.float32)
        w = rng.uniform(-1, 1, (wl["M"], wl["C"], 3, 3)).astype(np.float32)
        bufs, gold, _ = buffers(x, w, p["cols"], group_pairs=RS.group_pairs(wl, p["groups"]),
                                masters=p["masters_per_afeed"])
        sizes = {h["name"]: h["bytes"] for h in spec["host_buffers"]}
        assert sizes == {k: len(v) for k, v in bufs.items()}
        assert len(gold) == sizes[f"dram_{plan['topology']['output_bundle']}"]


def test_bambu_settings_are_stage_2s():
    s2 = _stage2()
    import bambu_target
    assert RS.BAMBU["flags"] == bambu_target.FLAGS and RS.BAMBU["release"] == bambu_target.RELEASE
    assert RS.BAMBU["device"] == bambu_target.DEVICE
    assert RS.RELEASE_FLOW == bambu_target.FLOW_RELEASE and set(RS.RELEASES) == set(bambu_target.RELEASES)
    for rel, b in RS.BAMBU_BY_RELEASE.items():     # the spec's block per release = stage 2's
        assert b["flags"] == bambu_target.flags(rel) and b["device"] == bambu_target.device(rel)
    assert RS.BAMBU["hls_clock_period_ns"] == bambu_target.CLOCK_NS
    assert RS.BAMBU["grp_units"] == s2.GRP_FLAGS and RS.BAMBU["drain_units"] == s2.DRAIN_FLAGS
    assert RS.SPLICE_VENDOR == s2.SPLICE_VENDOR and set(RS.PE_KINDS) == set(s2.PE_KINDS)


def test_resources_reproduce_rso_and_s2n1():
    b = RS.RELEASE_2410
    rso = RS.resources(dict(RSP80, stream_last=True, release=b), L64)
    assert {k: v for k, v in rso.items() if k != "ff"} == {"lut": 487_202, "dsp": 2_116, "bram": 582, "bundles": 10}
    assert abs(rso["ff"] / 512_896 - 1) < 0.01            # registers (2026-12-21): g64ff, this shape at line 2, routed
    s2n1 = RS.resources(dict(RSP80, stream_last=True, release=b), L128)
    assert (s2n1["dsp"], s2n1["bram"], s2n1["bundles"]) == (2_116, 454, 10)
    assert abs(s2n1["lut"] / 482_418 - 1) < 0.011                 # routed s2n1
    rsl = RS.resources(dict(RSP80, line=2, release=b), L64)
    assert rsl["bram"] == 710                                      # rsl placed: 710


def test_constants_are_the_templates():
    """The port carries the template's measurements unchanged."""
    T = RowSplitPipe
    assert RS.TAIL_CYCLES_TEMPLATE == T.TAIL_CYCLES_PER_OUTPUT_BEAT    # refitted: TAIL_REFIT_CYCLES
    for name in ("ROUND_LATENCY_NS", "LOADER_ROUND_OVER_L",
                 "XRT_OVERHEAD_US", "GRP_LUT_PER_COL",
                 "GRP_LUT_W_SLOPE", "DRAIN_LUT_W", "DRAIN_BRAM", "AFEED_LUT", "AFEED_CACHE_BRAM",
                 "MERGE_LUT", "WRITER_LUT", "WFEED_CACHE_LUT", "WFEED_CACHE_BRAM",
                 "FIFO_LUT_512", "FIFO_LUT_1024", "FIFO_LUTRAM_PER_BIT", "TOP_LUT", "INFRA_LUT"):
        assert getattr(RS, name) == getattr(T, name), name
    # wline 1 is the template's; wline >= 2 was measured after the port (2026-12-15, wpath)
    assert RS.WFEED_BEAT_CYCLES[1] == T.WFEED_BEAT_CYCLES[1]
    assert RS.WEIGHT_LOAD_CYCLES_PER_COL * 8 == T.PER_PASS_CYCLES
    assert RS.OPERATORS["vendor"]["mul"][1] * 16 + RS.OPERATORS["vendor"]["add"][1] * 15 \
        == T.GRP_DSP_PER_COL


def test_the_weight_feeder_price_is_its_measurement():
    """The wfeed is priced from its OOC synthesis (2026-11-21, /scratch/dguarnizo/polar_pw/res):
    a + b*Gf per feeder reproduces every measured Gf = 1, 2, 4, 8 at wline 1 and 4 within 100 LUT,
    and p_w feeders of G/p_w outputs cost p_w - 1 more masters (and AXI bundles), not more outputs.
    The template's wfeed (1,821 in-kernel at G = 4) is no longer the price: it was one point and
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
    assert four["lut"] - one["lut"] == round(3 * a + 3 * RS.BUNDLE_INFRA_LUT) or \
        abs(four["lut"] - one["lut"] - 3 * (a + RS.BUNDLE_INFRA_LUT)) <= 1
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
    assert (BOARD.routed_lut_limit, BOARD.routed_bram_limit) == (671_350, 1_382)   # stage1.py


@pytest.mark.slow
def test_same_inputs_same_choice(tmp_path):
    """One thread, a deterministic order and tie-break: two runs choose and rank alike."""
    outs = []
    for i in range(2):
        out = tmp_path / f"run{i}"
        r = subprocess.run([sys.executable, "-B", "main_cli.py", "--target", TARGET, "--layer",
                            "128,128,28,28,3,3", "--board", "alveo-u55c", "--param",
                            "groups=3,4,6", "--param", "block_W=16,24", "--param", "cols=8,16", "--param",
                            "grp_lut_adders=0", "--out", str(out), "-q"],
                           cwd=FF_DIR, capture_output=True, text=True, timeout=900)
        assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
        choice = json.loads((out / "ff_choice.json").read_text())
        choice["factorflow"].pop("command")
        outs.append((choice, (out / "ranking.json").read_text()))
    assert outs[0] == outs[1]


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

