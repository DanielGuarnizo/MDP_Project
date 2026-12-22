#!/usr/bin/env python3
"""add_mix.py STAGE2_DIR IN.v OUT.v FP_CORES.tcl: build some of a module's vendor adders without DSP.

WHY (2026-12-21). The shipped fp32 adder (floating_point 7.1, C_Mult_Usage Full_Usage, latency 0) is 278 LUT and 2 DSP;
the same core with No_Usage is 398 LUT, 0 DSP and FASTER (routed out of context, 8 copies, worst: 6.42 ns against 7.34;
/scratch/dguarnizo/polar_clk/cores). Both are IEEE-754 binary32 adds, bit for bit the same function, so which adder is
which is only a question of resources: FactorFlow chooses how many of a grp column's 15 tree adders go without DSP
(point parameter grp_lut_adders, ff_arch.json modules[grp].params.lut_adders = that x cols).

WHAT. Reads stage2.json "lut_adders" {module: instances}. IN.v is splice_vendor.py's output: the module's fp add wrapper
is `<ns>___float_adde8m23b_127nih` around one fp_add_l0, <ns> the namespace of the module file's first instance. It adds
a copy of that wrapper around fp_add_l0_nodsp and lets N of the instances in the module's datapath use it, evenly
spread over their order in the file (Bambu emits the units column by column). FP_CORES.tcl gets the new core. Without
"lut_adders" the file is copied unchanged.
"""
import json
import pathlib
import re
import sys

CORE, NODSP = "fp_add_l0", "fp_add_l0_nodsp"
FP_ADD = "__float_adde8m23b_127nih"


def mix(t: str, ns: str, n: int) -> tuple:
    """t with n of module ns's adders on the LUT-only core -> (text, adders in the module)."""
    w = f"{ns}_{FP_ADD}"
    m = re.search(rf"^module {re.escape(w)}\(.*?^endmodule\n", t, re.S | re.M)
    if not m or m.group(0).count(f"  {CORE} u (") != 1:
        raise SystemExit(f"FAIL add_mix: no spliced adder {w} around one {CORE}")
    new = m.group(0).replace(f"module {w}(", f"module {w}_nodsp(").replace(f"  {CORE} u (", f"  {NODSP} u (")
    d = re.search(rf"^module {re.escape(ns)}_datapath_top_level\(.*?^endmodule\n", t, re.S | re.M)
    if not d:
        raise SystemExit(f"FAIL add_mix: no datapath of {ns}")
    body = d.group(0)
    at = [x.start(1) for x in re.finditer(rf"^\s*({re.escape(w)})\s+(?:#\(.*?\)\s*)?\w+\s*\(", body, re.M | re.S)]
    if not 0 < n <= len(at):
        raise SystemExit(f"FAIL add_mix: {n} of {ns}'s {len(at)} adders asked")
    pick = sorted({(2 * i + 1) * len(at) // (2 * n) for i in range(n)})
    assert len(pick) == n, (n, len(at))
    out, pos = [], 0
    for k in pick:
        out += [body[pos:at[k]], w + "_nodsp"]
        pos = at[k] + len(w)
    out.append(body[pos:])
    t = t[:d.start()] + "".join(out) + t[d.end():]
    i = t.index(m.group(0)) + len(m.group(0))
    return t[:i] + "\n" + new + t[i:], len(at)


def main(d, src, dst, cores):
    rec = json.load(open(pathlib.Path(d) / "stage2.json"))
    want = rec.get("lut_adders") or {}
    t = open(src).read()
    if want:
        first = {}                       # module directory -> its first instance: the namespace of its Verilog
        for n, vd in rec["topology"]["instances"]:
            first.setdefault(vd, n)
        for mod, n in sorted(want.items()):
            t, tot = mix(t, first["v_" + mod], int(n))
            print(f"  add_mix: {n} of {mod}'s {tot} adders without DSP ({NODSP})")
        c = pathlib.Path(cores)
        tcl = c.read_text()
        k = tcl.count(f"{CORE} Add_Subtract 0 false Full_Usage")
        if k != 1:
            raise SystemExit(f"FAIL add_mix: {cores} does not create {CORE} once")
        c.write_text(tcl.replace(f"{CORE} Add_Subtract 0 false Full_Usage",
                                 f"{CORE} Add_Subtract 0 false Full_Usage {NODSP} Add_Subtract 0 false No_Usage"))
    open(dst, "w").write(t)
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__.split("\n")[0])
    sys.exit(main(*sys.argv[1:]))
