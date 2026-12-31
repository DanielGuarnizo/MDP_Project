"""Replace Bambu's fp32 adders and multipliers with Xilinx floating_point cores of the same latency.

Bambu 2024.10's units (__float_adde8m23b_127nih, __float_mule8m23b_127nih) have latency 0: combinational, done with
start. So are the cores; both compute IEEE-754 binary32 rounded to nearest even. This replaces a unit only after
checking in its Verilog that it has the expected ports and no register. The adder exists with DSPs and without:
FactorFlow says how many of a module's adders use none. A unit with registers behind it (pipeline_units.py) becomes a core with
the registers inside, with their enable; a multiplier of five cycles has the first of its four in front of the core, which cuts
off the choice of its operands.
"""
import re

from steps import Refused, need

from bambu import pipeline_units
from bambu.bambu_verilog import splice

ADD, ADD_NO_DSP, MULTIPLY = "fp_add_l0", "fp_add_l0_nodsp", "fp_mul_l0"
CORES = {ADD: ("Add_Subtract", "Full_Usage", 0), ADD_NO_DSP: ("Add_Subtract", "No_Usage", 0), MULTIPLY: ("Multiply", "Full_Usage", 0),
         "fp_add_l2": ("Add_Subtract", "Full_Usage", 2), "fp_add_l2_nodsp": ("Add_Subtract", "No_Usage", 2),
         "fp_mul_l2": ("Multiply", "Full_Usage", 2),
         "fp_add_l4": ("Add_Subtract", "Full_Usage", 4), "fp_add_l4_nodsp": ("Add_Subtract", "No_Usage", 4),
         "fp_mul_l3": ("Multiply", "Full_Usage", 3)}
LATE = {3: {ADD: "fp_add_l2", ADD_NO_DSP: "fp_add_l2_nodsp", MULTIPLY: "fp_mul_l2"},       # by the unit's cycles
        5: {ADD: "fp_add_l4", ADD_NO_DSP: "fp_add_l4_nodsp", MULTIPLY: "fp_mul_l3"}}
WITHOUT_DSP = {ADD: ADD_NO_DSP, **{late[ADD]: late[ADD_NO_DSP] for late in LATE.values()}}
PORTS = ["clock", "reset", "start_port", "done_port", "a", "b", "return_port"]


def insert(text, expected) -> tuple:
    """The kernel's Verilog -> (the Verilog with the cores, their names). expected: the number of unit modules."""
    module = {m.group(1): m.group(0) for m in re.finditer(r"^module\s+([\w$]+)\s*\(.*?^endmodule", text, re.S | re.M)}
    done, cased = {}, {}

    def replace(m):
        name, body = m.group(1), m.group(0)
        if [p.strip() for p in m.group(2).replace("\n", " ").split(",")] != PORTS:
            return body                             # the unit's own controller or datapath
        written = pipeline_units.case_of(name)
        if written:
            unit, case, cycles = written
            need(body == pipeline_units.behind(case, unit, cycles), f"{name} is not what pipeline_units.py writes")
            core = ADD if "_add" in name else MULTIPLY
            cased[name] = (unit, LATE[cycles][core] if case == "late" else core)
            return _unit(name, cased[name][1], cycles)
        inner = {i: module.get(_module_of(body, i), "") for i in ("Controller_i", "Datapath_i")}
        need(re.search(r"register_SHIFT #\(\.CONTROLLER_LENGTH\(0\)\)", inner["Controller_i"])
             and not re.search(r"^\s*register_\w+\b", body + inner["Datapath_i"], re.M)
             and not re.search(r"\.PIPE_PARAMETER\([1-9]\d*\)", inner["Datapath_i"])
             and all(re.search(rf"\[63:0\]\s*{p}\b", body) for p in ("a", "b", "return_port")),
             f"{name} is not Bambu 2024.10's latency-0 fp32 unit")
        done[name] = ADD if "_add" in name else MULTIPLY
        return _unit(name, done[name])

    text = re.sub(r"^module\s+([\w$]*__float_(?:add|mul)[\w$]*)\s*\((.*?)\).*?^endmodule", replace, text, flags=re.S | re.M)
    need(len(done) == expected, f"{len(done)} floating-point units replaced, {expected} expected: {sorted(done)}")
    for unit in {u for u, _ in cased.values()}:     # only the modules of these cases used it
        m = re.search(rf"^module {re.escape(unit)}\(.*?^endmodule\n", text, re.S | re.M)
        need(m and not re.search(rf"^\s*{re.escape(unit)}\s", text, re.M), f"{unit} is used beside them")
        text = text[:m.start()] + text[m.end():]
        del done[unit]
    return text, sorted({*done.values(), *(core for _, core in cased.values())})


def _module_of(body, instance):
    m = re.search(rf"^\s*([\w$]+)\s*(?:#\([^;]*?\))?\s*{instance}\s*\(", body, re.M)
    return m.group(1) if m else None


def _unit(name, core, cycles=None) -> str:
    """Bambu's unit around the core, whose registers, if it has any, move with its start: with fewer than cycles - 1, the
    others are in front of it. The operands and the result are the low halves of its 64-bit ports."""
    front = cycles - 1 - CORES[core][2] if cycles else 0
    a, b = [("a[31:0]", "b[31:0]"), ("ra", "rb")][front]
    before = "  reg [31:0] ra, rb;\n  always @(posedge clock) if (start_port) begin ra <= a[31:0]; rb <= b[31:0]; end\n" if front else ""
    clock = ".aclk(clock), .aclken(start_port), " if CORES[core][2] else ""
    return (f"module {name}(clock, reset, start_port, done_port, a, b, return_port);\n"
            "  input clock; input reset; input start_port;\n"
            "  input [63:0] a; input [63:0] b;\n"
            "  output done_port; output [63:0] return_port;\n"
            "  wire [31:0] res;\n"
            "  assign done_port = start_port;\n"
            "  assign return_port = {32'b0, res};\n"
            f"{before}"
            f"  {core} u ({clock}.s_axis_a_tvalid(1'b1), .s_axis_a_tdata({a}),\n"
            f"            .s_axis_b_tvalid(1'b1), .s_axis_b_tdata({b}),\n"
            "            .m_axis_result_tvalid(), .m_axis_result_tdata(res));\n"
            "endmodule")


def without_dsp(text, prefix, n) -> tuple:
    """Build n of a module's adders without DSPs, evenly spread over the module. prefix: the module's in the kernel.
    -> (the Verilog, the cores it now also uses)."""
    d = re.search(rf"^module {re.escape(prefix)}_datapath_top_level\(.*?^endmodule\n", text, re.S | re.M)
    name = rf"{re.escape(prefix)}___float_adde8m23b_127nih(?:_late\d+|_held)?"
    at = [x for x in re.finditer(rf"^\s*({name})\s+(?:#\(.*?\)\s*)?\w+\s*\(", d.group(0), re.M | re.S)] if d else []
    if not at:
        raise Refused(f"{prefix}: no adder around {ADD} to build without DSPs")
    need(n <= len(at), f"{prefix}: {n} adders without DSPs asked, it has {len(at)}")
    chosen = [at[k] for k in sorted({(2 * i + 1) * len(at) // (2 * n) for i in range(n)})]
    text = text[:d.start()] + splice(d.group(0), [(x.start(1), x.end(1), x.group(1) + "_nodsp") for x in chosen]) + text[d.end():]
    used = set()
    for unit in sorted({x.group(1) for x in chosen}):
        m = re.search(rf"^module {re.escape(unit)}\(.*?^endmodule\n", text, re.S | re.M)
        core = m and re.search(rf"  ({'|'.join(WITHOUT_DSP)}) u \(", m.group(0))
        need(core, f"{unit}: no adder around a core with DSPs")
        other = WITHOUT_DSP[core.group(1)]
        twin = m.group(0).replace(f"module {unit}(", f"module {unit}_nodsp(").replace(core.group(0), f"  {other} u (")
        text = text[:m.end()] + "\n" + twin + text[m.end():]
        used.add(other)
    return text, used


def create_tcl(cores) -> str:
    """The Vivado commands that create the cores in the open project."""
    rows = " ".join(f"{c} {op} {latency} {'true' if latency else 'false'} {dsp}"
                    for c, (op, dsp, latency) in sorted(CORES.items()) if c in cores)
    return ("# the floating-point cores of the kernel\n"
            f"foreach {{nm op lat ce dsp}} {{{rows}}} {{\n"
            "  create_ip -name floating_point -vendor xilinx.com -library ip -version 7.1 -module_name $nm\n"
            "  set cfg [list CONFIG.Operation_Type $op CONFIG.A_Precision_Type {Single} \\\n"
            "    CONFIG.C_A_Exponent_Width {8} CONFIG.C_A_Fraction_Width {24} \\\n"
            "    CONFIG.Result_Precision_Type {Single} CONFIG.C_Mult_Usage $dsp \\\n"
            "    CONFIG.C_Optimization {Speed_Optimized} CONFIG.Flow_Control {NonBlocking} \\\n"
            "    CONFIG.Has_ACLKEN $ce CONFIG.Maximum_Latency {false} CONFIG.C_Latency $lat]\n"
            "  if {$op eq \"Add_Subtract\"} { lappend cfg CONFIG.Add_Sub_Value {Add} }\n"
            "  set_property -dict $cfg [get_ips $nm]\n"
            "}\n")
