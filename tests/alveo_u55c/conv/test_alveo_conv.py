"""
Correctness tests for alveo-u55c x CONV.

Mirrors tests/eyeriss/conv/test_eyeriss_conv.py. These experiments live directly
under tests/alveo_u55c/conv/<exN>/ (no `generated/` subdir), each holding:
  - FF_output/FF_output.txt  -- the FactorFlow mapping (persistent)
  - config.json              -- with force=false so main.py reuses FF_output.txt

WHY THIS FILE EXISTS: until now nothing under tests/alveo_u55c/ was collected by
pytest, so `ex12_u55c` -- the project's headline 4096-PE case, and the only one
that exercises the alveo-u55c-conv architecture end to end -- was validated only
by hand. Both codegen bugs found in this project (accumulator-in-BRAM, and the
Phase-1 weight preload sitting inside the P/Q loops) showed up there and nowhere
else, so leaving it out of CI is exactly the wrong gap to have.

main.py runs _verify_sa_structure, _cpu_golden_check (seq + sa) and
_mop_runtime_check -- including the on-chip weight_tile fill counter. A zero exit
code means the generated C is structurally sound, functionally correct against the
CPU golden reference, and matches its analytic MOP expectations.

NOTE ON RUNTIME: ex12_u55c is a 4096-PE kernel (M=64 P=56 Q=56 C=64 R=3 S=3); its
mop_check compiles at -O0 and executes ~116M MACs on the CPU, so this case is
substantially slower than the small eyeriss ones. It is worth the wall-clock.
"""

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parents[3]      # tests/alveo_u55c/conv/ -> repo root
CONV_DIR = Path(__file__).parent


def _experiments():
    return [
        pytest.param(d, id=d.name)
        for d in sorted(CONV_DIR.glob("ex*"))
        if (d / "config.json").exists()
        and (d / "FF_output" / "FF_output.txt").exists()
    ]


@pytest.mark.parametrize("exp_dir", _experiments())
def test_correctness(exp_dir):
    r = subprocess.run(
        [sys.executable, "src/main.py", "--config", str(exp_dir / "config.json")],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
    )
    assert r.returncode == 0, (
        f"{exp_dir.name} FAILED:\nstdout:\n{r.stdout}\nstderr:\n{r.stderr}"
    )
