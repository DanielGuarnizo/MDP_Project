"""Replace Bambu's fp32 adders and multipliers with Xilinx floating_point cores of the same latency.

Bambu 2024.10's units (__float_adde8m23b_127nih, __float_mule8m23b_127nih) have latency 0: combinational, done with
start. So are the cores; both compute IEEE-754 binary32 rounded to nearest even. This replaces a unit only after
checking in its Verilog that it has the expected ports and no register. The adder exists with DSPs and without:
FactorFlow says how many of a module's adders use none.
"""
import re

from steps import Refused, need

from bambu.bambu_verilog import splice

ADD, ADD_NO_DSP, MULTIPLY = "fp_add_l0", "fp_add_l0_nodsp", "fp_mul_l0"
CORES = {ADD: ("Add_Subtract", "Full_Usage"), ADD_NO_DSP: ("Add_Subtract", "No_Usage"), MULTIPLY: ("Multiply", "Full_Usage")}
PORTS = ["clock", "reset", "start_port", "done_port", "a", "b", "return_port"]


def insert(text, expected) -> tuple:
    """The kernel's Verilog -> (the Verilog with the cores, their names). expected: the number of unit modules."""
    module = {m.group(1): m.group(0) for m in re.finditer(r"^module\s+([\w$]+)\s*\(.*?^endmodule", text, re.S | re.M)}
    done = {}

    def replace(m):
        name, body = m.group(1), m.group(0)
        if [p.strip() for p in m.group(2).replace("\n", " ").split(",")] != PORTS:
            return body                             # the unit's own controller or datapath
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
    return text, sorted(set(done.values()))


def _module_of(body, instance):
    m = re.search(rf"^\s*([\w$]+)\s*(?:#\([^;]*?\))?\s*{instance}\s*\(", body, re.M)
    return m.group(1) if m else None


def _unit(name, core) -> str:
    """Bambu's unit around the core. The operands and the result are the low halves of its 64-bit ports."""
    return (f"module {name}(clock, reset, start_port, done_port, a, b, return_port);\n"
            "  input clock; input reset; input start_port;\n"
            "  input [63:0] a; input [63:0] b;\n"
            "  output done_port; output [63:0] return_port;\n"
            "  wire [31:0] res;\n"
            "  assign done_port = start_port;\n"
            "  assign return_port = {32'b0, res};\n"
            f"  {core} u (.s_axis_a_tvalid(1'b1), .s_axis_a_tdata(a[31:0]),\n"
            "            .s_axis_b_tvalid(1'b1), .s_axis_b_tdata(b[31:0]),\n"
            "            .m_axis_result_tvalid(), .m_axis_result_tdata(res));\n"
            "endmodule")


def without_dsp(text, prefix, n) -> str:
    """Build n of a module's adders without DSPs, evenly spread over the module. prefix: the module's in the kernel."""
    unit = f"{prefix}___float_adde8m23b_127nih"
    m = re.search(rf"^module {re.escape(unit)}\(.*?^endmodule\n", text, re.S | re.M)
    d = re.search(rf"^module {re.escape(prefix)}_datapath_top_level\(.*?^endmodule\n", text, re.S | re.M)
    if not m or not d or m.group(0).count(f"  {ADD} u (") != 1:
        raise Refused(f"{prefix}: no adder around {ADD} to build without DSPs")
    twin = m.group(0).replace(f"module {unit}(", f"module {unit}_nodsp(").replace(f"  {ADD} u (", f"  {ADD_NO_DSP} u (")
    body = d.group(0)
    at = [x.start(1) for x in re.finditer(rf"^\s*({re.escape(unit)})\s+(?:#\(.*?\)\s*)?\w+\s*\(", body, re.M | re.S)]
    need(n <= len(at), f"{prefix}: {n} adders without DSPs asked, it has {len(at)}")
    chosen = {(2 * i + 1) * len(at) // (2 * n) for i in range(n)}
    text = text[:d.start()] + splice(body, [(at[k], at[k] + len(unit), unit + "_nodsp") for k in chosen]) + text[d.end():]
    end = text.index(m.group(0)) + len(m.group(0))
    return text[:end] + "\n" + twin + text[end:]


def create_tcl(cores) -> str:
    """The Vivado commands that create the cores in the open project."""
    rows = " ".join(f"{c} {CORES[c][0]} 0 false {CORES[c][1]}" for c in sorted(cores))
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
