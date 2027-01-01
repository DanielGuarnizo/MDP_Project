"""FactorFlow's floorplan -> the Tcl that applies it before placement.

FactorFlow assigns every module to one of the card's SLRs. A FIFO goes with the module that reads it, and what a memory port reads
with the module that writes its requests; the registers of a link that has them, one to each region it passes. The cells are
added to the regions the platform itself uses for its SLRs, and a cell that is not there stops the build.

Synthesis must keep each of those cells whole. Left alone it moves logic across their boundaries, up into the kernel,
where no region holds it: thousands of LUTs and carry chains, some of them placed an SLR away from the module they
belong to."""
import re

from steps import need

WHOLE = '(* keep_hierarchy = "yes" *) '
INSTANCE = re.compile(r"^( +)(?=\w+ (?:#\(.*\)\n +)?(\w+)_i \()", re.M)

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


def fifo(link) -> str:
    return f"f_{link['from'].replace('.', '_')}__{link['to'].replace('.', '_')}"


def registers(link) -> list:
    """[(cell, region)] of the registers of a link, of what sends its words in pieces at the writer's end, unless the writer has them so, and of what
    gives them to a reader that takes them on demand. None: its FIFO's region.
    What sends the words of a writer to several readers is beside the writer: senders(). And their registers are the readers' together: shared()."""
    regions = link.get("regions", ())
    return [(f"{fifo(link)}_p", regions[0] if regions else None)] * ("pieces" in link and "burst" not in link and "together" not in link and "in_pieces" not in link) \
        + [(f"{fifo(link)}_r{k}", slr) for k, slr in enumerate(regions)] + [(f"{fifo(link)}_given", None)] * ("on_demand" in link)


def senders(topology) -> dict:
    """{cell: the instance beside which it sits} of what sends the words of a writer in pieces to all their readers."""
    return {f"f_{f['from'].replace('.', '_')}_p": f["from"].split(".")[0] for f in topology["links"] if f.get("pieces", 1) > 1 and ("burst" in f or "together" in f)}


def shared(topology) -> dict:
    """{cell: region} of the registers that the readers of a writer's words share, one in each region that one of their links passes."""
    return {f"f_{f['from'].replace('.', '_')}_t{r}": r for f in topology["links"] if "burst" in f or "together" in f for r in f.get("regions", ())}


def whole(topology, verilog) -> str:
    """The kernel's Verilog, with every module and FIFO that the floorplan places kept whole in synthesis."""
    names = {n for n, _ in topology["instances"]} | {n for f in topology["links"] for n in (fifo(f), *(r for r, _ in registers(f)))} | set(senders(topology)) | set(shared(topology))
    marked = []

    def mark(m):
        if m[2] not in names:
            return m[0]
        marked.append(m[2])
        return m[1] + WHOLE
    out = INSTANCE.sub(mark, verilog)
    need(sorted(marked) == sorted(names), f"the kernel has not exactly one cell for each of "
                                          f"{sorted(names ^ set(marked))[:5] or 'its modules and FIFOs'}")
    return out


def tcl(assignment, topology, verilog) -> str:
    """assignment: {instance: SLR}; topology: the design's instances and links; verilog: the kernel, where every cell
    must be."""
    instances = [n for n, _ in topology["instances"]]
    need(set(assignment) == set(instances), f"FactorFlow's floorplan and the kernel differ in "
                                            f"{sorted(set(assignment) ^ set(instances))[:5]}")
    out = PROCEDURE
    asks = {f["to"].split(".")[0]: f["from"].split(".")[0] for f in topology["links"] if f["to"].endswith(".requests")}

    def home(link):
        """The SLR of a link's FIFO."""
        reader = link["to"].split(".")[0]
        return assignment[asks.get(reader, reader)]
    passed = {at for f in topology["links"] for _, at in registers(f)} - {None}           # a region can have nothing but registers
    for slr in sorted({*assignment.values(), *passed}):
        modules = [n for n in instances if assignment[n] == slr] + [cell for cell, n in senders(topology).items() if assignment[n] == slr]
        fifos = [fifo(f) for f in topology["links"] if home(f) == slr] \
            + [n for f in topology["links"] for n, at in registers(f) if (home(f) if at is None else at) == slr] \
            + [cell for cell, at in shared(topology).items() if at == slr]
        missing = [n for n in modules + fifos if f" {n}_i (" not in verilog]
        need(not missing, f"the kernel has no cells {missing[:5]}")
        out += "".join(f"_fp_put {slr} {{{' '.join(names)}}}\n" for names in (modules, fifos) if names)
    return out
