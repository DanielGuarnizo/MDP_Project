"""Stage 3: generated RTL -> a MEASURED routability verdict -> a bitstream.

WHAT STAGE 3 IS FOR
  Stage 1 answers "is there a feasible mapping?" and stage 2 turns that mapping
  into a buildable deploy. Both reason about resources with
  `feasibility.estimate()`, an analytical model. Stage 3 asks Vivado instead:
  it synthesises the RTL that was actually generated and reports what it costs.

WHY A MEASUREMENT AND NOT THE MODEL, EVEN THOUGH THE MODEL IS CALIBRATED
  `feasibility.CALIB` is fitted on designs built from the Xilinx `fp_mac` IP.
  The Bambu-MAC datapath is a different circuit. One-variable OOC comparison at
  the same switch set: a 12x16 Bambu mesh is 138,306 LUT against the fp_mac
  mesh's 200,602 -- 31.1% less -- with 71% fewer registers and half the DSPs.
  So for a Bambu design the model is not merely imprecise, it is biased, and in
  the direction that REFUSES designs that would route. Running it the other way
  is worse: a model calibrated on a cheaper PE would accept a design that does
  not close.

  Measured for `systolic_bpe12b` (12x16, w_edge_depth=32, counters on): mesh
  159,691 + sfeed 31,337 + sdrain 12,622 = 203,650 LUT, 311,539 with the
  platform, 79.7% of the ceiling. Model / measured = 1.291x.

  `estimate()` is therefore kept as the PREDICTION and the OOC synthesis as the
  AUTHORITY, and this module reports both plus the delta. A large delta is a
  signal to re-calibrate, not something to paper over.

WHY PER-MODULE OOC AND NOT ONE WRAPPER TOP
  Learned in E4, and it is the trap worth naming. A `probe_top` that
  instantiates feeder + mesh + drain and binds only `.clock` and `.reset` is
  legal Verilog, and synthesis then constant-folds every undriven handshake
  away: it measures a hollowed-out design and calls it a mesh. Out-of-context
  synthesis keeps a module's own ports as real boundary pins, which is what a
  per-module resource measurement needs. So each module is synthesised alone
  and the totals are summed.

  The sum is an UNDER-estimate of the integrated design by exactly the glue
  that OOC cannot see, so the check is applied with the same measured ceiling
  that the routed anchors were judged against, never a looser one.

WHAT IT REFUSES
  Routability, not capacity. `ROUTABLE_LUT_FRACTION = 0.30` is a measured fact
  about this device and this design family: builds at or above ~35% device LUT
  failed on WIRES, not on logic. A verdict here is a named refusal with the
  measured numbers attached, never a silent substitution of a smaller mesh.

USAGE
    # check the RTL a deploy already contains
    python -m codegen.stage3 --deploy /home/dguarnizo/workspace/deploy/systolic_bpe12

    # check, and if it passes, launch the bitstream build
    python -m codegen.stage3 --deploy .../systolic_bpe12 --bitstream

Exit codes: 0 = routable (and, with --bitstream, the build was launched);
2 = refused, with `stage3.json` naming what failed.
"""
from __future__ import annotations

import json
import math
import os
import pathlib
import re
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from codegen import feasibility  # noqa: E402

PART = "xcu55c-fsvh2892-2L-e"
VIVADO_SETTINGS = "/tools/Xilinx/Vivado/2024.2/settings64.sh"
FP_MAC_XCI = ("/home/dguarnizo/workspace/systolic_conv/fpip/ipdir/"
              "fp_mac/fp_mac.xci")

# The three modules that carry the design's own logic. `top_level` and the
# translator are platform glue whose cost is already inside PLATFORM_LUT, and
# synthesising them out of context would double-count the AXI plumbing.
DESIGN_TOPS = ("systolic_mesh", "sfeed", "sdrain")


# --------------------------------------------------------------------------
# measurement
# --------------------------------------------------------------------------
def _tcl(top: str, need_fp_mac: bool) -> str:
    """OOC synthesis script for one module.

    `read_ip` is emitted only when the RTL actually instantiates `fp_mac`. A
    Bambu-MAC design has no vendor IP at all, and asking Vivado to generate an
    IP nothing references wastes minutes per module and fails outright if the
    IP directory has moved.
    """
    ip = (f"read_ip {FP_MAC_XCI}\ngenerate_target all [get_ips]\n"
          if need_fp_mac else "")
    return (f"create_project -in_memory -part {PART}\n"
            f"read_verilog [glob *.v]\n"
            f"{ip}"
            f"synth_design -top {top} -part {PART} -mode out_of_context\n"
            f"report_utilization -file util_{top}.rpt\n"
            f'puts "=== SYNTH DONE {top} ==="\n')


def parse_util(path: str | pathlib.Path) -> dict:
    """Pull the four resources we gate on out of a `report_utilization` file.

    Matches on the row label, never on column position: the report's column
    layout differs between `-mode out_of_context` and a full implementation,
    and an index-based parser silently reads the wrong column.

    THE LABEL CARRIES A FOOTNOTE MARKER. Vivado writes the LUT row as
    `CLB LUTs*`, the asterisk pointing at "LUT value is adjusted to account for
    LUT combining". An exact-label match therefore misses it -- and misses ONLY
    it, because `CLB Registers`, `DSPs` and `Block RAM Tile` carry no marker.
    The result is a report that parses apparently fine and returns LUT = 0,
    which sails through a routability check as 27.6% of the ceiling.

    Found 2026-10-18 on a real report. The test that was supposed to cover this
    used a report I had written myself, so it only confirmed my own assumption;
    it now uses genuine Vivado output. A trailing `*` is accepted on every
    label rather than special-cased on one, since the marker is a property of
    the report format, not of that row.
    """
    txt = pathlib.Path(path).read_text()

    def g(label: str) -> float:
        m = re.search(r"^\|\s*" + re.escape(label) + r"\**\s*\|\s*([\d.]+)",
                      txt, re.M)
        return float(m.group(1)) if m else 0.0

    return {"lut": g("CLB LUTs"), "lut_logic": g("LUT as Logic"),
            "lut_mem": g("LUT as Memory"), "ff": g("CLB Registers"),
            "dsp": g("DSPs"), "bram": g("Block RAM Tile")}


def ooc_measure(src_dir: str | pathlib.Path, out_dir: str | pathlib.Path,
                tops: tuple[str, ...] = DESIGN_TOPS,
                jobs: int = 8) -> dict:
    """Synthesise each module out of context and return per-module utilisation.

    Results are written after EVERY module, so a kill costs one module rather
    than the whole measurement -- the same rule E4's harness arrived at after
    losing a sweep.
    """
    src_dir = pathlib.Path(src_dir)
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    vs = list(src_dir.glob("*.v"))
    if not vs:
        raise SystemExit(f"stage3: no .v files in {src_dir}")
    for v in vs:
        (out_dir / v.name).write_text(v.read_text())

    # Does this design use the vendor IP at all?
    need_fp_mac = any("fp_mac" in v.read_text() for v in vs)

    res_path = out_dir / "ooc.json"
    res: dict = json.loads(res_path.read_text()) if res_path.exists() else {}
    for top in tops:
        if top in res:
            print(f"  {top}: cached")
            continue
        (out_dir / f"run_{top}.tcl").write_text(_tcl(top, need_fp_mac))
        cmd = (f"source {VIVADO_SETTINGS} >/dev/null 2>&1 && "
               f"vivado -mode batch -nojournal -notrace "
               f"-source run_{top}.tcl -log v_{top}.log")
        r = subprocess.run(["bash", "-lc", cmd], cwd=str(out_dir),
                           capture_output=True, text=True, timeout=7200)
        rpt = out_dir / f"util_{top}.rpt"
        if not rpt.exists():
            tail = (r.stdout or "")[-1500:] + (r.stderr or "")[-1500:]
            raise SystemExit(f"stage3: OOC synthesis failed for {top}\n{tail}")
        res[top] = parse_util(rpt)
        res_path.write_text(json.dumps(res, indent=2))
        u = res[top]
        print(f"  {top:15s} LUT {u['lut']:>9,.0f}  FF {u['ff']:>9,.0f}  "
              f"DSP {u['dsp']:>6,.0f}  BRAM {u['bram']:>6,.0f}")
    return res


def ooc_measure_bambu(verilog: str | pathlib.Path, out_dir: str | pathlib.Path,
                      top: str = "top_level") -> dict:
    """Synthesise a BAMBU-generated Verilog file out of context.

    The Bambu path has ONE top (`top_level`) holding the whole design, not the
    three modules the structural path splits it into, so the per-module sum does
    not apply: there is nothing to sum. That also means OOC sees the real thing
    here rather than an under-count -- the AXI boundary is the module boundary.

    `read_verilog` takes the single file; Bambu emits every library module it
    needs into it (59 modules for the 192-PE ex12 design).
    """
    verilog = pathlib.Path(verilog)
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if not verilog.exists():
        raise SystemExit(f"stage3: {verilog} does not exist")
    (out / verilog.name).write_text(verilog.read_text())

    res_path = out / "ooc.json"
    if res_path.exists():
        cached = json.loads(res_path.read_text())
        if top in cached:
            print(f"  {top}: cached")
            return cached

    (out / f"run_{top}.tcl").write_text(
        f"create_project -in_memory -part {PART}\n"
        f"read_verilog {verilog.name}\n"
        f"synth_design -top {top} -part {PART} -mode out_of_context\n"
        f"report_utilization -file util_{top}.rpt\n"
        f'puts "=== SYNTH DONE {top} ==="\n')
    cmd = (f"source {VIVADO_SETTINGS} >/dev/null 2>&1 && "
           f"vivado -mode batch -nojournal -notrace "
           f"-source run_{top}.tcl -log v_{top}.log")
    r = subprocess.run(["bash", "-lc", cmd], cwd=str(out),
                       capture_output=True, text=True, timeout=28800)
    rpt = out / f"util_{top}.rpt"
    if not rpt.exists():
        tail = (r.stdout or "")[-2000:] + (r.stderr or "")[-2000:]
        raise SystemExit(f"stage3: OOC synthesis failed for {top}\n{tail}")
    res = {top: parse_util(rpt)}
    res_path.write_text(json.dumps(res, indent=2))
    u = res[top]
    print(f"  {top:15s} LUT {u['lut']:>9,.0f}  FF {u['ff']:>9,.0f}  "
          f"DSP {u['dsp']:>6,.0f}  BRAM {u['bram']:>6,.0f}")
    return res


# --------------------------------------------------------------------------
# verdict
# --------------------------------------------------------------------------
def routability(measured: dict, rows: int, cols: int, n_pos: int = 3136,
                precision: str = "fp32") -> dict:
    """Judge MEASURED utilisation against the measured routable ceiling.

    Returns a dict (not a `feasibility.Verdict`) because the fields differ: a
    Verdict carries a model's prediction, this carries a measurement plus the
    model's prediction alongside it so the two can be compared.
    """
    total = {k: sum(m.get(k, 0.0) for m in measured.values())
             for k in ("lut", "ff", "dsp", "bram")}

    # A ZERO IS NOT A MEASUREMENT. A parse that misses the LUT row returns 0,
    # and 0 is the most comfortable number there is: it passes every ceiling.
    # That is exactly what happened on the first real report (the label is
    # `CLB LUTs*`, with a footnote asterisk) -- stage 3 reported ROUTABLE at
    # 27.6% on a design it had not measured at all. A mesh of 192 PEs cannot
    # cost no LUTs and cannot cost fewer than its own DSP count, so refuse
    # rather than accept the flattering reading.
    # ALSO refuse an implausibly SMALL reading, not just a zero. A `top_level`
    # that is a thin wrapper gets constant-folded by Vivado in OOC: the design
    # elaborates (206 mentions of the inner module in the log) and then 366
    # removal messages later reports **90 LUT** for 192 float multipliers. That
    # sailed through the zero check and reported "ROUTABLE at 27.6%" on a design
    # that had been hollowed out -- the second time the same trap has produced a
    # flattering number. If the measurement is below 10% of the model's own
    # prediction, it is not a measurement.
    _floor = 0.10 * feasibility.estimate(rows * cols, cols, n_pos)["lut"]
    if total["lut"] <= 0.0 or total["lut"] < total["dsp"] or total["lut"] < _floor:
        return {
            "routable": False,
            "worst": "measurement",
            "factor": float("inf"),
            "measurement_failed": (
                f"LUT total read as {total['lut']:,.0f} against "
                f"{total['dsp']:,.0f} DSP and a plausibility floor of "
                f"{_floor:,.0f} (10% of the model's {feasibility.estimate(rows*cols, cols, n_pos)['lut']:,.0f}) "
                f"-- the report was not parsed, or the synthesis top was a "
                f"wrapper Vivado constant-folded. Synthesise the module that "
                f"holds the arithmetic."),
            "measured": total,
            "per_module": measured,
            "rows": rows, "cols": cols, "pes": rows * cols,
            "n_pos": n_pos, "precision": precision,
        }
    # The kernel does not get the whole device; the platform's share is the
    # same measured constant the analytical gate applies.
    need_lut = total["lut"] + feasibility.PLATFORM_LUT
    ceiling = feasibility.DEVICE["lut"] * feasibility.ROUTABLE_LUT_FRACTION

    pred = feasibility.estimate(rows * cols, cols, n_pos)
    over = {
        "lut": need_lut / ceiling,
        "ff": (total["ff"] + feasibility.PLATFORM_FF) / feasibility.DEVICE["ff"],
        "dsp": total["dsp"] / feasibility.DEVICE["dsp"],
        "bram": total["bram"] / feasibility.DEVICE["bram"],
    }
    worst = max(over, key=over.get)
    return {
        "routable": over[worst] <= 1.0,
        "worst": worst,
        "factor": over[worst],
        "measured": total,
        "measured_lut_with_platform": need_lut,
        "lut_ceiling": ceiling,
        "utilisation": over,
        "predicted": pred,
        # The model is calibrated on fp_mac designs; on a Bambu datapath this
        # ratio is expected to be well above 1 and that is information, not an
        # error. Recorded so a re-calibration has a number to start from.
        "model_over_measured_lut": (pred["lut"] / total["lut"]
                                    if total["lut"] else None),
        "per_module": measured,
        "rows": rows, "cols": cols, "pes": rows * cols,
        "n_pos": n_pos, "precision": precision,
    }


# --------------------------------------------------------------------------
# bitstream
# --------------------------------------------------------------------------
def launch_bitstream(deploy: str | pathlib.Path, log: str | None = None,
                     detach: bool = True) -> dict:
    """Start the deploy's own `build_all.sh`.

    Stage 3 does not reimplement the build. `build_all.sh` and
    `script_to_xo.tcl` are what produced every bitstream this project has run
    on the card, including the one it is trying to beat, and a second path to a
    bitstream is a second thing to keep correct.
    """
    deploy = pathlib.Path(deploy)
    script = deploy / "build_all.sh"
    if not script.exists():
        raise SystemExit(f"stage3: no build_all.sh in {deploy}")
    log = log or str(deploy / "build.log")
    cmd = f"cd {deploy} && nohup bash build_all.sh > {log} 2>&1 &"
    if not detach:
        cmd = f"cd {deploy} && bash build_all.sh > {log} 2>&1"
    subprocess.run(["bash", "-lc", cmd], check=False)
    return {"launched": True, "log": log, "deploy": str(deploy)}


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="Stage 3: measure the generated RTL, then build it")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--deploy",
                     help="a deploy directory (its src/ holds the generated RTL)")
    src.add_argument("--stage2",
                     help="a stage2_bambu output directory, holding the "
                          "BAMBU-generated top_level.v and its provenance")
    ap.add_argument("--top", default="top_level",
                    help="top module name for --stage2 (default top_level)")
    ap.add_argument("--out", default=None,
                    help="where to put the OOC runs (default: <deploy>/stage3)")
    ap.add_argument("--bitstream", action="store_true",
                    help="launch build_all.sh if the RTL is routable")
    ap.add_argument("--force", action="store_true",
                    help="build even if the measurement refuses (recorded)")
    ap.add_argument("--skip-ooc", action="store_true",
                    help="reuse a previous measurement in <out>/ooc.json")
    a = ap.parse_args(argv)

    if a.stage2:
        return _main_stage2(a)

    deploy = pathlib.Path(a.deploy)
    src = deploy / "src"
    if not src.is_dir():
        raise SystemExit(f"stage3: {src} does not exist")
    out = pathlib.Path(a.out) if a.out else deploy / "stage3"

    # rows/cols/n_pos come from the deploy's OWN provenance, never re-derived.
    prov_p = deploy / "provenance.json"
    if not prov_p.exists():
        raise SystemExit(f"stage3: {prov_p} missing; stage 2 writes it")
    prov = json.loads(prov_p.read_text())
    rows, cols = int(prov["rows"]), int(prov["cols"])
    n_pos = int(prov.get("rtl_switches", {}).get("npos_max", 3136))
    precision = prov.get("precision", "fp32")

    print(f"stage 3: {deploy.name}  {rows}x{cols} = {rows*cols} PEs  "
          f"n_pos={n_pos}  {precision}")
    print(f"  RTL: {src}")

    if a.skip_ooc:
        p = out / "ooc.json"
        if not p.exists():
            raise SystemExit(f"stage3: --skip-ooc but {p} does not exist")
        measured = json.loads(p.read_text())
    else:
        print("  per-module out-of-context synthesis:")
        measured = ooc_measure(src, out)

    verdict = routability(measured, rows, cols, n_pos, precision)
    verdict["deploy"] = str(deploy)
    verdict["source"] = "structural"
    out.mkdir(parents=True, exist_ok=True)
    (out / "stage3.json").write_text(json.dumps(verdict, indent=2))

    print()
    if "measurement_failed" in verdict:
        print(f"  REFUSED: {verdict['measurement_failed']}")
        print(f"  written: {out / 'stage3.json'}")
        return 2
    print(f"  MEASURED   LUT {verdict['measured']['lut']:>10,.0f}  "
          f"+ platform = {verdict['measured_lut_with_platform']:>10,.0f}")
    print(f"  ceiling    LUT {verdict['lut_ceiling']:>10,.0f}")
    for r in ("lut", "ff", "dsp", "bram"):
        print(f"    {r:5s} {verdict['utilisation'][r]:6.1%}")
    if verdict.get("model_over_measured_lut"):
        print(f"  model / measured LUT = "
              f"{verdict['model_over_measured_lut']:.3f}x  "
              f"(the model is fp_mac-calibrated; a ratio above 1 on a Bambu "
              f"datapath is information, not an error)")
    print()
    if not verdict["routable"] and not a.force:
        print(f"  REFUSED: {verdict['worst']} at {verdict['factor']:.1%}")
        print(f"  written: {out / 'stage3.json'}")
        return 2
    print(f"  ROUTABLE: worst resource {verdict['worst']} at "
          f"{verdict['factor']:.1%}")
    print(f"  written: {out / 'stage3.json'}")

    if a.bitstream:
        b = launch_bitstream(deploy)
        verdict["bitstream"] = b
        (out / "stage3.json").write_text(json.dumps(verdict, indent=2))
        print(f"  build launched; log {b['log']}")
    return 0


def _main_stage2(a) -> int:
    """The BAMBU path: structural checks here, resource verdict in stage 4.

    WHICH STAGE OWNS THE RESOURCE VERDICT, AND WHY IT IS NOT THIS ONE.

    Bambu's bare `top_level` CANNOT be measured out of context: its ports are
    memory-interface handshakes, and untied standalone Vivado constant-folds
    the design. MEASURED: `top_level` -> 90 LUT for 192 float multipliers, and
    `pos_body` alone -> 1 LUT. `routability()`'s plausibility floor then
    refuses every Bambu design -- which reads like a verdict but is an artefact
    of synthesising a module that has no real boundary pins.

    The module that does have them is verilog-1's `panda` (3 m_axi masters plus
    ap_clk/ap_rst_n/s_axi_control), and verilog-1 does not exist until stage 4
    has packaged it. So the resource verdict belongs to STAGE 4, which runs
    exactly that check on `panda` through `codegen.check_verilog1` and refuses
    before the build. Duplicating it here would mean two checks to keep in
    agreement, and the one that drifts is the one nobody reads.

    What IS knowable from verilog-0 is STRUCTURAL rather than synthesis-derived
    -- how many arithmetic units the RTL contains, at what precision, and
    whether anything is a black box -- so stage 3 reports that, compares the
    unit count against the mapping's PE count, and defers the rest by name.
    """
    from codegen import check_verilog1 as cv

    d = pathlib.Path(a.stage2)
    prov_p = d / "provenance.json"
    if not prov_p.exists():
        raise SystemExit(f"stage3: {prov_p} missing; stage 2 writes it")
    prov = json.loads(prov_p.read_text())

    vs = sorted(d.glob("top_level.v")) or sorted(d.glob("*.v"))
    if not vs:
        raise SystemExit(f"stage3: no .v in {d}")
    v = vs[0]

    til = prov.get("tiling", {})
    rows = math.prod(til.get("SARows", {}).values()) or 1
    cols = math.prod(til.get("SACols", {}).values()) or 1
    dims = prov.get("dims", {})
    n_pos = dims.get("P", 1) * dims.get("Q", 1)
    out = pathlib.Path(a.out) if a.out else d / "stage3"

    print(f"stage 3 (Bambu Verilog): {d.name}")
    print(f"  dims   : {dims}")
    print(f"  spatial: SARows {til.get('SARows')} x SACols {til.get('SACols')}"
          f"  = {rows * cols} PEs")
    print(f"  Verilog: {v.name}  ({v.stat().st_size:,} B)")

    graph = cv.parse_modules(v.parent)
    structural: dict = {}
    if not graph:
        print("  no Verilog modules found")
    else:
        tops = cv.find_tops(graph)
        top = a.top if a.top in graph else (tops[0] if len(tops) == 1 else None)
        if top is None:
            structural = {"ambiguous_tops": tops}
            print(f"  cannot pick a top among {tops}; pass --top")
        else:
            counts = cv.elaborate(graph, top)
            ar = cv.arithmetic(counts, graph)
            bb = cv.undeclared_refs(v.parent, set(graph))
            print(f"  modules: {len(graph)} declared, "
                  f"{sum(counts.values()):,} instances under `{top}`")
            print(f"  arithmetic in the RTL: {ar['mults']:,} multipliers, "
                  f"{ar['adds']:,} adders"
                  + (f"   [{ar['precision']['name']}]"
                     if ar["precision"] else ""))
            if ar["mults"] and rows * cols:
                # The mapping claims N PEs; the RTL either contains them or it
                # does not. A ratio far from 1 means Bambu's module binding did
                # not deliver the mapping, which no resource number would show.
                print(f"  vs the mapping's {rows * cols} PEs: "
                      f"{ar['mults'] / (rows * cols):.2f}x")
            print(f"  black boxes: {len(bb) if bb else 'none'}"
                  + (f" ({', '.join(sorted(bb)[:4])}) -- these synthesise "
                     f"EMPTY, so the build would succeed and compute garbage"
                     if bb else ""))
            structural = {"top": top, "modules": len(graph),
                          "instances": sum(counts.values()),
                          "mults": ar["mults"], "adds": ar["adds"],
                          "precision": ar["precision"], "black_boxes": bb,
                          "mults_over_mapping_pes":
                              (ar["mults"] / (rows * cols)
                               if rows * cols else None)}

    verdict = {
        "source": "bambu", "stage2": str(d), "dims": dims,
        "rows": rows, "cols": cols, "pes_from_mapping": rows * cols,
        "n_pos": n_pos, "structural": structural,
        "resource_verdict": "DEFERRED-to-stage4",
        "code": "S3.B1-verilog1-required",
        "why": ("Bambu's top_level hollows out under out-of-context synthesis "
                "-- 90 LUT measured for 192 float multipliers -- so no "
                "resource verdict taken from verilog-0 is trustworthy. "
                "verilog-1's `panda` has real boundary pins; stage 4 packages "
                "it and measures it there, and refuses before the build."),
    }
    out.mkdir(parents=True, exist_ok=True)
    (out / "stage3.json").write_text(json.dumps(verdict, indent=2, default=str))

    print()
    if structural.get("black_boxes"):
        print(f"  REFUSED S3.B2-black-boxes: "
              f"{len(structural['black_boxes'])} module(s) instantiated but "
              f"declared nowhere; they would synthesise as empty")
        print(f"  written: {out / 'stage3.json'}")
        return 2
    print("  resource verdict: DEFERRED to stage 4  "
          "(S3.B1-verilog1-required)")
    print("    Bambu's top_level cannot be synthesised out of context: it")
    print("    folds to ~90 LUT for 192 multipliers. The module with real")
    print("    boundary pins is verilog-1's `panda`, which stage 4 packages")
    print("    and then measures against the same ceiling.")
    print(f"  written: {out / 'stage3.json'}")
    print()
    print(f"  next:  python -m codegen.stage4 --stage2 {d} "
          f"--name <NAME> --check-only")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
