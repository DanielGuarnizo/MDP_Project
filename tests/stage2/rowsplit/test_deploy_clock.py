"""FactorFlow's kernel clock reaches the deploy: ff_arch.json clock.kernel_mhz -> stage2.json ->
mk_deploy.sh (deploy_clock.py -> kernel_clock.json) -> patch_clock.sh after the build.

    python -m pytest tests/stage2/rowsplit/test_deploy_clock.py

The Phase B review found the clock never reached the bitstream (no frequency setting, no patch
step). Proved end to end on the routed rso xclbin (2026-11-14, /scratch/dguarnizo/polar_c/clk):
patch_clock.sh at FactorFlow's 100 MHz wrote a patch whose CLOCK_FREQ_TOPOLOGY and
EMBEDDED_METADATA are byte-identical to the shipped dRP2/rso/patch100 (the one that ran on the
card) with the BITSTREAM section unchanged. These tests pin the refusals, which need no build.
"""
import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
DATA = pathlib.Path(__file__).resolve().parent / "data"
RPT = "build/vpp/reports/link/imp/impl_1_hw_bb_locked_timing_summary_postroute_physopted.rpt"


def _stage2(tmp_path, name):
    out = tmp_path / name
    r = subprocess.run([sys.executable, str(RS / "stage2.py"), "--arch", str(DATA / f"{name}_ff_arch.json"),
                        "--out", str(out)], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    return out / "stage2.json"


def test_the_spec_clock_reaches_kernel_clock_json(tmp_path):
    """R2 is pinned at 85 MHz (pe = bambu is 'failed' above 87.2 on 2024.10): 85 reaches the deploy."""
    rec = _stage2(tmp_path, "r2")
    want = json.loads((DATA / "r2_ff_arch.json").read_text())["clock"]["kernel_mhz"]
    kc = tmp_path / "kernel_clock.json"
    r = subprocess.run([sys.executable, str(RS / "deploy_clock.py"), str(rec), str(kc)], capture_output=True, text=True)
    assert r.returncode == 0 and want == 85 and json.loads(kc.read_text())["kernel_mhz"] == want


def test_a_record_without_a_clock_is_refused(tmp_path):
    rec = tmp_path / "stage2.json"
    rec.write_text(json.dumps({"derived": {}, "predicted": {}}))
    r = subprocess.run([sys.executable, str(RS / "deploy_clock.py"), str(rec), str(tmp_path / "k.json")],
                       capture_output=True, text=True)
    assert r.returncode == 2 and "REFUSED" in r.stdout


def _report(wns, req="10.000", freq="300.000"):
    """The three parts of a routed timing summary routed_clock.py reads, in Vivado's layout
    (copied from dRP2/rso's postroute_physopted report, widths shortened)."""
    return ("| Clock Summary\n-----\nClock    Waveform(ns)   Period(ns)   Frequency(MHz)\n"
            "  clk_kernel_00_unbuffered_net   {0.000 1.667}   3.333   %s\n"
            "| Intra Clock Table\n------\nclk_kernel_00_unbuffered_net  %s  0.000\n"
            "| Inter Clock Table\n\nFrom Clock:  clk_kernel_00_unbuffered_net\n  To Clock:  clk_kernel_00_unbuffered_net\n\n"
            "Slack (MET) :   %sns\n  Requirement:            %sns  (clk_kernel_00_unbuffered_net rise@%s)\n"
            % (freq, wns, wns.lstrip("-"), req, req))


def _deploy(tmp_path, mhz, wns, mc=3, req=None, log_mc=None):
    d = tmp_path / f"dep{mhz}"
    (d / "xo").mkdir(parents=True)
    (d / "xo" / "panda.xclbin").write_bytes(b"not a real xclbin")
    (d / RPT).parent.mkdir(parents=True)
    (d / RPT).write_text(_report(wns, req or "%.3f" % (mc * 1000 / 300)))
    (d / "pre_impl_relax.tcl").write_text("set MC %d\nset c [get_clocks clk_kernel_00_unbuffered_net]\n" % mc)
    if log_mc is not None:
        lg = d / "build/vpp/logs/link/imp/impl_1_runme.log"
        lg.parent.mkdir(parents=True)
        lg.write_text("RELAX: clock clk_kernel_00_unbuffered_net period 3.333 ns, multicycle %d -> effective "
                      "target %.3f ns\n" % (log_mc, 3.333 * log_mc))
    (d / "kernel_clock.json").write_text(json.dumps({"kernel_mhz": mhz}))
    return subprocess.run(["bash", str(RS / "patch_clock.sh"), str(d)], capture_output=True, text=True)


def test_a_clock_off_xrts_5_mhz_grid_is_refused(tmp_path):
    r = _deploy(tmp_path, 97, "0.100")
    assert r.returncode == 2 and "multiple of 5 MHz" in r.stdout


def test_a_clock_above_the_routed_fmax_is_refused(tmp_path):
    r = _deploy(tmp_path, 100, "-0.500")         # fmax = 1000 / 10.5 = 95.24 MHz
    assert r.returncode == 2 and "above the routed kernel fmax 95.24" in r.stdout
    assert not (tmp_path / "dep100" / "patch100").exists()


def test_mk_deploy_makes_the_build_end_with_the_clock_patch(tmp_path):
    """mk_deploy.sh appends patch_clock.sh to the deploy's build_all.sh (its block run here on a
    skeleton-shaped build_all.sh): the build's last step patches, and a refusal is said loudly.
    Proved on the routed rso xclbin (/scratch/dguarnizo/polar_c/c3/depsim, 2026-11-15): the step
    wrote patch100 with CLOCK_FREQ_TOPOLOGY byte-identical to the shipped dRP2/rso/patch100."""
    t = (RS / "mk_deploy.sh").read_text()
    block = t[t.index("# ... and the build ends"):]
    block = block[:block.index("\nEOF\n") + 5]
    d = tmp_path / "dep97"
    _deploy(tmp_path, 97, "0.100")                                   # a deploy patch_clock refuses
    (d / "build_all.sh").write_text('#!/bin/bash\nset -eo pipefail\n'
                                    'DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"\n')
    r = subprocess.run(["bash", "-c", "set -e\n" + block], env={"HERE": str(RS), "DEP": str(d), "PATH": "/usr/bin:/bin"},
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "patch_clock.sh" in (d / "build_all.sh").read_text()
    b = subprocess.run(["bash", str(d / "build_all.sh")], capture_output=True, text=True)
    assert b.returncode == 0 and "multiple of 5 MHz" in b.stdout and "CLOCK PATCH NOT APPLIED" in b.stdout


# ---- the routed fmax is 1000 / (3.333 ns x MC - WNS), not 1000 / (10 - WNS) (Phase C review, major 1)

def _fmax(d):
    r = subprocess.run([sys.executable, str(RS / "routed_clock.py"), str(d)], capture_output=True, text=True)
    return r.returncode, (json.loads(r.stdout) if r.returncode == 0 else r.stdout)


def test_mc4_target_is_13_333_ns_so_100_mhz_is_refused(tmp_path):
    """The review's case: MC 4 (the fp32 D bitstream's 13.333 ns target), WNS 0.000 -> fmax 75 MHz.
    The old 1000 / (10 - WNS) said 100 and would have let FactorFlow's 100 MHz through."""
    r = _deploy(tmp_path, 100, "0.000", mc=4, log_mc=4)
    assert r.returncode == 2 and "above the routed kernel fmax 75.0 MHz" in r.stdout and "MC 4" in r.stdout
    assert not (tmp_path / "dep100" / "patch100").exists()
    rc, f = _fmax(tmp_path / "dep100")
    assert rc == 0 and f["mc"] == 4 and abs(f["target_ns"] - 13.3333) < 1e-3 and f["fmax_mhz"] == 75.0


def test_mc3_target_is_10_ns(tmp_path):
    _deploy(tmp_path, 100, "0.058", mc=3, log_mc=3)
    rc, f = _fmax(tmp_path / "dep100")
    assert rc == 0 and f["mc"] == 3 and f["fmax_mhz"] == 100.58          # rso's routed WNS (F243)


def test_a_requirement_that_is_not_period_x_mc_is_refused(tmp_path):
    """The deploy says MC 4 but the report timed the kernel paths at 10.000 ns (MC 3)."""
    r = _deploy(tmp_path, 75, "0.000", mc=4, req="10.000")
    assert r.returncode == 2 and "Requirement is 10.000 ns" in r.stdout


def test_a_relax_that_did_not_run_as_the_deploy_says_is_refused(tmp_path):
    r = _deploy(tmp_path, 75, "0.000", mc=4, log_mc=3)
    assert r.returncode == 2 and "ran multicycle" in r.stdout


@pytest.mark.parametrize("deploy,mc,fmax", [
    ("/scratch/dguarnizo/dRP2/rso", 3, 100.58),           # 64-ch, routed WNS +0.058 (F243), ran at 100 MHz (F244)
    ("/scratch/dguarnizo/dRP3/s2n1_b2611", 3, 100.95),    # 128-ch on Bambu 2026.11, WNS +0.094 (F255)
    ("/scratch/dguarnizo/dD/c32w16tree", 4, 75.0),        # D, MC 4, WNS 0.000: 13.333 ns -> 75 MHz
])
def test_real_routed_reports(deploy, mc, fmax):
    if not (pathlib.Path(deploy) / RPT).exists():
        pytest.skip(f"{deploy} not on this machine")
    rc, f = _fmax(deploy)
    assert rc == 0 and f["mc"] == mc and f["fmax_mhz"] == fmax and f["path_requirement_ns"] == round(mc * 10 / 3, 3)
