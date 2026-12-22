"""p_w weight feeders (2026-11-21): FactorFlow's knob, built by stage 2 end to end.

    python -m pytest tests/stage2/rowsplit/test_weight_feeders.py

A point with p_w feeders (p_w divides G) has p_w instances of ONE wfeed module with G/p_w output
FIFOs, each its own AXI master (bundle masters*G + f) and host buffer dram_{masters*G + f}; feeder f
feeds the groups f*G/p_w + k from its port o{k}, and the writer's bundle comes after the feeders.
The PE array (afeeds, grps, drains, merge, writer) is the p_w = 1 array unchanged.

What is pinned: the feeders' buffers are exactly the p_w = 1 weight buffer split by groups (so the
golden does not move); FactorFlow's spec and ff_choice.json give the same plan; stage 2 builds the
spec (the emitted C and host buffers read back against it); a spec whose feeders are not the
layout the template and host_data build is a named refusal; p_w = 1 is every earlier spec, byte
for byte (R1's ff_arch.json in data/ is accepted unchanged and regenerates the 2024.10 regression:
test_translate.py).
"""
import copy
import json
import pathlib
import subprocess
import sys

import numpy as np
import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
sys.path.insert(0, str(RS))
sys.path.insert(0, str(ROOT / "src"))
import host_data  # noqa: E402
import stage2  # noqa: E402
import translate  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

FF_CLI = ROOT / "FactorFlow" / "main_cli.py"
FF_TARGET = ROOT / "src" / "design_flow" / "targets" / "rowsplit.py"
R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
R1P = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100)
BOARD = T.board("alveo-u55c")


def spec_of(p_w, wl=R1, **kw):
    p = dict(R1P, p_w=p_w, **kw)
    assert T.legal(p, wl) is None
    return json.loads(json.dumps(T.build_spec(p, wl, BOARD)))


def wfeed(s):
    return next(m for m in s["modules"] if m["kind"] == "wfeed")


# ------------------------------------------------------------------ host layout
@pytest.mark.parametrize("p_w", [2, 4])
def test_feeder_buffers_are_the_one_buffer_split_by_groups(p_w):
    rng = np.random.default_rng(1)
    x = rng.uniform(-1, 1, (64, 10, 10)).astype(np.float32)
    w = rng.uniform(-1, 1, (64, 64, 3, 3)).astype(np.float32)
    gp = T.group_pairs(R1, 4)
    one, gold1, _ = host_data.buffers(x, w, 8, group_pairs=gp, masters=2)
    many, gold, _ = host_data.buffers(x, w, 8, group_pairs=gp, masters=2, p_w=p_w)
    assert gold == gold1
    assert len(many) == len(one) + p_w - 1
    for i in range(8):                                   # the afeeds' buffers do not move
        assert many[f"dram_{i}"] == one[f"dram_{i}"]
    ref = np.frombuffer(one["dram_8"], "<f4").reshape(72, 4, 8, 16)
    gf = 4 // p_w
    parts = [np.frombuffer(many[f"dram_{8 + f}"], "<f4").reshape(72, gf, 8, 16) for f in range(p_w)]
    assert np.array_equal(np.concatenate(parts, axis=1), ref)
    assert many[f"dram_{8 + p_w}"] == one["dram_9"]     # the output buffer, last


def test_host_data_refuses_feeders_that_do_not_divide_the_groups():
    x = np.zeros((64, 10, 10), np.float32)
    w = np.zeros((64, 64, 3, 3), np.float32)
    with pytest.raises(ValueError, match="must divide"):
        host_data.buffers(x, w, 8, group_pairs=T.group_pairs(R1, 4), masters=2, p_w=3)


# ------------------------------------------------------------------ the spec describes the feeders
@pytest.mark.parametrize("p_w", [2, 4])
def test_the_spec_names_every_feeder_its_groups_master_and_buffer(p_w):
    s = spec_of(p_w)
    wf, gf = wfeed(s), 4 // p_w
    assert wf["count"] == p_w and wf["params"]["outputs"] == gf
    assert [i["name"] for i in wf["instances"]] == [f"wfeed{f}" for f in range(p_w)]
    assert [i["groups"] for i in wf["instances"]] == [list(range(f * gf, (f + 1) * gf)) for f in range(p_w)]
    links = {f["from"]: f["to"] for f in s["fifos"] if f["from"].startswith("wfeed")}
    assert links == {f"wfeed{g // gf}.o{g % gf}": f"grp{g}.w" for g in range(4)}
    ax = [(x["bundle"], x["instance"], x["buffer"]) for x in s["axi"]]
    assert ax[8:] == [(8 + f, f"wfeed{f}", f"dram_{8 + f}") for f in range(p_w)] + [(8 + p_w, "writer", f"dram_{8 + p_w}")]
    assert s["topology"]["output_bundle"] == 8 + p_w
    assert s["predicted"]["resources"]["bundles"] == 8 + p_w + 1 == len(s["axi"])
    sizes = {h["name"]: h["bytes"] for h in s["host_buffers"]}
    assert all(sizes[f"dram_{8 + f}"] == 72 * gf * 8 * 64 for f in range(p_w))


def test_one_feeder_is_every_earlier_spec():
    """p_w = 1: the instance keeps its name and has no groups list (the stored specs are accepted)."""
    s = spec_of(1)
    assert wfeed(s)["instances"] == [{"name": "wfeed"}]
    assert s["axi"][8]["instance"] == "wfeed" and s["topology"]["output_bundle"] == 9
    stored = json.loads((pathlib.Path(__file__).resolve().parent / "data" / "r1_ff_arch.json").read_text())
    for k in ("modules", "fifos", "axi", "host_buffers", "topology"):
        assert s[k] == stored[k], k


@pytest.mark.skipif(not FF_CLI.exists(), reason="FactorFlow not here")
def test_factorflows_spec_and_choice_give_the_same_plan(tmp_path):
    # the shipped drain: stage2.plan(choice) refuses the lean one by design (it is built from ff_arch.json only)
    pins = [f"{k}={v}" for k, v in dict(R1P, p_w=2, release="2024.10", drain_body="shipped").items()]
    r = subprocess.run([sys.executable, str(FF_CLI), "--target", str(FF_TARGET), "--layer", "64,64,8,8,3,3",
                        "--board", "alveo-u55c", "--objective", "time", "--out", str(tmp_path / "ff")]
                       + [a for kv in pins for a in ("--param", kv)], capture_output=True, text=True, cwd=ROOT)
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    a = translate.plan(json.loads((tmp_path / "ff" / "ff_arch.json").read_text()))
    c = json.loads((tmp_path / "ff" / "ff_choice.json").read_text())
    assert c["params"]["p_w"] == 2
    stage2.validate(c)
    b = stage2.plan(c)
    for k in ("generators", "bambu", "topology", "splice", "modules", "bambu_release"):
        assert a[k] == b[k], k
    assert {x: y for x, y in a["derived"].items() if x != "kernel_mhz"} == b["derived"]
    assert a["generators"]["small"][-2:] == ["--feeders", 2] and "--p_w" in a["generators"]["host"]


@pytest.mark.parametrize("p_w", [2, 4])
def test_stage2_builds_the_feeders_and_reads_them_back(tmp_path, p_w):
    f = tmp_path / "a.json"
    f.write_text(json.dumps(spec_of(p_w)))
    out = tmp_path / "s2"
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--arch", str(f), "--out", str(out)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-1500:]
    c = (out / "v_wfeed" / "conv.c").read_text()
    gf = 4 // p_w
    assert c.count("mode = fifo") == gf and c.count("mode = m_axi") == 1
    assert f"One of {p_w} weight feeders" in c
    rec = json.loads((out / "stage2.json").read_text())
    assert rec["derived"]["weight_feeders"] == p_w
    assert [i for i, d in rec["topology"]["instances"] if d == "v_wfeed"] == [f"wfeed{k}" for k in range(p_w)]
    bins = sorted(p.name for p in (out / "input_data").glob("dram_*.bin"))
    assert len(bins) == 8 + p_w + 1
    assert any("AXI masters" in n for n in rec["notes"])


# ------------------------------------------------------------------ refusals, by name
def _edit(fn):
    def f():
        s = spec_of(2)
        fn(s)
        return s
    return f


def _link(s, a, b):
    for x in s["fifos"]:
        if x["from"] == a:
            x["to"] = b
    s["topology"]["links"] = [[x["from"], x["to"]] for x in s["fifos"]]


BAD = {
    "links swapped": (_edit(lambda s: (_link(s, "wfeed0.o0", "grp2.w"), _link(s, "wfeed1.o0", "grp0.w"))),
                      "wfeed0: its outputs reach"),
    "groups list": (_edit(lambda s: wfeed(s)["instances"][1].__setitem__("groups", [3, 2])), "wfeed1: groups"),
    "feeder bundles": (_edit(lambda s: [x.__setitem__("instance", {"wfeed0": "wfeed1", "wfeed1": "wfeed0"}[x["instance"]])
                                        for x in s["axi"] if x["instance"].startswith("wfeed")]),
                       "wfeed0: AXI bundles"),
    "outputs x count": (_edit(lambda s: wfeed(s)["params"].__setitem__("outputs", 1)), "modules[wfeed]"),
}


@pytest.mark.parametrize("why", sorted(BAD))
def test_a_feeder_layout_the_template_does_not_build_is_refused(why):
    make, msg = BAD[why]
    with pytest.raises(translate.Refused, match=msg.replace("[", r"\[")):
        translate.plan(make())


def test_stage2_choice_refuses_feeders_that_do_not_divide_the_groups():
    c = {"params": {"p_w": 3}}
    s = spec_of(2)
    p = translate.plan(s)["params"]
    ch = {"schema": stage2.SCHEMA, "family": stage2.FAMILY, "precision": "fp32", "board": "alveo-u55c",
          "workload": dict(R1, N=1), "params": dict(p, **c["params"])}
    with pytest.raises(ValueError, match="weight feeders must divide"):
        stage2.validate(ch)


# ------------------------------------------------------------------ the target: legality and model
def test_p_w_is_searched_and_legal_only_when_it_divides_the_groups():
    assert T.params(R1)["p_w"] == [1, 2, 3, 4, 6, 9, 12, 18]          # divisors of the group counts
    assert T.legal(dict(R1P, p_w=3), R1).startswith("p_w = 3 weight feeders must divide the 4 groups")
    assert T.legal(dict(R1P, p_w=4), R1) is None
    assert T.resources(dict(R1P, p_w=4), R1)["bundles"] == 4 * 2 + 4 + 1


def test_the_weight_path_is_divided_across_the_feeders():
    w1 = T.predict(R1P, R1)
    for p_w in (2, 4):
        w = T.predict(dict(R1P, p_w=p_w), R1)
        assert w["n_w_own"] == pytest.approx(w1["n_w_own"] / p_w)
        assert w["n_comp"] == w1["n_comp"] and w["n_load"] == w1["n_load"]
    assert T.evidence(R1P, R1)["p_w"] == "measured"
