# After the logic optimisation: the constants that it left behind.
# Bambu reads a port through a shifter, and in a module of one state the amount is a constant, 0. Synthesis leaves these shifters in; the
# logic optimisation removes them. But where synthesis has put the adder of the amount into a carry chain the constant stops in front of
# it: in a kernel with groups of 13 columns a quarter of the LUTs were such shifters.
# So the kernel's carry chains that have nothing but constants become LUTs (the property CARRY_REMAP), and the constants go on from there.
# Without it a kernel is larger, not wrong: an error here never stops a build.
proc _constant_chains {} {
  # the kernel's CARRY8 cells whose inputs are all constants
  foreach type {GROUND POWER} {
    foreach pin [get_pins -quiet -leaf -of [get_nets -quiet -hier -filter "TYPE == $type"] -filter {DIRECTION == IN && REF_NAME == CARRY8 && NAME =~ */panda_1/inst/core/*}] { set constant($pin) 1 }
  }
  foreach pin [array names constant] { incr n([file dirname $pin]) }
  set chains {}
  foreach cell [array names n] {
    if {$n($cell) < 16} { continue }
    set live 0
    foreach pin [get_pins -of [get_cells $cell] -filter {DIRECTION == IN}] { if {![info exists constant($pin)] && [llength [get_nets -quiet -of $pin]]} { set live 1 } }
    if {!$live} { lappend chains $cell }
  }
  return $chains
}

proc _luts {} { regexp {CLB LUTs\*?\s*\|\s*(\d+)} [report_utilization -return_string] - n; return $n }

if {[catch {
  set before [_luts]
  for {set round 1} {$round <= 4 && [llength [set chains [_constant_chains]]]} {incr round} {
    puts "fold_constants.tcl: [llength $chains] carry chains with nothing but constants"
    set_property CARRY_REMAP 8 [get_cells $chains]
    opt_design -property_opt_only
    opt_design -propconst -sweep
  }
  puts "fold_constants.tcl: $before LUTs before, [_luts] after"
} err]} { puts "fold_constants.tcl: $err" }
