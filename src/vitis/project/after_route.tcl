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
