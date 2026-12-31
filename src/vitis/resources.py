"""What the routed design uses of the card, from Vivado's own reports."""
import re

from steps import need

REPORT, REGIONS = "build/vpp/reports/link/imp/impl_1_full_util_routed.rpt", "build/vpp/reports/link/imp/impl_1_slr_util_routed.rpt"
POWER = "reports/routed_power.rpt"
ROWS = {"lut": "CLB LUTs", "ff": "CLB Registers", "bram": "Block RAM Tile", "dsp": "DSPs"}


def routed(folder) -> dict:
    """{"lut", "ff", "bram", "dsp"} of the whole design, the platform's part included."""
    report = folder / REPORT
    need(report.is_file(), f"no routed utilization report {report}")
    text, out = report.read_text(errors="replace"), {}
    for name, row in ROWS.items():
        m = re.search(rf"^\|\s*{re.escape(row)}\s*\|\s*([\d.]+)\s*\|", text, re.M)
        need(m, f"{report} has no row {row!r}")
        out[name] = float(m.group(1)) if "." in m.group(1) else int(m.group(1))
    return out


def wires(folder) -> dict:
    """{"boundary wires": the share of its wires that the boundary between two regions crossed most has in use}, the
    platform's included, by the name FactorFlow's objective gives it."""
    report = folder / REGIONS
    need(report.is_file(), f"no routed report of the regions {report}")
    rows = re.findall(r"^\|\s*SLR\d <-> SLR\d\s*\|\s*(\d+)\s*\|[^|]*\|\s*(\d+)\s*\|", report.read_text(errors="replace"), re.M)
    need(rows, f"{report} has no row of a boundary")
    return {"boundary wires": round(max(int(used) / int(of) for used, of in rows), 4)}


def current(folder) -> dict:
    """{"milliamps": what the whole chip draws of its core supply}, by the name FactorFlow's objective gives it. An estimate: Vivado guesses
    how often each signal changes. A build without that report is as good as one with it, and has {}."""
    report = folder / POWER
    m = report.is_file() and re.search(r"^\|\s*Vccint\s*\|\s*[\d.]+\s*\|\s*([\d.]+)\s*\|", report.read_text(errors="replace"), re.M)
    return {"milliamps": round(1000 * float(m.group(1)))} if m else {}
