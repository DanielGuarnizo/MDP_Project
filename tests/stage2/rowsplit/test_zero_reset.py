"""The grp's zero-leg register muxes as synchronous resets (zero_reset.py, run by post_hls.sh last when stage2.json
"post_hls" names it; FactorFlow's knob grp_zero_reset -> modules[grp].params.zero_reset; grp1 2026-12-20).

    python -m pytest tests/stage2/rowsplit/test_zero_reset.py

data/bambu2410_grp_nd_c1w8.v.gz is test_coalesce.py's Bambu 2024.10 nd grp (16 multipliers, 15 adders). 42 of its
registers take "sel ? x : 0" (the product / tree / slot registers zeroed at a pass start): zero_reset.py writes each as
register_SE_zr (if (wenable & zr) q <= 0; else if (wenable) q <= x), the same register in the flip-flop's reset
template. MEASURED (polar_lean/grp1/exp/nd_c1w8_zr, _cofwzr): Bambu's own Verilator testbench PASS 32/32 at 115
cycles (Bambu's Verilog + zero_reset) and at 105 (coalesce_regs + fuse_write + zero_reset); module tests at 4 and 8
columns and the shipped form (latency-0 Xilinx cores, onehot, xsim) in polar_lean/grp1/NOTE.md. What is pinned: each
rewritten register had a mux with exactly one zero leg and reads the other leg; the reset is the select that picked the
zero leg (polarity); registers coalesce_regs.py merged keep their merged input and reset on the leg the merge picks;
the pass is idempotent; the record names it only when the spec asks, after the other two passes.
"""
import gzip
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
sys.path.insert(0, str(RS))
sys.path.insert(0, str(ROOT / "src"))
import coalesce_regs  # noqa: E402
import fuse_write  # noqa: E402
import translate  # noqa: E402
import zero_reset  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

DATA = pathlib.Path(__file__).parent / "data" / "bambu2410_grp_nd_c1w8.v.gz"
R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
R1P = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0)
BOARD = T.board("alveo-u55c")


def run(tmp_path, text, mod, name):
    src, dst = tmp_path / f"{name}_in.v", tmp_path / f"{name}_out.v"
    src.write_text(text)
    rc = mod.main(str(src), str(dst))
    return rc, dst.read_text()


def dp_of(v):
    d = v[v.index("module datapath_top_level("):]
    return coalesce_regs.parse_dp(d[:d.index("endmodule")])


def test_each_zero_leg_becomes_the_registers_reset(tmp_path, capsys):
    v = gzip.decompress(DATA.read_bytes()).decode()
    insts0, _, _ = dp_of(v)
    drv0 = {n: k for k, it in insts0.items() for p, n in it["ports"].items() if p.startswith("out")}
    rc, out = run(tmp_path, v, zero_reset, "zr")
    assert rc == 0 and "42 registers (1344 bits)" in capsys.readouterr().out
    assert out.count("module register_SE_zr(") == 1
    insts1, _, assigns1 = dp_of(out)
    zr = [n for n, it in insts1.items() if it["typ"] == "register_SE_zr"]
    assert len(zr) == 42
    for n in zr:
        m = insts0[drv0[insts0[n]["ports"]["in1"]]]
        assert m["typ"] == "MUX_GATE"
        z1 = zero_reset.is_zero(m["ports"]["in1"], insts0, drv0)
        z2 = zero_reset.is_zero(m["ports"]["in2"], insts0, drv0)
        assert z1 != z2
        # reads the other leg; resets when the select picks the zero leg (MUX_GATE: sel ? in1 : in2)
        assert insts1[n]["ports"]["in1"] == (m["ports"]["in2"] if z1 else m["ports"]["in1"])
        assert assigns1[f"zr_{n}"] == (m["ports"]["sel"] if z1 else "~" + m["ports"]["sel"])
    # nothing but those registers changes in the controller
    ctl = lambda x: x[x.index("module controller_top_level("):x.index("endmodule", x.index("module controller_top_level("))]
    assert ctl(out) == ctl(v)
    rc, again = run(tmp_path, out, zero_reset, "zr2")
    assert rc == 0 and again == out


def test_merged_registers_reset_on_the_leg_the_merge_picks(tmp_path, capsys):
    v = gzip.decompress(DATA.read_bytes()).decode()
    _, co = run(tmp_path, v, coalesce_regs, "co")
    _, cofw = run(tmp_path, co, fuse_write, "fw")
    rc, out = run(tmp_path, cofw, zero_reset, "zr")
    assert rc == 0 and "(30 of them merged by coalesce_regs.py)" in capsys.readouterr().out
    _, _, assigns = dp_of(out)
    merged = [k for k in assigns if k.startswith("zr_") and "?" in assigns[k]]
    assert len(merged) == 30
    for k in merged:
        reg = k[3:]
        we = re.match(r"(\w+) \?", assigns[k]).group(1)
        assert re.match(r"%s \?" % we, assigns[f"coal_in_{reg}"])          # the same write enable picks the leg


def test_the_record_orders_the_three_passes():
    p = dict(R1P, grp_ctrl="nd", grp_coalesce=True, grp_fuse_write=True, grp_zero_reset=True)
    assert T.legal(p, R1) is None and T.key(p).endswith("/nd/co/fw/zr")
    assert "zero_reset" in T.legal(dict(R1P, grp_zero_reset=True), R1)
    s = json.loads(json.dumps(T.build_spec(p, R1, BOARD)))
    a = translate.plan(s)
    translate.check_spec(s, a["params"])
    assert a["post_hls"] == {"grp": ["coalesce_regs", "fuse_write", "zero_reset"]}
    s1 = json.loads(json.dumps(T.build_spec(dict(R1P, grp_ctrl="nd", grp_zero_reset=True), R1, BOARD)))
    assert translate.plan(s1)["post_hls"] == {"grp": ["zero_reset"]}
    assert T.core(dict(R1P, grp_ctrl="nd", grp_zero_reset=True), R1) == T.core(dict(R1P, grp_ctrl="nd"), R1)
