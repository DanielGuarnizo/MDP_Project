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


def gen_structural_probe(m, n_chunk: int, rows: int, module: str = "map_probe",
                         dut: str = "tb_top.dut.u_sfeed") -> str:
    """A simulation probe that checks the hardware implements THIS mapping.

    A golden comparison proves the design computes the right convolution; it
    cannot say which mapping produced it. This watches the feeder's latched lane
    parameters and asserts that lane r of chunk ch carries exactly the
    (c_in, rk, s) the mapping assigns -- the structural evidence that was
    missing (BOTTLENECK_LOG #55).

    The expected values are emitted as a table computed in Python from the
    mapping, NOT recomputed in Verilog from the same formula the DUT uses --
    otherwise a wrong formula would agree with itself.
    """
    from .data_layout import reduction_tap
    tbl = [[reduction_tap(m, ch, r) for r in range(rows)] for ch in range(n_chunk)]
    L = [f"// AUTO-GENERATED structural check against the FactorFlow mapping.",
         f"// rows carry {dict(m.levels.get('SARows', {}))},"
         f" cols carry {dict(m.levels.get('SACols', {}))}",
         "`timescale 1ns/1ps",
         f"module {module};",
         f"    localparam ROWS = {rows}, NCHUNK = {n_chunk};",
         "    // Expected (c_in, rk, s) per [chunk][row], computed from the mapping.",
         f"    reg [15:0] exp_c [0:{n_chunk*rows-1}];",
         f"    reg [15:0] exp_r [0:{n_chunk*rows-1}];",
         f"    reg [15:0] exp_s [0:{n_chunk*rows-1}];",
         "    integer checked = 0, bad = 0;",
         "    integer i;",
         "    initial begin"]
    for ch in range(n_chunk):
        for r in range(rows):
            c, rk, s = tbl[ch][r]
            i = ch * rows + r
            L.append(f"        exp_c[{i}] = {c}; exp_r[{i}] = {rk}; exp_s[{i}] = {s};")
    L += ["    end",
          "",
          "    // Sample when the feeder leaves lane setup, i.e. once every lane's",
          "    // parameters for this chunk are latched.",
          "    reg [3:0] prev_state;",
          f"    always @(posedge tb_top.clock) if (tb_top.reset) begin",
          f"        prev_state <= {dut}.state;",
          f"        if (prev_state == 1 && {dut}.state != 1) begin",
          f"            for (i = 0; i < ROWS; i = i + 1) begin",
          f"                if ({dut}.c_in_r[i] !== exp_c[{dut}.ch*ROWS + i] ||",
          f"                    {dut}.rk_r[i]   !== exp_r[{dut}.ch*ROWS + i] ||",
          f"                    {dut}.s_r[i]    !== exp_s[{dut}.ch*ROWS + i]) begin",
          "                    bad = bad + 1;",
          "                    if (bad <= 6)",
          '                        $display("  MAP MISMATCH ch=%0d row=%0d got(c=%0d,r=%0d,s=%0d) exp(c=%0d,r=%0d,s=%0d)",',
          f"                            {dut}.ch, i, {dut}.c_in_r[i], {dut}.rk_r[i], {dut}.s_r[i],",
          f"                            exp_c[{dut}.ch*ROWS+i], exp_r[{dut}.ch*ROWS+i], exp_s[{dut}.ch*ROWS+i]);",
          "                end",
          "                checked = checked + 1;",
          "            end",
          "        end",
          "    end",
          "",
            # A probe that checked NOTHING used to print IMPLEMENTS, because the
            # verdict was `bad == 0`. Renumbering S_LANE, or dropping the per-lane
            # c_in_r/rk_r/s_r registers, silently turns the project's strongest
            # structural check into a passing no-op. Zero checks is a FAILURE.
            '    final begin',
            '        if (checked == 0)',
            '            $display("MAPPING CHECK: 0 checked -> DOES NOT (probe never fired: is S_LANE still state 1, do c_in_r/rk_r/s_r still exist?)");',
            '        else',
            '            $display("MAPPING CHECK: %0d lane-assignments checked, %0d wrong -> %s",',
            '                     checked, bad, bad == 0 ? "IMPLEMENTS THE MAPPING" : "DOES NOT");',
            '    end',
          "endmodule", ""]
    return "\n".join(L)
