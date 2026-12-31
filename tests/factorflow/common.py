"""Puts FactorFlow/ on sys.path for its tests."""
import os
import sys

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
FF_DIR = os.path.join(REPO, "FactorFlow")
if FF_DIR not in sys.path:
    sys.path.insert(0, FF_DIR)


def whole_first_pass(p: dict, wl: dict) -> int:
    """The cycles that a flow kernel from before 2026-12-30 takes more than today's: it put as many pairs before its first pass as a pass
    has, today's only those that bring the weights (first_pairs() of FactorFlow/targets/rowsplit/flow.py)."""
    from targets.rowsplit import flow, hardware
    n = hardware.column_positions(p, wl)
    return 2 * (n // 2 - flow.first_pairs(n, p["cols"])) if p.get("grp_ctrl") == "flow" else 0
