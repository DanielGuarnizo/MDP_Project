"""Stage 2 of the row-split family: THE CONTRACT (ff_choice.json) -> C, host buffers, topology.

These run the generators and numpy only (seconds). The composed RTL fixtures that prove the
generated kernels bit-exact on Bambu 2024.10 (the flow's release) and 2026.11 are run by hand with run_fixture.sh (minutes to
tens of minutes); their results are recorded at the bottom of this file's docstring when run:

  R1 64,64,8,8,3,3   4 groups x 9 pairs, cols 8   (the regression)   /scratch/dguarnizo/polar_a/s2/r1
  R2 16,32,8,8,3,3   6 groups x 3 pairs, cols 8   (taps on rows)     /scratch/dguarnizo/polar_a/s2/r2
  R3 32,64,8,8,3,3   3 groups x 12 pairs, cols 16 (chunks shared)    /scratch/dguarnizo/polar_a/s2/r3
  (2026-11-13, Bambu 2026.11, Verilator 4.038, memory latency 21 cycles, seed 3)
  R1  PASS  4,096 / 4,096 outputs exact, 57,983 cycles  (= the 2026.11 regression b2611/r17s, 57,983)
  R2  PASS  1,024 / 1,024 outputs exact,  7,587 cycles  (pe = bambu; 8 drain adders, FactorFlow's)
  R3  PASS  2,048 / 2,048 outputs exact, 32,556 cycles  (1 master per afeed, stream_last, 8 adders)
  (2026-11-18, Bambu 2024.10, from FactorFlow's ff_arch.json: /scratch/dguarnizo/polar_e/fx)
  R1  PASS  4,096 / 4,096, 57,934 cycles (= ffsim64/r17s)   R2  PASS  1,024 / 1,024, 7,406 (85 MHz point)
  R3  PASS  2,048 / 2,048, 37,832 (FactorFlow's per-dimension split, not the hand pairs above)
  The inputs are hand-written from THE CONTRACT (polar_a/s2/choices/write_choices.py); FactorFlow's
  own ff_choice.json for the same points (polar_a/s2/ffcheck/rN) has identical params and makes
  stage 2 write identical C, host buffers, Bambu flags and topology. Only 301 / 1,024 (R2) and
  516 / 2,048 (R3) golden words equal the correctly rounded exact sum, so the PASS pins the order.

What is pinned here, each by running it:
  1. the 64-channel 8x8 layer's choice regenerates the C of every module byte-identical to the
     regression built and simulated on Bambu 2026.11 (ffsim64/r17s/s2), and its 20 host
     buffers + golden byte-identical, from ff_choice.json AND from the legacy mapping.json;
  2. the golden is THE CONTRACT's order, checked against an independent scalar evaluation;
  3. the drain's C tree and the golden's tree are the same carry-up tree for every G;
  4. the host layout and the afeed's addressing agree on every pass of an irregular group
     (the BASE table read back against the input tensor);
  5. the topology (instances, links, AXI bundles) follows the choice; variants are shared;
  6. a choice the generators cannot build is a named refusal (exit 2), never a guess;
  7. FactorFlow's own ff_choice.json (its CLI, params pinned) builds the same kernel as the
     hand-written one, and its extension derived.drain_adders is what Bambu is given.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import pathlib
import re
import subprocess
import sys

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
REF_R17S = pathlib.Path("/scratch/dguarnizo/ffsim64/r17s")     # the 2024.10 regression's stage 2 (57,934 cyc)
MODULES6 = ("afeed", "grp", "drain", "wfeed", "merge", "writer")


def _load(name, path):
    sys.path.insert(0, str(RS))
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


s2 = _load("rowsplit_stage2", RS / "stage2.py")
hd = _load("rowsplit_host_data", RS / "host_data.py")


def wl(M, C, P, Q, R, S):
    return {"M": M, "C": C, "P": P, "Q": Q, "R": R, "S": S, "N": 1,
            "Pstride": 1, "Qstride": 1, "Rdilation": 1, "Sdilation": 1}


def chunk_major_contiguous(C, R, S, G):
    pairs = [[c, r, s] for c in range(C // 16) for r in range(R) for s in range(S)]
    n = len(pairs) // G
    return [pairs[g * n:(g + 1) * n] for g in range(G)]


def choice(w, cols, gp, W=16, line=1, wline=1, masters=2, stream_last=False, pe="vendor"):
    n_mb, ppg = w["M"] // cols, len(gp[0])
    return {"schema": "ff-choice/1", "workload": w, "precision": "fp32", "board": "alveo-u55c",
            "family": "row-split-pipe",
            "params": {"cols": cols, "groups": len(gp), "group_pairs": gp, "block_W": W,
                       "line": line, "wline": wline, "masters_per_afeed": masters, "p_w": 1,
                       "stream_last": stream_last, "pe": pe},
            "derived": {"n_pos": w["P"] * w["Q"], "n_mb": n_mb, "pairs_per_group": ppg,
                        "n_pass": n_mb * ppg, "bundles": len(gp) * masters + 2}}


R1 = choice(wl(64, 64, 8, 8, 3, 3), 8, [[[g, r, s] for r in range(3) for s in range(3)] for g in range(4)])
R2 = choice(wl(16, 32, 8, 8, 3, 3), 8, chunk_major_contiguous(32, 3, 3, 6), pe="bambu")
R3 = choice(wl(32, 64, 8, 8, 3, 3), 16, chunk_major_contiguous(64, 3, 3, 3), masters=1, stream_last=True)
# R3 as FactorFlow writes it since 2026-11-14: its groups split the reduction per dimension
# (SARows R:3), so group g holds tap row g of every chunk, 4 chunks x 3 s per pass list; the
# contiguous split above (chunks cut across groups) is not a per-dimension tiling and FF no
# longer chooses it. Stage 2 still builds both.
R3_FF = choice(wl(32, 64, 8, 8, 3, 3), 16, [[[c, g, s] for c in range(4) for s in range(3)] for g in range(3)],
               masters=1, stream_last=True)


def run_stage2(tmp_path, ch, name="c"):
    f = tmp_path / f"{name}.json"
    f.write_text(json.dumps(ch))
    out = tmp_path / name
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--choice", str(f), "--out", str(out)],
                       capture_output=True, text=True)
    return r, out


# ------------------------------------------------------------------ 1. the regression
@pytest.mark.skipif(not (REF_R17S / "s2" / "v_grp" / "conv.c").exists(), reason="r17s reference not on this machine")
def test_r1_choice_regenerates_the_2410_regression_byte_for_byte(tmp_path):
    r, out = run_stage2(tmp_path, R1)
    assert r.returncode == 0, r.stdout + r.stderr
    for m in MODULES6:
        assert (out / f"v_{m}" / "conv.c").read_bytes() == (REF_R17S / "s2" / f"v_{m}" / "conv.c").read_bytes(), m
    ref = REF_R17S / "s2" / "input_data"
    files = sorted(p.name for p in ref.iterdir())
    assert len(files) == 21
    for n in files:
        assert (out / "input_data" / n).read_bytes() == (ref / n).read_bytes(), n


@pytest.mark.skipif(not (REF_R17S / "s1" / "mapping.json").exists(), reason="r17s reference not on this machine")
def test_legacy_mapping_json_still_builds_and_equals_the_contract_form(tmp_path):
    out = tmp_path / "legacy"
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--stage1", str(REF_R17S / "s1"), "--out", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    rec = json.loads((out / "stage2.json").read_text())
    assert rec["source_kind"] == "mapping"
    assert rec["params"]["group_pairs"] == R1["params"]["group_pairs"]
    for m in MODULES6:
        assert (out / f"v_{m}" / "conv.c").read_bytes() == (REF_R17S / "s2" / f"v_{m}" / "conv.c").read_bytes(), m


RSL_S1, RSL_C = pathlib.Path("/scratch/dguarnizo/s1runs/stage1_rsl"), pathlib.Path("/scratch/dguarnizo/rslsrc")
RSN_S1, RSP80 = pathlib.Path("/scratch/dguarnizo/s1runs/stage1_rsn"), pathlib.Path("/scratch/dguarnizo/REF_rsp80")


@pytest.mark.skipif(not (RSL_S1 / "mapping.json").exists() or not (RSP80 / "2_c_sources").exists(),
                    reason="rsl / rsp80 references not on this machine")
def test_the_board_designs_regenerate_from_their_stage1_mappings(tmp_path):
    """rsl (line-2 loader) and rsp80 = rsn's C, the 64-channel 56x56 bitstreams that ran on the
    card, from their legacy stage-1 mappings: six modules each, and rsp80's 20 shipped buffers."""
    for s1, name in ((RSL_S1, "rsl"), (RSN_S1, "rsn")):
        r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--stage1", str(s1), "--out", str(tmp_path / name)],
                           capture_output=True, text=True)
        assert r.returncode == 0, r.stdout + r.stderr
    for m in MODULES6:
        assert (tmp_path / "rsl" / f"v_{m}" / "conv.c").read_bytes() == (RSL_C / f"v_{m}" / "conv.c").read_bytes(), m
        assert (tmp_path / "rsn" / f"v_{m}" / "conv.c").read_bytes() == (RSP80 / "2_c_sources" / f"{m}.c").read_bytes(), m
    shipped = RSP80 / "0_deploy_dir" / "input_data"
    bins = sorted(shipped.glob("*.bin"))
    assert len(bins) == 20
    for f in bins:
        assert (tmp_path / "rsn" / "input_data" / f.name).read_bytes() == f.read_bytes(), f.name


def test_r1_bambu_flags_are_the_2410_regression_flags():
    """The flags stage 2 records for R1 = the ones the 2024.10 regression ran with
    (ffsim64/r17s/s2/stage2.json, byte for byte; 2026.11 renames only the device)."""
    p = s2.plan(R1)
    if (REF_R17S / "s2" / "stage2.json").exists():
        assert p["bambu"] == json.loads((REF_R17S / "s2" / "stage2.json").read_text())["bambu"]
    assert p["bambu_release"] == "2024.10"
    assert p["bambu"]["grp"].endswith("--pipelining=__float -C=__float_mule8m23b_127nih=128,__float_adde8m23b_127nih=128")
    assert p["bambu"]["drain"].endswith("--pipelining=__float -C=__float_adde8m23b_127nih=8")
    for f in p["bambu"].values():
        assert "--device-name=xcu55c-2Lfsvh2892-VVD " in f
    p11 = s2.plan(dict(R1, params=dict(R1["params"], release="2026.11")))
    assert p11["bambu_release"] == "2026.11"
    for f in p11["bambu"].values():
        assert "--device-name=xcu55c-2Lfsvh2892 " in f and "-VVD" not in f
    assert p["modules"] == ["afeed", "drain", "grp", "merge", "wfeed", "writer"]
    assert p["splice"] == {"grp": 2, "drain": 1}


# ------------------------------------------------------------------ 2. the golden's order
def _scalar_contract(x, w, cols, gp):
    """THE CONTRACT, one output at a time with float32 scalars: lane tree, group tree with the
    odd element carried up, passes accumulated in order. Independent of host_data's code."""
    C, H, Wd = x.shape
    M, _, R, S = w.shape
    P, Q = H - R + 1, Wd - S + 1
    f = np.float32

    def tr(v):
        v = list(v)
        while len(v) > 1:
            nxt = [f(v[i] + v[i + 1]) for i in range(0, len(v) - 1, 2)]
            if len(v) % 2:
                nxt.append(v[-1])
            v = nxt
        return v[0]
    out = np.zeros((M, P, Q), np.float32)
    for m in range(M):
        for p in range(P):
            for q in range(Q):
                acc = None
                for j in range(len(gp[0])):
                    parts = [tr([f(x[16 * c + i, p + r, q + s] * w[m, 16 * c + i, r, s]) for i in range(16)])
                             for c, r, s in (gp[g][j] for g in range(len(gp)))]
                    v = tr(parts)
                    acc = v if acc is None else f(acc + v)
                out[m, p, q] = acc
    return out


@pytest.mark.parametrize("gp_name,G", [("chunk-major", 6), ("chunk-major", 3), ("chunk-major", 9), ("scattered", 6)])
def test_golden_is_the_contract_order(gp_name, G):
    M, C, P, Q, R, S, cols = 8, 32, 3, 2, 3, 3, 8
    gp = chunk_major_contiguous(C, R, S, G)
    if gp_name == "scattered":          # pairs dealt round-robin: every group touches both chunks
        flat = [[c, r, s] for c in range(C // 16) for r in range(R) for s in range(S)]
        gp = [flat[g::G] for g in range(G)]
    rng = np.random.default_rng(7)
    x = rng.uniform(-1, 1, (C, P + R - 1, Q + S - 1)).astype(np.float32)
    w = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
    got = hd.reference(x, w, cols, group_pairs=gp)
    assert got.tobytes() == _scalar_contract(x, w, cols, gp).tobytes()
    # and it is the convolution (fp64 reference), to fp32 rounding
    d = np.zeros((M, P, Q))
    for r in range(R):
        for s in range(S):
            d += np.einsum("chw,mc->mhw", x[:, r:r + P, s:s + Q].astype(np.float64), w[:, :, r, s].astype(np.float64))
    assert np.max(np.abs(got - d)) < 1e-4


def test_the_order_is_observable():
    """A different group order gives different bits on this data, so the bit-exact fixture
    really tests THE CONTRACT's order (not merely the arithmetic)."""
    M, C, P, Q, R, S, cols = 8, 32, 3, 2, 3, 3, 8
    gp = chunk_major_contiguous(C, R, S, 6)
    rng = np.random.default_rng(7)
    x = rng.uniform(-1, 1, (C, P + R - 1, Q + S - 1)).astype(np.float32)
    w = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
    a = hd.reference(x, w, cols, group_pairs=gp)
    b = hd.reference(x, w, cols, group_pairs=gp[::-1])
    assert a.tobytes() != b.tobytes()


# ------------------------------------------------------------------ 3. one tree, two places
def _contract_tree_str(names):
    v = list(names)
    while len(v) > 1:
        v = [f"({v[i]} + {v[i+1]})" for i in range(0, len(v) - 1, 2)] + ([v[-1]] if len(v) % 2 else [])
    return v[0]


@pytest.mark.parametrize("G", [1, 2, 3, 4, 5, 6, 7, 8, 9, 12])
def test_drain_c_tree_is_the_contract_tree(tmp_path, G):
    out = tmp_path / f"d{G}"
    subprocess.run([sys.executable, str(RS / "gen_drain.py"), "--npos", "64", "--nchunk", "3", "--nmb", "2",
                    "--nin", str(G), "--w", "16", "--unswitch", "--wideacc", "--accw", "8", "--adders", "8",
                    "--skip", "1", "--out", str(out)], check=True, capture_output=True)
    line = next(l for l in (out / "conv.c").read_text().splitlines() if "float v0 = " in l)
    assert line.strip() == f"float v0 = {_contract_tree_str([f'x{i}_0' for i in range(G)])};"
    # and host_data's tree adds in that same order (a 3-input case on values where order shows)
    if G == 3:
        a, b, c = np.float32(1e8), np.float32(-1e8), np.float32(1.0)
        assert hd.tree([a, b, c]) == np.float32(np.float32(a + b) + c) == np.float32(1.0)


# ------------------------------------------------------------------ 4. host layout <-> afeed
@pytest.mark.parametrize("ch,g", [(R3, 0), (R3, 1), (R3, 2), (R2, 4)])
def test_afeed_addressing_reads_the_host_layout(tmp_path, ch, g):
    """Read every pass of group g the way the generated afeed does -- buf[BASE[j] + p*WD + q],
    buf = the raw beats the host writes for that afeed's masters -- and compare with the input
    tensor at the pair's tap."""
    wl_, pr = ch["workload"], ch["params"]
    M, C, P, Q, R, S = (wl_[k] for k in ("M", "C", "P", "Q", "R", "S"))
    H, WD = P + R - 1, Q + S - 1
    rng = np.random.default_rng(1)
    x = rng.uniform(-1, 1, (C, H, WD)).astype(np.float32)
    w = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
    bufs, _, _ = hd.buffers(x, w, pr["cols"], group_pairs=pr["group_pairs"], masters=pr["masters_per_afeed"])
    ms = pr["masters_per_afeed"]
    per = [np.frombuffer(bufs[f"dram_{ms * g + i}"], "<f4").reshape(-1, 16) for i in range(ms)]
    buf = np.zeros((sum(len(b) for b in per), 16), np.float32)
    for i in range(ms):
        buf[i::ms] = per[i]                                  # beat b on master b % M at b // M
    p = s2.plan(ch)
    v = p["derived"]["afeed_variant_of_group"][g]
    name = "afeed" if p["derived"]["afeed_variants"] == 1 else f"afeed{v}"
    out = tmp_path / "af"
    subprocess.run([sys.executable, str(RS / "gen_afeed.py"), *map(str, p["generators"][name]), "--out", str(out)],
                   check=True, capture_output=True)
    src = (out / "conv.c").read_text()
    base = [int(b) for b in re.search(r"BASE\[NPG\] = \{([^}]*)\}", src).group(1).split(",")]
    gp = pr["group_pairs"][g]
    assert len(base) == len(gp)
    for j, (c, r, s) in enumerate(gp):
        for pp in range(P):
            for q in range(Q):
                assert np.array_equal(buf[base[j] + pp * WD + q], x[16 * c:16 * c + 16, pp + r, q + s]), (j, pp, q)


def test_regular_lists_keep_the_shipped_loop_nest_and_others_get_the_table(tmp_path):
    p1, p3 = s2.plan(R1), s2.plan(R3)
    for p, name, table in ((p1, "afeed", False), (p3, "afeed0", True)):
        out = tmp_path / name
        subprocess.run([sys.executable, str(RS / "gen_afeed.py"), *map(str, p["generators"][name]), "--out", str(out)],
                       check=True, capture_output=True)
        assert ("static const int BASE[NPG]" in (out / "conv.c").read_text()) == table


def test_weights_are_pass_major_in_the_pair_order():
    wl_, pr = R3["workload"], R3["params"]
    M, C, P, Q, R, S = (wl_[k] for k in ("M", "C", "P", "Q", "R", "S"))
    rng = np.random.default_rng(2)
    x = rng.uniform(-1, 1, (C, P + R - 1, Q + S - 1)).astype(np.float32)
    w = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
    bufs, _, _ = hd.buffers(x, w, pr["cols"], group_pairs=pr["group_pairs"], masters=1)
    G, cols, gp = pr["groups"], pr["cols"], pr["group_pairs"]
    wq = np.frombuffer(bufs[f"dram_{G}"], "<f4").reshape(-1, 16)
    ppg = len(gp[0])
    for mb in range(M // cols):
        for j in range(ppg):
            for g in range(G):
                c_, r, s = gp[g][j]
                for c in range(cols):
                    assert np.array_equal(wq[((mb * ppg + j) * G + g) * cols + c], w[mb * cols + c, 16 * c_:16 * c_ + 16, r, s])


# ------------------------------------------------------------------ 5. topology
@pytest.mark.parametrize("ch", [R1, R2, R3], ids=["R1", "R2", "R3"])
def test_topology_follows_the_choice(ch):
    p = s2.plan(ch)
    pr, t = ch["params"], p["topology"]
    G, cols, ms = pr["groups"], pr["cols"], pr["masters_per_afeed"]
    names = [i for i, _ in t["instances"]]
    assert names[:G] == [f"afeed{g}" for g in range(G)] and names[G:G + 3] == ["wfeed", "writer", "merge"]
    assert sorted(names) == sorted([f"afeed{g}" for g in range(G)] + [f"grp{g}" for g in range(G)]
                                   + [f"drain{c}" for c in range(cols)] + ["wfeed", "writer", "merge"])
    links = {tuple(l) for l in t["links"]}
    assert len(links) == len(t["links"]) == 2 * G + G * cols + cols + 1
    for g in range(G):
        assert (f"afeed{g}.o", f"grp{g}.a") in links and (f"wfeed.o{g}", f"grp{g}.w") in links
        for c in range(cols):
            assert (f"grp{g}.o{c}", f"drain{c}.s{g}") in links
    assert len(t["bundles"]) == G * ms + 2 == ch["derived"]["bundles"] and t["output_bundle"] == G * ms + 1
    # every instance's module directory is one stage 2 writes and records Bambu flags for
    assert {d[2:] for _, d in t["instances"]} == set(p["modules"]) == set(p["bambu"])


def test_groups_with_the_same_slot_table_share_one_module():
    p2 = s2.plan(R2)
    assert p2["derived"]["afeed_variants"] == 3
    assert p2["derived"]["afeed_variant_of_group"] == [0, 1, 2, 0, 1, 2]
    assert [d for i, d in p2["topology"]["instances"] if i.startswith("afeed")] == \
        ["v_afeed0", "v_afeed1", "v_afeed2", "v_afeed0", "v_afeed1", "v_afeed2"]
    assert s2.plan(R3)["derived"]["afeed_chunks_of_group"] == [[0, 1], [1, 2], [2, 3]]


def test_drain_adders_are_factorflows_when_the_file_gives_them(tmp_path):
    # a legacy choice (no derived.drain_adders): twice ceil(W*G/(W+3)), 8 at the shipped G=4 W16
    assert [s2.drain_adders(c) for c in (R1, R2, R3)] == [8, 12, 6]
    assert s2.plan(R1)["bambu"]["drain"].endswith("-C=__float_adde8m23b_127nih=8")
    # THE CONTRACT's extension (FactorFlow, ff_agent_result.json): built as given ...
    ch = copy.deepcopy(R3)
    ch["derived"].update(drain_adders=8, chunks_per_group=2)
    assert s2.validate(ch) == [] and s2.plan(ch)["derived"]["drain_adders"] == 8
    assert s2.plan(ch)["bambu"]["drain"].endswith("-C=__float_adde8m23b_127nih=8")
    # ... with a note when it is below what keeps up (3 at G=3 W16), and the C never changes
    ch["derived"]["drain_adders"] = 2
    assert any("will bind" in n for n in s2.validate(ch))
    r_a, out_a = run_stage2(tmp_path, ch, "a2")
    ch["derived"]["drain_adders"] = 8
    r_b, out_b = run_stage2(tmp_path, ch, "a8")
    assert r_a.returncode == r_b.returncode == 0
    assert (out_a / "v_drain" / "conv.c").read_bytes() == (out_b / "v_drain" / "conv.c").read_bytes()


# ------------------------------------------------------------------ 6. refusals
def _bad(mut):
    ch = copy.deepcopy(R2)
    mut(ch)
    return ch


BAD = {
    "schema": _bad(lambda c: c.update(schema="ff-choice/0")),
    "unequal counts": _bad(lambda c: c["params"]["group_pairs"][0].pop()),
    "pair twice": _bad(lambda c: c["params"]["group_pairs"][1].__setitem__(0, [0, 0, 0])),
    "pair outside": _bad(lambda c: c["params"]["group_pairs"][5].__setitem__(2, [2, 0, 0])),
    "groups vs lists": _bad(lambda c: c["params"].update(groups=5)),
    "p_w": _bad(lambda c: c["params"].update(p_w=4)),     # R2 has 6 groups: 4 feeders do not divide them
    "masters": _bad(lambda c: c["params"].update(masters_per_afeed=3)),
    "stream_last W8": _bad(lambda c: c["params"].update(stream_last=True, block_W=8)),
    "W not dividing": _bad(lambda c: c["params"].update(block_W=24)),
    "pe": _bad(lambda c: c["params"].update(pe="dsp48")),
    "stride": _bad(lambda c: c["workload"].update(Pstride=2)),
    "precision": _bad(lambda c: c.update(precision="int8")),
    "derived": _bad(lambda c: c["derived"].update(n_pass=7)),
    "evidence failed": _bad(lambda c: c.update(evidence={"line=4": "failed"})),
    "missing field": _bad(lambda c: c["params"].pop("block_W")),
    "chunks_per_group": _bad(lambda c: c["derived"].update(chunks_per_group=2)),
    "drain_adders": _bad(lambda c: c["derived"].update(drain_adders=0)),
}


@pytest.mark.parametrize("why", sorted(BAD))
def test_unbuildable_choice_is_a_named_refusal(tmp_path, why):
    r, out = run_stage2(tmp_path, BAD[why], "bad")
    assert r.returncode == 2, (why, r.stdout, r.stderr)
    assert r.stdout.startswith("REFUSED: ")
    assert not (out / "stage2.json").exists()


def test_hand_flags_are_refused_with_a_contract(tmp_path):
    f = tmp_path / "c.json"
    f.write_text(json.dumps(R2))
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--choice", str(f), "--out", str(tmp_path / "o"),
                        "--stream_last"], capture_output=True, text=True)
    assert r.returncode == 2 and "ff_choice.json decides" in r.stdout


# ------------------------------------------------------------------ 7. FactorFlow's own file
FF_CLI = ROOT / "FactorFlow" / "main_cli.py"
FF_TARGET = ROOT / "src" / "design_flow" / "targets" / "rowsplit.py"


@pytest.mark.skipif(not (FF_CLI.exists() and FF_TARGET.exists()), reason="FactorFlow target not here")
@pytest.mark.parametrize("name,layer,pins,hand", [
    # pe=bambu is evidence 'failed' above 87.2 MHz on Bambu 2024.10 (F250): R2's point is pinned at 85.
    # Since 2026-12-15 both arrays price OUTSIDE the routed envelope with 512-bit grp->drain links
    # (best floorplan pressure 1.32 / 1.07: routing 'failed'), so FactorFlow chooses them with
    # 128-bit links, and the hand-written choice is given the same link. A narrow link's drain reads
    # 4-position beats, which stream_last cannot (it needs 16), so R3 is pinned without it.
    ("r2", "16,32,8,8,3,3", "groups=6 cols=8 masters_per_afeed=2 stream_last=False pe=bambu clock_mhz=85", R2),
    ("r3", "32,64,8,8,3,3", "groups=3 cols=16 masters_per_afeed=1 stream_last=False pe=vendor",
     dict(R3_FF, params=dict(R3_FF["params"], stream_last=False)))])
def test_factorflows_own_choice_builds_the_same_kernel_as_the_hand_written_one(tmp_path, name, layer, pins, hand):
    # the hand-written files: one feeder, the nested grp (the default of grp_ctrl; the space offers nd since 2026-12-17)
    # and none of its post-HLS passes (proven on the nd grp only; the space offers them on since 2026-12-21)
    pins = pins.split() + ["block_W=16", "line=1", "wline=1", "p_w=1", "grp_ctrl=nested",
                           "grp_coalesce=False", "grp_zero_reset=False"]
    hand = dict(hand, params=dict(hand["params"], link_bits=128))
    r = subprocess.run([sys.executable, str(FF_CLI), "--target", str(FF_TARGET), "--layer", layer,
                        "--precision", "fp32", "--board", "alveo-u55c", "--objective", "time",
                        "--out", str(tmp_path / "ff")] + [a for kv in pins for a in ("--param", kv)],
                       capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout[-2000:] + r.stderr[-2000:]
    ff = json.loads((tmp_path / "ff" / "ff_choice.json").read_text())
    assert ff["params"] == hand["params"]
    # max(8, needed): R2 (6 groups, 128-bit link) is drain-limited (DRAIN_WORD_*, 2026-12-17): its pass is
    # the narrow drain's word period, so the 8 adders keep up
    assert ff["derived"]["drain_adders"] == {"r2": 8, "r3": 8}[name]
    r1, out_ff = run_stage2(tmp_path, ff, "from_ff")
    ch = copy.deepcopy(hand)
    ch["derived"].update(drain_adders=ff["derived"]["drain_adders"],
                         chunks_per_group=ff["derived"]["chunks_per_group"])
    r2, out_hand = run_stage2(tmp_path, ch, "from_hand")
    assert r1.returncode == r2.returncode == 0, r1.stdout + r2.stdout
    files = sorted(p.relative_to(out_hand) for p in out_hand.glob("v_*/conv.c")) + \
        sorted(p.relative_to(out_hand) for p in (out_hand / "input_data").iterdir())
    assert files and all((out_ff / f).read_bytes() == (out_hand / f).read_bytes() for f in files)
    a, b = (json.loads((o / "stage2.json").read_text()) for o in (out_ff, out_hand))
    assert a["bambu"] == b["bambu"] and a["topology"] == b["topology"] and a["generators"] == b["generators"]
