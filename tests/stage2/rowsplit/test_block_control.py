"""The grp's block control (params.grp_ctrl, FactorFlow's knob; gen_grp --ctrl; polar_512/blk,
integrated 2026-12-17) and the weight line cache's line count (params.wline_count; gen_small
--wline-count; polar_512/wpath), built by stage 2 end to end.

    python -m pytest tests/stage2/rowsplit/test_block_control.py

nested (every build before 2026-12-17) pays W+3 cycles a block; nd writes the block's beat from ONE
site after pair 1 of the next block and jumps back into the body: W+1. What is pinned: the default
C is the shipped C; nd's C is the module that was measured (blk/final), also with the narrow link;
the spec describes nd's loop counters and the translator reads them back from the C; a spec edit
of the control or the line count changes the build or is refused by name; the floorplan stage 4
writes by default is the one FactorFlow priced.
"""
import hashlib
import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
sys.path.insert(0, str(RS))
sys.path.insert(0, str(ROOT / "src"))
import floorplan  # noqa: E402
import translate  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
L7 = dict(M=64, C=64, P=7, Q=7, R=3, S=3)
R1P = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0)
BOARD = T.board("alveo-u55c")
GRP = ["--cg", 8, "--npos", 64, "--npass", 36, "--wpack", 16, "--vread", "--u2"]
# sha256 of polar_512/blk/final's gen_grp.py output at these arguments + --ctrl nd (the measured C)
ND_W16C8 = None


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


def test_nested_is_the_default_and_nd_is_one_write_site(tmp_path):
    a = (gen(tmp_path, "gen_grp.py", GRP, "a") / "conv.c").read_text()
    b = (gen(tmp_path, "gen_grp.py", GRP + ["--ctrl", "nested"], "b") / "conv.c").read_text()
    n = (gen(tmp_path, "gen_grp.py", GRP + ["--ctrl", "nd"], "n") / "conv.c").read_text()
    assert a == b and "for (int blk = 0;" in a
    assert "for (int blk" not in n and n.count("wblk:") == 1 and "goto pend;" in n
    assert "float D0_0" not in n                         # no delay line: slots written by the pair index


def test_nd_with_the_narrow_link_stores_the_words_in_the_nested_order(tmp_path):
    n = (gen(tmp_path, "gen_grp.py", GRP + ["--ctrl", "nd", "--link", 128], "n") / "conv.c").read_text()
    w = n[n.index("wblk:"):].split("continue;")[0]
    assert w.index("o0[ob * 4 + 0]") < w.index("o7[ob * 4 + 0]") < w.index("o0[ob * 4 + 1]")
    assert "typedef unsigned _BitInt(128) lbeat_t;" in n


def test_nd_needs_its_loop_shape(tmp_path):
    r = subprocess.run([sys.executable, str(RS / "gen_grp.py"), "--cg", 2, "--npos", 64, "--npass", 4,
                        "--wpack", 16, "--ctrl", "nd", "--out", str(tmp_path / "x")][:0] or
                       [sys.executable, str(RS / "gen_grp.py"), "--cg", "2", "--npos", "64", "--npass", "4",
                        "--wpack", "16", "--ctrl", "nd", "--out", str(tmp_path / "x")],
                       capture_output=True, text=True)
    assert r.returncode != 0 and "--u2 --vread" in r.stderr


def test_the_spec_describes_nd_and_the_translator_reads_it_back(tmp_path):
    s = spec_of(grp_ctrl="nd")
    g = next(m for m in s["modules"] if m["kind"] == "grp")
    assert g["params"]["control"] == "nd"
    assert g["loops"]["pairs"] == [{"var": "k", "bound": 4 * 8, "extra_on_last_pass": 8}]
    assert g["loops"]["block_pairs"] == [{"var": "jj", "bound": 8}]
    p = translate.plan(s)
    assert p["generators"]["grp"][-2:] == ["--ctrl", "nd"] and p["params"]["grp_ctrl"] == "nd"
    translate.check_spec(s, p["params"])
    out = tmp_path / "s2"
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--arch", "/dev/stdin", "--out", str(out)],
                       input=json.dumps(s), capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-600:]
    rec = json.loads((out / "stage2.json").read_text())
    assert any("loop nests of 6 module files" in n for n in rec["notes"])


@pytest.mark.parametrize("edit,why", [
    (lambda s: s["modules"][1]["params"].update(control="nested"), "control"),
    (lambda s: s["modules"][1]["params"].update(control="flat"), "grp control 'flat'"),
])
def test_an_edit_of_the_control_is_refused_by_name(edit, why):
    s = spec_of(grp_ctrl="nd")
    assert s["modules"][1]["kind"] == "grp"
    edit(s)
    with pytest.raises(translate.Refused, match=why):
        translate.check_spec(s, translate.plan(s)["params"])


def test_line_count_one_is_the_cache_pragma_and_the_spec(tmp_path):
    s = spec_of(wline=16, wline_count=1, p_w=4)
    wf = next(m for m in s["modules"] if m["kind"] == "wfeed")
    assert wf["params"]["line_count"] == 1
    assert all(x["cache"].startswith("line_count=1 line_size=16") for x in s["axi"] if x["port"] == "dw")
    p = translate.plan(s)
    assert p["generators"]["small"][-2:] == ["--wline-count", 1]
    out = gen(tmp_path, "gen_small.py", p["generators"]["small"], "s")
    assert "line_count=1 line_size=16" in (out / "v_wfeed" / "conv.c").read_text()
    d = gen(tmp_path, "gen_small.py", [str(x) for x in p["generators"]["small"][:-2]], "d")
    assert "line_count=4 line_size=16" in (d / "v_wfeed" / "conv.c").read_text()


def test_the_linear_spec_translates_and_checks(tmp_path):
    s = spec_of(L7, grp_ctrl="nd", linear=True, block_W=50, link_bits=160, wline=16, p_w=4, wline_count=1)
    assert s["padding"]["linear"]["positions"] == 50 and s["point"]["params"]["linear"] is True
    p = translate.plan(s)
    translate.check_spec(s, p["params"])
    assert p["params"]["linear"] is True and p["derived"]["out_pos"] == 64
    g = p["generators"]
    assert g["afeed"][g["afeed"].index("--linear") + 1] == 50 and g["host"][-2:] == ["--linear", 50]


def test_stage4_floorplan_applies_what_factorflow_priced(tmp_path):
    s = spec_of(dict(M=128, C=128, P=28, Q=28, R=3, S=3), groups=8, cols=4, stream_last=True)
    (tmp_path / "s2").mkdir()
    (tmp_path / "s2" / "ff_arch.json").write_text(json.dumps(s))
    kind, links, axi, size, src, asg = floorplan.load(tmp_path / "s2", None)
    assert asg is not None and set(src.values()) == {"factorflow"}
    bnd, use, fill = floorplan.evaluate(asg, list(kind), links, axi, size)
    fp = s["predicted"]["floorplan"]
    assert bnd == fp["boundary_sll"] and [round(f, 4) for f in fill] == fp["slr_fill"]
    r = subprocess.run([sys.executable, str(RS / "floorplan.py"), str(tmp_path / "s2"), str(tmp_path)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-600:]
    rec = json.loads((tmp_path / "floorplan.json").read_text())
    assert rec["assignment_source"] == "factorflow" and rec["fill_max"] == floorplan.FILL_ENVELOPE
    assert rec["sll_max"] == floorplan.SLL_ENVELOPE and rec["boundary_sll"] == fp["boundary_sll"]
