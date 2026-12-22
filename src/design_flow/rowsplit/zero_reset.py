#!/usr/bin/env python3
"""zero_reset.py IN.v OUT.v: turn Bambu's "register <- sel ? x : 0" input muxes into the register's synchronous reset.

WHY (grp1, 2026-12-20). After coalesce_regs.py the nd grp's remaining datapath LUT is mostly 2:1 muxes in front of
register inputs (Vivado 2024.2 OOC, fp cores as black boxes: c8w16 12,025 LUT3 + 8,225 LUT4 of 14,882 LUT). One
family of them has a constant-zero leg (the tree / product / slot registers Bambu zeroes at a pass start, and lane
values selected to 0): Bambu writes them as register_SE (if (wenable) q <= in1) behind a MUX_GATE, so every bit is
a LUT; the FPGA flip-flop's own synchronous reset (FDRE R, priority over CE) does the same for free.

WHAT. For every register_SE whose input is a MUX_GATE read by nothing else, one leg of which is the constant 0
(through zero-extending converters), it instantiates register_SE_zr instead: in1 = the other leg, and
zr = the select value that picks the zero leg; register_SE_zr is

    always @(posedge clock) if (wenable & zr) q <= 0; else if (wenable) q <= in1;

which is the original register (if (wenable) q <= (zr ? 0 : in1)) written in the flip-flop's reset template, so
it is equal cycle for cycle without any reading of the controller. Run it last (after coalesce_regs.py and
fuse_write.py, which leave a merged register's input as an assign it does not touch).
"""
import re, sys

sys.path.insert(0, __import__("os").path.dirname(__import__("os").path.abspath(__file__)))
import coalesce_regs as C  # noqa: E402

ZR_MODULE = """
// zero_reset.py: register_SE with the zero leg of its input mux as a synchronous reset (FDRE R, CE = wenable)
module register_SE_zr(clock,
  reset,
  in1,
  wenable,
  zr,
  out1);
  parameter BITSIZE_in1=1,
    BITSIZE_out1=1;
  input clock;
  input reset;
  input [BITSIZE_in1-1:0] in1;
  input wenable;
  input zr;
  output [BITSIZE_out1-1:0] out1;
  reg [BITSIZE_out1-1:0] reg_out1 =0;
  assign out1 = reg_out1;
  always @(posedge clock)
    if (wenable & zr)
      reg_out1 <= 0;
    else if (wenable)
      reg_out1 <= in1;
endmodule
"""


def is_zero(net, insts, drv):
    """True when the net is the constant 0 through zero-extending (unsigned) converters"""
    d = drv.get(net)
    while d is not None and insts[d]["typ"] in ("UUdata_converter_FU", "IUdata_converter_FU"):
        if insts[d]["typ"] == "IUdata_converter_FU":
            pass                               # sign extension of 0 is 0
        net = insts[d]["ports"]["in1"]; d = drv.get(net)
    if d is None or insts[d]["typ"] != "constant_value": return False
    v = re.search(r"\.value\(([^)]*)\)", insts[d]["params"])
    m = re.fullmatch(r"\d+'[bB]([01_]+)", v.group(1).strip()) if v else None
    return bool(m) and int(m.group(1).replace("_", ""), 2) == 0


def main(src, dst):
    t = open(src).read()
    if "module register_SE_zr(" in t:
        print("zero_reset: already applied"); open(dst, "w").write(t); return 0
    a, b = C.block(t, "module datapath_top_level(")
    dp = t[a:b]
    insts, gates, assigns = C.parse_dp(dp)
    drv = {n: k for k, it in insts.items() for p, n in it["ports"].items() if p.startswith("out") or p == "return_port"}
    readers = {}
    for n, it in insts.items():
        for p, net in it["ports"].items():
            if not (p.startswith("out") or p == "return_port"): readers.setdefault(net, []).append(n)
    used_elsewhere = set()
    for x in list(assigns.values()) + [" ".join(v) for v in gates.values()]:
        used_elsewhere |= set(re.findall(r"[A-Za-z_]\w*", x))
    edits, extra, nbits = [], [], 0
    for n, it in insts.items():
        if it["typ"] != "register_SE": continue
        net = it["ports"]["in1"]; m = drv.get(net)
        if m is None or insts[m]["typ"] != "MUX_GATE": continue
        if len(readers.get(net, [])) != 1 or net in used_elsewhere: continue
        P = insts[m]["ports"]
        z1, z2 = is_zero(P["in1"], insts, drv), is_zero(P["in2"], insts, drv)
        if z1 == z2: continue                  # no zero leg (or both: leave it)
        x, zr = (P["in2"], P["sel"]) if z1 else (P["in1"], f"~{P['sel']}")   # MUX_GATE: out = sel ? in1 : in2
        s0, s1 = it["span"]; txt = dp[s0:s1]
        txt = txt.replace("register_SE #", "register_SE_zr #", 1)
        txt = re.sub(r"\.in1\(%s\)" % re.escape(net), f".in1({x}),\n    .zr(zr_{n})", txt, count=1)
        edits.append((s0, s1, txt))
        extra.append((f"  wire zr_{n};", f"  assign zr_{n} = {zr};"))
        nbits += C.width(it) or 0
    # registers coalesce_regs.py merged: in1 = coal_in_K, "assign coal_in_K = weD ? A : B;" -- each leg that is a mux
    # with a zero leg (and read nowhere else) loses it; the reset is the leg's zero select, picked by weD like the leg
    asg_edits = {}
    refs = {}
    for v in list(assigns.values()) + [" ".join(v) for v in gates.values()]:
        for x in re.findall(r"[A-Za-z_]\w*", v): refs[x] = refs.get(x, 0) + 1
    for n, it in insts.items():
        if it["typ"] != "register_SE": continue
        net = it["ports"]["in1"]
        if not net.startswith("coal_in_") or net not in assigns: continue
        mm = re.fullmatch(r"(\w+)\s*\?\s*(\w+)\s*:\s*(\w+)", assigns[net])
        if not mm: continue
        we, legs = mm.group(1), [mm.group(2), mm.group(3)]
        new_legs, zrs = [], []
        for L in legs:
            m = drv.get(L)
            ok = (m is not None and insts[m]["typ"] == "MUX_GATE" and not readers.get(L) and refs.get(L, 0) == 1)
            if ok:
                P = insts[m]["ports"]
                z1, z2 = is_zero(P["in1"], insts, drv), is_zero(P["in2"], insts, drv)
                ok = z1 != z2
            if ok:
                new_legs.append(P["in2"] if z1 else P["in1"]); zrs.append(P["sel"] if z1 else f"~{P['sel']}")
            else:
                new_legs.append(L); zrs.append("1'b0")
        if zrs == ["1'b0", "1'b0"]: continue
        asg_edits[net] = f"{we} ? {new_legs[0]} : {new_legs[1]}"
        s0, s1 = it["span"]; txt = dp[s0:s1]
        txt = txt.replace("register_SE #", "register_SE_zr #", 1)
        txt = re.sub(r"\.in1\(%s\)" % re.escape(net), f".in1({net}),\n    .zr(zr_{n})", txt, count=1)
        edits.append((s0, s1, txt))
        extra.append((f"  wire zr_{n};", f"  assign zr_{n} = {we} ? {zrs[0]} : {zrs[1]};"))
        nbits += C.width(it) or 0
    edits.sort()
    out, pos = [], 0
    for s0, s1, txt in edits:
        out.append(dp[pos:s0]); out.append(txt); pos = s1
    out.append(dp[pos:])
    ndp = "".join(out)
    if extra:
        mm = re.search(r"^  wire ", ndp, re.M)
        ndp = (ndp[:mm.start()] + "  // zero_reset.py: the zero legs as synchronous resets\n" +
               "\n".join(d for d, _ in extra) + "\n" + ndp[mm.start():])
        ndp = ndp.rstrip() + "\n  // zero_reset.py: reset when the mux selected its zero leg\n" + "\n".join(x for _, x in extra) + "\n"
    for net, rhs in asg_edits.items():
        ndp, k = re.subn(r"(\n\s*assign %s = )[^;]*;" % re.escape(net), lambda m_: m_.group(1) + rhs + ";", ndp, count=1)
        assert k == 1, net
    res = t[:a] + ndp + t[b:]
    if extra:
        res = res.rstrip() + "\n" + ZR_MODULE
    open(dst, "w").write(res)
    print(f"zero_reset: {len(extra)} registers ({nbits} bits): the zero leg of their input mux is now their reset "
          f"({len(asg_edits)} of them merged by coalesce_regs.py)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
