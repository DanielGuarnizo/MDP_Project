# post_place.tcl — Vivado post-placement hook called by v++ via:
#   --vivado.prop run.impl_1.STEPS.PLACE_DESIGN.TCL.POST=<path>/post_place.tcl
#
# WHY THIS EXISTS
# Seven board builds of the large CONV kernels have failed at ROUTING with
# 100k-330k node overlaps while the U55C sat ~84% empty. Vivado's own error
# tells you what to do next and nobody had done it:
#
#   ERROR: [VPL 35-2] Design is not legally routed. There are N node overlaps.
#   Resolution: Run report_design_analysis -congestion and -complexity to find
#   potential sources of congestion ...
#
# Routing is the expensive step (~4-5 h of a ~5 h build). Placement finishes in
# ~1-2 h. Emitting the congestion map here means one probe answers WHERE the
# design is congested for a fraction of the cost, instead of another blind
# parameter sweep.
#
# Set HACC_STOP_AFTER_PLACE=1 to abort deliberately once the reports are on
# disk — that turns a ~5 h build into a ~1-2 h diagnostic probe.
#
# Every report is wrapped in catch so a reporting failure never aborts a build
# that was otherwise going to succeed.

set _deploy_dir [file dirname [file normalize [info script]]]

proc _pp_report {label body} {
    puts "\n=== post_place.tcl: $label ==="
    if {[catch {uplevel 1 $body} _err]} {
        puts "=== $label FAILED: $_err (continuing) ==="
    } else {
        puts "=== $label written ==="
    }
}

# 1. Congestion + complexity — the whole point of this hook.
#    -congestion gives per-region placer/router congestion levels; -complexity
#    gives Rent exponent and average fanout per hierarchy, which is what
#    distinguishes "too much logic" from "logic that is wired too densely".
_pp_report "report_design_analysis -congestion -complexity" {
    report_design_analysis -congestion -complexity \
        -file [file join $_deploy_dir impl_1_design_analysis_placed.rpt]
}

# 2. Per-SLR utilisation. HBM is physically in SLR0 on the U55C, so an AXI-heavy
#    kernel crowds SLR0 while SLR1/SLR2 stay empty. Measured on eyeriss ex12:
#    SLR0 59.15% CLB vs SLR1 17.22% / SLR2 11.39%.
_pp_report "report_utilization -slr" {
    report_utilization -slr \
        -file [file join $_deploy_dir impl_1_slr_util_placed.rpt]
}

# 3. Full utilisation, for the netlist-size lever (Bambu --clock-period).
_pp_report "report_utilization" {
    report_utilization \
        -file [file join $_deploy_dir impl_1_full_util_placed.rpt]
}

# 4. Post-place timing. The platform constrains the kernel clock to 300 MHz
#    regardless of what Bambu targeted, so WNS here is large and negative by
#    design; Vitis AUTO-FREQ-SCALING later rescales the clock to
#    1000/(period + |WNS|). Captured so the clock chain can be audited without
#    reopening Vivado.
_pp_report "report_timing_summary" {
    report_timing_summary -no_detailed_paths \
        -file [file join $_deploy_dir impl_1_timing_placed.rpt]
}

puts "\n=== post_place.tcl: reports in $_deploy_dir ===\n"

# 5. Optional deliberate abort — diagnostic probe mode.
if {[info exists ::env(HACC_STOP_AFTER_PLACE)] && $::env(HACC_STOP_AFTER_PLACE) eq "1"} {
    puts "=== post_place.tcl: HACC_STOP_AFTER_PLACE=1 -- stopping before route ==="
    puts "=== This build failure is INTENTIONAL. Reports above are valid. ==="
    error "HACC_STOP_AFTER_PLACE: halting after placement (diagnostic probe)"
}
