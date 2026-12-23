"""FactorFlow's floorplan -> the Tcl that applies it before placement.

FactorFlow assigns every module to one of the card's SLRs. A FIFO goes with the module that reads it. The cells are
added to the regions the platform itself uses for its SLRs, and a cell that is not there stops the build."""
from steps import need

PROCEDURE = """# Written by src/vitis/floorplan.py: every module and FIFO of the kernel to the SLR FactorFlow chose for it.
set _core [get_cells -quiet -hier -filter {NAME =~ */panda_1/inst/core}]
if {[llength $_core] != 1} { error "floorplan.tcl: expected one kernel core cell, got [llength $_core]: $_core" }
proc _fp_put {slr names} {
  global _core
  set pb [get_pblocks -quiet pblock_dynamic_SLR$slr]
  if {[llength $pb] != 1} { error "floorplan.tcl: no pblock_dynamic_SLR$slr in this platform" }
  set cells {}
  foreach n $names {
    set c [get_cells -quiet $_core/${n}_i]
    if {[llength $c] != 1} { error "floorplan.tcl: cell $_core/${n}_i not found" }
    lappend cells $c
  }
  add_cells_to_pblock $pb $cells
  puts "FLOORPLAN: [llength $cells] cells -> $pb"
}
"""


def tcl(assignment, topology, verilog) -> str:
    """assignment: {instance: SLR}; topology: the design's instances and links; verilog: the kernel, where every cell
    must be."""
    instances = [n for n, _ in topology["instances"]]
    need(set(assignment) == set(instances), f"FactorFlow's floorplan and the kernel differ in "
                                            f"{sorted(set(assignment) ^ set(instances))[:5]}")
    out = PROCEDURE
    for slr in sorted(set(assignment.values())):
        modules = [n for n in instances if assignment[n] == slr]
        fifos = [f"f_{f['from'].replace('.', '_')}__{f['to'].replace('.', '_')}" for f in topology["links"]
                 if assignment[f["to"].split(".")[0]] == slr]
        missing = [n for n in modules + fifos if f" {n}_i (" not in verilog]
        need(not missing, f"the kernel has no cells {missing[:5]}")
        out += "".join(f"_fp_put {slr} {{{' '.join(names)}}}\n" for names in (modules, fifos) if names)
    return out
