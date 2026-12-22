"""Stage 1, reproducibility: the same three inputs give the same outputs.

FactorFlow's multithreaded search returns tied candidates in thread-completion
order, so its printed mapping changed from run to run. Stage 1 runs it with one
thread; this test is what holds that in place. Only wall-clock times may differ.
"""
import re

import pytest

from .common import S1, WORKLOADS, request

FILES = ("mapping.json", "candidates.json", "FF_output.txt", "ff_result.json",
         "arch_space.py", "comp.py")
TIMING = re.compile(r'(Finished in: [0-9.]+s|"runtime_s": [0-9.e-]+)')


@pytest.mark.slow
def test_two_runs_are_identical_but_for_wall_time(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        assert S1.run(request(WORKLOADS["small"]), str(d)) == S1.EXIT_OK
    for f in FILES:
        ta = TIMING.sub("T", (a / f).read_text().replace(str(a), "OUT"))
        tb = TIMING.sub("T", (b / f).read_text().replace(str(b), "OUT"))
        assert ta == tb, f


def test_stage1_runs_factorflow_single_threaded():
    assert S1.FF_OPTIONS[:2] == ["--threads", "1"]
    assert "--objective" in S1.FF_OPTIONS
