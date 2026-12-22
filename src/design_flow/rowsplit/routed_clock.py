#!/usr/bin/env python3
"""routed_clock.py <deploy dir> -- the routed kernel fmax of a built deploy, from its own reports.

The kernel clock domain clk_kernel_00_unbuffered_net is constrained by the platform at 300 MHz
(period 3.333 ns, the routed report's Clock Summary). pre_impl_relax.tcl, which every row-split
deploy runs before implementation, puts a multicycle of MC on that domain (mk_deploy.sh's third
argument writes `set MC <MC>`), so the target every intra-kernel setup path is timed against is
period x MC: 10.000 ns at MC 3 (rso, s2n1), 13.333 ns at MC 4 (the fp32 d65 bitstream). The routed
fmax is therefore

    fmax = 1000 / (period x MC - WNS)     (WNS = setup WNS of clk_kernel_00, Intra Clock Table)

and NOT 1000 / (10 - WNS), which is right only at MC 3 (Phase C review, major 1: at MC 4 and
WNS 0.000 it says 100 MHz where the routed design reaches 75).

Three independent readings of the target must agree or the fmax is REFUSED (exit 2):
  - MC from the deploy's pre_impl_relax.tcl (`set MC N`);
  - MC from the implementation log's own `RELAX: ... multicycle N` line, when the log is there
    (the relax that RAN, not the one in the folder);
  - the Requirement of the worst clk_kernel_00 -> clk_kernel_00 setup path in the report, which
    Vivado prints with the multicycle applied (rso: 10.000 ns = 3 x 3.3333).

Requested clock (mk_deploy.sh REQ, 2026-12-22): pre_impl_relax.tcl then also sets a setup User Uncertainty UU on the
domain, so the report keeps Requirement = period x MC but every slack is UU lower, and the real path delay is
target - UU - WNS. The fmax is therefore

    fmax = 1000 / (period x MC - UU - WNS)

UU is read from the worst clk_kernel_00 path's `User Uncertainty (UU): X ns` line and cross-checked against the
`RELAX: requested ... setup uncertainty U ns` line of the implementation log; a report without UU (every deploy
built without REQ) has UU = 0 and the result is exactly the formula above without it.
Prints one JSON object (period_ns, mc, target_ns, uu_ns, wns_ns, fmax_mhz, sources).
"""
import json
import pathlib
import re
import sys

CLOCK = "clk_kernel_00_unbuffered_net"
RPT = "build/vpp/reports/link/imp/impl_1_hw_bb_locked_timing_summary_postroute_physopted.rpt"
IMPL_LOG = "build/vpp/logs/link/imp/impl_1_runme.log"
TOL_NS = 0.01          # the report prints 3 decimals: 3 x 3.333 = 9.999 vs Requirement 10.000


class Refused(Exception):
    pass


def _section(txt: str, start: str, end: str) -> str:
    i = txt.find(start)
    if i < 0:
        raise Refused(f"no '{start}' section in the timing report")
    j = txt.find(end, i + len(start))
    return txt[i:j if j > 0 else len(txt)]


def clock_period_ns(txt: str, clock: str = CLOCK) -> float:
    """Period from the Clock Summary's Frequency(MHz) column (300.000 -> 3.33333 ns): the Period
    column is rounded to 3 decimals, and 3 x 3.333 is 1 ps short of the 10.000 the report times."""
    sec = _section(txt, "Clock Summary", "Intra Clock Table")
    for line in sec.splitlines():
        f = line.split()
        if f and f[0] == clock:
            m = re.search(r"\}\s+([\d.]+)\s+([\d.]+)\s*$", line)
            if not m:
                raise Refused(f"cannot read the period of {clock} in the Clock Summary: {line.strip()[:120]}")
            return 1000.0 / float(m.group(2))
    raise Refused(f"no {clock} row in the Clock Summary")


def intra_wns_ns(txt: str, clock: str = CLOCK) -> float:
    sec = _section(txt, "Intra Clock Table", "Inter Clock Table")
    for line in sec.splitlines():
        f = line.split()
        if f and f[0] == clock:
            return float(f[1])
    raise Refused(f"no {clock} row in the Intra Clock Table")


def path_requirement_ns(txt: str, clock: str = CLOCK):
    """Requirement of the worst setup path of the clock's own path group (multicycle applied), or
    None when the report carries no path detail for it."""
    m = re.search(r"^From Clock:\s+%s\s*\n\s*To Clock:\s+%s\s*\n(.{0,6000})" % (re.escape(clock), re.escape(clock)),
                  txt, re.S | re.M)
    if not m:
        return None
    r = re.search(r"Requirement:\s+([\d.]+)ns", m.group(1))
    return float(r.group(1)) if r else None


def path_uu_ns(txt: str, clock: str = CLOCK):
    """User Uncertainty (UU, ns) of the worst setup path of the clock's own group, 0.0 when that path
    carries no UU line, None when the report has no path detail for the clock."""
    m = re.search(r"^From Clock:\s+%s\s*\n\s*To Clock:\s+%s\s*\n(.{0,6000})" % (re.escape(clock), re.escape(clock)),
                  txt, re.S | re.M)
    if not m:
        return None
    u = re.search(r"User Uncertainty\s+\(UU\):\s+([\d.]+)\s*ns", m.group(1))
    return float(u.group(1)) if u else 0.0


def requested_uu(deploy: pathlib.Path):
    """(uu_ns or None, source) from the implementation log's RELAX line of the requested clock; None when
    there is no log or it carries no such line (the build requested nothing, or was not run)."""
    log = deploy / IMPL_LOG
    if not log.exists():
        return None, None
    ran = re.findall(r"RELAX: requested [\d.]+ ns \(target [\d.]+ ns\): setup uncertainty ([\d.]+) ns",
                     log.read_text(errors="replace"))
    if not ran:
        return None, None
    vals = {round(float(x), 3) for x in ran}
    if len(vals) != 1:
        raise Refused(f"the implementation log's RELAX lines give different uncertainties {sorted(vals)} ({log})")
    return vals.pop(), f"{log.name} RELAX: requested ... setup uncertainty"


def multicycle(deploy: pathlib.Path) -> tuple:
    """(MC, source). No pre_impl_relax.tcl -> MC 1 (the platform's own 3.333 ns target)."""
    tcl = deploy / "pre_impl_relax.tcl"
    if not tcl.exists():
        mc, src = 1, "no pre_impl_relax.tcl in the deploy: no multicycle"
    else:
        ms = re.findall(r"^set MC (\d+)\s*$", tcl.read_text(), re.M)
        if len(ms) != 1:
            raise Refused(f"{tcl} sets MC {len(ms)} times (expected exactly one `set MC N`)")
        mc, src = int(ms[0]), f"{tcl} (set MC {ms[0]})"
    log = deploy / IMPL_LOG
    if log.exists():
        ran = re.findall(r"RELAX: clock %s period [\d.]+ ns, multicycle (\d+)" % re.escape(CLOCK),
                         log.read_text(errors="replace"))
        if ran and any(int(x) != mc for x in ran):
            raise Refused(f"the implementation ran multicycle {sorted(set(ran))} ({log}) but the deploy "
                          f"says MC {mc}: the folder is not the build")
        if ran:
            src += f"; the implementation log's RELAX line agrees ({log.name})"
        elif mc != 1:
            raise Refused(f"{log} has no 'RELAX: ... multicycle' line, yet the deploy sets MC {mc}: "
                          f"pre_impl_relax.tcl did not run")
    return mc, src


def routed_fmax(deploy) -> dict:
    deploy = pathlib.Path(deploy)
    rpt = deploy / RPT
    if not rpt.exists() or rpt.stat().st_size == 0:
        raise Refused(f"no routed timing summary {rpt}")
    txt = rpt.read_text(errors="replace")
    per = clock_period_ns(txt)
    wns = intra_wns_ns(txt)
    mc, mc_src = multicycle(deploy)
    target = per * mc
    req = path_requirement_ns(txt)
    if req is not None and abs(req - target) > TOL_NS:
        raise Refused(f"the worst {CLOCK} path's Requirement is {req:.3f} ns but period {per:.4f} x MC {mc} "
                      f"= {target:.3f} ns: the multicycle that was timed is not the deploy's")
    uu_rpt = path_uu_ns(txt)
    uu_log, uu_src = requested_uu(deploy)
    uu = uu_rpt or 0.0
    uu_how = "report: no User Uncertainty line (UU = 0)"
    if uu_rpt:
        uu_how = "report: worst clk_kernel_00 path's User Uncertainty (UU)"
    if uu_log is not None:
        if uu_rpt is not None and abs(uu_log - uu) > TOL_NS:
            raise Refused(f"the implementation log requested a setup uncertainty of {uu_log:.3f} ns ({uu_src}) but the "
                          f"worst path's User Uncertainty is {uu:.3f} ns: the report is not that build")
        if uu_rpt is None:                 # no path detail in the report: the log is the only reading
            uu, uu_how = uu_log, f"{uu_src} (the report has no path detail)"
        else:
            uu_how += f"; the implementation log's RELAX line agrees ({uu_src})"
    elif uu > 0 and (deploy / IMPL_LOG).exists():
        raise Refused(f"the report carries UU {uu:.3f} ns but {IMPL_LOG} has no 'RELAX: requested' line: "
                      f"the deploy's pre_impl_relax.tcl did not request it")
    if target - uu - wns <= 0:
        raise Refused(f"target {target:.3f} ns - UU {uu:.3f} ns - WNS {wns:+.3f} ns is not a positive period")
    return {"clock": CLOCK, "period_ns": round(per, 5), "mc": mc, "target_ns": round(target, 4),
            "path_requirement_ns": req, "uu_ns": uu, "wns_ns": wns,
            "fmax_mhz": round(1000.0 / (target - uu - wns), 2),
            "sources": {"report": str(rpt), "mc": mc_src,
                        "uu": uu_how,
                        "formula": "fmax = 1000 / (period x MC - UU - WNS of the clock's Intra Clock Table row)"}}


def main(argv) -> int:
    try:
        r = routed_fmax(argv[1])
    except Refused as e:
        print(f"REFUSED: {e}")
        return 2
    print(json.dumps(r))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
