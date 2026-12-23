"""What the routed design uses of the card, from Vivado's own report."""
import re

from steps import need

REPORT = "build/vpp/reports/link/imp/impl_1_full_util_routed.rpt"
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
