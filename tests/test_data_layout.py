"""The host-side permutation must agree with the hardware's decode, exactly."""
import sys, re
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
from codegen.ff_mapping import parse
from codegen.data_layout import reduction_tap, permute_weights
from codegen.systolic.mesh import gen_feeder_struct

FF = """
DRAM ----------> Q: 4, P: 7
BRAM ----------> S: 3, C: 16, M: 8, Q: 14, P: 8
SACols --------> M: 8
SARows --------> C: 4, R: 3
"""
WL = dict(M=64, C=64, P=56, Q=56, R=3, S=3)
MP = parse(FF, WL)


def test_mapping_covers_every_tap_exactly_once():
    # Cc=8 keeps the same factorisation at a size the test can enumerate.
    Cc, Rk, Sk, rows, n_chunk = 8, 3, 3, 12, 6
    seen = [reduction_tap(MP, ch, r) for ch in range(n_chunk) for r in range(rows)]
    assert len(seen) == Cc * Rk * Sk
    assert len(set(seen)) == len(seen), "a tap is counted twice"
    assert set(seen) == {(c, r, s) for c in range(Cc) for r in range(Rk) for s in range(Sk)}


def test_permutation_is_a_bijection():
    Cc, Rk, Sk, rows, n_chunk, M = 8, 3, 3, 12, 6, 2
    flat = list(range(M * Cc * Rk * Sk))
    out = permute_weights(flat, MP, M, Cc, Rk, Sk, rows, n_chunk)
    assert sorted(out) == sorted(flat), "permutation lost or duplicated a weight"


def test_permutation_rejects_a_mapping_that_double_counts():
    bad = parse(FF.replace("C: 4, R: 3", "C: 2, R: 3"), WL)   # 6 rows, not 12
    try:
        permute_weights(list(range(2 * 72)), bad, 2, 8, 3, 3, 12, 6)
    except ValueError as e:
        assert "exactly once" in str(e) or "out-of-range" in str(e)
    else:
        raise AssertionError("a mapping that cannot cover the taps was accepted")


def test_hardware_decode_matches_the_host_permutation():
    # The Verilog must use the same ROW_C / ROW_R / S_TMP the host permutes by.
    v = gen_feeder_struct(MP.rows, MP.cols, mapping=MP)
    got = {k: int(re.search(rf"localparam {k}\s*=\s*(\d+)", v).group(1))
           for k in ("ROW_C", "ROW_R", "S_TMP", "FF_MAPPED" if False else "MAPPED")}
    assert got["MAPPED"] == 1
    assert got["ROW_C"] == MP.levels["SARows"]["C"]
    assert got["ROW_R"] == MP.levels["SARows"]["R"]
    assert got["S_TMP"] == MP.levels["BRAM"]["S"]
