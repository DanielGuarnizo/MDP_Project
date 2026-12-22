"""The grp's post-HLS register-pair merge (coalesce_regs.py, run by post_hls.sh when stage2.json "post_hls"
names it; FactorFlow's knob grp_coalesce -> modules[grp].params.coalesce; grp1 2026-12-20).

    python -m pytest tests/stage2/rowsplit/test_coalesce.py

data/bambu2410_grp_nd_c1w8.v.gz is Bambu 2024.10's top_level.v (vendored clang16 build, the flow's flags) of
gen_grp.py --cg 1 --npos 16 --npass 2 --wpack 8 --u2 --vread --ctrl nd: 16 multipliers and 15 adders, every
input of them behind a 2:1 MUX_GATE of two registers (46 pairs: 30 adder inputs, 16 lane activations).
MEASURED (polar_lean/grp1/exp/nd_c1w8): Bambu's own testbench PASS 32/32 at 54 cycles, before and after the
merge. What is pinned: all 46 pairs merge and no fp-unit input keeps a mux; the new nets are declared before
their first use (xsim and Vivado refuse an implicit 1-bit net); a write the proof does not allow leaves that
pair as Bambu wrote it; the record names the pass only when the spec asks for it; post_hls.sh applies once.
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
import translate  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

DATA = pathlib.Path(__file__).parent / "data" / "bambu2410_grp_nd_c1w8.v.gz"
R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
R1P = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0)
BOARD = T.board("alveo-u55c")


def run(tmp_path, text):
    src, dst = tmp_path / "in.v", tmp_path / "out.v"
    src.write_text(text)
    rc = coalesce_regs.main(str(src), str(dst))
    return rc, dst.read_text()


def fp_inputs(v):
    """(unit, port, driver instance type) of every fp-unit input of the datapath"""
    dp = v[v.index("module datapath_top_level("):]
    dp = dp[:dp.index("endmodule")]
    insts, _, _ = coalesce_regs.parse_dp(dp)
    drv = {n: k for k, it in insts.items() for p, n in it["ports"].items() if p.startswith("out")}
    return [(u, p, insts[drv[it["ports"][p]]]["typ"] if it["ports"][p] in drv else "wire")
            for u, it in insts.items() if it["typ"].startswith("__float_") for p in ("a", "b")]


def test_every_pair_merges_and_no_fp_input_keeps_a_mux(tmp_path):
    v = gzip.decompress(DATA.read_bytes()).decode()
    assert sum(t == "MUX_GATE" for _, _, t in fp_inputs(v)) == 46
    rc, out = run(tmp_path, v)
    assert rc == 0
    assert all(t != "MUX_GATE" for _, _, t in fp_inputs(out))
    assert out.count("assign coal_we_reg_") == 46
    # only the datapath changes: the controller is Bambu's, character for character
    ctl = lambda x: x[x.index("module controller_top_level("):]
    assert ctl(out) == ctl(v)


def test_the_new_nets_are_declared_before_their_first_use(tmp_path):
    rc, out = run(tmp_path, gzip.decompress(DATA.read_bytes()).decode())
    for n in set(re.findall(r"\bcoal_(?:in|we)_reg_\d+\b", out)):
        first = re.search(r"\b%s\b" % n, out)
        assert out[out.rfind("\n", 0, first.start()) + 1:first.start()].strip().startswith("wire"), n
    dp = out[out.index("module datapath_top_level("):]
    dp = dp[:dp.index("endmodule")]
    assert dp.rstrip().splitlines()[-1].lstrip().startswith("assign coal_we_reg_")   # assigns after every net


def test_a_write_the_proof_does_not_allow_leaves_the_pair(tmp_path):
    v = gzip.decompress(DATA.read_bytes()).decode()
    _, out = run(tmp_path, v)
    k, d = re.search(r"assign coal_we_reg_(\d+) = wrenable_reg_\1 \| wrenable_reg_(\d+);", out).groups()
    # write D wherever K is written: on those transitions the merged register could not hold both
    c = v.index("module controller_top_level(")
    head, ctl = v[:c], v[c:]
    ctl = re.sub(r"(\n(\s+)wrenable_reg_%s = 1'b1;)" % k, r"\1\n\2wrenable_reg_%s = 1'b1;" % d, ctl)
    rc, out2 = run(tmp_path, head + ctl)
    assert rc == 3                                       # not every pair merged: the caller is told
    assert out2.count("assign coal_we_reg_") == 45 and f"coal_we_reg_{k}" not in out2 and f"coal_we_reg_{d}" not in out2


def test_the_record_names_the_pass_only_when_the_spec_asks(tmp_path):
    p = dict(R1P, grp_ctrl="nd", grp_coalesce=True)
    assert T.legal(p, R1) is None and T.key(p).endswith("/nd/co")
    assert "nd grp" in T.legal(dict(R1P, grp_coalesce=True), R1)          # nested: refused
    s = json.loads(json.dumps(T.build_spec(p, R1, BOARD)))
    g = next(m for m in s["modules"] if m["kind"] == "grp")
    assert g["params"]["coalesce"] is True
    a = translate.plan(s)
    translate.check_spec(s, a["params"])
    assert a["post_hls"] == {"grp": ["coalesce_regs"]} and a["params"]["grp_coalesce"] is True
    # the same point without the knob: no field, no record entry (every older file builds byte-identically)
    s0 = json.loads(json.dumps(T.build_spec(dict(R1P, grp_ctrl="nd"), R1, BOARD)))
    assert "coalesce" not in next(m for m in s0["modules"] if m["kind"] == "grp")["params"]
    assert "post_hls" not in translate.plan(s0)
    # an edit of the field is refused by name (the spec must be FactorFlow's description of the build)
    g["params"]["coalesce"] = False
    with pytest.raises(translate.Refused, match="grp_coalesce"):
        translate.check_spec(s, translate.plan(s)["params"])


def test_post_hls_applies_the_recorded_pass_once(tmp_path):
    d = tmp_path / "s2"
    (d / "v_grp").mkdir(parents=True)
    v = gzip.decompress(DATA.read_bytes()).decode()
    (d / "v_grp" / "top_level.v").write_text(v)
    (d / "stage2.json").write_text(json.dumps({"modules": ["grp"], "post_hls": {"grp": ["coalesce_regs"]}}))
    r = subprocess.run(["bash", str(RS / "post_hls.sh"), str(d)], capture_output=True, text=True)
    assert r.returncode == 0 and "merged 46 pairs" in r.stdout, r.stdout + r.stderr
    assert (d / "v_grp" / "top_level.bambu.v").read_text() == v
    r = subprocess.run(["bash", str(RS / "post_hls.sh"), str(d)], capture_output=True, text=True)
    assert r.returncode == 0 and "already applied" in r.stdout
    (d / "stage2.json").write_text(json.dumps({"modules": ["grp"]}))      # no field: nothing runs
    r = subprocess.run(["bash", str(RS / "post_hls.sh"), str(d)], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout == ""
