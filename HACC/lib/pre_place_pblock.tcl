# pre_place_pblock.tcl  v6 -- structural systolic accelerator
# Runs before place_design via STEPS.PLACE_DESIGN.TCL.PRE.
#
# WHY: v3 failed routing with "Design is not legally routed. There are 89 node
# overlaps". Nine of the ten conflicted nets were our own inter-PE FIFOs
# (u_mesh/fa_*, u_mesh/fp_*); the tenth was the platform's triple_slr crossing
# in hmss_0. The kernel had spread across the SLR boundary and was competing
# with the shell for crossing resources. At ~20% device LUT it fits in one SLR.
#
# TWO BUGS IN THE PREVIOUS VERSION, both of which produced NO warning:
#   1. It read the dynamic pblock's RECTANGLE property, which came back EMPTY,
#      so `foreach r $rect` added no ranges: the pblock existed with no region
#      and constrained nothing.
#   2. Its final diagnostic used `get_cells -hierarchical ... -of_objects`,
#      which Vivado rejects, killing the whole pre-place step over a log line.
#
# So this version derives the range from several candidate properties, and
# ERRORS OUT if it cannot find one. A constraint script that silently does
# nothing is worse than no script: the build still runs and the result gets
# attributed to a constraint that was never applied.

set core_cell "level0_i/ulp/panda_1/inst/core"

if {[llength [get_cells -quiet $core_cell]] == 0} {
    error "pre_place_pblock: $core_cell not found -- hierarchy changed?"
}

set dr_name ""
foreach candidate {pblock_dynamic_SLR0 pblock_dynamic_region} {
    if {[llength [get_pblocks -quiet $candidate]] > 0} { set dr_name $candidate; break }
}
if {$dr_name eq ""} {
    error "pre_place_pblock: no dynamic region pblock found"
}

# RECTANGLE was empty on this platform; GRID_RANGES / DERIVED_RANGES carry the
# real site ranges. Try each and report which one supplied them.
set ranges {}
foreach prop {GRID_RANGES DERIVED_RANGES RECTANGLE} {
    set v [get_property -quiet $prop [get_pblocks $dr_name]]
    if {$v ne ""} {
        set ranges $v
        puts "INFO: pre_place_pblock -- using $prop from $dr_name: $v"
        break
    }
}

set pb pblock_panda_core
if {[llength [get_pblocks -quiet $pb]] > 0} { delete_pblocks $pb }
create_pblock $pb
add_cells_to_pblock $pb [get_cells $core_cell]

if {[llength $ranges] > 0} {
    foreach r $ranges { resize_pblock $pb -add $r }
} else {
    # Fall back to the SLR itself. Still a real constraint, unlike doing nothing.
    puts "WARNING: pre_place_pblock -- no range property on $dr_name; using SLR0"
    resize_pblock $pb -add [get_slrs -quiet SLR0]
}

set applied [get_property -quiet GRID_RANGES [get_pblocks $pb]]
if {$applied eq ""} {
    error "pre_place_pblock: $pb ended up with NO ranges -- refusing to continue,\
           the build would otherwise proceed unconstrained and the result would be\
           attributed to a constraint that was never applied."
}

set_property CONTAIN_ROUTING false [get_pblocks $pb]
set_property EXCLUDE_PLACEMENT false [get_pblocks $pb]

puts "INFO: pre_place_pblock -- $pb ranges = $applied"
puts "INFO: pre_place_pblock -- confined $core_cell successfully"
