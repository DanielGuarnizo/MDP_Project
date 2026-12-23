"""FactorFlow's two commands: main_cli.py takes a config.json and nothing else; mapper_cli.py is FactorFlow's original
use, one computation on one hand-written architecture."""
import json
import subprocess
import sys

import pytest

from .common import FF_DIR

GOOD = {"workload": {"M": 128, "C": 128, "P": 28, "Q": 28, "R": 3, "S": 3}, "precision": "fp32", "board": "alveo-u55c"}


def run(script, *args):
    return subprocess.run([sys.executable, script, *map(str, args)], cwd=FF_DIR, capture_output=True, text=True, timeout=600)


def without(d, k):
    return {x: v for x, v in d.items() if x != k}


@pytest.mark.parametrize("cfg, why", [
    (dict(GOOD, objective="time"), "unknown objective"),
    (dict(GOOD, budget={"lut": 1}), "every other decision is FactorFlow's"),
    (without(GOOD, "board"), "missing board"),
    (dict(GOOD, workload=dict(GOOD["workload"], Pstride=2)), "unknown Pstride"),
    (dict(GOOD, workload=without(GOOD["workload"], "S")), "missing S"),
    (dict(GOOD, workload=dict(GOOD["workload"], M=0)), "M must be a positive integer"),
    (dict(GOOD, workload=dict(GOOD["workload"], M="128")), "M must be a positive integer"),
    (dict(GOOD, workload=[128, 128, 28, 28, 3, 3]), "give the layer as"),
    (dict(GOOD, precision="int8"), "precision 'int8'"),
    (dict(GOOD, board="nope"), "unknown board 'nope'"),
    (dict(GOOD, workload=dict(GOOD["workload"], C=40)), "C = 40 is not a multiple"),
    ([GOOD], "give an object"),
])
def test_the_config_holds_the_layer_the_precision_and_the_board(tmp_path, cfg, why):
    (tmp_path / "config.json").write_text(json.dumps(cfg))
    r = run("main_cli.py", tmp_path / "config.json")
    assert r.returncode == 1 and why in r.stdout, r.stdout[-600:] + r.stderr[-600:]
    assert not (tmp_path / "1_factorflow").exists()


def test_a_config_that_is_not_json_or_not_there(tmp_path):
    (tmp_path / "config.json").write_text("{")
    assert "is not JSON" in run("main_cli.py", tmp_path / "config.json").stdout
    assert "No such file" in run("main_cli.py", tmp_path / "other.json").stdout


@pytest.mark.parametrize("extra", [["--objective", "time"], ["--out", "x"], ["-q"], ["second.json"]])
def test_the_command_takes_no_options(tmp_path, extra):
    (tmp_path / "config.json").write_text(json.dumps(GOOD))
    for args in ([tmp_path / "config.json", *extra], [*extra, tmp_path / "config.json"]):
        r = run("main_cli.py", *args)
        assert r.returncode == 1 and "takes the path of a config.json and nothing else" in r.stdout
    assert not (tmp_path / "1_factorflow").exists()


def test_the_original_factorflow_maps_a_computation_on_an_architecture():
    r = run("mapper_cli.py", "eyeriss", 16, 12, 16, "-q", "-t", "1")
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    r = run("test.py")                        # FactorFlow's own tests: the mapper against Timeloop's counts
    assert r.returncode == 0 and r.stdout.count("PASSED!") == 23, r.stdout[-800:] + r.stderr[-800:]
