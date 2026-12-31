"""The clock FactorFlow chose: what the implementation is asked, and what the routed kernel reaches."""
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

from tests.common import SRC

from steps import Refused
from vitis import clock


def _run(tcl) -> list:
    """The commands a Tcl script runs, with the platform's clock standing in for Vivado's."""
    if not shutil.which("tclsh"):
        pytest.skip("no tclsh")
    vivado = """proc get_clocks {args} { return [lindex $args end] }
proc get_property {name of} { return 3.33333 }
proc set_multicycle_path {args} { puts "multicycle $args" }
proc set_clock_uncertainty {args} { puts "uncertainty $args" }
"""
    r = subprocess.run(["tclsh"], input=vivado + tcl, capture_output=True, text=True)
    assert not r.stderr, r.stderr
    return r.stdout.splitlines()


@pytest.mark.parametrize("mhz, cycles, uncertainty, required", [(100, 3, 0, 10.0), (110, 3, 0.909, 9.091), (115, 3, 1.304, 8.696), (120, 3, 1.667, 8.333),
                                                                (85, 4, 1.569, 11.765), (150, 2, 0, 6.667)])
def test_the_target_is_the_period_of_factorflows_clock(mhz, cycles, uncertainty, required):
    t = clock.timing(mhz)
    assert (t["requirement_ns"], t["cycles"], t["uncertainty_ns"]) == (required, cycles, uncertainty)
    out = _run(clock.constraints(mhz))
    assert out[:2] == [f"multicycle {cycles} -setup -from {clock.CLOCK} -to {clock.CLOCK}", f"multicycle {cycles - 1} -hold -from {clock.CLOCK} -to {clock.CLOCK}"]
    asked = [float(x.split()[2]) for x in out if x.startswith("uncertainty")]
    assert len(asked) == (uncertainty > 0) and abs(cycles * 1000 / 300 - sum(asked) - 1000 / mhz) < 0.001
    assert out[-1] == f"KERNEL CLOCK: {cycles} cycles of 3.33333 ns, required {required:.3f} ns"
    assert f"{required:.3f} ns" in clock.describe(mhz)


@pytest.mark.parametrize("mhz", range(20, 300, 5))
def test_a_held_unit_gets_two_periods(mhz):
    out = _run("proc get_cells {args} { return {a b c} }\nproc set_max_delay {args} { puts \"at most $args\" }\n" + clock.constraints(mhz, 3))
    (ns,) = [float(x.split()[2]) for x in out if x.endswith(f"-from {clock.CLOCK} -through {{a b c}} -to {clock.CLOCK}")]
    assert abs(ns - clock.timing(mhz)["uncertainty_ns"] - 2000 / mhz) < 0.002
    assert "-through" not in clock.constraints(mhz)
    with pytest.raises(AssertionError, match="expected 4 units held for two cycles, got 3"):
        _run("proc get_cells {args} { return {a b c} }\n" + clock.constraints(mhz, 4))


@pytest.mark.parametrize("mhz", range(20, 300, 5))
def test_the_buffers_addresses_get_two_periods(mhz):
    out = _run("proc get_cells {args} { return {a b} }\nproc set_max_delay {args} { puts \"at most $args\" }\n" + clock.constraints(mhz, 0, True))
    (ns,) = [float(x.split()[2]) for x in out if x.endswith(f"-from {{a b}} -to {clock.CLOCK}")]
    assert abs(ns - clock.timing(mhz)["uncertainty_ns"] - 2000 / mhz) < 0.002
    with pytest.raises(AssertionError, match="found no register of a buffer's address"):
        _run("proc get_cells {args} { return {} }\n" + clock.constraints(mhz, 0, True))


@pytest.mark.parametrize("mhz", [97, 0, -100, 300, None])
def test_a_clock_the_card_cannot_set_is_refused(mhz):
    with pytest.raises(Refused, match="steps of 5 MHz"):
        clock.timing(mhz)


def test_nothing_but_factorflows_clock_can_change_the_target(tmp_path):
    """The step takes one argument, reads no environment variable, and its Tcl does not either. Four builds were once
    packaged for 150 MHz by hand while FactorFlow had asked for 100."""
    script = SRC / "vitis" / "run.py"
    for extra in (["2"], ["--mc", "2"], ["--mhz=150"]):
        r = subprocess.run([sys.executable, str(script), str(tmp_path), *extra], capture_output=True, text=True)
        assert r.returncode == 1 and "python src/vitis/run.py" in r.stderr and not list(tmp_path.iterdir())
    code = "import sys; sys.path.insert(0, sys.argv[1]); from vitis import clock; print(clock.constraints(100))"
    env = {**os.environ, "MC": "2", "REQ": "6.667", "CYCLES": "2", "PLATFORM_MHZ": "200", "KERNEL_MHZ": "150", "FLOORPLAN": "0"}
    assert subprocess.run([sys.executable, "-c", code, str(SRC)], env=env, capture_output=True, text=True).stdout.strip() == clock.constraints(100).strip()
    for f in [*(SRC / "vitis").rglob("*.py"), *(SRC / "vitis").rglob("*.tcl"), SRC / "steps.py", SRC / "machine.py"]:
        assert not re.search(r"os\.environ|getenv|::env|argparse", f.read_text()), f


REPORT = """| Intra Clock Table
  {c}  {wns}  0.000
| Inter Clock Table

From Clock:  {c}
  To Clock:  {c}

  Requirement:            {requirement}ns  ({c} rise@{requirement}ns)
{uu}"""


def _build(tmp_path, wns="0.058", requirement="10.000", uu=None, logged="10.000"):
    """A folder with the files of a finished build that routed() reads."""
    for f in (clock.REPORT, clock.LOG):
        (tmp_path / f).parent.mkdir(parents=True, exist_ok=True)
    line = f"    User Uncertainty             (UU):    {uu}ns\n" if uu else ""
    (tmp_path / clock.REPORT).write_text(REPORT.format(c=clock.CLOCK, wns=wns, requirement=requirement, uu=line))
    (tmp_path / clock.LOG).write_text(f"# puts \"KERNEL CLOCK: x\"\nKERNEL CLOCK: 3 cycles of 3.333 ns, required {logged} ns\n" if logged else "")
    return tmp_path


def test_the_routed_clock_is_the_period_less_the_slack(tmp_path):
    assert clock.routed(_build(tmp_path), 100)["fmax_mhz"] == 100.58          # the 64-channel design of 2026-11-15
    assert clock.routed(_build(tmp_path, wns="-0.500"), 100)["fmax_mhz"] == 95.24
    assert clock.routed(_build(tmp_path, wns="0.000", uu="1.667", logged="8.333"), 120)["fmax_mhz"] == 120
    held = _build(tmp_path, wns="-1.000", requirement="11.667", uu="1.667", logged="5.000")       # the worst path has two periods
    assert clock.routed(held, 200)["fmax_mhz"] == 166.67 and clock.routed(held, 200)["requirement_ns"] == 5


@pytest.mark.parametrize("mhz, build, why", [
    (100, dict(requirement="6.667"), r"timed the kernel at 6.667 ns \(150 MHz\), FactorFlow's 100 MHz is 10.000"),
    (100, dict(logged="6.667"), "asked for .'6.667'., FactorFlow's 100 MHz is 10.000"),
    (100, dict(logged=None), "asked for no period"), (120, dict(logged="8.333"), "timed the kernel at 10.000"),
    (100, dict(uu="1.667"), "timed the kernel at 8.333"), (120, dict(uu="1.667"), "FactorFlow's 120 MHz is 8.333")])
def test_a_build_timed_at_another_period_is_refused(tmp_path, mhz, build, why):
    with pytest.raises(Refused, match=why):
        clock.routed(_build(tmp_path, **build), mhz)


def _xclbinutil(sections):
    """Stands in for xclbinutil on a file that is a JSON of its sections."""
    def run(arguments, log):
        words = arguments.split()
        value = lambda option: [words[i + 1] for i, w in enumerate(words) if w == option]            # noqa: E731
        data = json.loads(open(value("--input")[0]).read())
        for x in value("--dump-section"):
            name, _, file = x.split(":")
            open(file, "w").write(data[name])
        for x in value("--replace-section"):
            name, _, file = x.split(":")
            data[name] = open(file).read()
        if value("--output"):
            open(value("--output")[0], "w").write(json.dumps(data))
    return run


SECTIONS = {"BITSTREAM": "bits", "CLOCK_FREQ_TOPOLOGY": json.dumps({"clock_freq_topology": {"m_clock_freq": [
    {"m_name": "DATA_CLK", "m_freq_Mhz": "300"}, {"m_name": "hbm_aclk", "m_freq_Mhz": "450"}]}}),
    "EMBEDDED_METADATA": '<clock port="DATA_CLK" frequency="300.0MHz"/><clock port="KERNEL_CLK" frequency="500.0MHz"/>',
    "SYSTEM_METADATA": '{"achieved_frequency": 300, "x": {"achieved_frequency": 500}}'}


def test_setting_the_clock_changes_the_three_places_that_name_it(tmp_path, monkeypatch):
    monkeypatch.setattr(clock, "_xclbinutil", _xclbinutil(SECTIONS))
    (tmp_path / "in").write_text(json.dumps(SECTIONS))
    clock.set_clock(tmp_path / "in", 100, tmp_path / "out")
    out = json.loads((tmp_path / "out").read_text())
    assert clock.declared_mhz(tmp_path / "in") == 300 and clock.declared_mhz(tmp_path / "out") == 100
    assert out["EMBEDDED_METADATA"] == SECTIONS["EMBEDDED_METADATA"].replace("300.0", "100.0")
    assert out["SYSTEM_METADATA"] == SECTIONS["SYSTEM_METADATA"].replace("300", "100.0") and out["BITSTREAM"] == "bits"


def test_a_file_with_two_candidates_is_not_changed(tmp_path, monkeypatch):
    monkeypatch.setattr(clock, "_xclbinutil", _xclbinutil(SECTIONS))
    (tmp_path / "in").write_text(json.dumps(dict(SECTIONS, SYSTEM_METADATA=SECTIONS["SYSTEM_METADATA"].replace("500", "300"))))
    with pytest.raises(Refused, match="names 2 clocks"):
        clock.set_clock(tmp_path / "in", 100, tmp_path / "out")
    assert not (tmp_path / "out").exists()
