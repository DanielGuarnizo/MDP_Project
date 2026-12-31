"""FactorFlow's own output, straight into the generator."""
import json
import subprocess
import sys

import pytest

from tests.common import SRC

import steps
from generator import run


@pytest.mark.slow
@pytest.mark.parametrize("layer", [dict(M=16, C=32, P=7, Q=7, R=3, S=3), dict(M=24, C=48, P=14, Q=14, R=1, S=1)])
def test_a_choice_of_factorflow_generates(tmp_path, layer):
    config = tmp_path / "L" / "config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"workload": layer, "precision": "fp32", "board": "alveo-u55c"}))
    r = subprocess.run([sys.executable, str(SRC.parent / "FactorFlow" / "main_cli.py"), str(config)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout[-800:] + r.stderr[-800:]
    run.step(config.parent / "1_factorflow", config.parent / "2_c")
    assert steps.read(config.parent / "2_c" / "design.json")["kind"] == "choice"
