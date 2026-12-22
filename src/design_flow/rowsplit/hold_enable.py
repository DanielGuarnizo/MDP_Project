#!/usr/bin/env python3
"""hold_enable.py IN.v OUT.v: turn Bambu's "register <- cond ? x : itself" input selects into the register's enable.

WHY (2026-12-21). A C assignment `v = cond ? x : v` on a carried value (the weight registers of gen_grp.py --zip:
WB = last pair ? SH : WB, SH = this column's pair ? w : SH) comes out of Bambu as a register_SE written EVERY
iteration behind a ui_cond_expr_FU whose other leg is the register's own output: one LUT a bit to rewrite a value the
flip-flop would keep by itself. MEASURED (Vivado 2024.2 OOC, fp cores as black boxes): the 14-column flow grp is
22,522 LUT, 2 x 512 of its 1,609 LUT a column these selects; Vivado does not move them to the enable (CE is in use).

WHAT. For every register (register_SE, or zero_reset.py's register_SE_zr) whose input is a ui_cond_expr_FU with one leg the register's own output, it instantiates register_SE_he: in1 = the other leg and

    if (wenable & zr) q <= 0; else if (wenable & he) q <= in1;        (he = the condition that picks the new value)

which is `if (wenable) q <= zr ? 0 : (cond ? in1 : q)` without the self assignment: equal cycle for cycle, with no
reading of the controller. Run it after zero_reset.py (whose zr leg is outside the select).
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import coalesce_regs as C  # noqa: E402

HE_MODULE = """
// hold_enable.py: register_SE / register_SE_zr with "keep the old value" as the enable (FDRE CE = wenable & he)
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


def main(src, dst):
    t = open(src).read()
    if "module register_SE_he(" in t:
        print("hold_enable: already applied"); open(dst, "w").write(t); return 0
    a, b = C.block(t, "module datapath_top_level(")
    dp = t[a:b]
    insts, gates, assigns = C.parse_dp(dp)
    drv = {n: k for k, it in insts.items() for p, n in it["ports"].items() if p.startswith("out") or p == "return_port"}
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
        w = [C.width(insts[m], p) for p in ("in2", "in3")]
        if w[0] != w[1] or w[0] != C.width(it):   # a resizing select: not the identity
            continue
        x, he = (P["in2"], f"|{P['in1']}") if P["in3"] == q else (P["in3"], f"~(|{P['in1']})")
        s0, s1 = it["span"]; txt = dp[s0:s1]
        zr = "" if it["typ"] == "register_SE_zr" else ".zr(1'b0),\n    "
        txt = txt.replace(it["typ"] + " #", "register_SE_he #", 1)
        txt, k = re.subn(r"\.in1\(%s\)" % re.escape(net), f".in1({x}),\n    {zr}.he(he_{n})", txt, count=1)
        assert k == 1, n
        edits.append((s0, s1, txt)); wires.append((f"  wire he_{n};", f"  assign he_{n} = {he};")); nbits += w[0]
    edits.sort()
    out, pos = [], 0
    for s0, s1, txt in edits:
        out += [dp[pos:s0], txt]; pos = s1
    ndp = "".join(out + [dp[pos:]])
    if wires:
        mm = re.search(r"^  wire ", ndp, re.M)
        ndp = (ndp[:mm.start()] + "  // hold_enable.py: the kept values as enables\n" + "\n".join(d for d, _ in wires) + "\n"
               + ndp[mm.start():])
        ndp = ndp.rstrip() + "\n  // hold_enable.py: write only when the select picks the new value\n" + "\n".join(x for _, x in wires) + "\n"
    res = t[:a] + ndp + t[b:]
    if wires:
        res = res.rstrip() + "\n" + HE_MODULE
    open(dst, "w").write(res)
    print(f"hold_enable: {len(wires)} registers ({nbits} bits): the leg that keeps their value is now their enable")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
