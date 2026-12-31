"""Use the flip-flops' enable where Bambu rewrites a register with its own value.

"v = cond ? x : v" comes out of Bambu as a register written in every iteration behind a select whose other leg is the
register itself: one LUT a bit. For every such register this instantiates one with an input more, he, the condition
that picks the new value, and enables the register with it: the same register, cycle for cycle. Runs after zero_reset.
"""
import re

from bambu.bambu_verilog import block, declare, drivers, parse_datapath, splice, width

REGISTER = """
// hold_enable: register_SE / register_SE_zr with "keep the old value" as the enable (FDRE CE = wenable & he)
module register_SE_he(clock,
  reset,
  in1,
  wenable,
  zr,
  he,
  out1);
  parameter BITSIZE_in1=1,
    BITSIZE_out1=1;
  input clock;
  input reset;
  input [BITSIZE_in1-1:0] in1;
  input wenable;
  input zr;
  input he;
  output [BITSIZE_out1-1:0] out1;
  reg [BITSIZE_out1-1:0] reg_out1 =0;
  assign out1 = reg_out1;
  always @(posedge clock)
    if (wenable & zr)
      reg_out1 <= 0;
    else if (wenable & he)
      reg_out1 <= in1;
endmodule
"""


def rewrite(t):
    """A module's Verilog -> (the rewritten Verilog, report lines)."""
    a, b = block(t, "module datapath_top_level(")
    dp = t[a:b]
    insts, gates, assigns = parse_datapath(dp)
    drv = drivers(insts)
    edits, wires, nbits = [], [], 0
    for n, it in insts.items():
        if it["typ"] not in ("register_SE", "register_SE_zr"):
            continue
        net, q = it["ports"]["in1"], it["ports"].get("out1")
        m = drv.get(net)
        if q is None or m is None or insts[m]["typ"] != "ui_cond_expr_FU":
            continue
        P = insts[m]["ports"]                     # out = in1 != 0 ? in2 : in3
        if (P["in2"] == q) == (P["in3"] == q):    # no own leg, or both
            continue
        w = [width(insts[m], p) for p in ("in2", "in3")]
        if w[0] != w[1] or w[0] != width(it):   # a resizing select: not the identity
            continue
        x, he = (P["in2"], f"|{P['in1']}") if P["in3"] == q else (P["in3"], f"~(|{P['in1']})")
        s0, s1 = it["span"]; txt = dp[s0:s1]
        zr = "" if it["typ"] == "register_SE_zr" else ".zr(1'b0),\n    "
        txt = txt.replace(it["typ"] + " #", "register_SE_he #", 1)
        txt, k = re.subn(r"\.in1\(%s\)" % re.escape(net), f".in1({x}),\n    {zr}.he(he_{n})", txt, count=1)
        assert k == 1, n
        edits.append((s0, s1, txt)); wires.append((f"  wire he_{n};", f"  assign he_{n} = {he};")); nbits += w[0]
    ndp = declare(splice(dp, edits), [d for d, _ in wires], [x for _, x in wires],
                  "hold_enable: write only when the select picks the new value")
    t = t[:a] + ndp + t[b:]
    return (t.rstrip() + "\n" + REGISTER if wires else t), [
        f"hold_enable: {len(wires)} registers ({nbits} bits) keep their value by their enable"]
