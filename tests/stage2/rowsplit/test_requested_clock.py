"""The requested implementation clock (2026-12-22, clock study polar_clk/RESULTS.md): per stage.

    python -m pytest tests/stage2/rowsplit/test_requested_clock.py

stage 1 (FactorFlow target): clock_mhz offered {100,110,115,120}, > 120 refused, 'model' evidence and +6.5% LUT
above 100, a point without the parameter is 100 (older specs byte-identical).
stage 2/4 (deploy): REQ absent -> pre_impl_relax.tcl untouched; REQ set (or kernel_mhz > 100) -> the
set_clock_uncertainty block. routed_clock.py: fmax = 1000 / (period x MC - UU - WNS), UU = 0 without a UU line.
"""
import json
import pathlib
import shutil
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
RS = ROOT / "src" / "design_flow" / "rowsplit"
SKEL = pathlib.Path("/scratch/dguarnizo/dD/c32w16tree/pre_impl_relax.tcl")
RPT = "build/vpp/reports/link/imp/impl_1_hw_bb_locked_timing_summary_postroute_physopted.rpt"
LOG = "build/vpp/logs/link/imp/impl_1_runme.log"
sys.path.insert(0, str(ROOT / "src"))


# ---- deploy: the mk_deploy.sh REQ block
def _req_block():
    t = (RS / "mk_deploy.sh").read_text()
    b = t[t.index("# REQ (ns, optional 4th"):]
    return b[:b.index("\nfi\n", b.index("cat >> $DEP/pre_impl_relax.tcl")) + 4]


def _run_block(tmp_path, req, mhz=100):
    S = tmp_path / "s2"
    S.mkdir()
    (S / "stage2.json").write_text(json.dumps({"derived": {"kernel_mhz": mhz}}))
    dep = tmp_path / "dep"
    dep.mkdir()
    (dep / "pre_impl_relax.tcl").write_text("set MC 3\nputs hello\n")
    r = subprocess.run(["bash", "-c", "set -e\n" + _req_block()], capture_output=True, text=True,
                       env={"HERE": str(RS), "S": str(S), "DEP": str(dep), "REQ": req, "PATH": "/usr/bin:/bin"})
    return r, (dep / "pre_impl_relax.tcl").read_text()


def test_no_req_leaves_the_deploy_file_identical(tmp_path):
    r, txt = _run_block(tmp_path, "", 100)
    assert r.returncode == 0 and txt == "set MC 3\nputs hello\n"


def test_req_adds_the_uncertainty_block(tmp_path):
    r, txt = _run_block(tmp_path, "8.333")
    assert r.returncode == 0, r.stderr
    assert txt.startswith("set MC 3\nputs hello\n")
    assert "set REQ 8.333" in txt and "set_clock_uncertainty -setup [expr {$per*$MC - $REQ}] -from $c -to $c" in txt
    assert "RELAX: requested $REQ ns" in txt and "if {$REQ < [expr {$per*$MC}]}" in txt


def test_kernel_mhz_above_100_derives_req_from_stage2(tmp_path):
    r, txt = _run_block(tmp_path, "", 120)
    assert r.returncode == 0 and "set REQ 8.333" in txt


def test_a_nonpositive_req_is_refused(tmp_path):
    r, _ = _run_block(tmp_path, "-1")
    assert r.returncode == 2 and "REFUSED" in r.stdout


def test_kernel_clock_json_gets_request_ns_only_above_100(tmp_path):
    for mhz, want in ((100, None), (115, 8.696), (120, 8.333)):
        s = tmp_path / f"s{mhz}.json"
        s.write_text(json.dumps({"derived": {"kernel_mhz": mhz}}))
        o = tmp_path / f"k{mhz}.json"
        assert subprocess.run([sys.executable, str(RS / "deploy_clock.py"), str(s), str(o)]).returncode == 0
        assert json.loads(o.read_text()).get("request_ns") == want


# ---- routed_clock.py
def _report(wns, uu=None):
    path = ("Slack (MET) :   %sns\n  Requirement:            9.999ns  (clk rise@9.999ns)\n" % wns.lstrip("-")
            + ("    User Uncertainty         (UU):    %sns\n" % uu if uu is not None else ""))
    return ("| Clock Summary\n-----\nClock    Waveform(ns)   Period(ns)   Frequency(MHz)\n"
            "  clk_kernel_00_unbuffered_net   {0.000 1.667}   3.333   300.000\n"
            "| Intra Clock Table\n------\nclk_kernel_00_unbuffered_net  %s  0.000\n"
            "| Inter Clock Table\n\nFrom Clock:  clk_kernel_00_unbuffered_net\n  To Clock:  clk_kernel_00_unbuffered_net\n\n"
            % wns + path)


def _dep(tmp_path, name, wns, uu=None, log=None):
    d = tmp_path / name
    (d / RPT).parent.mkdir(parents=True)
    (d / RPT).write_text(_report(wns, uu))
    (d / "pre_impl_relax.tcl").write_text("set MC 3\n")
    if log is not None:
        (d / LOG).parent.mkdir(parents=True)
        (d / LOG).write_text(log)
    return d


def _fmax(d):
    r = subprocess.run([sys.executable, str(RS / "routed_clock.py"), str(d)], capture_output=True, text=True)
    return r.returncode, (json.loads(r.stdout) if r.returncode == 0 else r.stdout)


RELAX = "RELAX: clock clk_kernel_00_unbuffered_net period 3.333 ns, multicycle 3 -> effective target 9.999 ns\n"
REQL = "RELAX: requested 8.333 ns (target 9.99999 ns): setup uncertainty 1.6666667 ns on c\n"


def test_without_uu_the_result_is_todays(tmp_path):
    rc, f = _fmax(_dep(tmp_path, "a", "0.058"))
    assert rc == 0 and f["uu_ns"] == 0.0 and f["fmax_mhz"] == round(1000 / (10 - 0.058), 2) == 100.58


def test_uu_enters_the_formula(tmp_path):
    rc, f = _fmax(_dep(tmp_path, "b", "-0.2", uu="1.667", log=RELAX + REQL))
    assert rc == 0 and f["uu_ns"] == 1.667 and f["fmax_mhz"] == round(1000 / (10 - 1.667 + 0.2), 2)


def test_uu_without_the_relax_request_in_the_log_is_refused(tmp_path):
    rc, out = _fmax(_dep(tmp_path, "c", "0.0", uu="1.667", log=RELAX))
    assert rc == 2 and "did not request" in out


def test_a_log_uncertainty_that_differs_from_the_report_is_refused(tmp_path):
    rc, out = _fmax(_dep(tmp_path, "d", "0.0", uu="0.5", log=RELAX + REQL))
    assert rc == 2 and "not that build" in out


# ---- FactorFlow target
def _target():
    import importlib
    return importlib.import_module("design_flow.targets.rowsplit")


L64 = dict(M=64, C=64, P=56, Q=56, R=3, S=3)


def _point(T, **kw):
    p = dict(T._G8C8_2611 if False else T._S2N1_2611, release=T.RELEASE_2410)
    p.update(kw)
    return p


def test_clock_offered_and_legality():
    T = _target()
    assert tuple(T.CLOCK_OFFERED) == (100, 110, 115, 120) and T.MAX_CLOCK_MHZ == 120
    p = _point(T)
    wl = L64
    assert T.legal(dict(p, clock_mhz=120), wl) in (None, "") or "clock" not in str(T.legal(dict(p, clock_mhz=120), wl))
    assert "clock_mhz 125" in str(T.legal(dict(p, clock_mhz=125), wl))


def test_requested_clock_costs_6_5_percent_lut_and_is_model_evidence():
    T = _target()
    wl, p = L64, _point(_target())
    a, b = T.resources(p, wl), T.resources(dict(p, clock_mhz=115), wl)
    assert b["lut"] == round(a["lut"] * 1.065) or abs(b["lut"] - a["lut"] * 1.065) <= 1
    assert b["dsp"] == a["dsp"] and b["bram"] == a["bram"]
    assert T._evidence(dict(p, clock_mhz=115), wl)["clock"][0] == "model"
    t100, t120 = T.predict(p, wl)["time_ms"], T.predict(dict(p, clock_mhz=120), wl)["time_ms"]
    assert 1.1 < t100 / t120 <= 1.2     # ~1/f: the HBM latency is fixed in ns, so a cycle count grows a little


@pytest.mark.skipif(not shutil.which("tclsh"), reason="no tclsh")
def test_the_tcl_block_runs_and_its_log_line_is_what_routed_clock_reads(tmp_path):
    """Run the block under tclsh with the Vivado commands stubbed: the RELAX line it prints parses back."""
    r, txt = _run_block(tmp_path, "8.333")
    stub = ("proc set_clock_uncertainty {args} {puts \"UNC $args\"}\nset per 3.3333333333333335\nset MC 3\nset c clk\n"
            + txt[txt.index("set REQ"):])
    out = subprocess.run(["tclsh"], input=stub, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    import re
    m = re.search(r"RELAX: requested [\d.]+ ns \(target [\d.]+ ns\): setup uncertainty ([\d.]+) ns", out.stdout)
    assert m and abs(float(m.group(1)) - (10.0 - 8.333)) < 1e-6 and "UNC -setup" in out.stdout
