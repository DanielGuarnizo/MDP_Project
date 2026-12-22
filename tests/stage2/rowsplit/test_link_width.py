"""The grp -> drain link width (link_bits, user decision 2026-12-15): FactorFlow's knob, built by
stage 2 end to end, and the SLR floorplan FactorFlow prices every point with.

    python -m pytest tests/stage2/rowsplit/test_link_width.py

link_bits = 0 is every earlier build: one 32 x W-bit beat a block on each of the G x cols
all-to-all grp -> drain links. link_bits = L (128) sends the block as NWB = 32W/L words of L bits,
word q = the sums of positions q*L/32 .., stored by the grp in q order (gen_grp --link) and read
by the SHIPPED drain C at W' = L/32 positions a beat (gen_drain --w L/32 --skip NWB, no new C), so
the arithmetic and its order do not change and neither do the host buffers or the golden.

What is pinned: link 0 regenerates the shipped C (and L = 32 x W is the same as 0); the narrow C
has the shape whose cycles and correctness were measured (module tests, composed fixtures); the
spec, the choice and stage 2 agree on the link, and a spec whose two ends disagree is a named
refusal; FactorFlow prices the link's cycles and resources as measured; floorplan.py's counted
search scores exactly what evaluate() scores for the instance assignment it stands for, and the
routing evidence puts the failed g8c8m2l2 outside the routed envelope and the routed 4 x 8
designs inside it.
"""
import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
DATA = pathlib.Path(__file__).resolve().parent / "data"
sys.path.insert(0, str(RS))
sys.path.insert(0, str(ROOT / "src"))
import floorplan  # noqa: E402
import stage2  # noqa: E402
import translate  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
L128 = dict(M=128, C=128, P=28, Q=28, R=3, S=3)
R1P = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0)
BOARD = T.board("alveo-u55c")


def gen(tmp_path, script, args, name):
    out = tmp_path / name
    r = subprocess.run([sys.executable, str(RS / script), *map(str, args), "--out", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-800:]
    return out


def spec_of(wl=R1, **kw):
    p = dict(R1P, **kw)
    assert T.legal(p, wl) is None, T.legal(p, wl)
    return json.loads(json.dumps(T.build_spec(p, wl, BOARD)))


GRP = ["--cg", 2, "--npos", 64, "--npass", 4, "--wpack", 16, "--vread", "--u2"]
# sha256 of /scratch/dguarnizo/polar_narrow/exp/u_dg8w4/conv.c, the narrow drain module test
# measured 128/128 exact (2,063 cycles) and synthesised OOC (5,481 LUT), 2026-12-15
U_DG8W4_SHA256 = "19245a180265d5782cafbab1c9aa48ce8aee9f2e4d1e56b57503b28358bf9a70"
DRAIN = ["--npos", 64, "--nchunk", 9, "--nmb", 2, "--nin", 4, "--w", 16, "--unswitch", "--wideacc",
         "--accw", 8, "--adders", 8, "--skip", 1]


# ------------------------------------------------------------------ the generators
@pytest.mark.parametrize("script,args", [("gen_grp.py", GRP)])
def test_a_link_of_one_beat_a_block_is_the_shipped_c(tmp_path, script, args):
    """--link 0 and --link 32W emit the C (and module test) of no --link, byte for byte."""
    ref = gen(tmp_path, script, args, "ref")
    for lb in (0, 512):
        out = gen(tmp_path, script, args + ["--link", lb], f"l{lb}")
        for f in ("conv.c", "tb.c"):
            assert (out / f).read_bytes() == (ref / f).read_bytes(), (lb, f)


def test_the_grp_stores_the_block_as_words_in_order(tmp_path):
    c = (gen(tmp_path, "gen_grp.py", GRP + ["--link", 128], "g") / "conv.c").read_text()
    assert "typedef unsigned _BitInt(128) lbeat_t;" in c and "lbeat_t *o0, lbeat_t *o1)" in c
    assert "volatile lbeat_t" not in c                   # volatile orders every port's stores
    for col in (0, 1):
        stores = [ln.strip() for ln in c.splitlines() if ln.strip().startswith(f"o{col}[")]
        assert len(stores) == 4                          # NWB = 512/128 plain stores, q order
        for q, s in enumerate(stores):
            assert s.startswith(f"o{col}[(ps * NB + blk) * 4 + {q}] = (lbeat_t)S{col}_{4 * q} |")
            assert f"((lbeat_t)S{col}_{4 * q + 3} << 96)" in s
    assert "for (int k" not in c                         # no loop: a shift register in one FAILED


def test_the_drain_reads_a_word_as_a_beat_of_l_over_32_positions():
    """A narrow link's drain is the shipped drain C at --w L/32, --accw gcd(L/32, 8), --skip NWB
    (the zero block's words): no --link, no word loop (the word-array form cost 24,728 LUT)."""
    s = spec_of(link_bits=128)
    a = translate.plan(s)
    d = a["generators"]["drain"]
    assert "--link" not in d and "--stream_last" not in d
    assert d[d.index("--w") + 1] == 4 and d[d.index("--accw") + 1] == "4" and d[d.index("--skip") + 1] == "4"
    w = translate.plan(spec_of())["generators"]["drain"]
    assert w[w.index("--w") + 1] == 16 and w[w.index("--accw") + 1] == "8" and w[w.index("--skip") + 1] == "1"


def test_the_narrow_drain_c_is_the_module_test_that_was_measured(tmp_path):
    """Byte for byte the C of the module test measured bit-exact (exp/u_dg8w4: 2,063 cycles,
    5,481 LUT), checked against a hash so the test needs no scratch file."""
    import hashlib
    out = gen(tmp_path, "gen_drain.py", ["--nin", 8, "--w", 4, "--npos", 64, "--nchunk", 9, "--nmb", 2,
                                         "--skip", 4, "--wideacc", "--unswitch", "--accw", 4, "--adders", 8], "d")
    c = (out / "conv.c").read_text()
    assert "void top_level(ib_t *s0, ib_t *s1, ib_t *s2, ib_t *s3, ib_t *s4, ib_t *s5, ib_t *s6, ib_t *s7, obeat_t *sout)" in c
    assert "typedef unsigned _BitInt(128) ib_t;" in c and "for (int q" not in c
    assert hashlib.sha256(c.encode()).hexdigest() == U_DG8W4_SHA256


@pytest.mark.parametrize("bad", [96, 1024, 48])
def test_a_link_that_is_not_whole_floats_dividing_the_block_is_refused(tmp_path, bad):
    r = subprocess.run([sys.executable, str(RS / "gen_grp.py"), *map(str, GRP), "--link", str(bad),
                        "--out", str(tmp_path / "x")], capture_output=True, text=True)
    assert r.returncode != 0 and "--link" in r.stderr


# ------------------------------------------------------------------ the spec and stage 2
def test_the_spec_describes_the_narrow_link():
    s = spec_of(link_bits=128)
    mods = {m["kind"]: m for m in s["modules"]}
    assert {f["width_bits"] for f in s["fifos"] if f["from"].startswith("grp")} == {128}
    assert mods["grp"]["params"]["output_beat_bits"] == mods["drain"]["params"]["input_beat_bits"] == 128
    assert mods["grp"]["params"]["output_beats_per_block"] == mods["drain"]["params"]["input_beats_per_block"] == 4
    assert mods["drain"]["params"]["W"] == 4 and mods["drain"]["params"]["skip_beats"] == 4
    assert mods["drain"]["loops"]["main"][2] == {"var": "k", "bound": 4 * 4}
    assert s["point"]["params"]["link_bits"] == 128 and s["point"]["key"].endswith("/link128")
    w = spec_of()
    assert {f["width_bits"] for f in w["fifos"] if f["from"].startswith("grp")} == {512}
    assert {m["kind"]: m for m in w["modules"]}["drain"]["params"]["W"] == 16
    assert w["host_buffers"] == s["host_buffers"]          # the host and the golden do not move


def test_the_translation_and_the_choice_build_the_same_link():
    s = spec_of(link_bits=128)
    a = translate.plan(s)
    translate.check_spec(s, a["params"])
    assert a["params"]["link_bits"] == 128
    assert a["generators"]["grp"][-2:] == ["--link", 128] and "--link" not in a["generators"]["drain"]
    choice = {"schema": "ff-choice/1", "workload": s["workload"], "precision": "fp32", "board": "alveo-u55c",
              "family": T.NAME, "params": a["params"],
              "derived": {"drain_adders": a["derived"]["drain_adders"]}}
    stage2.validate(choice)
    b = stage2.plan(choice)
    for k in ("generators", "bambu", "topology", "modules"):
        assert a[k] == b[k], k
    assert b["derived"]["grp_drain_link_bits"] == 128


@pytest.mark.parametrize("edit,why", [
    (lambda s: s["modules"][1]["params"].update(output_beat_bits=256), "one link width"),
    (lambda s: [m["params"].update(output_beat_bits=256) for m in s["modules"] if m["kind"] == "grp"]
     and [m["params"].update(input_beat_bits=256) for m in s["modules"] if m["kind"] == "drain"], "beats_per_block"),
])
def test_a_spec_whose_link_ends_disagree_is_refused_by_name(edit, why):
    s = spec_of(link_bits=128)
    assert s["modules"][1]["kind"] == "grp"
    edit(s)
    with pytest.raises(translate.Refused, match=why):
        translate.plan(s)


def test_stage2_builds_the_narrow_link_and_reads_it_back(tmp_path):
    f = tmp_path / "a.json"
    f.write_text(json.dumps(spec_of(link_bits=128)))
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--arch", str(f), "--out", str(tmp_path / "s2")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-1500:]
    assert "loop nests of 6 module files equal the spec's" in r.stdout
    assert "FIFO links: every port linked once, widths from the C" in r.stdout


def test_stage2_refuses_a_choice_link_no_template_builds():
    s = spec_of(link_bits=128)
    a = translate.plan(s)
    for bad in (100, 512, 64 * 32):
        c = {"schema": "ff-choice/1", "workload": s["workload"], "precision": "fp32", "board": "alveo-u55c",
             "family": T.NAME, "params": dict(a["params"], link_bits=bad)}
        with pytest.raises(ValueError, match="link_bits"):
            stage2.validate(c)


# ------------------------------------------------------------------ FactorFlow's price of the link
def test_factorflow_prices_the_links_cycles_as_measured():
    w, n = T.core(dict(R1P), L128), T.core(dict(R1P, link_bits=128), L128)
    assert n["link_words"] == 4 and w["link_words"] == 1
    assert n["grp_pass"] - w["grp_pass"] == pytest.approx(w["blocks"] * 3 * T.GRP_LINK_WORD_CYCLES)
    assert n["drain_pop"] == pytest.approx(w["blocks"] * (T.DRAIN_LINK_CYCLES_A + 4 * T.DRAIN_LINK_CYCLES_B))
    assert n["drain_adders"] >= w["drain_adders"]
    # at 8 groups the 128-bit drain's word period limits the pass (DRAIN_WORD_*, the composed g8
    # fixture): the pass is its words x the period, and no adder count shortens it
    g8 = dict(T.FP_ANCHOR)
    g8n = T.core(dict(g8, link_bits=128), L128)
    assert g8n["drain_pass"] == pytest.approx(g8n["blocks"] * 4 * T.DRAIN_WORD_CYCLES_G8[128])
    assert g8n["pass_t"] == g8n["drain_pass"] > g8n["grp_pass"] + g8n["c_wl"]
    assert g8n["drain_adders"] >= T.core(g8, L128)["drain_adders"]


def test_factorflow_prices_the_narrow_fifos_and_logic():
    """LUT: the G x cols FIFOs 384 bits narrower, the measured grp link logic, the drain priced at
    its own 4-position beat, and the drain adders the extra beats cost (vendor 237 LUT, 2 DSP)."""
    w, n = T.resources(dict(R1P), L128), T.resources(dict(R1P, link_bits=128), L128)
    G, cols = 4, 8
    da = T.core(dict(R1P, link_bits=128), L128)["drain_adders"] - T.core(dict(R1P), L128)["drain_adders"]
    lut = (-T.FIFO_LUTRAM_PER_BIT * (512 - 128) * G * cols + G * cols * T.GRP_LINK_LUT_PER_COL
           - cols * T.DRAIN_LUT_B * G * (16 - 4) + cols * da * T.OPERATORS["vendor"]["add"][0])
    assert n["lut"] - w["lut"] == pytest.approx(lut, abs=2)
    assert n["dsp"] - w["dsp"] == cols * da * T.OPERATORS["vendor"]["add"][1]


def test_link_is_a_point_parameter_with_its_own_legality():
    assert T.params(R1)["link_bits"] == [0, 128, 160]          # 160: the linear layout only (LINK_RUN)
    assert "linear" in T.legal(dict(R1P, link_bits=160, block_W=40), dict(R1, P=10))
    assert T.legal(dict(R1P, link_bits=128), R1) is None
    assert "link_bits" in T.legal(dict(R1P, link_bits=96), R1)
    assert "2024.10" in T.legal(dict(R1P, link_bits=128, release="2026.11"), R1)
    assert "stream_last" in T.legal(dict(R1P, link_bits=128, stream_last=True), R1)
    assert T.legal(dict(R1P, stream_last=True), R1) is None
    assert T.key(dict(R1P, link_bits=128)).endswith("/link128") and "link" not in T.key(dict(R1P))


# ------------------------------------------------------------------ the floorplan FactorFlow prices
@pytest.mark.parametrize("name", ["r1", "s2n1", "s128"])
def test_the_counted_search_scores_what_evaluate_scores(tmp_path, name):
    """RowSplitPrice's cost of its best state = floorplan.evaluate() of the instance assignment that
    state stands for, on the real ff_arch.json (same links, FIFOs, AXI wires, sizes)."""
    (tmp_path / "ff_arch.json").write_text((DATA / f"{name}_ff_arch.json").read_text())
    kind, links, axi, size, _, _ = floorplan.load(tmp_path, None)
    a = json.loads((DATA / f"{name}_ff_arch.json").read_text())
    n = lambda k: sum(1 for v in kind.values() if v == k)
    sizes = {kind[i]: size[i] for i in kind}      # the sizes load() gives (FactorFlow's own, 2026-12-17)
    link = next(f["width_bits"] for f in a["fifos"] if f["from"].startswith("grp"))
    P = floorplan.RowSplitPrice(n("grp"), n("drain"), n("wfeed"),
                                sum(1 for b in a["axi"] if b["instance"] == "afeed0"), link, sizes)
    r = P.best()
    assert not r["bound"]
    bnd, _, fill = floorplan.evaluate(P.expand(r["state"]), list(kind), links, axi, size)
    assert bnd == r["sll"]
    assert [round(f, 4) for f in fill] == r["fill"]


def test_the_failed_build_is_outside_the_envelope_and_the_routed_ones_inside():
    S = {k: floorplan.SIZES_2410[k] for k in T.FP_KINDS}
    g8 = floorplan.RowSplitPrice(8, 8, 1, 2, 512, S).best()       # g8c8m2l2: did not route, twice
    assert not g8["inside"] and g8["pressure"] > 1.3              # whole-design basis (2026-12-22): 1.395
    s2 = floorplan.RowSplitPrice(4, 8, 1, 2, 512, S).best()       # rso / s2n1: routed at 100 MHz
    assert s2["inside"]
    n = floorplan.RowSplitPrice(8, 8, 1, 2, 128, S).best()        # the same 8 x 8 at 128-bit links
    # the kernel's SLLs plus the platform's on each boundary (whole-design basis, 2026-12-22); the kernel's
    # alone were [10_636, 9_834] on the kernel-only basis (= floorplan.py's local search, FF_NOTE what-if)
    assert all(v > p_ for v, p_ in zip(n["sll"], floorplan.PLATFORM_SLL))


def test_factorflows_floorplan_sizes_are_the_measured_ones_at_the_failed_build():
    s = T.floorplan_sizes(T.FP_ANCHOR, T.FP_ANCHOR_LAYER)
    for k in T.FP_KINDS:
        assert s[k] == pytest.approx(floorplan.SIZES_2410[k])


def test_routing_evidence_follows_the_floorplan():
    ev = T.evidence(T.FP_ANCHOR, T.FP_ANCHOR_LAYER)
    assert ev["routing"] == "failed"
    assert "g8c8m2l2" in T.evidence_basis(T.FP_ANCHOR, T.FP_ANCHOR_LAYER)["routing"]
    rso = dict(R1P, stream_last=True)
    assert T.evidence(rso, dict(M=64, C=64, P=56, Q=56, R=3, S=3))["routing"] == "measured"
    assert T.evidence(rso, L128)["routing"] == "measured"
    # g8c8n128 as BUILT (dRP6, routed, 1.384x AutoSA on the card): p_w 2, wline 1 -- it defines the LUT and SLL
    # envelope as FactorFlow prices it (pressure 1.0). The p_w 1 / wline 4 variant was never built and is outside
    # on the whole-design basis (SLL 16,096, SLR1 DSP 0.525; 2026-12-22).
    g8n = dict(T.FP_ANCHOR, link_bits=128, stream_last=False, p_w=2, wline=1)
    assert T.evidence(g8n, T.FP_ANCHOR_LAYER)["routing"] != "failed"
    assert T.evidence(dict(g8n, p_w=1, wline=4), T.FP_ANCHOR_LAYER)["routing"] == "failed"
    sp = spec_of(link_bits=128)
    assert sp["predicted"]["floorplan"]["inside_envelope"] is True
