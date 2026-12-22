"""CHAIN REDUCTION (reduce = chain, 2026-12-18): FactorFlow's knob, built by stage 2 end to end.

    python -m pytest tests/stage2/rowsplit/test_chain.py            # fast
    python -m pytest tests/stage2/rowsplit/test_chain.py -m slow    # + Bambu module tests (minutes)

reduce = drain is every earlier build: every grp sends each column's partial sums to that column's
drain (G x cols all-to-all links) and the drain adds its G inputs with a balanced tree. reduce = chain:
group 0 is the plain nd grp, groups 1..G-1 the chained grp 'grpc' (gen_grp --chain) that receives the
running sum of groups 0..g-1 from group g-1 (one FIFO a column), adds its own tree's output at the root
and forwards it; only the last group's links reach the drains, which take one input (gen_drain --nin 1)
and only accumulate the passes. The golden is the chain's left fold in group order (host_data --reduce
chain).

What is pinned: the chained grp's C has the measured shape (whole-beat hops, the root's two registers,
the write after pair 2 with the next block's pops, no pops at the last write, volatile weights) and
refuses what failed (--link, the nested control, W < 8); the plain grp and every drain-mode point are
unchanged; host_data's chain golden is the left fold; the spec, the translator and the choice build the
same chain and a spec whose chain fields disagree is a named refusal; the legality refuses what was not
run; FactorFlow prices the chain's cycles and resources by its constants; the counted floorplan search
scores what floorplan.evaluate() scores for the instance assignment it stands for, in both directions.
"""
import json
import pathlib
import re
import subprocess
import sys

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
sys.path.insert(0, str(RS))
sys.path.insert(0, str(ROOT / "src"))
import floorplan  # noqa: E402
import host_data  # noqa: E402
import stage2  # noqa: E402
import translate  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
L7 = dict(M=64, C=128, P=7, Q=7, R=3, S=3)
G8 = dict(M=128, C=128, P=8, Q=8, R=3, S=3)
R1C = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0,
           grp_ctrl="nd", reduce="chain")
L7C = dict(R1C, groups=8, block_W=10, wline=8, masters_per_afeed=1, p_w=8, linear=True, wline_count=1)
G8C = dict(R1C, groups=8, line=2, wline=16, masters_per_afeed=1, p_w=4, wline_count=1)


def spec_of(p=R1C, wl=R1):
    return json.loads(json.dumps(T.build_spec(p, wl, T.board("alveo-u55c"))))


def gen_grp(tmp, *args):
    r = subprocess.run([sys.executable, str(RS / "gen_grp.py"), "--cg", "2", "--npos", "64", "--npass", "4",
                        "--vread", "--u2", *map(str, args), "--out", str(tmp)], capture_output=True, text=True)
    return r, (tmp / "conv.c").read_text() if r.returncode == 0 else ""


# ------------------------------------------------------------------ the generators
def test_the_chained_grp_has_the_measured_shape(tmp_path):
    r, c = gen_grp(tmp_path / "c", "--wpack", 16, "--ctrl", "nd", "--chain")
    assert r.returncode == 0, r.stderr
    assert "volatile beat_t *w" in c                                 # its weight pops stay in order
    assert "cbeat_t *ci0, cbeat_t *ci1)" in c                         # one whole-beat hop a column
    assert c.count("XB0 = ci0[") == 2                                 # the zero block + one a block
    assert "int wr = jj == 2," in c and "int wz = wr & (ob == NPASS * NB);" in c
    assert "if (wz) goto wlast;" in c and "wlast: o0[ob]" in c and "E20 = E10; E10 = s30a;" in c
    wl = c.split("wlast:")[1].split("pend:")[0]
    assert "ci0[" not in wl                                           # the last write pops nothing
    assert "__float_adde8m23b_127nih=34" in (tmp_path / "c" / "run.sh").read_text()   # 17 a column


@pytest.mark.parametrize("args,why", [
    (["--wpack", 16, "--ctrl", "nd", "--chain", "--link", 128], "REORDER"),
    (["--wpack", 16, "--chain"], "needs --ctrl nd"),
])
def test_the_chained_grp_refuses_what_failed(tmp_path, args, why):
    r, _ = gen_grp(tmp_path / "x", *args)
    assert r.returncode != 0 and why in r.stderr


def test_the_plain_grp_is_unchanged_by_the_chain(tmp_path):
    a, ca = gen_grp(tmp_path / "a", "--wpack", 16, "--ctrl", "nd")
    assert a.returncode == 0 and "ci0" not in ca and "volatile beat_t *w" not in ca and "int wr = jj == 1," in ca


def test_the_chain_golden_is_the_left_fold_in_group_order():
    rng = np.random.default_rng(7)
    x = rng.uniform(-1, 1, (64, 6, 6)).astype(np.float32)
    w = rng.uniform(-1, 1, (8, 64, 3, 3)).astype(np.float32)
    gp = T.group_pairs(dict(M=8, C=64, P=4, Q=4, R=3, S=3), 4)
    o = host_data.reference(x, w, cols=8, group_pairs=gp, reduce="chain")
    t = host_data.reference(x, w, cols=8, group_pairs=gp)
    m, p_, q_ = 3, 1, 2
    acc = None
    for j in range(len(gp[0])):
        parts = [host_data.tree([np.float32(x[c * 16 + r, rk + p_, s + q_] * w[m, c * 16 + r, rk, s])
                                 for r in range(16)]) for c, rk, s in (gp[g][j] for g in range(4))]
        v = np.float32(np.float32(np.float32(parts[0] + parts[1]) + parts[2]) + parts[3])
        acc = v if acc is None else np.float32(acc + v)
    assert o[m, p_, q_] == acc
    assert not np.array_equal(o, t)          # 4 groups: a different order, so a different golden
    gp2 = T.group_pairs(dict(M=8, C=64, P=4, Q=4, R=3, S=3), 2)
    assert np.array_equal(host_data.reference(x, w, 8, group_pairs=gp2, reduce="chain"),
                          host_data.reference(x, w, 8, group_pairs=gp2))      # 2 groups: the same expression


# ------------------------------------------------------------------ the spec, the translator, the choice
def test_the_spec_describes_the_chain():
    s = spec_of()
    fr = [(f["from"], f["to"]) for f in s["fifos"]]
    assert ("grp0.o3", "grp1.ci3") in fr and ("grp2.o7", "grp3.ci7") in fr
    assert [t for f, t in fr if t.startswith("drain")] == [f"drain{c}.s0" for c in range(8)]
    assert [f for f, t in fr if t.startswith("drain")] == [f"grp3.o{c}" for c in range(8)]
    g = {m["kind"]: m for m in s["modules"]}
    assert [i.get("module") for i in g["grp"]["instances"]] == ["grp", "grpc", "grpc", "grpc"]
    assert g["grp"]["variants"][1]["adders"] == 8 * T.CHAIN_ADDERS_PER_COL
    assert g["drain"]["params"]["inputs"] == 1 and g["drain"]["params"]["accumulator_word"] == 16
    assert s["pe"]["splice"] == {"grp": 2, "drain": 1, "grpc": 2}
    assert s["accumulation"]["pass_value"] == translate.ACCUMULATION_CHAIN["pass_value"]
    assert s["point"]["params"]["reduce"] == "chain" and s["point"]["key"].endswith("/chain")
    assert "reduce" not in spec_of(dict(R1C, reduce="drain"))["point"]["params"]


@pytest.mark.parametrize("p,wl", [(R1C, R1), (L7C, L7), (G8C, G8)])
def test_the_translation_and_the_choice_build_the_same_chain(p, wl):
    s = spec_of(p, wl)
    a = translate.plan(s)
    translate.check_spec(s, a["params"])
    assert a["params"]["reduce"] == "chain"
    assert a["generators"]["grpc"] == a["generators"]["grp"] + ["--chain"]
    assert a["generators"]["drain"][a["generators"]["drain"].index("--nin") + 1] == 1
    assert a["generators"]["host"][-2:] == ["--reduce", "chain"]
    assert a["bambu"]["grpc"].endswith(f"__float_adde8m23b_127nih={p['cols'] * 17}")
    choice = {"schema": "ff-choice/1", "workload": s["workload"], "precision": "fp32", "board": "alveo-u55c",
              "family": T.NAME, "params": a["params"],
              "derived": {"drain_adders": a["derived"]["drain_adders"]}}
    stage2.validate(choice)
    b = stage2.plan(choice)
    for k in ("generators", "bambu", "topology", "modules", "splice"):
        assert a[k] == b[k], k


def _grp(s):
    return next(m for m in s["modules"] if m["kind"] == "grp")


@pytest.mark.parametrize("edit,why", [
    (lambda s: _grp(s)["instances"][2].update(module="grp"), "reduce chain builds group 0"),
    (lambda s: _grp(s)["variants"][1].update(adders=128), "gen_grp --chain needs 17"),
    (lambda s: next(m for m in s["modules"] if m["kind"] == "drain")["params"].update(inputs=4), "one input"),
    (lambda s: s["accumulation"].update(pass_value=translate.ACCUMULATION["pass_value"]), "accumulation.pass_value"),
    (lambda s: _grp(s)["params"].update(control="nested"), "needs nd"),
])
def test_a_spec_whose_chain_fields_disagree_is_refused_by_name(edit, why):
    s = spec_of()
    edit(s)
    with pytest.raises(translate.Refused, match=why):
        translate.plan(s)


def test_a_drain_spec_cannot_claim_a_grpc():
    s = spec_of(dict(R1C, reduce="drain"))
    _grp(s)["instances"][1]["module"] = "grpc"
    with pytest.raises(translate.Refused, match="one grp module without reduce chain"):
        translate.plan(s)


def test_stage2_builds_the_chain_and_reads_it_back(tmp_path):
    f = tmp_path / "a.json"
    f.write_text(json.dumps(spec_of()))
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--arch", str(f), "--out", str(tmp_path / "s2")],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-1500:]
    assert "loop nests of 7 module files equal the spec's" in r.stdout
    assert (tmp_path / "s2" / "v_grpc" / "conv.c").exists()
    rec = json.loads((tmp_path / "s2" / "stage2.json").read_text())
    assert rec["splice"] == {"grp": 2, "drain": 1, "grpc": 2}
    assert ["grp3.o0", "drain0.s0"] in rec["topology"]["links"]


# ------------------------------------------------------------------ the floorplan FactorFlow prices
@pytest.mark.parametrize("p,wl", [(R1C, R1), (L7C, L7), (G8C, G8)])
def test_the_counted_chain_floorplan_scores_what_evaluate_scores(tmp_path, p, wl):
    s = spec_of(p, wl)
    (tmp_path / "ff_arch.json").write_text(json.dumps(s))
    kind, links, axi, size, _, asg = floorplan.load(tmp_path, None)
    sizes = {kind[i]: size[i] for i in kind}
    P = floorplan.RowSplitPrice(p["groups"], p["cols"], p["p_w"], p["masters_per_afeed"],
                                T.link_words(p)[0], sizes, chain=True)
    for d in (0, 1):
        r = P.best()
        st = tuple(r["state"][:5]) + (d,)
        fill, sll = P.cost(*st)
        bnd, _, fl = floorplan.evaluate(P.expand(st), list(kind), links, axi, size)
        assert bnd == sll
        assert [round(f, 4) for f in fl] == [round(f, 4) for f in fill]
    assert asg is not None and asg == P.expand(T.floorplan_price(p, wl)["state"])


def test_the_chain_crosses_a_boundary_once_not_g_times_cols():
    sz = T.floorplan_sizes(dict(G8C, reduce="drain", link_bits=128), G8)
    st = ([[1, 0, 0], [0, 4, 0], [0, 0, 3]], [8, 0, 0], [0, 0, 0, 0], 0, 0)
    dr = floorplan.RowSplitPrice(8, 8, 4, 1, 512, sz).cost(*st)[1]
    ch = floorplan.RowSplitPrice(8, 8, 4, 1, 512, dict(sz, grpc=sz["grp"]), chain=True).cost(*st, 1)[1]
    # all-to-all: 7 grps above boundary 0|1 x 8 drains below it; the chain: one hop, the last grp beside the drains
    assert dr[0] - ch[0] == 514 * (7 * 8 - 8)


# ------------------------------------------------------------------ Bambu (slow)
@pytest.mark.slow
def test_the_chained_grp_is_bit_exact_in_its_module_test(tmp_path):
    r, _ = gen_grp(tmp_path / "c", "--wpack", 16, "--ctrl", "nd", "--chain")
    assert r.returncode == 0
    subprocess.run(["bash", str(tmp_path / "c" / "run.sh")], capture_output=True, timeout=3600)
    log = (tmp_path / "c" / "HLS_output" / "simulation" / "testbench.log").read_text()
    assert "PASS  512/512 exact" in log
    cyc = int(re.search(r"Total cycles\D*(\d+)", (tmp_path / "c" / "df.log").read_text()).group(1))
    assert cyc == 345            # ut4/c16, 2026-12-18 (the plain nd grp: 310 = 17 blocks x 2 less, minus 1)
