"""The LEAN drain (gen_drain --body lean; point parameter drain_body = lean, 2026-12-20).

    python -m pytest tests/stage2/rowsplit/test_lean_drain.py

The lean body pipelines the drain's adder tree ACROSS iterations (PP positions an iteration, one
PP-position accumulator word read ahead and stored, ONE pop site), so Bambu binds every add to its
own operator input with no binding mux. Measured (/scratch/dguarnizo/polar_lean/drain, NOTE.md): the
Bambu 2024.10 module tests are bit-exact on every shape below, the composed fixtures bit-exact on the
128-ch (W 8 and W 16) and linear (W 10) shapes. These tests pin what does not need Bambu: the C is
THE CONTRACT's summation (natively, when a clang with _BitInt is found: $LEAN_CLANG or clang-18/19 on
PATH), its loop nest reads back as the spec's, and the target makes it legal only where it was built.
"""
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
sys.path.insert(0, str(RS))
sys.path.insert(0, str(ROOT / "src"))
import translate  # noqa: E402
from design_flow.targets import rowsplit as T  # noqa: E402

# (name, gen_drain arguments): every form the target's rule emits, plus the edges of the C
# (one pass, one slice a beat, 8 inputs, the linear partial beat, the late store)
GRID = ["--npos", "64", "--nchunk", "9", "--nmb", "2", "--unswitch", "--wideacc", "--accw", "8", "--skip", "1",
        "--body", "lean"]
SHAPES = [
    ("w8_stream_select", GRID + ["--nin", "4", "--w", "8", "--pp", "4", "--slice", "select", "--adders", "16",
                                 "--stream_last"]),
    ("w16_stream_select", GRID + ["--nin", "4", "--w", "16", "--pp", "4", "--slice", "select", "--adders", "16",
                                  "--stream_last"]),
    ("w8_dump_select", GRID + ["--nin", "4", "--w", "8", "--pp", "4", "--slice", "select", "--adders", "16"]),
    ("g8_w16_stream", GRID + ["--nin", "8", "--w", "16", "--pp", "4", "--slice", "select", "--adders", "32",
                              "--stream_last"]),
    ("w16_stream_shift_late", GRID + ["--nin", "4", "--w", "16", "--pp", "4", "--adders", "8", "--stream_last",
                                      "--late_store"]),
    ("one_pass_stream", ["--npos", "64", "--nchunk", "1", "--nmb", "2", "--unswitch", "--wideacc", "--accw", "8",
                         "--skip", "1", "--body", "lean", "--nin", "4", "--w", "8", "--pp", "4", "--stream_last"]),
    ("one_slice_a_beat", GRID + ["--nin", "4", "--w", "16", "--pp", "16", "--adders", "64", "--stream_last"]),
    ("linear_w10", ["--npos", "50", "--nchunk", "9", "--nmb", "2", "--nin", "4", "--w", "10", "--unswitch",
                    "--wideacc", "--accw", "2", "--partial", "--skip", "1", "--body", "lean", "--pp", "2",
                    "--adders", "8"]),
]


def _gen(tmp_path, name, argv):
    out = tmp_path / name
    subprocess.run([sys.executable, str(RS / "gen_drain.py"), *argv, "--out", str(out)], check=True,
                   capture_output=True)
    return out


def _clang():
    for c in (os.environ.get("LEAN_CLANG"), shutil.which("clang-19"), shutil.which("clang-18"),
              "/opt/rocm-6.3.3/lib/llvm/bin/clang-18"):
        if c and os.path.exists(c):
            return c
    return None


@pytest.mark.parametrize("name,argv", SHAPES, ids=[s[0] for s in SHAPES])
def test_the_lean_c_is_the_contracts_sum(tmp_path, name, argv):
    cc = _clang()
    if cc is None:
        pytest.skip("no clang with _BitInt (set LEAN_CLANG)")
    d = _gen(tmp_path, name, argv)
    subprocess.run([cc, "-O1", "-w", "-o", str(d / "a.out"), str(d / "conv.c"), str(d / "tb.c")], check=True)
    r = subprocess.run([str(d / "a.out")], capture_output=True, text=True)
    assert r.returncode == 0 and r.stdout.startswith("PASS"), r.stdout


@pytest.mark.parametrize("stream", [True, False])
def test_the_lean_nest_reads_back_as_the_spec(tmp_path, stream):
    argv = GRID + ["--nin", "4", "--w", "8", "--pp", "4", "--slice", "select", "--adders", "16"] \
        + (["--stream_last"] if stream else [])
    c = translate.read_c(str(_gen(tmp_path, "n", argv) / "conv.c"))
    prm = {"body": "lean", "positions_per_iteration": 4, "W": 8, "stream_last": stream}
    assert translate._nest_drain(c, prm) == {"main": [("mb", 2, 1, 0), ("ps", 9, 1, 0), ("k", 8, 1, 0)]}
    with pytest.raises(translate.Refused):
        translate._nest_drain(c, dict(prm, positions_per_iteration=2))


def test_the_late_store_needs_three_words_a_pass(tmp_path):
    argv = ["--npos", "16", "--nchunk", "2", "--nmb", "1", "--nin", "2", "--w", "8", "--unswitch", "--wideacc",
            "--accw", "8", "--skip", "1", "--body", "lean", "--pp", "8", "--late_store"]
    r = subprocess.run([sys.executable, str(RS / "gen_drain.py"), *argv, "--out", str(tmp_path / "x")],
                       capture_output=True, text=True)
    assert r.returncode != 0 and "three entries" in r.stderr


WL = dict(M=128, C=128, P=28, Q=28, R=3, S=3)
P128 = dict(precision="fp32", groups=4, cols=8, block_W=8, line=1, wline=4, masters_per_afeed=2, p_w=1,
            stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0, grp_ctrl="nd",
            wline_count=1)


def test_the_rule_builds_what_was_measured():
    assert T.lean_drain(dict(P128, block_W=8)) == dict(pp=4, slice="select", late_store=False, bambu_adders=16,
                                                       units=8, states=2, beat_cycles=6.0)
    assert T.lean_drain(dict(P128, block_W=16))["beat_cycles"] == 10.0
    w10 = T.lean_drain(dict(P128, block_W=10))
    assert (w10["pp"], w10["slice"], w10["units"], w10["beat_cycles"]) == (2, "shift", 8, 11.0)


def test_lean_is_offered_and_legal_only_where_built():
    assert T.params(WL)["drain_body"] == ["shipped", "lean", "flow"]  # FF chooses (2026-12-20; flow 2026-12-21)
    lean = dict(P128, drain_body="lean")
    assert T.legal(lean, WL) is None and T.key(lean).endswith("/lean")
    assert T.legal(dict(lean, stream_last=True), WL) is None          # stream_last at any W
    assert T.legal(dict(P128, stream_last=True), WL) is not None      # the shipped body: W 16 only
    assert T.legal(dict(lean, link_bits=128), WL) is not None
    assert T.legal(dict(lean, reduce="chain"), WL) is not None
    assert T.legal(dict(lean, release="2026.11"), WL) is not None


def test_the_default_point_is_unchanged():
    assert "/lean" not in T.key(P128) and "drain_body" not in T.point_params(P128)
    assert T.predict(P128, WL)["drain_adders"] == 8


def test_the_rule_emits_only_forms_bit_exact_in_a_composed_fixture():
    # 4/shift passed its module tests and FAILED composed (translate.LEAN_COMPOSED): the flow refuses it
    for w in (8, 10, 12, 14, 16):
        r = T.lean_drain(dict(P128, block_W=w))
        assert (r["pp"], r["slice"], r["late_store"]) in translate.LEAN_COMPOSED
    assert (4, "shift", False) not in translate.LEAN_COMPOSED
