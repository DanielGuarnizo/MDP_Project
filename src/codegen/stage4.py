"""Stage 4: Bambu Verilog -> a packaged, pre-flighted, built xclbin.

    python -m codegen.stage4 --stage2 DIR --name conv192 --wait

Stage 2 hands over `top_level.v` plus the `.mem` files Bambu emitted
(verilog-0). Stage 4 wraps it for Vitis (verilog-1), REFUSES if the wrapped
design cannot build, then runs the real build and verifies the artefact.

WHY EACH PRE-FLIGHT EXISTS -- every one of these cost a build before it was a
check, which is why they are not optional:

  .mem files        Bambu names them by BARE filename in $readmemh. If they are
                    not copied into the deploy AND listed in script_to_xo.tcl
                    AND imported into the .xo, synthesis runs with
                    UNINITIALISED arrays: the build succeeds, routes, and
                    computes garbage. The only outward sign is N
                    `could not open $readmem` critical warnings.
  black boxes       An instantiated-but-undeclared module synthesises EMPTY.
                    Same failure, different cause.
  the pblock cell   `pre_place_pblock.tcl` hard-references
                    `.../panda_1/inst/core` and errors out if absent. That is
                    deliberate -- a constraint script that silently does
                    nothing is worse than none -- but it kills the build an
                    hour in, so check the cell exists first.
  disk              The NFS quota is INVISIBLE TO df. It has both hung Vivado
                    silently and thrown away a routed, timing-met design at
                    the final checkpoint write. A `dd` test without
                    `conv=fsync` is worthless because it only fills page cache.
  routability       OOC synthesis against the MEASURED ceiling, not the
                    analytical model, which is biased on Bambu designs.

AFTER the build it reads the achieved clock OUT OF THE XCLBIN -- never from the
log and never from `xbutil`, which prints the REQUEST -- and reports the worst
timing path with its own hierarchy, because whether the limiter is ours or the
platform's decides whether a clock patch is even applicable.

Exit codes: 0 = built (or launched, without --wait), 2 = refused, 1 = failed.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from codegen import check_verilog1 as cv  # noqa: E402
from codegen import feasibility  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[2]
HACC_GEN = REPO / "HACC" / "generate_hacc_project.py"
DEFAULT_PLATFORM = "xilinx_u55c_gen3x16_xdma_3_202210_1"
# Builds go to scratch. The deploy tree plus the Vitis IP cache is multi-GB and
# the home quota is invisible to df; exceeding it also breaks VS Code Remote.
DEFAULT_ROOT = pathlib.Path(os.environ.get("MDP_BUILD_ROOT",
                                           f"/scratch/{os.environ.get('USER','')}"))


def _run(cmd: str, cwd: pathlib.Path | None = None, timeout: int = 3600):
    return subprocess.run(["bash", "-lc", cmd], cwd=str(cwd) if cwd else None,
                          capture_output=True, text=True, timeout=timeout)


def refuse(code: str, msg: str, out: pathlib.Path | None = None) -> int:
    print(f"\n  REFUSED {code}: {msg}")
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / "failure.json").write_text(
            json.dumps({"stage": 4, "code": code, "message": msg}, indent=2))
        print(f"  written: {out / 'failure.json'}")
    return 2


# ------------------------------------------------------------------ preflight

def check_disk(root: pathlib.Path, need_gb: int = 20) -> dict:
    """Free space AND a real fsync'd write. df alone does not catch a quota."""
    root.mkdir(parents=True, exist_ok=True)
    du = _run(f"df -BG {root} | tail -1")
    free = None
    m = re.search(r"\s(\d+)G\s+(\d+)%", du.stdout or "")
    if m:
        free = int(m.group(1))
    probe = root / f".stage4_probe_{os.getpid()}"
    # conv=fsync is the whole point: without it this only fills page cache and
    # a full quota still reports success.
    w = _run(f"dd if=/dev/zero of={probe} bs=1M count=64 conv=fsync 2>&1; "
             f"rm -f {probe}")
    ok = "copied" in (w.stdout or "") or "records out" in (w.stdout or "")
    return {"free_gb": free, "fsync_write_ok": ok,
            "enough": ok and (free is None or free >= need_gb)}


def verilog0(stage2: pathlib.Path) -> dict:
    """Locate verilog-0: the top and the .mem files beside it."""
    v = stage2 / "top_level.v"
    if not v.exists():
        cands = sorted(stage2.glob("*.v"))
        if not cands:
            return {}
        v = cands[0]
    return {"verilog": v, "mem": sorted(stage2.glob("*.mem")),
            "c": sorted(stage2.glob("*.c"))}


# -------------------------------------------------------------------- package

def package(v0: dict, deploy: pathlib.Path, platform: str, target: str,
            kernel_mhz: float | None, dims: list | None) -> dict:
    """verilog-0 -> verilog-1 via the HACC generator."""
    if deploy.exists():
        shutil.rmtree(deploy)
    cmd = [f"python3 {HACC_GEN}", f"--verilog {v0['verilog']}",
           f"--output {deploy}", f"--platform {platform}", f"--target {target}"]
    if v0["mem"]:
        cmd.append("--mem-file " + " ".join(str(p) for p in v0["mem"]))
    if kernel_mhz:
        # hacc_gen's cli.py declares --kernel-mhz as type=int, so a float here makes
        # argparse reject the whole invocation with a bare usage message. stage4 declared
        # it type=float, so the flag could NEVER reach v++ from here -- which is the real
        # reason it was written off as a "dead knob" (F122). int() it.
        cmd.append(f"--kernel-mhz {int(kernel_mhz)}")
    if dims:
        cmd.append("--workload conv --dims " + " ".join(str(d) for d in dims))
    # --c-source builds the host's verification map but expects the old
    # emitter's store pattern, so it is deliberately NOT passed: everything
    # else generates, and stage 5 derives the golden by running the C itself.
    r = _run(" \\\n  ".join(cmd), timeout=1800)
    return {"returncode": r.returncode, "stdout": r.stdout[-4000:],
            "stderr": r.stderr[-2000:]}


def preflight_deploy(deploy: pathlib.Path, n_mem: int) -> list:
    """Everything that must hold before a 4-8 h build is worth starting."""
    problems = []
    src = deploy / "src"
    tcl = deploy / "script_to_xo.tcl"
    if not src.is_dir():
        return [f"no src/ in {deploy}"]
    if not tcl.exists():
        return [f"no script_to_xo.tcl in {deploy}"]

    got = len(list(src.glob("*.mem")))
    if got != n_mem:
        problems.append(f"{got} .mem files in src/ but verilog-0 had {n_mem}")
    listed = len(re.findall(r"\.mem", tcl.read_text()))
    # the generator writes two lines per file: add_files + set_property
    if n_mem and listed < n_mem:
        problems.append(f"script_to_xo.tcl references {listed} .mem paths for "
                        f"{n_mem} files -- arrays would be UNINITIALISED")

    # the cell pre_place_pblock.tcl requires, if that hook is wired in
    pb = deploy / "pre_place_pblock.tcl"
    if pb.exists():
        m = re.search(r'set core_cell\s+"([^"]+)"', pb.read_text())
        if m:
            leaf = m.group(1).rsplit("/", 1)[-1]
            wrap = src / "panda_wrapper.v"
            if wrap.exists() and not re.search(
                    rf"^\s*\w+\s+{re.escape(leaf)}\s*\(", wrap.read_text(), re.M):
                problems.append(
                    f"pre_place_pblock.tcl requires an instance named "
                    f"`{leaf}`, which panda_wrapper.v does not declare -- that "
                    f"hook errors out and would kill the build at placement")

    bb = cv.undeclared_refs(src, set(cv.parse_modules(src)))
    if bb:
        problems.append(f"black boxes (instantiated, declared nowhere): "
                        f"{', '.join(sorted(bb)[:5])} -- these synthesise "
                        f"EMPTY and the build would compute garbage")
    return problems


# ----------------------------------------------------------------- post-build

def read_clock(xclbin: pathlib.Path, xrt: str) -> dict:
    """Achieved clocks, OUT OF THE XCLBIN.

    Not from the build log and not from `xbutil`, which prints the clock that
    was REQUESTED. XRT also quantises to 5 MHz steps, so a printed request has
    been wrong by 3.6% before and every host-derived cycle count with it.
    """
    # Parse the WHOLE --info: a windowed sed clipped the section and returned
    # hbm_aclk (353 MHz) as the kernel clock on a design running at 89.
    r = _run(f"source {xrt}/setup.sh >/dev/null 2>&1; "
             f"xclbinutil --input {xclbin} --info 2>/dev/null")
    txt = r.stdout or ""
    freqs = [int(x) for x in re.findall(r"Frequency:\s+(\d+)\s*MHz", txt)]
    named = {m.group(1): int(m.group(2)) for m in re.finditer(
        r"Name:\s+(\S+)\s*\n\s*Frequency:\s+(\d+)\s*MHz", txt)}
    # The kernel clock is the one Vitis auto-scales, i.e. the slowest -- the
    # platform's hbm_aclk and the 500 MHz clock are both above it. Reported
    # alongside every frequency found so the choice is inspectable, and
    # cross-checked against the timing report in _verify().
    return {"frequencies_mhz": sorted(freqs), "named": named,
            "kernel_mhz": min(freqs) if freqs else None}


def worst_path(deploy: pathlib.Path) -> dict:
    """The worst violated path, and whether it is OURS or the platform's.

    This decides whether the xclbin clock patch is applicable at all: it works
    when the limiter is the platform's hbm_aclk crossing, and makes the design
    fail when the limiter is inside the kernel.
    """
    rpts = list((deploy / "build" / "vpp" / "reports").rglob("*timing_summary*.rpt"))
    rpts += list(deploy.glob("impl_1_timing*.txt")) + \
            list(deploy.glob("impl_1_timing*.rpt"))
    # NEWEST FIRST by mtime. Sorting by name put the pre-physopt `routed`
    # report after `postroute_physopted`, so the reported worst path was one
    # optimisation stage stale (-7.854/34 levels instead of -7.785/31).
    rpts.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
    for r in rpts:
        try:
            txt = r.read_text(errors="replace")
        except OSError:
            continue
        m = re.search(r"Slack \(VIOLATED\) :\s*(-[\d.]+)ns(.{0,2000})", txt, re.S)
        if not m:
            continue
        blk = m.group(2)
        def g(pat):
            mm = re.search(pat, blk)
            return mm.group(1).strip() if mm else None
        srcp = g(r"Source:\s+(\S+)")
        return {"report": str(r), "slack_ns": float(m.group(1)),
                "source": srcp, "destination": g(r"Destination:\s+(\S+)"),
                "requirement_ns": g(r"Requirement:\s+([\d.]+)ns"),
                "data_path_delay": g(r"Data Path Delay:\s+(.+?)\n"),
                "logic_levels": g(r"Logic Levels:\s+(.+?)\n"),
                "inside_kernel": bool(srcp and "panda_1/inst/core" in srcp)}
    return {}


def verify_xo(deploy: pathlib.Path, n_mem: int) -> dict:
    """The .mem files must be INSIDE the .xo, not merely next to it."""
    xo = deploy / "xo" / "panda.xo"
    if not xo.exists():
        return {"xo": None}
    r = _run(f"unzip -l {xo} 2>/dev/null | grep -c '\\.mem'")
    inside = int((r.stdout or "0").strip() or 0)
    return {"xo": str(xo), "mem_inside": inside, "mem_expected": n_mem,
            "ok": inside >= n_mem}


# ---------------------------------------------------------------------- build

def build(deploy: pathlib.Path, wait: bool, timeout_h: float) -> dict:
    log = deploy / "build_all.log"
    t0 = time.time()
    if not wait:
        # setsid so the build survives this process and any tmux server dying
        _run(f"cd {deploy} && setsid nohup bash build_all.sh "
             f"> {log} 2>&1 < /dev/null & echo started")
        return {"launched": True, "log": str(log)}
    r = _run(f"cd {deploy} && bash build_all.sh", timeout=int(timeout_h * 3600))
    return {"launched": True, "waited": True, "returncode": r.returncode,
            "seconds": round(time.time() - t0, 1), "log": str(log)}


def main(argv: list | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(
        description="Stage 4: Bambu Verilog -> packaged, pre-flighted, built xclbin")
    ap.add_argument("--stage2", required=True,
                    help="stage-2 output dir (top_level.v + .mem)")
    ap.add_argument("--name", required=True, help="deploy name")
    ap.add_argument("--out", default=None,
                    help=f"deploy parent (default {DEFAULT_ROOT})")
    ap.add_argument("--platform", default=DEFAULT_PLATFORM)
    ap.add_argument("--target", default="hw", choices=["hw", "hw_emu"])
    ap.add_argument("--kernel-mhz", type=float, default=200.0,
                    help="requested kernel clock, passed to v++ as "
                         "--kernel_frequency. DEFAULTS TO 200 AND MUST NOT BE "
                         "NONE. Its VALUE is nearly a dead knob -- the platform "
                         "clamps 115 and 200 alike to a 100 MHz clk_kernel_00 -- "
                         "but its ABSENCE is not: with no flag at all v++ uses the "
                         "platform default of 300 MHz, clk_kernel_00 becomes "
                         "3.333 ns, and a ~95 MHz design reports WNS -25.6 ns with "
                         "286k failing endpoints. That cost a 9 h build. The proven "
                         "systolic_m16wd deploy passes 200; match it.")
    ap.add_argument("--clock-ns", type=float, default=10.0,
                    help="period the routability check times against")
    ap.add_argument("--wait", action="store_true",
                    help="block until the build finishes (default: launch and "
                         "return, so no session has to stay alive for hours)")
    ap.add_argument("--timeout-h", type=float, default=12.0)
    ap.add_argument("--check-only", action="store_true",
                    help="package and pre-flight, do not build")
    ap.add_argument("--verify-built", action="store_true",
                    help="skip straight to verifying an already-built deploy "
                         "(xclbin present, .mem inside the .xo, achieved clock, "
                         "worst path) -- what to call after a detached build")
    ap.add_argument("--skip-ooc", action="store_true",
                    help="skip the OOC routability measurement (~20 min)")
    ap.add_argument("--force", action="store_true",
                    help="build even if a pre-flight check refuses")
    ap.add_argument("--xrt", default="/opt/xilinx/xrt",
                    help="XRT root for reading the xclbin")
    a = ap.parse_args(argv)

    stage2 = pathlib.Path(a.stage2)
    root = pathlib.Path(a.out) if a.out else DEFAULT_ROOT
    deploy = root / a.name
    prov: dict = {"stage": 4, "stage2": str(stage2), "name": a.name,
                  "deploy": str(deploy), "platform": a.platform,
                  "target": a.target}

    print(f"stage4: {stage2} -> {deploy}")

    if a.verify_built:
        v0 = verilog0(stage2)
        if not v0:
            return refuse("S4.C1-no-verilog", f"no .v in {stage2}")
        if (deploy / "stage4.json").exists():
            try:
                prov.update(json.loads((deploy / "stage4.json").read_text()))
            except Exception:
                pass
        return _verify(deploy, len(v0["mem"]), a.xrt, prov)

    # ---- 1. verilog-0
    v0 = verilog0(stage2)
    if not v0:
        return refuse("S4.C1-no-verilog", f"no .v in {stage2}")
    print(f"  verilog-0: {v0['verilog'].name}  "
          f"({v0['verilog'].stat().st_size // 1024} KB), "
          f"{len(v0['mem'])} .mem, {len(v0['c'])} .c")
    prov["verilog0"] = {"top": str(v0["verilog"]), "n_mem": len(v0["mem"])}

    # ---- 2. disk
    d = check_disk(root)
    print(f"  disk: {d['free_gb']} GB free, fsync write "
          f"{'OK' if d['fsync_write_ok'] else 'FAILED'}")
    if not d["enough"] and not a.force:
        return refuse("S4.C2-disk", f"not enough usable space under {root} "
                      f"(the NFS quota is invisible to df; a plain dd without "
                      f"conv=fsync would not have caught this)", deploy)
    prov["disk"] = d

    # ---- 3. package
    dims = None
    pj = stage2 / "provenance.json"
    if pj.exists():
        try:
            dims = json.loads(pj.read_text()).get("dims")
        except Exception:
            dims = None
    print(f"  packaging (verilog-0 -> verilog-1) ...")
    pk = package(v0, deploy, a.platform, a.target, a.kernel_mhz, dims)
    prov["package"] = {"returncode": pk["returncode"]}
    if pk["returncode"] != 0 or not (deploy / "src").is_dir():
        return refuse("S4.C3-package-failed",
                      (pk["stderr"] or pk["stdout"])[-1200:], deploy)
    print(f"  deploy: {deploy}")

    # ---- 4. pre-flight
    probs = preflight_deploy(deploy, len(v0["mem"]))
    prov["preflight"] = probs
    if probs:
        for p in probs:
            print(f"  PREFLIGHT: {p}")
        if not a.force:
            return refuse("S4.C4-preflight", f"{len(probs)} problem(s) above; "
                          f"each has silently produced a garbage-computing "
                          f"bitstream before", deploy)
    else:
        print("  pre-flight: .mem complete and listed, no black boxes, "
              "pblock cell present")

    # ---- 5. routability, measured
    if not a.skip_ooc:
        src = deploy / "src"
        graph = cv.parse_modules(src)
        tops = cv.find_tops(graph)
        top = "panda" if "panda" in tops else (tops[0] if len(tops) == 1 else None)
        if top is None:
            return refuse("S4.C5-ambiguous-top",
                          f"cannot tell which module is the boundary: {tops}",
                          deploy)
        ar = cv.arithmetic(cv.elaborate(graph, top), graph)
        print(f"  OOC synthesis of `{top}` at {a.clock_ns} ns "
              f"({ar['mults']} multipliers in the RTL) ...")
        u, t = cv.synth(deploy / "stage4_ooc", top, a.clock_ns, "ap_clk")
        v = cv.verdict(u, ar)
        prov["routability"] = {"top": top, "measured": u, "verdict": v,
                               "timing": t, "arithmetic":
                               {k: ar[k] for k in ("mults", "adds", "precision")}}
        print(f"    LUT {u['lut']:,.0f} (+platform = "
              f"{v['lut_with_platform']:,.0f}) = {v['factor']:.1%} of ceiling, "
              f"DSP {u['dsp']:,.0f}, BRAM {u['bram']:,.0f}")
        if t.get("wns") is not None:
            print(f"    WNS {t['wns']:+.3f} ns at {a.clock_ns} ns "
                  f"-> {1000 / (a.clock_ns - t['wns']):.1f} MHz (synthesis level)")
        # F42: the 30% line is calibrated on 2-D fp_mac MESHES (wire-congestion
        # failures), and AutoSA ROUTED at 40.5% of this device. So refuse only
        # an IMPOSSIBLE measurement; report size as a risk against the designs
        # measured to route here, and let the build decide.
        dl = v["device_fraction"]["lut"]
        biggest = max(lv for _, lv in cv.ROUTED_ANCHORS)
        print(f"    LUT = {dl:.1%} of the DEVICE; "
              f"{v['lut_vs_calibrated_line']:.1%} of the calibrated "
              f"{feasibility.ROUTABLE_LUT_FRACTION:.0%} line")
        for nm, lv in cv.ROUTED_ANCHORS:
            print(f"      ROUTED {lv:>9,} ({lv/feasibility.DEVICE['lut']:5.1%})  {nm}")
        for nm, lv, note in cv.ROUTING_FAILURES:
            print(f"      FAILED {lv:>9,} ({lv/feasibility.DEVICE['lut']:5.1%})  {nm} -- {note}")
        if v["lut_with_platform"] > biggest:
            print(f"    WARNING above the largest design known to route here "
                  f"({biggest:,}) -- this build is a gamble")
        else:
            print(f"    at or below the largest design known to route here "
                  f"({biggest:,})")
        if v["implausible"] and not a.force:
            return refuse("S4.C6-implausible", "; ".join(v["implausible"]), deploy)

    (deploy / "stage4.json").write_text(json.dumps(prov, indent=2, default=str))
    if a.check_only:
        print(f"\n  --check-only: packaged and pre-flighted, not built")
        print(f"  written: {deploy / 'stage4.json'}")
        return 0

    # ---- 6. build
    print(f"\n  building ({'blocking' if a.wait else 'launched detached'}) ...")
    b = build(deploy, a.wait, a.timeout_h)
    prov["build"] = b
    if not a.wait:
        (deploy / "stage4.json").write_text(json.dumps(prov, indent=2, default=str))
        print(f"  build running; log {b['log']}")
        print(f"  when it finishes, verify with:  python -m codegen.stage4 "
              f"--stage2 {stage2} --name {a.name} --verify-built")
        return 0

    # ---- 7. verify the artefact
    return _verify(deploy, len(v0["mem"]), a.xrt, prov)


def _verify(deploy: pathlib.Path, n_mem: int, xrt: str, prov: dict) -> int:
    xclbin = deploy / "xo" / "panda.xclbin"
    prov["xo_check"] = verify_xo(deploy, n_mem)
    if prov["xo_check"].get("xo") and not prov["xo_check"].get("ok"):
        return refuse("S4.C7-mem-not-in-xo",
                      f"{prov['xo_check']['mem_inside']} .mem files inside the "
                      f".xo but {n_mem} expected -- the arrays would be "
                      f"UNINITIALISED on the card", deploy)
    if not xclbin.exists():
        log = deploy / "build_all.log"
        tail = log.read_text(errors="replace")[-1500:] if log.exists() else ""
        return refuse("S4.C8-no-xclbin", f"build produced no xclbin\n{tail}",
                      deploy)

    prov["clock"] = read_clock(xclbin, xrt)
    prov["worst_path"] = worst_path(deploy)
    print(f"\n  xclbin: {xclbin} "
          f"({xclbin.stat().st_size // 1024 // 1024} MB)")
    print(f"  .mem inside the .xo: {prov['xo_check']['mem_inside']}/{n_mem}")
    if prov["clock"].get("kernel_mhz"):
        print(f"  achieved kernel clock: {prov['clock']['kernel_mhz']} MHz "
              f"(from the xclbin; all clocks found: "
              f"{prov['clock']['frequencies_mhz']})")
    wp = prov["worst_path"]
    # Two INDEPENDENT derivations of the same number: the xclbin's own
    # topology, and requirement + |WNS| from the timing report. If they
    # disagree, one of them is being read wrongly and the build should not be
    # trusted on its clock.
    if wp and wp.get("requirement_ns") and prov["clock"].get("kernel_mhz"):
        derived = 1000.0 / (float(wp["requirement_ns"]) + abs(wp["slack_ns"]))
        prov["clock"]["derived_from_timing_mhz"] = round(derived, 1)
        delta = abs(derived - prov["clock"]["kernel_mhz"])
        print(f"  cross-check: requirement {wp['requirement_ns']} ns + |WNS| "
              f"{abs(wp['slack_ns']):.3f} -> {derived:.1f} MHz "
              + ("(agrees with the xclbin)" if delta <= 2.0 else
                 f"(DISAGREES with the xclbin by {delta:.1f} MHz -- one of the "
                 f"two is misread; do not trust the clock)"))
    if wp:
        where = "INSIDE THE KERNEL" if wp.get("inside_kernel") else "the platform"
        print(f"  worst path: {wp['slack_ns']:+.3f} ns, {where}")
        print(f"    {wp.get('data_path_delay')}")
        print(f"    logic levels: {wp.get('logic_levels')}")
        if wp.get("inside_kernel"):
            print("    -> the limiter is OUR logic, so the xclbin clock patch "
                  "does NOT apply; the lever is Bambu's --clock-period")
        else:
            print("    -> the limiter is the platform crossing, so the xclbin "
                  "clock patch MAY apply (see scripts/oc_patch.py)")
    (deploy / "stage4.json").write_text(json.dumps(prov, indent=2, default=str))
    print(f"  written: {deploy / 'stage4.json'}")
    print(f"\n  BUILT. Run it with:  python -m codegen.stage5 "
          f"--deploy {deploy} --host <board-host>")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
