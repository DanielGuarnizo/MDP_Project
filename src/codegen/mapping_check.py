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
from .ff_mapping import Mapping, SPATIAL, REDUCTION_DIMS, OUTPUT_DIMS, SCALE_KEYS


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


# ── the family rule, in ONE place ──────────────────────────────────────────
# A row of the mesh reduces, so a row index is a tap over the flattened (C,R,S)
# reduction. A row BROADCASTS ITS ACTIVATION EAST, so two columns see the same
# activation and can therefore differ only by WEIGHT -- that is, only by M.
#
# This was previously written twice with different strengths. `compare_geometry`
# allowed columns to carry any of OUTPUT_DIMS = (M,P,Q), so a mapping with
# `SACols -> Q:2` passed both `validate()` and the gate -- verified -- while the
# architecture builder enforced the real rule by writing `dims=['M']`. The
# deleted `arch_alveo_u55c_conv` declared `SACols dims=['Q','M']` and returned
# exactly that mapping (the list of gaps G21), so the permissive check would have
# accepted hardware that cannot be built. One rule, one definition.
ROW_DIMS = ("C", "R", "S")
COL_DIMS = ("M",)


def compare_geometry(m: Mapping, rows: int, cols: int) -> list:
    """Problems with building `rows x cols` for this mapping; empty means it agrees."""
    bad = []
    if rows != m.rows:
        bad.append(f"rows {rows} != mapping's SARows product {m.rows}")
    if cols != m.cols:
        bad.append(f"cols {cols} != mapping's SACols product {m.cols}")
    for lvl, dims, why in (
            ("SARows", ROW_DIMS, "rows reduce, so a row carries only the "
                                 "flattened (C,R,S) reduction"),
            ("SACols", COL_DIMS, "a row broadcasts its activation east, so "
                                 "columns can differ only by weight, i.e. by M")):
        f = m.levels.get(lvl, {})
        wrong = [d for d in f if d not in dims]
        if wrong:
            bad.append(f"{lvl} carries {wrong}: {why}")
    return bad


# Precisions way-2 RTL can actually GENERATE. All three are now measured, so
# `feasibility.PE_COST` no longer refuses int8 or fp16 and the budget for them
# is honest (216 fp32 PEs, 355 fp16, 1,292 int8). But a measured COST is not a
# generator: `gen_pe_fp` instantiates the fp32 `fp_mac` IP at LAT=19, and the
# feeder packs 16 operands per 512-bit beat where int8 needs 64. So a non-fp32
# mapping must be refused for BUILD, by name, rather than built as fp32 --
# which is what would have happened, since the RTL generator takes no precision argument at
# all and `mk_deploy.sh` writes `"precision": "fp32"` into the provenance
# regardless (the list of gaps G32).
RTL_PRECISIONS = ("fp32",)


def unbuildable_features(m: Mapping, precision: str = "fp32") -> list:
    """Reasons way-2 RTL cannot build this mapping today, each with a name.

    A feature the generator has not implemented is a REFUSAL WITH A REASON, not
    a silent substitution -- the specification R-IN2. Each entry here is a gap in
    the RTL, not in the mapping: FactorFlow expresses all of them correctly.
    """
    out = []
    if precision not in RTL_PRECISIONS:
        out.append(
            f"precision {precision}: the per-PE cost is measured, but there is no "
            f"{precision} datapath generator. gen_pe_fp instantiates the fp32 fp_mac "
            f"core at LAT=19, and the feeder packs 16 operands per 512-bit beat where "
            f"{precision} needs {512 // {'fp32': 32, 'fp16': 16, 'int8': 8}.get(precision, 32)}. "
            f"The RTL generator can generate: {list(RTL_PRECISIONS)}.")
    for key, naming in (("Pstride", "stride along P"), ("Qstride", "stride along Q"),
                        ("Rdilation", "dilation along R"), ("Sdilation", "dilation along S")):
        if m.scale(key) != 1:
            out.append(
                f"{naming} is {m.scale(key)}: the feeder's address generation assumes 1. "
                f"The input extent would be {m.input_extent()}, and nothing in "
                f"sfeed.v strides the activation stream.")
    if m.workload.get("N", 1) != 1:
        out.append(f"batch N = {m.workload['N']}: there is no batch loop in the "
                   f"feeder or the drain.")
    # The generator's own GEOMETRY limit. Imported from the generator rather
    # than restated, so the gate cannot drift from the rule it is enforcing:
    # a column's weights are one AXI beat, so rows <= dw/width (16 at 512/fp32).
    # Without this the gate passed meshes the feeder RAISES on -- 27x8 for VGG
    # conv1_1 and 49x4 for a stride-1 ResNet stem, both reported BUILDABLE
    # (measured 2026-10-16). `plan.choose` ranks by cycles and knows nothing of
    # the generator, so the mapping stage has to carry the limit.
    from .systolic.mesh import feeder_max_rows
    _maxrows = feeder_max_rows()
    if m.rows > _maxrows:
        out.append(
            f"the mesh has {m.rows} rows, above the feeder's limit of {_maxrows}: "
            f"a column's weights are fetched as ONE 512-bit beat, so more than "
            f"{_maxrows} rows would need multi-beat column fills, which "
            f"sfeed.v's weight FSM does not implement. gen_feeder_struct raises.")
    # An output tile split across levels means the kernel must be run once per
    # tile, or the feeder needs an outer loop over tiles. `sdrain.v` allocates
    # cols*2 arrays of n_pos words for ONE tile and the host invokes once.
    inner = [lvl for lvl in m.order if lvl not in ("DRAM",)]
    above = {d: 1 for d in ("P", "Q")}
    for d in ("P", "Q"):
        above[d] = m.levels.get("DRAM", {}).get(d, 1)
    tiled = {d: v for d, v in above.items() if v != 1}
    if tiled and any(m.levels.get(lvl, {}).get(d, 1) != 1
                     for lvl in inner for d in tiled):
        out.append(
            f"the output is TILED: {tiled} sits above the on-chip store while the "
            f"same dimension is also allocated below it, so the kernel would have "
            f"to be invoked once per output tile. sdrain.v allocates cols*2 arrays "
            f"of n_pos words for a single tile.")
    return out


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
