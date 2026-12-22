"""The weight feeder's ONE-LINE AXI cache (params.wline_count 1 -> gen_small --wline-count 1 ->
`#pragma HLS cache ... line_count=1`) and the post-HLS fix that makes Bambu 2024.10's RTL of it
well defined (src/design_flow/rowsplit/cache_index_fix.py).

    python -m pytest tests/stage2/rowsplit/test_one_line_cache.py

WHY THIS FILE EXISTS (HANG, 2026-12-18, /scratch/dguarnizo/polar_chain/hang). FactorFlow's free
512-ch #1 (4g8c/W10/.../nd/lin/lc1) passed the composed Verilator fixture bit-exact and then HUNG
in the shipped-form xsim fixture: Bambu's IOB_cache_memory at LINE_OFF_W = 0 (one line) assigns
its `index` wire only under `generate if (LINE_OFF_W > 0)` and keeps the one-way tag in an
IOB_ram_sp with a ZERO-width address. Verilator reads the floating net as 0; xsim reads X, the
cache never missed, the wfeed pushed zeros without one AXI read and stopped a pass short.
Every check the flow had was blind to it: stage 2's C is correct, the C-level module tests never
see Bambu's cache, and the composed fixture ran Verilator. What would have caught it is what this
file pins: Bambu's own Verilog for the one-line cache, linted (Verilator -Wall names the undriven
net) before and after the fix, and the end-to-end path stage 2 -> Bambu -> fix -> lint.

data/bambu2410_wfeed_line1.v.gz is Bambu 2024.10's top_level.v (vendored clang16 build, the flow's
flags from bambu_target.py) for the wfeed of FactorFlow's pinned point
6,256,7,7,3,3 2g2c/W10/l1/lw8/m2/pw2/dump/nd/lin/lc1 (polar_chain/hang/mini/s2/v_wfeed), unmodified.
That point's shipped form hung in xsim without the fix and ran 384/384 bit-exact, 22,384 cycles
(= Verilator's 22,383 + 1), with it.
"""
import gzip
import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
sys.path.insert(0, str(RS))
sys.path.insert(0, str(ROOT / "src"))
import bambu_target  # noqa: E402
import cache_index_fix as cif  # noqa: E402
import translate  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

DATA = pathlib.Path(__file__).parent / "data" / "bambu2410_wfeed_line1.v.gz"
VERILATOR = shutil.which("verilator")
needs_verilator = pytest.mark.skipif(VERILATOR is None, reason="verilator not on PATH")
UNDRIVEN_INDEX = re.compile(r"UNDRIVEN: .*Signal is not driven: 'index'")
ZERO_WIDTH_ADDR = ("Input port connection 'addr' expects 2 bits", "requires 1 bit index, not 2 bits")


def bambu_wfeed():
    return gzip.decompress(DATA.read_bytes()).decode()


def lint(tmp_path, text, name="w.v"):
    f = tmp_path / name
    f.write_text(text)
    r = subprocess.run([VERILATOR, "--lint-only", "-Wall", "-Wno-fatal", "-Wno-TIMESCALEMOD",
                        "--top-module", "top_level", str(f)], capture_output=True, text=True, timeout=900)
    return r.stderr


def test_the_vendored_wfeed_is_one_line_one_way_write_through():
    t = bambu_wfeed()
    assert re.search(r"\.N_WAYS\(1\),\s*\.LINE_OFF_W\(0\),", t)
    assert ".WRITE_POL(0)" in t
    assert cif.one_line_prefixes(t) == [""]          # Bambu's own file: no namespace prefix yet


@needs_verilator
def test_bambu_leaves_the_index_undriven_and_the_tag_address_zero_width(tmp_path):
    err = lint(tmp_path, bambu_wfeed())
    assert UNDRIVEN_INDEX.search(err), err[-2000:]
    assert all(w in err for w in ZERO_WIDTH_ADDR), err[-2000:]


@needs_verilator
def test_the_fixed_cache_has_no_undriven_net_and_no_zero_width_address(tmp_path):
    fixed, patched = cif.fix(bambu_wfeed())
    assert patched == ["IOB_cache_memory"]
    err = lint(tmp_path, fixed)
    assert "UNDRIVEN" not in err, err[-2000:]
    assert not any(w in err for w in ZERO_WIDTH_ADDR), err[-2000:]


def test_the_fix_is_exactly_the_index_branch_and_the_tag_address_width():
    t = bambu_wfeed()
    fixed, _ = cif.fix(t)
    added = fixed.count("\n") - t.count("\n")
    assert added == 5                                 # else / begin / index / index_reg / end
    assert fixed.count("IOB_ram_sp #(.BITSIZE_addr(INDEX_W),") == t.count("IOB_ram_sp #(.BITSIZE_addr(LINE_OFF_W),") == 4
    # undo both edits -> Bambu's text, byte for byte
    undo = re.sub(r"\n[ \t]*else   /\* line_count 1:.*?\n[ \t]*end(?=[ \t]*\n[ \t]*endgenerate)", "", fixed, count=1, flags=re.S)
    undo = undo.replace("IOB_ram_sp #(.BITSIZE_addr(INDEX_W),   /* cache_index_fix.py */", "IOB_ram_sp #(.BITSIZE_addr(LINE_OFF_W),")
    assert undo == t


def test_a_kernel_without_a_one_line_cache_is_copied_byte_for_byte():
    t = bambu_wfeed().replace(".LINE_OFF_W(0),", ".LINE_OFF_W(2),")   # the writer's line_count 4
    assert cif.fix(t) == (t, [])
    assert cif.fix("module top_level(); endmodule\n") == ("module top_level(); endmodule\n", [])


def test_the_assembled_namespace_is_fixed_and_the_fix_is_idempotent():
    t = re.sub(r"(?<![\w$])(IOB_\w+)", r"wfeed0_\1", bambu_wfeed())   # assemble_rowsplit.sh's prefixing
    fixed, patched = cif.fix(t)
    assert patched == ["wfeed0_IOB_cache_memory"]
    assert cif.fix(fixed) == (fixed, [])


@pytest.mark.parametrize("edit, why", [
    (lambda t: t.replace(".WRITE_POL(0)", ".WRITE_POL(1)", 1), "write-through"),
    (lambda t: t.replace(".LINE_OFF_W(0)", ".LINE_OFF_W(L)", 1), "not a literal"),
    (lambda t: re.sub(r"\n[ \t]*assign index_reg = addr_reg[^\n]*", "", t, count=1), "expected ONE"),
])
def test_a_cache_the_fix_does_not_know_is_refused_by_name(edit, why):
    with pytest.raises(SystemExit, match=why):
        cif.fix(edit(bambu_wfeed()))


def test_the_flow_fixes_the_assembled_kernel_before_anything_reads_it():
    mk = (RS / "mk_deploy.sh").read_text()
    assert (mk.index("assemble_rowsplit.sh $S") < mk.index("cache_index_fix.py $S/verilog1/top_level.v $S/verilog1/top_level.v")
            < mk.index("splice_vendor.py"))
    rf = (RS / "run_fixture.sh").read_text()
    assert (rf.index("assemble_rowsplit.sh $D") < rf.index("cache_index_fix.py $D/verilog1/top_level.v $D/verilog1/top_level.v")
            < rf.index("fixture.py $D"))


@pytest.mark.slow
@needs_verilator
@pytest.mark.skipif(not pathlib.Path(bambu_target.settings("2024.10")).exists(), reason="Bambu 2024.10 not here")
def test_stage2s_one_line_feeder_through_bambu_ships_a_driven_cache(tmp_path):
    """stage 2 (wline_count 1) -> gen_small -> Bambu 2024.10 -> cache_index_fix -> lint: the path that hung."""
    p = dict(precision="fp32", groups=2, cols=2, block_W=10, line=1, wline=8, masters_per_afeed=2, p_w=2,
             stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0,
             grp_ctrl="nd", linear=True, wline_count=1)
    wl = dict(M=6, C=256, P=7, Q=7, R=3, S=3)
    assert T.legal(p, wl) is None, T.legal(p, wl)
    s = json.loads(json.dumps(T.build_spec(p, wl, T.board("alveo-u55c"))))
    g = translate.plan(s)["generators"]["small"]
    r = subprocess.run([sys.executable, str(RS / "gen_small.py"), *map(str, g), "--out", str(tmp_path)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-800:]
    wf = tmp_path / "v_wfeed"
    assert "line_count=1 line_size=8" in (wf / "conv.c").read_text()
    r = subprocess.run(["bash", "-c", f"source {bambu_target.settings('2024.10')} && cd {wf} && "
                        f"timeout 1200 {bambu_target.flags('2024.10')} > hls.log 2>&1"],
                       capture_output=True, text=True)
    assert r.returncode == 0 and (wf / "top_level.v").exists(), (wf / "hls.log").read_text()[-1500:]
    raw = (wf / "top_level.v").read_text()
    assert UNDRIVEN_INDEX.search(lint(tmp_path, raw, "raw.v"))      # still Bambu's defect: the fix is needed
    fixed, patched = cif.fix(raw)
    assert patched == ["IOB_cache_memory"]
    err = lint(tmp_path, fixed, "fixed.v")
    assert "UNDRIVEN" not in err and not any(w in err for w in ZERO_WIDTH_ADDR), err[-2000:]
