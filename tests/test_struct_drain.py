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


def test_every_column_accumulates_in_the_same_cycle():
    # This is the whole point: the Bambu drain read COLS psums serially at
    # ~43.5 cycles each, which was the measured bottleneck.
    v = gen_drain_struct(8, npos_max=64)
    for c in range(8):
        assert f"acc{c}[k] <= (ch == 0) ? ps{c}_dout : acc{c}[k] + ps{c}_dout;" in v
        assert f"ps{c}_read = (state == S_ACC) && all_ready;" in v
    assert "wire all_ready = ps0_empty_n & ps1_empty_n" in v


def test_write_strobe_covers_only_the_word_written():
    v = gen_drain_struct(8, npos_max=64)
    assert "assign wstrb = 64'hF << (w_lane * 4);" in v, "full strobe would clobber the line"
    assert "wdata[w_lane*32 +: 32]" in v, "data must sit in its own lane"


def test_write_address_is_line_aligned():
    v = gen_drain_struct(8, npos_max=64)
    assert re.search(r"awaddr\s*<=\s*\(wr_word & ~32'd15\)", v), \
        "a 512-bit burst must start on a 64-byte boundary"


def test_output_index_matches_the_drain_layout():
    # dram_out[((mb*COLS + c)*P + p)*Q + q] with k = p*Q+q means
    # word = mb*COLS*P*Q + c*P*Q + k, i.e. index by (column, position).
    v = gen_drain_struct(8, npos_max=64)
    assert "(wr_i / 8) + ((wr_i % 8) * P * Q)" in v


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
