"""The drain with stream_last is correct for EVERY pass count per output-channel group.

    python -m pytest tests/stage2/rowsplit/test_drain_passes.py

The Phase B review found every output wrong with stream_last and 1 or 2 passes per group (4096 of
4096 mismatches; /scratch/dguarnizo/polar_b/review/fix{2,3,4}.summary). Two different causes, both
in what the compiler may do to the C gen_drain emitted, both fixed in gen_drain.py and proved by
Bambu 2026.11 runs (unit: /scratch/dguarnizo/polar_c/drain_unit c1/c2 FAIL -> f1/f2 PASS; composed
fixtures, bit-exact: /scratch/dguarnizo/polar_c/t1/{k1top,k1g4,k3c16}, 2026-11-14). The same C is
bit-exact on Bambu 2024.10 (2026-11-18, /scratch/dguarnizo/polar_e/fx: k1g4 4096/4096 3,410 cycles,
k1top 4096/4096 6,769):

  1 pass   nothing reads the accumulator, so the skip-beat guard `acc_w[0] = 0` was a dead store:
           the compiler dropped it, its test, and the pops of the leading zero block, which was
           then consumed as data. The guard now pushes on sout (observable, never executed).
  2 passes the peeled first-pass and last-pass loops were adjacent siblings with equal trip
           counts and Bambu FUSED them, interleaving the two passes' FIFO pops. The last pass now
           stays inside the (not unrolled) ps loop as its else branch.

These tests pin the emitted shapes; the composed fixtures are the proof that they compute right.
"""
import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
sys.path.insert(0, str(RS))
import translate  # noqa: E402


def _gen(tmp_path, nch, stream=True):
    out = tmp_path / f"d{nch}{'s' if stream else 'd'}"
    argv = [sys.executable, str(RS / "gen_drain.py"), "--npos", "64", "--nchunk", str(nch), "--nmb", "3",
            "--nin", "2", "--w", "16", "--unswitch", "--wideacc", "--accw", "8", "--adders", "8",
            "--skip", "1", "--out", str(out)] + (["--stream_last"] if stream else [])
    subprocess.run(argv, check=True, capture_output=True)
    return out / "conv.c"


def _prm(nch, stream=True):
    return {"stream_last": stream, "passes_per_group": nch, "output_beats_per_group": 4}


@pytest.mark.parametrize("nch", [1, 2, 3, 9])
def test_every_pass_count_has_the_spec_loop_nest(tmp_path, nch):
    c = translate.read_c(str(_gen(tmp_path, nch)))
    nest = translate._nest_drain(c, _prm(nch))
    assert [(v, b) for v, b, *_ in nest["main"]] == [("mb", 3), ("ps", nch), ("k", 4)]


def test_one_pass_keeps_the_skip_pops_observable(tmp_path):
    t = _gen(tmp_path, 1).read_text()
    guard = [l for l in t.splitlines() if "== 1u)" in l]
    assert len(guard) == 1 and guard[0].rstrip().endswith("sout[NMB * NBO] = 0;"), guard
    assert "acc_w[0] = 0" not in t


@pytest.mark.parametrize("nch", [2, 3])
def test_two_passes_keep_the_last_pass_inside_the_ps_loop(tmp_path, nch):
    t = _gen(tmp_path, nch).read_text()
    k_loops = len(re.findall(r"for \(int k = 0; k < NB; k\+\+\)", t))
    if nch == 2:   # first and last pass are the two branches of ONE ps loop: never siblings
        assert "#pragma GCC nounroll\n        for (int ps = 0; ps < NCHUNK; ps++) {" in t and k_loops == 2
    else:          # 3+: the middle passes keep the two loops apart (fixtures R3, s128, rso)
        assert "for (int ps = 0; ps < NCHUNK - 1; ps++)" in t and k_loops == 3


def test_without_stream_last_nothing_changed(tmp_path):
    """The dump drain (the accumulator is read by the dump loop) is emitted as before."""
    for nch in (1, 2):
        t = _gen(tmp_path, nch, stream=False).read_text()
        assert "acc_w[0] = 0;" in t and "nounroll\n        for (int ps" not in t
