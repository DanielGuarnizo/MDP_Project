"""FactorFlow's command line, the features stage 1 uses: --objective, --json and
architecture spaces. Checked on a toy GEMM architecture, independent of the
design flow's hardware description.
"""
import json
import subprocess
import sys

import pytest

from .common import FF_DIR

SPACE = '''
from computations import gemm_coupling
from levels import MemLevel, FanoutLevel, ComputeLevel
from arch import Arch

def toy(name, mesh, lut):
    arch = Arch([
        MemLevel(name="DRAM", size=2**64-1, value_access_energy=1.0,
                 read_bandwidth=64, write_bandwidth=64, bypasses=[]),
        FanoutLevel(name="Cols", mesh=mesh, dims=["M"]),
        MemLevel(name="Registers", size=4, value_access_energy=0.1,
                 read_bandwidth=2, write_bandwidth=2,
                 factors_constraints={"M": 1, "K": 1, "N": 1}, bypasses=[]),
        ComputeLevel(name="Compute", mesh=1, compute_energy=1.0, cycles=1),
    ], coupling=gemm_coupling, name=name)
    arch.resources = {"lut": lut}
    return arch

# A twin of "mesh8" ties with it; "mesh16" is fastest but over budget.
arch_space = [toy("mesh2", 2, 10), toy("mesh8", 8, 100), toy("mesh8-twin", 8, 100),
              toy("mesh16", 16, 1000)]
resource_budget = {"lut": 500}
'''


def cli(tmp_path, *args):
    out = tmp_path / "result.json"
    r = subprocess.run([sys.executable, "main_cli.py", *map(str, args), "--json", str(out)],
                       cwd=FF_DIR, capture_output=True, text=True, timeout=600)
    return r, (json.loads(out.read_text()) if out.exists() else None)


@pytest.fixture
def space(tmp_path):
    p = tmp_path / "space.py"
    p.write_text(SPACE)
    return p


def test_space_drops_what_exceeds_the_budget_and_keeps_the_best(tmp_path, space):
    r, res = cli(tmp_path, space, 16, 16, 16, "--threads", "1", "--objective", "latency")
    assert r.returncode == 0, r.stderr[-2000:]
    by = {c["name"]: c for c in res["candidates"]}
    assert by["mesh16"]["status"] == "over budget" and by["mesh16"]["over"] == {"lut": [1000, 500]}
    assert by["mesh2"]["latency"] > by["mesh8"]["latency"]
    assert res["chosen"] == "mesh8"
    assert "Chosen architecture: mesh8" in r.stdout


def test_ties_go_to_the_earlier_architecture(tmp_path, space):
    r, res = cli(tmp_path, space, 16, 16, 16, "--threads", "1", "--objective", "latency")
    by = {c["name"]: c for c in res["candidates"]}
    assert by["mesh8"]["latency"] == by["mesh8-twin"]["latency"]
    assert res["chosen"] == "mesh8"


def test_json_reports_loops_and_traffic_per_level(tmp_path, space):
    r, res = cli(tmp_path, space, 16, 16, 16, "--threads", "1", "--objective", "latency")
    chosen = next(c for c in res["candidates"] if c["name"] == res["chosen"])
    levels = {lv["name"]: lv for lv in chosen["levels"]}
    assert levels["Cols"]["factors"] == {"M": 8}
    assert levels["DRAM"]["reads"]["in"] > 0 and "latency" in levels["DRAM"]
    assert res["settings"]["OBJECTIVE"] == "latency" and res["settings"]["MULTITHREADED"] is False


def test_unknown_objective_is_refused(tmp_path, space):
    r, _ = cli(tmp_path, space, 16, 16, 16, "--objective", "fastest")
    assert r.returncode == 1 and "unknown objective" in r.stdout


def test_single_architecture_files_are_unchanged(tmp_path):
    """A file defining `arch` runs as before; --json then reports that one."""
    p = tmp_path / "one.py"
    p.write_text(SPACE + "\narch = arch_space[1]\ndel arch_space\n")
    r, res = cli(tmp_path, p, 16, 16, 16, "--threads", "1")
    assert r.returncode == 0, r.stderr[-2000:]
    assert "Architecture space" not in r.stdout and "Objective:" not in r.stdout
    assert res["chosen"] == "mesh8" and len(res["candidates"]) == 1
    assert res["settings"]["OBJECTIVE"] == "wart"
