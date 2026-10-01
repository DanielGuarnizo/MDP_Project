"""Verify a generated design implements a GIVEN mapping, not merely a correct conv.

WHY THIS IS SEPARATE FROM THE GOLDEN CHECK
  Comparing outputs against a CPU golden proves the design computes the right
  convolution. It cannot distinguish WHICH mapping produced it -- the bit-exact
  hardware run would have passed identically for any correct implementation.
  So "we implemented FF's mapping" needs structural evidence, and this module
  produces it (BOTTLENECK_LOG #55).

WHAT IS CHECKED
  The mapping fixes, for every PE, which factor-tuple it handles. Given the
  mapping we can enumerate that assignment and emit it as the ground truth a
  generated datapath must agree with -- both as a machine-readable table and as
  Verilog localparams the design can be built from, so geometry and decode come
  from one source instead of being transcribed twice.
"""
from __future__ import annotations
from .ff_mapping import Mapping, SPATIAL, REDUCTION_DIMS, OUTPUT_DIMS


def assignment_table(m: Mapping) -> list:
    """One row per PE: (r, c, {dim: index}) exactly as the mapping prescribes."""
    return [(r, c, m.pe_assignment(r, c))
            for r in range(m.rows) for c in range(m.cols)]


def expected_geometry(m: Mapping) -> dict:
    """The geometry a generator MUST use for this mapping."""
    return {
        "rows": m.rows,
        "cols": m.cols,
        "row_dims": dict(m.levels.get("SARows", {})),
        "col_dims": dict(m.levels.get("SACols", {})),
        "temporal": {lvl: dict(f) for lvl, f in m.levels.items()
                     if lvl not in SPATIAL and f},
        "temporal_iterations": m.temporal_iterations(),
    }


def gen_mapping_header(m: Mapping, name: str = "ff_mapping") -> str:
    """Verilog localparams derived from the mapping.

    A datapath that includes this cannot silently drift from the mapping: the
    mesh dimensions and the per-axis factors have exactly one definition.
    """
    g = expected_geometry(m)
    L = [f"// AUTO-GENERATED from the FactorFlow mapping -- do not edit.",
         f"// {m.rows} rows x {m.cols} cols = {m.pes} PEs,"
         f" {g['temporal_iterations']:,} temporal iterations.",
         f"// Rows carry reduction dims {list(g['row_dims'])};"
         f" cols carry output dims {list(g['col_dims'])}.",
         f"`ifndef {name.upper()}_VH",
         f"`define {name.upper()}_VH",
         f"localparam FF_ROWS = {m.rows};",
         f"localparam FF_COLS = {m.cols};"]
    for d, v in g["row_dims"].items():
        L.append(f"localparam FF_ROW_{d} = {v};   // rows unroll {d} by {v}")
    for d, v in g["col_dims"].items():
        L.append(f"localparam FF_COL_{d} = {v};   // cols unroll {d} by {v}")
    for lvl, f in g["temporal"].items():
        for d, v in f.items():
            L.append(f"localparam FF_{lvl.upper()}_{d} = {v};")
    L += ["`endif", ""]
    return "\n".join(L)


def compare_geometry(m: Mapping, rows: int, cols: int) -> list:
    """Problems with building `rows x cols` for this mapping; empty means it agrees."""
    bad = []
    if rows != m.rows:
        bad.append(f"rows {rows} != mapping's SARows product {m.rows}")
    if cols != m.cols:
        bad.append(f"cols {cols} != mapping's SACols product {m.cols}")
    for lvl, dims in (("SARows", REDUCTION_DIMS), ("SACols", OUTPUT_DIMS)):
        f = m.levels.get(lvl, {})
        wrong = [d for d in f if d not in dims]
        if wrong:
            bad.append(f"{lvl} carries {wrong}, which a reducing-rows mesh cannot host there")
    return bad
