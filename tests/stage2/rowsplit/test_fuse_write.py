"""The grp's post-HLS beat-write fusion (fuse_write.py, run by post_hls.sh after coalesce_regs.py when stage2.json
"post_hls" names it; FactorFlow's knob grp_fuse_write -> modules[grp].params.fuse_write; grp1 2026-12-20).

    python -m pytest tests/stage2/rowsplit/test_fuse_write.py

data/bambu2410_grp_nd_c1w8.v.gz is Bambu 2024.10's top_level.v of gen_grp.py --cg 1 --npos 16 --npass 2 --wpack 8
--u2 --vread --ctrl nd (test_coalesce.py's): the pair's branch state S_2 packs the beat into a register and goes to
S_10, which only starts the FIFO write (S_11 waits while the FIFO is full). MEASURED (polar_lean/grp1/exp/nd_c1w8):
Bambu's own Verilator testbench PASS 32/32 at 115 cycles, 105 after fuse_write and after coalesce_regs + fuse_write
(module tests at 4 and 8 columns, W 8/10/16: polar_lean/grp1/mt/fuse_summary.txt). What is pinned: the write state's
work moves into the one path of S_2 that went to it and nothing else in the controller changes; the writer reads
the beat register's input in S_2 and the register in the wait state, muxed only on the bits that can change in
between; a pattern the proof does not allow is left as Bambu wrote it; it composes with coalesce_regs in either
order; the record names the pass only when the spec asks; post_hls.sh applies both passes once, in order.
"""
import gzip
import json
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
sys.path.insert(0, str(RS))
sys.path.insert(0, str(ROOT / "src"))
import coalesce_regs  # noqa: E402
import fuse_write  # noqa: E402
import translate  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

DATA = pathlib.Path(__file__).parent / "data" / "bambu2410_grp_nd_c1w8.v.gz"
R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
R1P = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0)
BOARD = T.board("alveo-u55c")


def bambu():
    return gzip.decompress(DATA.read_bytes()).decode()


def run(tmp_path, text, mod=fuse_write, name="fw"):
    src, dst = tmp_path / f"{name}_in.v", tmp_path / f"{name}_out.v"
    src.write_text(text)
    rc = mod.main(str(src), str(dst))
    return rc, dst.read_text()


def ctl_states(v):
    _, _, states = coalesce_regs.parse_ctl(v[v.index("module controller_top_level("):])
    return states


def test_the_write_state_folds_into_the_pair_state(tmp_path, capsys):
    v = bambu()
    s0 = ctl_states(v)
    assert {e.get("_next_state") for e, _ in s0["S_2"]} >= {"S_10"}
    rc, out = run(tmp_path, v)
    assert rc == 0 and "fused 1 (S_10 into S_2, wait S_11); 128 data bits muxed, 128 read" in capsys.readouterr().out
    s1 = ctl_states(out)
    # nothing goes to S_10 any more; S_2's path that did now starts the writer and goes on or waits
    assert not any(e.get("_next_state") == "S_10" for ps in s1.values() for e, _ in ps)
    sel = re.search(r"\.start_port\(\{(selector_IN_UNBOUNDED_\w+)\}\)", out[out.index("o0_bambu_artificial_ParmMgr_Write_fifo_modgen #("):]).group(1)
    fused = [e for e, _ in s1["S_2"] if e.get(sel) == 1]
    assert fused and {e["_next_state"] for e in fused} == {"S_0", "S_11"}
    # every other state is Bambu's, path for path
    assert all(s1[s] == s0[s] for s in s0 if s != "S_2")
    # the writer reads the fused nets; half the beat's bits keep the register in the wait state
    m = re.search(r"assign (fuse_in2_\w+) = \{(.*)\};", out)
    assert m and out.count(f".in2({m.group(1)})") == 1
    assert m.group(2).count("wrenable_reg_") == m.group(2).count(" ? ")


def test_it_composes_with_coalesce_regs_in_either_order(tmp_path, capsys):
    v = bambu()
    rc1, co = run(tmp_path, v, coalesce_regs, "co")
    rc2, cofw = run(tmp_path, co, fuse_write, "cofw")
    rc3, fw = run(tmp_path, v, fuse_write, "fw")
    rc4, fwco = run(tmp_path, fw, coalesce_regs, "fwco")
    assert (rc1, rc2, rc3, rc4) == (0, 0, 0, 0)
    log = capsys.readouterr().out
    assert log.count("merged 46 pairs") == 2 and log.count("fused 1 (S_10 into S_2") == 2
    for x in (cofw, fwco):
        assert x.count("assign coal_we_reg_") == 46 and "fuse_write.py: the beat write of S_10" in x


def test_a_beat_register_written_elsewhere_leaves_the_write_state(tmp_path):
    v = bambu()
    reg = re.search(r"\.in2\(out_(reg_\d+)_\1\)", v[v.index("o0_bambu_artificial_ParmMgr_Write_fifo_modgen #("):]).group(1)
    c = v.index("module controller_top_level(")
    head, ctl = v[:c], v[c:]
    # write the beat register in the pair's pop state too: the writer could no longer read its input there
    ctl2 = re.sub(r"(\n(\s+)S_0 :\n\s+begin\n)", r"\1\2    wrenable_%s = 1'b1;\n" % reg, ctl, count=1)
    assert ctl2 != ctl
    rc, out = run(tmp_path, head + ctl2)
    assert rc == 3 and "fuse_write.py: the beat write" not in out and out == head + ctl2


def test_the_record_names_the_pass_only_when_the_spec_asks():
    p = dict(R1P, grp_ctrl="nd", grp_coalesce=True, grp_fuse_write=True)
    assert T.legal(p, R1) is None and T.key(p).endswith("/nd/co/fw")
    assert "fuse_write" in T.legal(dict(R1P, grp_fuse_write=True), R1)                     # nested: refused
    assert "fuse_write" in T.legal(dict(R1P, grp_ctrl="nd", grp_fuse_write=True, link_bits=128), R1)
    s = json.loads(json.dumps(T.build_spec(p, R1, BOARD)))
    g = next(m for m in s["modules"] if m["kind"] == "grp")
    assert g["params"]["fuse_write"] is True and g["params"]["coalesce"] is True
    a = translate.plan(s)
    translate.check_spec(s, a["params"])
    assert a["post_hls"] == {"grp": ["coalesce_regs", "fuse_write"]} and a["params"]["grp_fuse_write"] is True
    s1 = json.loads(json.dumps(T.build_spec(dict(R1P, grp_ctrl="nd", grp_fuse_write=True), R1, BOARD)))
    assert translate.plan(s1)["post_hls"] == {"grp": ["fuse_write"]}
    # the grp's pass: one cycle a block less (W instead of W + 1), nothing else
    k0, k1 = T.core(dict(R1P, grp_ctrl="nd"), R1), T.core(dict(R1P, grp_ctrl="nd", grp_fuse_write=True), R1)
    assert k0["grp_pass"] - k1["grp_pass"] == k0["blocks"]
    assert {k: v for k, v in k0.items() if k != "grp_pass"} == {k: v for k, v in k1.items() if k != "grp_pass"} \
        or k1["grp_pass"] + k1["c_wl"] < k0["grp_pass"] + k0["c_wl"]
    g["params"]["fuse_write"] = False
    with pytest.raises(translate.Refused, match="grp_fuse_write"):
        translate.check_spec(s, translate.plan(s)["params"])


def test_post_hls_applies_both_passes_once_in_order(tmp_path):
    d = tmp_path / "s2"
    (d / "v_grp").mkdir(parents=True)
    v = bambu()
    (d / "v_grp" / "top_level.v").write_text(v)
    (d / "stage2.json").write_text(json.dumps({"modules": ["grp"], "post_hls": {"grp": ["fuse_write", "coalesce_regs"]}}))
    r = subprocess.run(["bash", str(RS / "post_hls.sh"), str(d)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    lines = r.stdout.splitlines()
    assert "merged 46 pairs" in lines[0] and "fused 1 (S_10 into S_2" in lines[1]
    assert (d / "v_grp" / "top_level.bambu.v").read_text() == v
    r = subprocess.run(["bash", str(RS / "post_hls.sh"), str(d)], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.count("already applied") == 2
