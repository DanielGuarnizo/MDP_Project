# After placement: where the design is congested and how full each SLR is, for FactorFlow's models. If routing fails,
# these reports are what is left of the build. A failing report never stops it.
set _here [file dirname [file normalize [info script]]]
foreach {command file} {
  {report_design_analysis -congestion -complexity} placed_congestion.rpt
  {report_utilization -slr}                        placed_slr_utilization.rpt
  report_utilization                               placed_utilization.rpt
  {report_timing_summary -no_detailed_paths}       placed_timing.rpt
} {
  if {[catch {eval $command -file [file join $_here reports $file]} err]} { puts "after_place.tcl: $file: $err" }
}
