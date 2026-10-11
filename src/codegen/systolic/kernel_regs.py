"""Expose the state_hist counters through the kernel's AXI-Lite control slave.

`top_level_translator.v` and `panda_wrapper.v` are the two STATIC files in a
deploy -- copied from the baseline, not regenerated -- so the counter plumbing
through them is applied by this patcher rather than by hand. It is idempotent
and it refuses rather than guess if an anchor has moved.

THE PROTOCOL (docs/BOTTLENECK_LOG.md #136)
    One address, 0x50. Each AXI-Lite read of it returns the next counter in
    `mesh.STATE_COUNTERS` order and advances a pointer inside `state_hist`; the
    pointer rewinds on `ap_start`. So 23 counters cost ONE address and TWO
    wires through the wrapper, and adding more later needs no wrapper change.

WHY NOT ONE ADDRESS PER COUNTER
    23 addresses means 23 ports threaded through two static files, every one a
    chance to mis-wire a number that will then look plausible on the board.
"""
from __future__ import annotations

import pathlib

ADDR_DBG = 0x50


def _sub(text: str, old: str, new: str, tag: str, path) -> str:
    if new in text:
        return text                      # already patched; idempotent
    if text.count(old) != 1:
        raise ValueError(
            f"{path}: anchor {tag!r} matched {text.count(old)} times, expected 1")
    return text.replace(old, new)


def patch_translator(path) -> bool:
    """Add the read-only counter window to the AXI-Lite register file."""
    p = pathlib.Path(path)
    t = orig = p.read_text()
    t = _sub(t, "    output wire ap_start\n);",
             "    output wire ap_start,\n"
             "    // state_hist counter window (#136): read-only, one address.\n"
             "    input  wire [31:0] dbg_val,\n"
             "    output wire        dbg_rd\n);",
             "ports", p)
    t = _sub(t, "    ADDR_N_POS = 8'h4C,",
             f"    ADDR_N_POS = 8'h4C,\n    ADDR_DBG = 8'h{ADDR_DBG:02X},", "addr", p)
    t = _sub(t, "                ADDR_N_POS: rdata <= reg_n_pos[31:0];",
             "                ADDR_N_POS: rdata <= reg_n_pos[31:0];\n"
             "                // rdata is registered on ar_hs, so it captures the\n"
             "                // PRE-increment counter -- read N times for N counters.\n"
             "                ADDR_DBG: rdata <= dbg_val;", "read-case", p)
    t = _sub(t, "    assign ar_hs = s_axi_control_ARVALID & s_axi_control_ARREADY;",
             "    assign ar_hs = s_axi_control_ARVALID & s_axi_control_ARREADY;\n"
             "    assign dbg_rd = ar_hs && (raddr == ADDR_DBG);", "ar_hs", p)
    if t != orig:
        p.write_text(t)
    return t != orig


def patch_wrapper(path) -> bool:
    """Wire `dbg_val`/`dbg_rd` between the core and the translator."""
    p = pathlib.Path(path)
    t = orig = p.read_text()
    t = _sub(t, "  wire [31:0] n_pos;\n",
             "  wire [31:0] n_pos;\n"
             "  wire [31:0] dbg_val;   // state_hist counter window (#136)\n"
             "  wire        dbg_rd;\n", "wires", p)
    t = _sub(t, "  top_level_translator translator (\n",
             "  top_level_translator translator (\n"
             "    .dbg_val(dbg_val),\n    .dbg_rd(dbg_rd),\n", "translator", p)
    t = _sub(t, "  top_level core (\n",
             "  top_level core (\n"
             "    .dbg_rd(dbg_rd),\n    .dbg_val(dbg_val),\n", "core", p)
    if t != orig:
        p.write_text(t)
    return t != orig


def patch_deploy(src_dir) -> dict:
    """Patch both static files of a deploy's `src/`. Idempotent."""
    d = pathlib.Path(src_dir)
    return {"translator": patch_translator(d / "top_level_translator.v"),
            "wrapper": patch_wrapper(d / "panda_wrapper.v")}
