"""The constants that the logic optimisation leaves behind: which carry chains the Vitis step turns into LUTs. A few commands stand in for Vivado's."""
import shutil
import subprocess

import pytest

from tests.common import SRC

SCRIPT = (SRC / "vitis/project/fold_constants.tcl").read_text()
VIVADO = """
array set net {}
foreach i {0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15 16} { foreach c {dead live} { set net($c/$i) [expr {$i % 5 ? "gnd" : "vcc"}] } }
set net(live/17) carry
set net(dead/17) ""
proc get_nets {args} {
  global net
  set at [lsearch $args -of]
  if {$at >= 0} { return $net([lindex $args $at+1]) }
  return [expr {[string match "*GROUND*" $args] ? "gnd" : "vcc"}]
}
proc get_pins {args} {
  global net
  set of [lindex $args [lsearch $args -of]+1]
  set found {}
  foreach pin [lsort [array names net]] { if {$net($pin) eq $of || [file dirname $pin] eq $of} { lappend found $pin } }
  return $found
}
proc get_cells {cells} { return $cells }
proc set_property {name value cells} { global net; puts "$name $value $cells"; foreach c $cells { array unset net $c/* } }
proc opt_design {args} { puts "opt_design $args" }
proc report_utilization {args} { return "| CLB LUTs*   | 4321 |" }
"""


def _run(tcl) -> list:
    if not shutil.which("tclsh"):
        pytest.skip("no tclsh")
    r = subprocess.run(["tclsh"], input=VIVADO + tcl, capture_output=True, text=True)
    assert r.returncode == 0 and not r.stderr, r.stderr
    return r.stdout.splitlines()


def test_only_the_chains_with_nothing_but_constants_become_luts():
    assert _run(SCRIPT) == ["fold_constants.tcl: 1 carry chains with nothing but constants", "CARRY_REMAP 8 dead", "opt_design -property_opt_only",
                            "opt_design -propconst -sweep", "fold_constants.tcl: 4321 LUTs before, 4321 after"]


def test_a_kernel_without_such_chains_is_left_alone():
    assert _run("array unset net dead/*\n" + SCRIPT) == ["fold_constants.tcl: 4321 LUTs before, 4321 after"]


def test_an_error_does_not_stop_the_build():
    assert _run('proc opt_design {args} { error "no licence" }\n' + SCRIPT)[-1] == "fold_constants.tcl: no licence"
