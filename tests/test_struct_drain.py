"""The structural drain's write path, pinned.

Its two subtle parts have both bitten us before in other forms: a full write
strobe clobbering a 512-bit line's other bytes, and an unaligned burst address
(which real HBM silently aligns DOWN -- the bug that made the first board run
compute garbage).
"""
import re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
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
