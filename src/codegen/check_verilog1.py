"""Check whether a verilog-1 design will build: resources, routability, timing.

TERMINOLOGY (worth keeping)
  verilog-0  what Bambu emits: `top_level.v` plus any `.mem` initialisation
             files it references BY BARE FILENAME in $readmemh.
  verilog-1  verilog-0 after the renaming/wrapping that makes it packageable
             for Vitis/HACC: `panda_wrapper.v` (module `panda`, the kernel the
             shell sees), `top_level_translator.v` (AXI-Lite control),
             `panda_libtech.v`, Bambu's `top_level.v`, and the `.mem` files.
             `HACC/generate_hacc_project.py` produces it.

NOTHING IN HERE IS WORKLOAD-SPECIFIC OR PIPELINE-SPECIFIC.
  The top module, the clock, and the design's arithmetic content are all
  DERIVED FROM THE VERILOG ITSELF or passed as flags. There is no PE count, no
  mesh shape and no `n_pos` baked in, so the same command checks a Bambu
  monolith, a structural mesh, or anything else that claims to be a kernel.

WHY IT CHECKS verilog-1 AND NOT verilog-0
  Out-of-context synthesis of Bambu's bare `top_level` HOLLOWS OUT: its
  handshake inputs are untied standalone, Vivado constant-folds the design and
  reports ~90 LUT for 192 float multipliers, which then sails through any
  ceiling as "routable". `panda` has the m_axi ports plus ap_clk/ap_rst_n/
  s_axi_control as real boundary pins, so its logic survives. `--top` is still
  a flag, because which module is the real boundary is a property of the
  design, not of this script.

THE ARITHMETIC CROSS-CHECK IS THE POINT
  Resource numbers alone cannot tell a correct design from a folded one. So
  this elaborates the module hierarchy from the Verilog, counts how many
  arithmetic units the design ACTUALLY contains, and compares that against the
  DSPs Vivado reports. On the convM Bambu design: `col_dot` x16, each holding
  12 multipliers = 192 multipliers, x2 DSP each = 384 DSP, which is exactly
  what synthesis reported. A design whose DSP count does not follow from its
  own instance count has either folded away or is not what the mapping claims.

WHAT IT IS AND IS NOT
  Synthesis-level: resource counts and a WNS against a clock YOU specify. It
  is NOT post-route, so the WNS is optimistic -- a screen that catches designs
  which cannot possibly fit or close, not a guarantee. The ceiling is
  `feasibility.ROUTABLE_LUT_FRACTION`, measured on this device and this design
  family: builds at or above ~35% device LUT failed on WIRES, not on logic.

USAGE
    python -m codegen.check_verilog1 --src /path/to/v1/src
    python -m codegen.check_verilog1 --src ... --top panda --clock-ns 10.0
    python -m codegen.check_verilog1 --src ... --list-modules   # no synthesis
    python -m codegen.check_verilog1 --src ... --pes 192 --cols 16 --n-pos 3136

Exit codes: 0 = routable, 2 = refused (reason named), 1 = synthesis failed.
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from codegen import feasibility  # noqa: E402
from codegen.stage3 import PART, VIVADO_SETTINGS, parse_util  # noqa: E402

# Everything verilog-1 can consist of. `.mem` is NOT optional: Bambu references
# those by BARE FILENAME in $readmemh, so a check that copies only *.v
# synthesises the design with uninitialised arrays. It builds clean and
# computes garbage; the only outward sign is N `could not open $readmem data
# file` critical warnings, which is how this was found (28 of them).
DESIGN_GLOBS = ("*.v", "*.sv", "*.mem", "*.dat", "*.xci", "*.xdc")

# Arithmetic units, by module-name shape rather than by a fixed list, so this
# recognises Bambu's softfloat naming, the Xilinx IP wrapper, and a generated
# structural PE alike. Bambu spells precision INTO the name:
# `__float_mule8m23b_127nih` = 8 exponent bits, 23 mantissa, bias 127, which is
# exactly IEEE-754 binary32. That makes precision a readable property of the
# RTL instead of something taken on trust from a config file.
# The `(^|_)` prefix is required, not cosmetic: an ASSEMBLED design has every module
# namespaced per source file (`kern___float_mule8m23b_127nih`), so `^__float_mul` matches
# nothing and the whole report degrades to "arithmetic: NONE recognised" -- i.e. every
# DSP/MAC and LUT/MAC verdict silently becomes meaningless on exactly the verilog-1 the
# stage-4 resource check is supposed to run on. The controller/datapath copies that this
# also matches are removed from the headline by the `nested` logic below, the same way
# `ui_mult_expr_FU` already is.
ARITH_PATTERNS = (
    ("fp_mul", re.compile(r"(^|_)__float_mul", re.I)),
    ("fp_add", re.compile(r"(^|_)__float_(add|sub)", re.I)),
    ("fp_div", re.compile(r"(^|_)__float_div", re.I)),
    ("fp_mac", re.compile(r"(^|_)fp_mac|^mac(_dly)?$", re.I)),
    ("int_mul", re.compile(r"(^|_)(ui_)?mult_expr", re.I)),
)
PRECISION_RE = re.compile(r"e(\d+)m(\d+)b_(\d+)")

# `and a (x, y);` is a gate primitive, not a missing module, and a declaration
# like `reg signed [7:0] x;` matches the same shape. Without this list every
# design reports dozens of phantom black boxes and the real one hides among
# them.
VERILOG_KEYWORDS = frozenset("""
and or nand nor xor xnor buf not bufif0 bufif1 notif0 notif1 pmos nmos cmos
rpmos rnmos rcmos tran tranif0 tranif1 rtran rtranif0 rtranif1 pullup pulldown
assign always initial generate endgenerate if else case casex casez endcase
begin end wire reg integer real time realtime parameter localparam input
output inout signed unsigned module endmodule function endfunction task
endtask for while repeat forever return posedge negedge wait disable fork join
defparam specify endspecify genvar automatic static const logic bit byte
shortint int longint shortreal void struct union enum typedef package
endpackage interface endinterface modport class endclass virtual extends
implements supply0 supply1 tri tri0 tri1 triand trior trireg wand wor scalared
vectored small medium large highz0 highz1 strong0 strong1 weak0 weak1 pull0
pull1 force release deassign event casting default""".split())


# ---------------------------------------------------------------- elaboration

def parse_modules(src: pathlib.Path) -> dict:
    """Map module name -> {child module name: instantiation count}.

    Instantiations are matched ONLY against names that are declared as modules
    somewhere in the design. That restriction is what makes a regex safe here:
    an unrestricted `^\\s*(\\w+)\\s+(\\w+)\\s*\\(` also matches `else`, `or`
    and `generate`, which is how a naive count reads 18 instances of `else`.
    """
    bodies: dict = {}
    for f in sorted(src.glob("*.v")) + sorted(src.glob("*.sv")):
        txt = f.read_text(errors="replace")
        txt = re.sub(r"//[^\n]*", "", txt)
        txt = re.sub(r"/\*.*?\*/", "", txt, flags=re.S)
        # `\bmodule\b` cannot match inside `endmodule` (no word boundary
        # between `d` and `m`), so the two keywords stay distinguishable
        # without anchoring either to the start of a line.
        for m in re.finditer(r"\bmodule\s+([A-Za-z_][\w$]*)(.*?)\bendmodule\b",
                             txt, re.S):
            bodies[m.group(1)] = m.group(2)

    declared = set(bodies)
    graph: dict = {}
    for name, body in bodies.items():
        kids: dict = {}
        # optional #(params) between module name and instance name
        for im in re.finditer(
                r"(?:^|;|\bbegin\b|\bend\b|\bendgenerate\b)\s*"
                r"([A-Za-z_][\w$]*)\s*(?:#\s*\([^;]*?\)\s*)?"
                r"\s+([A-Za-z_][\w$]*)\s*\(", body, re.M | re.S):
            child = im.group(1)
            if child in declared and child != name:
                kids[child] = kids.get(child, 0) + 1
        graph[name] = kids
    return graph


def undeclared_refs(src: pathlib.Path, declared: set) -> dict:
    """Instantiated module names that NOTHING in the design declares.

    These are BLACK BOXES. Vivado synthesises them as empty, so the design
    builds and computes garbage, and the resource report looks cheap rather
    than broken -- `top_level` folding to 90 LUT for 192 multipliers is the
    same failure wearing a different hat.

    `parse_modules` deliberately counts only children it can resolve, so
    without this check a design full of black boxes elaborates "cleanly".
    """
    missing: dict = {}
    for f in sorted(src.glob("*.v")) + sorted(src.glob("*.sv")):
        txt = f.read_text(errors="replace")
        txt = re.sub(r"//[^\n]*", "", txt)
        txt = re.sub(r"/\*.*?\*/", "", txt, flags=re.S)
        for m in re.finditer(
                r"(?:^|;|\bbegin\b|\bend\b|\bendgenerate\b)\s*"
                r"([A-Za-z_][\w$]*)\s*(?:#\s*\([^;]*?\)\s*)?"
                r"\s+([A-Za-z_][\w$]*)\s*\(", txt, re.M | re.S):
            name, inst = m.group(1), m.group(2)
            if (name in declared or name in VERILOG_KEYWORDS
                    or inst in VERILOG_KEYWORDS):
                continue
            missing.setdefault(name, 0)
            missing[name] += 1
    return missing


def find_tops(graph: dict) -> list:
    """Modules nobody instantiates. One of these is the design top."""
    used = {c for kids in graph.values() for c in kids}
    return sorted(set(graph) - used)


def elaborate(graph: dict, top: str) -> dict:
    """Total instance count of every module, as elaborated under `top`.

    Multiplies down the hierarchy -- 16 `col_dot` each holding 12 multipliers
    is 192 multipliers, which a flat text count would report as 12.
    """
    memo: dict = {}

    def walk(mod: str, seen: frozenset) -> dict:
        if mod in memo:
            return memo[mod]
        if mod in seen:          # cannot happen in legal Verilog; don't hang
            return {}
        tot: dict = {}
        for child, n in graph.get(mod, {}).items():
            tot[child] = tot.get(child, 0) + n
            for g, m in walk(child, seen | {mod}).items():
                tot[g] = tot.get(g, 0) + n * m
        memo[mod] = tot
        return tot

    return walk(top, frozenset())


def arithmetic(counts: dict, graph: dict | None = None) -> dict:
    """Classify elaborated instance counts into arithmetic kinds + precision.

    NESTING MATTERS, and getting it wrong silently halves the headline figure.
    Bambu's `__float_mule8m23b_127nih` contains one `ui_mult_expr_FU` -- the
    24x24 mantissa multiply, which is the unit that actually consumes the DSPs.
    Counting both as "multipliers" gives 384 on a 192-MAC design and turns a
    measured 2.00 DSP/MAC into a meaningless 1.00. So any arithmetic unit
    reachable from another arithmetic unit is marked `nested` and kept out of
    the headline count, while still being reported.
    """
    kinds: dict = {}
    units: dict = {}
    prec = None
    for mod, n in counts.items():
        for kind, pat in ARITH_PATTERNS:
            if pat.search(mod):
                kinds.setdefault(kind, 0)
                kinds[kind] += n
                units[mod] = units.get(mod, 0) + n
                pm = PRECISION_RE.search(mod)
                if pm and prec is None:
                    e, m_, b = (int(pm.group(1)), int(pm.group(2)),
                                int(pm.group(3)))
                    name = {(8, 23, 127): "fp32 (IEEE-754 binary32)",
                            (5, 10, 15): "fp16 (IEEE-754 binary16)",
                            (8, 7, 127): "bfloat16"}.get((e, m_, b))
                    prec = {"exp_bits": e, "mant_bits": m_, "bias": b,
                            "name": name or f"e{e}m{m_}b{b}",
                            "total_bits": 1 + e + m_}
                break

    # which arithmetic units live INSIDE another arithmetic unit
    nested: dict = {}
    if graph:
        for outer in units:
            for inner in elaborate(graph, outer):
                if inner in units and inner != outer:
                    nested[inner] = outer

    outer_units = {m: n for m, n in units.items() if m not in nested}
    mults = sum(n for m, n in outer_units.items()
                if any(k in ("fp_mul", "fp_mac", "int_mul")
                       for k, pat in ARITH_PATTERNS if pat.search(m)))
    adds = sum(n for m, n in outer_units.items()
               if any(k == "fp_add"
                      for k, pat in ARITH_PATTERNS if pat.search(m)))
    return {"by_kind": kinds, "by_module": units, "nested": nested,
            "precision": prec, "mults": mults, "adds": adds}


# ------------------------------------------------------------------ synthesis

def collect(src: pathlib.Path, work: pathlib.Path) -> dict:
    """Copy every design file into the work dir, by extension."""
    work.mkdir(parents=True, exist_ok=True)
    counts: dict = {}
    for g in DESIGN_GLOBS:
        n = 0
        for f in sorted(src.glob(g)):
            shutil.copy2(f, work / f.name)
            n += 1
        if n:
            counts[g] = n
    return counts


def synth(work: pathlib.Path, top: str, clock_ns: float, clock_port: str,
          timeout_s: int = 28_800) -> tuple:
    """Synthesise `top` out of context; return (utilisation, timing)."""
    # create_clock must come AFTER synth_design: `get_ports` cannot resolve a
    # port before the design is elaborated, and Vivado exits straight after
    # create_project if the constraint is placed earlier. -quiet so a design
    # whose clock is named something else still yields utilisation.
    (work / "run.tcl").write_text(
        f"create_project -in_memory -part {PART}\n"
        f"read_verilog [glob *.v]\n"
        f"synth_design -top {top} -part {PART} -mode out_of_context\n"
        # Only constrain if the port exists, else Vivado ABORTS the script and
        # the utilisation report is never written (cost: one 47-minute run).
        # Try the given name, then the usual alternatives.
        f'set _clk [get_ports -quiet {clock_port}]\n'
        f'if {{[llength $_clk] == 0}} {{ foreach c {{clock ap_clk clk}} '
        f'{{ set _clk [get_ports -quiet $c]; if {{[llength $_clk] > 0}} '
        f'{{ puts "INFO: clock port auto-detected as $c"; break }} }} }}\n'
        f'if {{[llength $_clk] > 0}} {{ create_clock -period {clock_ns:.3f} '
        f'-name clk_main $_clk }} else {{ puts "WARNING: no clock port found; '
        f'utilisation only" }}\n' 
        f"report_utilization -file util.rpt\n"
        f"report_timing_summary -no_detailed_paths -file timing.rpt\n"
        f'puts "=== DONE ==="\n')
    cmd = (f"source {VIVADO_SETTINGS} >/dev/null 2>&1 && "
           f"vivado -mode batch -nojournal -notrace -source run.tcl -log v.log")
    r = subprocess.run(["bash", "-lc", cmd], cwd=str(work),
                       capture_output=True, text=True, timeout=timeout_s)
    if not (work / "util.rpt").exists():
        tail = (work / "v.log").read_text()[-3000:] if (work / "v.log").exists() \
            else (r.stdout or "")[-3000:]
        raise SystemExit("check_verilog1: synthesis produced no utilisation "
                         "report.\n" + tail)
    u = parse_util(work / "util.rpt")

    t: dict = {"wns": None}
    if (work / "timing.rpt").exists():
        m = re.search(r"^\s*(-?\d+\.\d+)\s+(-?\d+\.\d+)\s+(\d+)\s+(\d+)\s",
                      (work / "timing.rpt").read_text(), re.M)
        if m:
            t = {"wns": float(m.group(1)), "tns": float(m.group(2)),
                 "failing": int(m.group(3)), "total": int(m.group(4))}
    if (work / "v.log").exists():
        log = (work / "v.log").read_text()
        t["readmem_missing"] = len(re.findall(r"could not open \$readmem", log))
        t["critical_warnings"] = len(re.findall(r"^CRITICAL WARNING", log, re.M))
    return u, t


# Designs MEASURED to route on this exact card, as whole-device LUT. These are
# the only honest reference points for "will it route", and they span DESIGN
# FAMILIES, which is the thing `ROUTABLE_LUT_FRACTION` cannot see.
# The budget the PLACER enforces is not the device and not LUT-as-Logic: it is TOTAL LUTs
# inside `pblock_panda_core`, which `pre_place_pblock.tcl` confines to ONE SLR. Two builds
# (7 h 21 m) failed because this check reported % of DEVICE and nothing compared against the
# real ceiling:
#   build 1  W=8 depth 32: placer saw 388,676 LUT as Logic vs 386,880  -> Place 30-640
#   build 2  W=8 depth  8: placer saw 403,790 TOTAL LUTs   vs 386,880  -> Place 30-487
# The placer also counts ~3.4% more than this OOC does, because of what the platform
# contributes inside the pblock (403,790 measured against our 390,489 on the same design).
MIN_LUT_PER_INT_MUL = 20           # conservative: F139 MEASURED 58 for Bambu int8
PBLOCK_LUT_CAPACITY = 386_880      # pblock_panda_core, from Place 30-487
PBLOCK_PLACER_MARKUP = 1.034       # placer total / OOC total, measured on convw8d8

ROUTED_ANCHORS = (
    ("oc116 (2-D fp_mac mesh, ours)", 371_631),
    ("AutoSA (systolic, 16x7x8)", 528_024),      # autosa_build/FINDINGS.md 5,7
)
# And the FAILURES behind ROUTABLE_LUT_FRACTION, for the same reason.
ROUTING_FAILURES = (
    ("16x16 fp_mac mesh", 455_000, "89 node overlaps, failed after 32 h"),
    ("broadcast design", 542_000, "86.85% vertical wires, not routable"),
)


def verdict(u: dict, arith: dict | None = None,
            blackbox: dict | None = None) -> dict:
    """Report measured utilisation. REFUSE only what is impossible, not what is
    merely large.

    WHY THIS DOES NOT REFUSE ON LUT ANY MORE (F42, 2026-10-21).
    `feasibility.ROUTABLE_LUT_FRACTION = 0.30` is calibrated on ONE design
    family -- 2-D `fp_mac` systolic meshes -- whose failures were WIRE
    congestion ("86.85% vertical wires"), not logic capacity. Its own comment
    says "Measured on this device WITH THIS DESIGN STYLE".
    **AutoSA routed at 528,024 LUT = 40.5% of this device**, 1.35x above that
    line, so the line is not a property of the silicon. Applying it to a
    dataflow design of FIFO-connected stages (far less global interconnect)
    refused a design at 35.0% that is SMALLER than one known to route.

    So: report the fraction, name the family it came from, place the design
    against the routed anchors, and let a build decide. Refuse only
    measurements that cannot be real (zero/folded, LUT < DSP, black boxes) or
    that exceed the DEVICE itself.
    """
    dev = feasibility.DEVICE
    ceil = dev["lut"] * feasibility.ROUTABLE_LUT_FRACTION
    lut = u["lut"] + feasibility.PLATFORM_LUT
    ff = u["ff"] + feasibility.PLATFORM_FF
    over = {"lut": lut / ceil, "ff": ff / dev["ff"],
            "dsp": u["dsp"] / dev["dsp"], "bram": u["bram"] / dev["bram"]}
    worst = max(over, key=over.get)
    # fraction of the DEVICE, which is what the routed anchors are expressed in
    dev_frac = {k: (lut if k == "lut" else ff if k == "ff" else u[k]) / dev[k]
                for k in ("lut", "ff", "dsp", "bram")}

    # A zero or implausibly tiny LUT count is a FOLDED design, not a cheap one:
    # synthesising a thin wrapper out of context does exactly that, and it
    # passes every ceiling on the way through.
    why, notes = [], []
    if u["lut"] <= 0:
        why.append("LUT count is zero -- the report did not parse, or the "
                   "design folded away entirely")
    if u["dsp"] > 0 and u["lut"] < u["dsp"]:
        why.append(f"LUT ({u['lut']:,.0f}) below DSP ({u['dsp']:,.0f})")
    # The RTL says how many multipliers the design contains. If it contains
    # some and synthesis found no DSPs at all, the arithmetic did not survive
    # -- UNLESS every multiplier is an integer one. Bambu maps an int8 multiply
    # into LUTs, not a DSP48 (F139 measured 58 LUT each and 0 DSP on a design
    # that was otherwise correct and timing-clean), so for an integer-only
    # design "0 DSP" is the expected result and refusing on it is a false
    # alarm. The folding question still has to be answered, just with the
    # right evidence: a folded design has no logic either, so require the LUT
    # count to be consistent with N LUT-based multipliers.
    # A caller that passes no `by_kind` has told us nothing about precision, so
    # fall back to the STRICT refusal -- an unknown design must not be waved
    # through as integer-only.
    _bk = (arith or {}).get("by_kind") or {}
    int_only = _bk.get("int_mul", 0) > 0 and not any(k.startswith("fp_") for k in _bk)
    if arith and arith["mults"] > 0 and u["dsp"] == 0:
        if not int_only:
            why.append(f"the RTL instantiates {arith['mults']:,} multipliers but "
                       f"synthesis reports 0 DSP -- the arithmetic was folded or "
                       f"the wrong top was synthesised")
        else:
            floor = arith["mults"] * MIN_LUT_PER_INT_MUL
            have = u.get("lut_logic") or u["lut"]
            if have < floor:
                why.append(
                    f"integer-only arithmetic, so 0 DSP is expected, but "
                    f"{have:,.0f} logic LUTs is below the {floor:,} floor for "
                    f"{arith['mults']:,} LUT-based multipliers "
                    f"({MIN_LUT_PER_INT_MUL} each) -- the arithmetic was folded")
            else:
                notes.append(
                    f"integer-only arithmetic: 0 DSP is CORRECT, not folding. "
                    f"{arith['mults']:,} multipliers in {have:,.0f} logic LUTs = "
                    f"{have/arith['mults']:.1f} LUT each (F139 measured 58 for "
                    f"int8); all {u.get('dsp_avail', 9024):,} DSPs are free, "
                    f"which is headroom this design has not spent")
    if blackbox:
        why.append(f"{len(blackbox)} module(s) are instantiated but declared "
                   f"nowhere ({', '.join(sorted(blackbox)[:4])}) -- Vivado "
                   f"synthesises them as empty")
    # ONLY the device is a hard limit (F42). The calibrated 30% line is a RISK
    # signal, reported below, not a verdict.
    for r in ("lut", "ff", "dsp", "bram"):
        if dev_frac[r] > 1.0:
            why.append(f"{r} at {dev_frac[r]:.1%} of the DEVICE -- more than "
                       f"the part physically has")
    return {"routable": not why, "implausible": why, "notes": notes,
            "worst": worst, "factor": over[worst], "utilisation": over,
            "device_fraction": dev_frac,
            "lut_vs_calibrated_line": over["lut"],
            "lut_with_platform": lut, "ff_with_platform": ff,
            "lut_ceiling": ceil, "measured": u}


# ----------------------------------------------------------------------- main

def main(argv: list | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="Check any verilog-1 design: resources, routability, timing")
    ap.add_argument("--src", required=True, help="Verilog source directory")
    ap.add_argument("--top", default=None,
                    help="synthesis top. Default: auto-detected as the module "
                         "nobody instantiates (refuses if that is ambiguous)")
    ap.add_argument("--clock-ns", type=float, default=10.0,
                    help="clock period to time against. HACC builds are "
                         "implemented at 10 ns, so that is the default; pass "
                         "8.0 to see the headroom for a post-build patch")
    ap.add_argument("--clock-port", default="ap_clk")
    ap.add_argument("--out", default=None, help="work dir (default <src>/../check)")
    ap.add_argument("--list-modules", action="store_true",
                    help="elaborate the hierarchy and exit; no synthesis")
    ap.add_argument("--pes", type=int, default=None,
                    help="optional: compare against the analytical gate. "
                         "Default for --pes is the multiplier count the RTL "
                         "itself contains")
    ap.add_argument("--cols", type=int, default=None)
    ap.add_argument("--n-pos", type=int, default=None)
    ap.add_argument("--skip-synth", action="store_true",
                    help="reuse util.rpt / timing.rpt already in --out")
    a = ap.parse_args(argv)

    src = pathlib.Path(a.src)
    if not src.is_dir():
        raise SystemExit(f"check_verilog1: {src} is not a directory")
    work = pathlib.Path(a.out) if a.out else src.parent / "check"
    print(f"check_verilog1: {src}")

    # ---- hierarchy, from the Verilog alone
    graph = parse_modules(src)
    if not graph:
        raise SystemExit(f"check_verilog1: no Verilog modules found in {src}")
    blackbox = undeclared_refs(src, set(graph))
    if blackbox:
        print("  BLACK BOXES -- instantiated but declared nowhere:")
        for name, n in sorted(blackbox.items(), key=lambda x: -x[1])[:12]:
            print(f"    {n:>5} x {name}")
        print("    Vivado synthesises these as EMPTY: the build succeeds and "
              "the design computes garbage, while the resource report looks "
              "cheap rather than broken.")
    else:
        print("  no black boxes: every instantiated module is declared here")

    tops = find_tops(graph)
    top = a.top
    if top is None:
        if len(tops) == 1:
            top = tops[0]
            print(f"  top (auto-detected): {top}")
        else:
            raise SystemExit(
                f"check_verilog1: {len(tops)} modules are instantiated by "
                f"nobody, so the top is ambiguous: {', '.join(tops)}\n"
                f"  pass --top NAME. Synthesising the wrong one measures a "
                f"hollowed-out design and calls it routable.")
    elif top not in graph:
        raise SystemExit(f"check_verilog1: no module `{top}` in {src}. "
                         f"Declared: {', '.join(sorted(graph)[:12])} ...")
    else:
        print(f"  top: {top}" + ("" if top in tops else
              f"   NOTE this module IS instantiated by another, so it is not "
              f"the design boundary (uninstantiated: {', '.join(tops)})"))

    counts = elaborate(graph, top)
    ar = arithmetic(counts, graph)
    print(f"  modules: {len(graph)} declared, "
          f"{sum(counts.values()):,} instances elaborated under {top}")
    if ar["by_module"]:
        print("  arithmetic the RTL actually contains:")
        for mod, n in sorted(ar["by_module"].items(), key=lambda x: -x[1]):
            tag = (f"   (nested inside {ar['nested'][mod]}, so NOT counted "
                   f"again)" if mod in ar["nested"] else "")
            print(f"    {n:>7,} x {mod}{tag}")
        if ar["precision"]:
            p = ar["precision"]
            print(f"  precision from the module name: {p['name']} "
                  f"-- {p['exp_bits']} exp + {p['mant_bits']} mant, "
                  f"bias {p['bias']}, {p['total_bits']} bits")
    else:
        print("  arithmetic: NONE recognised (a control-only design, or the "
              "units are named outside the patterns this knows)")

    if a.list_modules:
        print("\n  uninstantiated (top candidates): " + ", ".join(tops))
        return 0

    # ---- synthesis
    if a.skip_synth:
        u = parse_util(work / "util.rpt")
        t = {"wns": None}
    else:
        fc = collect(src, work)
        print("  files: " + ", ".join(f"{v}x {k}" for k, v in fc.items()))
        if "*.mem" not in fc and re.search(
                r"\$readmem", " ".join(f.read_text(errors="replace")
                                       for f in src.glob("*.v"))):
            print("  WARNING the RTL calls $readmem but there are no .mem "
                  "files here. Bambu names them by bare filename; without "
                  "them the arrays synthesise UNINITIALISED.")
        print(f"  synthesising `{top}` out of context at "
              f"{a.clock_ns:.3f} ns ...")
        u, t = synth(work, top, a.clock_ns, a.clock_port)

    v = verdict(u, ar, blackbox)
    print()
    for k in ("lut", "lut_logic", "lut_mem", "ff", "dsp", "bram"):
        print(f"  {k:10s} {u.get(k, 0):>12,.0f}")
    print()
    print(f"  LUT + platform ({feasibility.PLATFORM_LUT:,}) = "
          f"{v['lut_with_platform']:>11,.0f}")
    print(f"  routable ceiling               = {v['lut_ceiling']:>11,.0f}"
          f"   ({feasibility.ROUTABLE_LUT_FRACTION:.0%} of device, measured)")
    for r in ("lut", "ff", "dsp", "bram"):
        print(f"    {r:5s} {v['utilisation'][r]:7.1%}")

    # DSP per multiplier is a derived fact, not an assumption: it falls out of
    # the elaborated instance count divided into what Vivado reported.
    if ar["mults"] and u["dsp"]:
        print(f"\n  DSP / multiplier = {u['dsp'] / ar['mults']:.2f}   "
              f"({u['dsp']:,.0f} DSP over {ar['mults']:,} top-level "
              f"multipliers)")
        print(f"  LUT / multiplier = {u['lut'] / ar['mults']:,.0f}"
              + (f"   (+ {ar['adds']:,} adders sharing that LUT)"
                 if ar["adds"] else ""))

    if t.get("wns") is not None:
        ach = a.clock_ns - t["wns"]
        print(f"\n  WNS at {a.clock_ns:.3f} ns : {t['wns']:+.3f} ns "
              f"({t.get('failing', 0):,} failing of {t.get('total', 0):,})")
        print(f"  achievable period  : {ach:.3f} ns = {1000 / ach:.1f} MHz "
              f"(SYNTHESIS level; post-route will be worse)")
    elif not a.skip_synth:
        print(f"\n  no timing: port `{a.clock_port}` not found, so the clock "
              f"constraint matched nothing. Pass --clock-port.")
    if t.get("readmem_missing"):
        print(f"  WARNING {t['readmem_missing']} missing $readmem data files "
              f"-- those arrays are UNINITIALISED")

    # ---- optional comparison against the analytical gate
    pes = a.pes if a.pes is not None else (ar["mults"] or None)
    if pes and a.cols and a.n_pos:
        e = feasibility.estimate(pes, a.cols, a.n_pos)
        print(f"\n  analytical gate, {pes} PEs / {a.cols} cols / "
              f"n_pos {a.n_pos}:")
        print(f"    predicts  LUT {e['lut']:>11,.0f}  DSP {e['dsp']:>6,.0f}  "
              f"BRAM {e['bram']:>6,.0f}")
        print(f"    measured  LUT {u['lut']:>11,.0f}  DSP {u['dsp']:>6,.0f}  "
              f"BRAM {u['bram']:>6,.0f}")
        print(f"    model / measured: LUT {e['lut'] / max(u['lut'], 1):.3f}x  "
              f"DSP {e['dsp'] / max(u['dsp'], 1):.3f}x")
        print("    (the gate is calibrated on fp_mac designs; a ratio != 1 on "
              "a Bambu design is the known bias, not an error)")
    elif pes:
        print(f"\n  analytical comparison skipped: --cols and --n-pos not "
              f"given (--pes would default to {pes} from the RTL)")

    # ---- routability RISK, reported against designs MEASURED to route (F42)
    dl = v["device_fraction"]["lut"]
    print(f"\n  LUT = {dl:.1%} of the DEVICE ({feasibility.DEVICE['lut']:,})")
    # THE GATE THAT ACTUALLY DECIDES A BUILD (rule 28). % of device cannot see it.
    _pl = u["lut"] * PBLOCK_PLACER_MARKUP
    _fr = _pl / PBLOCK_LUT_CAPACITY
    print(f"  PBLOCK GATE: total CLB LUTs {u['lut']:,} x {PBLOCK_PLACER_MARKUP} = "
          f"{_pl:,.0f} vs pblock_panda_core {PBLOCK_LUT_CAPACITY:,} = {_fr:.1%}")
    if _fr >= 1.0:
        print(f"    WILL NOT PLACE -- over by {_pl - PBLOCK_LUT_CAPACITY:,.0f} LUT. "
              f"Two builds died here (Place 30-640 / 30-487).")
    elif _fr > 0.96:
        print(f"    TIGHT -- above oc116's ROUTED 96.1% of this pblock; placement may still "
              f"fail on CLB packing even when the LUT total fits.")
    else:
        print(f"    fits, {PBLOCK_LUT_CAPACITY - _pl:,.0f} LUT of margin")
    print(f"  vs the calibrated line ({feasibility.ROUTABLE_LUT_FRACTION:.0%} "
          f"of device): {v['lut_vs_calibrated_line']:.1%} of it")
    print("    that line is calibrated on 2-D fp_mac MESHES, whose failures were")
    print("    WIRE congestion, not logic. It is a risk signal, not a limit.")
    print("  measured on this card:")
    for nm, lv in ROUTED_ANCHORS:
        print(f"    ROUTED  {lv:>9,} ({lv/feasibility.DEVICE['lut']:5.1%})  {nm}")
    for nm, lv, note in ROUTING_FAILURES:
        print(f"    FAILED  {lv:>9,} ({lv/feasibility.DEVICE['lut']:5.1%})  {nm} -- {note}")
    biggest = max(lv for _, lv in ROUTED_ANCHORS)
    if v["lut_with_platform"] <= biggest:
        print(f"  -> at or below the largest design known to route here "
              f"({biggest:,}). Reasonable build candidate.")
    else:
        print(f"  -> ABOVE the largest design known to route here "
              f"({biggest:,}). A build is a genuine gamble.")

    print()
    for n in v.get("notes", []):
        print(f"  NOTE: {n}")
    if v["implausible"]:
        for w in v["implausible"]:
            print(f"  REFUSED: {w}")
        return 2
    print(f"  PLAUSIBLE: no impossible measurement; worst resource "
          f"{v['worst']} at {v['factor']:.1%} of the calibrated line")
    work.mkdir(parents=True, exist_ok=True)
    (work / "check_verilog1.json").write_text(json.dumps(
        {"src": str(src), "top": top, "clock_ns": a.clock_ns,
         "black_boxes": blackbox,
         "verdict": v, "timing": t, "arithmetic": ar,
         "instances": counts}, indent=2, default=str))
    print(f"  written: {work / 'check_verilog1.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
