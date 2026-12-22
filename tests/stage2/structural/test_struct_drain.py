"""The structural drain's write path, pinned.

Its two subtle parts have both bitten us before in other forms: a full write
strobe clobbering a 512-bit line's other bytes, and an unaligned burst address
(which real HBM silently aligns DOWN -- the bug that made the first board run
compute garbage).
"""
import re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[3] / "src"))
from codegen.systolic.mesh import gen_drain_struct, gen_conv_top_struct

B = "/home/dguarnizo/workspace/systolic_conv/"


def test_columns_accumulate_independently():
    """Each column needs its OWN position counter.

    Activations flow west to east, so column c produces its k-th partial sum
    about c*LAT cycles after column 0. A single shared position counter assigns
    the wrong k to the skewed columns -- the lockstep version ran 1.71x faster
    than the Bambu drain and got every one of 512 outputs wrong
    (BOTTLENECK_LOG #66).
    """
    v = gen_drain_struct(8, npos_max=64)
    assert "all_ready" not in v, "lockstep across columns ignores the systolic skew"
    for c in range(8):
        assert f"wire take{c} = (state == S_ACC) && ps{c}_empty_n;" in v
        assert f"reg [31:0] ch{c};" in v          # per-column chunk counter too
        # Accumulation goes through an FP adder, not `+`: a Verilog `+` on
        # IEEE-754 bit patterns is an INTEGER add and produced 512/512 wrong
        # (BOTTLENECK_LOG #67).
        assert f"fp_mac u_add{c} (" in v
        assert f"acc{c}[k{c}] + ps{c}_dout" not in v
    assert "32'h3F800000" in v, "adder needs 1.0 as the multiplicand"
    # All columns may still accumulate in the same cycle when data is there --
    # that is the speedup; what is removed is the REQUIREMENT that they do.
    assert "all_done = (ch0 >= n_chunk)" in v


def test_write_strobe_covers_only_this_column_s_words():
    """The strobe must never cover a word outside the column being written.

    This used to read `wstrb = 64'hF << (w_lane * 4)` -- one live word per beat.
    The packed writeback (#89) fills up to 16 words per beat, so the property is
    unchanged but the risk is LARGER: a line at the start or end of a column
    overhangs it, and a strobe bit set on an overhanging word would clobber the
    NEIGHBOURING column's output. `g_live` is what gates it, and
    tests/test_sdrain_sim.py::test_a_column_length_that_is_not_a_multiple_of_the_line
    exercises that case in simulation.
    """
    v = gen_drain_struct(8, npos_max=64)
    assert "wire g_live = (g_addr >= cbase) && (g_addr < cbase + n_pos);" in v, \
        "nothing bounds a line to the column it belongs to"
    # The strobe is only ever SET under g_live, and starts cleared each line.
    assert re.search(r"if \(g_live\) begin\s*\n\s*wdata\[", v), \
        "the gather must write data and strobe only for live words"
    assert "wdata <= 0; wstrb <= 0;" in v, "a line must start with nothing live"
    assert "assign wstrb" not in v, "wstrb is now a register, cleared per line"


def test_write_address_is_line_aligned():
    """A 512-bit beat must start on a 64-byte boundary.

    Real HBM silently aligns an unaligned burst DOWN, which is what made the
    first board run compute garbage. `lbase` is maintained 16-word aligned --
    it starts at `cbase & ~15` and advances by 16 -- so the shift is the whole
    address computation and there is no masking left to get wrong.
    """
    v = gen_drain_struct(8, npos_max=64)
    assert re.search(r"awaddr\s*<=\s*lbase << 2;", v), \
        "awaddr must come straight from the line-aligned lbase"
    assert re.search(r"lbase <= mb_obase & ~32'd15;", v), "first line must be aligned"
    assert re.search(r"lbase <= \(cbase \+ pq_r\) & ~32'd15;", v), \
        "each column's first line must be aligned"
    assert "lbase <= lbase + 16;" in v, "lines advance by exactly one 64-byte line"


def test_output_index_matches_the_drain_layout():
    """The host reads dram_out[((mb*COLS + c)*P + p)*Q + q], i.e.
    word = mb*COLS*P*Q + c*P*Q + k. The drain must address exactly that.

    It used to compute the whole thing combinationally per word, with two
    runtime multiplies in front of awaddr. It is now carried incrementally --
    `mb_obase` by COLS*P*Q per batch, `cbase` by P*Q per column, `lbase` by 16
    per line -- so the same layout is produced by adds. The scoreboard in
    tests/test_sdrain_sim.py recomputes the address in Python and checks every
    word, which is what actually pins the layout; this pins the strength
    reduction that replaced the multiplies.
    """
    v = gen_drain_struct(8, npos_max=64)
    assert "cbase <= cbase + pq_r;" in v, "column stride must be P*Q, added not multiplied"
    assert "mb_obase <= mb_obase + 8 * pq_r;" in v, "batch stride must be COLS*P*Q"
    assert "cbase <= mb_obase;" in v, "column 0 starts at the batch base"
    assert "(wr_i / 8)" not in v and "((wr_i % 8) * P * Q)" not in v, \
        "the per-word combinational address (and its two multiplies) must be gone"


def test_top_can_use_either_drain():
    struct = gen_conv_top_struct(12, 8, B + "feeder.v", B + "d12/drain.v", struct_drain=True)
    bambu = gen_conv_top_struct(12, 8, B + "feeder.v", B + "d12/drain.v", struct_drain=False)
    assert "sdrain #(.WIDTH(32)) u_drain" in struct and ".ps7_dout(ps7_dout)" in struct
    assert "drain u_drain" in bambu and "sdrain" not in bambu


def test_collector_is_omitted_with_the_structural_drain():
    # coll_cols serialises the COLS psum streams for the Bambu drain. The
    # structural drain reads them directly, so instantiating both leaves two
    # drivers on every ps{c}_read; the drain then "completed" on contention
    # while the feeder had barely started.
    v = gen_conv_top_struct(12, 8, B + "feeder.v", B + "d12/drain.v", struct_drain=True)
    assert "u_coll" not in v
    for c in range(8):
        assert v.count(f".ps{c}_read(ps{c}_read)") == 1


# ---------------------------------------------------------------------------
# BOTTLENECK_LOG #99. The feeder writes all ROWS lanes on one cycle, gated on
# the AND of every lane's room, and a position needs rows*LAT cycles to cross
# the psum chain. If the west-edge FIFOs cannot cover that traversal, rows
# 1..ROWS-1 back up while waiting for partial sums, one full FIFO drops
# a_ready for ALL lanes, and row 0 starves -- 69 cycles per output position on
# the board against an ideal of 1.
#
# This is the whole 1.08x-instead-of-31.8x story, and the fix is twelve FIFOs.
# ---------------------------------------------------------------------------
def test_west_edge_fifos_cover_the_psum_chain_latency():
    import re
    from codegen.systolic.mesh import gen_mesh
    for rows, cols, lat in ((12, 8, 19), (8, 8, 19), (4, 4, 19), (12, 8, 7)):
        v = gen_mesh(rows, cols, pe_lat=lat)
        got = dict()
        for d, a, name in re.findall(
                r"sfifo #\(\.WIDTH\(WIDTH\), \.DEPTH\((\w+)\), \.AW\((\d+)\)\) (f\w+) \(", v):
            got[name] = (d, a)
        need = rows * lat
        for r in range(rows):
            d, a = got[f"fa_{r}_0"]
            assert d.isdigit() and int(d) >= need, (
                f"rows={rows} lat={lat}: west-edge FIFO fa_{r}_0 is depth {d}, "
                f"needs >= rows*LAT = {need} or the lockstep write deadlocks "
                "throughput down to depth/(rows*LAT)")
            assert int(a) == max(1, (int(d) - 1).bit_length()), \
                f"fa_{r}_0 AW={a} does not address DEPTH={d}"
        # and ONLY those: deepening the rest measured no further gain, so it
        # must not be paid for.
        for r in range(rows):
            for c in range(1, cols):
                assert got[f"fa_{r}_{c}"][0] == "DEPTH", \
                    f"fa_{r}_{c} was widened; only the west edge needs it"


def test_only_twelve_fifos_are_widened():
    """The cost of #99's fix, pinned. 12 x 256 x 32 bits = 98 Kbit = 3 BRAM36
    out of 2016, against a 4.8x cycle gain. If a future change widens all 316
    it would be 2.59 Mbit for no measured benefit."""
    import re
    from codegen.systolic.mesh import gen_mesh
    v = gen_mesh(12, 8)
    wide = re.findall(r"\.DEPTH\((\d+)\), \.AW\(\d+\)\) (f\w+) \(", v)
    assert len(wide) == 12, f"{len(wide)} FIFOs widened, expected exactly 12"
    assert all(int(d) == 256 for d, _ in wide), [d for d, _ in wide]
    assert all(re.fullmatch(r"fa_\d+_0", n) for _, n in wide), [n for _, n in wide]
    bits = 12 * 256 * 32
    assert bits == 98_304, bits


# ── #131: the writeback fuses ───────────────────────────────────────────────

def test_the_shipped_drain_configuration_is_byte_identical_to_what_was_measured():
    """Both fuses default off. If the shipped emission drifts, a board A/B stops
    being a single-variable experiment -- which is the whole point of the flags.
    """
    from pathlib import Path
    shipped = Path("/home/dguarnizo/workspace/deploy/systolic_m16db/src/sdrain.v")
    if not shipped.exists():                       # deploy tree not present
        import pytest
        pytest.skip("systolic_m16db deploy not available")
    assert gen_drain_struct(16, dual_gather=True, dbl_buffer=True) == shipped.read_text()


def test_wb_fuse_removes_the_w_wb_state_and_nothing_else():
    base = gen_drain_struct(16, dual_gather=True, dbl_buffer=True)
    fused = gen_drain_struct(16, dual_gather=True, dbl_buffer=True, wb_fuse=True)
    assert "W_WB: begin" in base and "W_WB: begin" not in fused
    # the write is now asserted on the last gather cycle
    assert "awvalid <= 1'b1; wvalid <= 1'b1; wlast <= 1'b1;" in fused


def test_wb_pipe_requires_the_states_it_folds_into():
    import pytest
    with pytest.raises(ValueError, match="needs wb_fuse"):
        gen_drain_struct(16, dual_gather=True, dbl_buffer=True, wb_pipe=True)
    with pytest.raises(ValueError, match="double-buffered writer"):
        gen_drain_struct(16, dual_gather=True, wb_fuse=True, wb_pipe=True)


def test_wb_pipe_duplicates_the_address_advance_and_says_so():
    """lbase_nx/cbase_nx are a second copy of what the FSM does. #80 was a
    duplicated address computation that drifted; the comment must name it so
    the next person maintains both arms together."""
    rtl = gen_drain_struct(16, dual_gather=True, dbl_buffer=True,
                           wb_fuse=True, wb_pipe=True)
    assert "wire [31:0] lbase_nx" in rtl and "wire [31:0] cbase_nx" in rtl
    assert "#80" in rtl, "the duplication must carry its own warning"
    # W_GSTART survives for the FIRST beat of a writeback, entered from W_IDLE
    # -- one cycle per writeback, not per beat. What must be gone is the
    # per-beat return to it from W_WB_W, which is where the 3,135 cycles were.
    body = rtl.split("case (wstate)")[1].split("endcase")[0]
    wb_w = body.split("W_WB_W: begin")[1]
    # the ASSIGNMENT, not the substring: the comment in that arm names the
    # state it folds, and matching on the name alone found the comment
    assert "wstate <= W_GSTART" not in wb_w, "W_WB_W must return straight to W_GATHER"
    assert "wstate <= W_GATHER" in wb_w
    assert "W_GSTART: begin" in body        # still there for the first beat
