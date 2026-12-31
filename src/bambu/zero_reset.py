"""Use the flip-flops' synchronous reset where Bambu selects a zero.

Bambu writes "register <- sel ? x : 0" as a register behind a multiplexer: one LUT a bit. For every register whose
input is a multiplexer read by nothing else, with a constant zero leg, this instantiates a register with one input
more, zr, which resets it when the zero leg would have been written: the same register, cycle for cycle. Runs after
coalesce_registers and fuse_write.
"""
import re

from bambu.bambu_verilog import block, declare, drivers, is_conv, parse_datapath, splice, width

REGISTER = """
// zero_reset: register_SE with the zero leg of its input mux as a synchronous reset (FDRE R, CE = wenable)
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
        net = insts[d]["ports"]["in1"]; d = drv.get(net)
    if d is None or insts[d]["typ"] != "constant_value": return False
    v = re.search(r"\.value\(([^)]*)\)", insts[d]["params"])
    m = re.fullmatch(r"\d+'[bB]([01_]+)", v.group(1).strip()) if v else None
    return bool(m) and int(m.group(1).replace("_", ""), 2) == 0


def _dead(insts, readers, used_elsewhere) -> set:
    """The registers, multiplexers and converters whose output nothing reads, or only others of them: what coalesce_registers leaves of a pair, which
    Vivado drops. What they read counts as read by nobody."""
    dead, more = set(), True
    while more:
        more = {n for n, it in insts.items() if n not in dead and (it["typ"] in ("register_SE", "MUX_GATE") or is_conv(n, it))
                and it["ports"]["out1"] not in used_elsewhere and all(r in dead for r in readers.get(it["ports"]["out1"], []))}
        dead |= more
    return dead


def rewrite(t):
    """A module's Verilog -> (the rewritten Verilog, report lines)."""
    a, b = block(t, "module datapath_top_level(")
    dp = t[a:b]
    insts, gates, assigns = parse_datapath(dp)
    drv = drivers(insts)
    readers = {}
    for n, it in insts.items():
        for p, net in it["ports"].items():
            if not (p.startswith("out") or p == "return_port"): readers.setdefault(net, []).append(n)
    used_elsewhere = set()
    for x in list(assigns.values()) + [" ".join(v) for v in gates.values()]:
        used_elsewhere |= set(re.findall(r"[A-Za-z_]\w*", x))
    dead = _dead(insts, readers, used_elsewhere)
    readers = {net: [n for n in who if n not in dead] for net, who in readers.items()}
    edits, extra, nbits = [], [], 0
    for n, it in insts.items():
        if it["typ"] != "register_SE" or n in dead: continue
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
        nbits += width(it) or 0
    # the registers coalesce_registers merged: in1 = coal_in_K, "assign coal_in_K = weD ? A : B;". Each leg that is a
    # multiplexer with a zero leg (and read nowhere else) loses it; the reset is that leg's zero select, picked by weD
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
        nbits += width(it) or 0
    ndp = declare(splice(dp, edits), [d for d, _ in extra], [x for _, x in extra],
                  "zero_reset: the zero legs as synchronous resets")
    for net, rhs in asg_edits.items():
        ndp, k = re.subn(r"(\n\s*assign %s = )[^;]*;" % re.escape(net), lambda m_: m_.group(1) + rhs + ";", ndp, count=1)
        assert k == 1, net
    t = t[:a] + ndp + t[b:]
    return (t.rstrip() + "\n" + REGISTER if extra else t), [
        f"zero_reset: {len(extra)} registers ({nbits} bits) reset instead of selecting a zero "
        f"({len(asg_edits)} of them merged by coalesce_registers)"]
