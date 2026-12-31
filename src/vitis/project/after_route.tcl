# After routing: repair what hold violations the router left, before Vitis's own physical optimisation, and write the
# reports of the routed design. A failing command never stops the build.
set _here [file dirname [file normalize [info script]]]
proc _try {command} { if {[catch {uplevel 1 $command} err]} { puts "after_route.tcl: $command: $err" } }
_try {report_power -file [file join $_here reports routed_power.rpt]}
_try {phys_opt_design -hold_fix}
_try {route_design -tns_cleanup}
_try {report_timing_summary -no_detailed_paths -file [file join $_here reports routed_timing_summary.rpt]}
_try {report_timing -max_paths 100 -nworst 1 -sort_by slack -path_type summary -file [file join $_here reports routed_worst_paths.rpt]}
_try {report_design_analysis -timing -max_paths 50 -setup -file [file join $_here reports routed_design_analysis.rpt]}
_try {report_timing -max_paths 3 -nworst 1 -sort_by slack -path_type full -input_pins -file [file join $_here reports routed_worst_paths_full.rpt]}
# For each pair of the kernel's parts: the paths between them that miss the clock (up to 50,000 in all), and the worst one's
# slack, delay and share of wire
proc _part {pin} { return [lindex [regexp -inline {/inst/(?:core/)?([^/\[]+)} $pin] 1] }
proc _failing_paths {file} {
  set n [dict create]; set first [dict create]
  foreach p [get_timing_paths -setup -max_paths 50000 -nworst 1 -slack_lesser_than 0 -sort_by slack] {
    set k "[_part [get_property STARTPOINT_PIN $p]] -> [_part [get_property ENDPOINT_PIN $p]]"
    if {![dict exists $n $k]} {
      set d [get_property DATAPATH_DELAY $p]
      dict set first $k [format "%.3f ns slack, %.3f ns, %.0f%% wire, %s levels, from %s to %s" [get_property SLACK $p] $d \
        [expr {100.0 * [get_property DATAPATH_NET_DELAY $p] / $d}] [get_property LOGIC_LEVELS $p] \
        [get_property STARTPOINT_PIN $p] [get_property ENDPOINT_PIN $p]]
    }
    dict incr n $k
  }
  set out [open $file w]
  dict for {k v} $n { puts $out "$k: $v paths, the worst: [dict get $first $k]" }
  close $out
}
_try {_failing_paths [file join $_here reports routed_failing_paths.txt]}
