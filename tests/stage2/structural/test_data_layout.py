"""The host-side permutation must agree with the hardware's decode, exactly."""
import sys, re
from pathlib import Path

import pytest
sys.path.insert(0, str(Path(__file__).parents[3] / "src"))
from codegen.ff_mapping import parse
from codegen.data_layout import reduction_tap, permute_weights
from codegen.systolic.mesh import gen_feeder_struct


def _chunk_divs(sp):
    """Positional divisor of each reduction dim in the chunk index.

    Mirrors reduction_tap's `for d in reversed(REDUCTION)`: S is least
    significant, then R, then C.
    """
    divs, div = {}, 1
    for d in reversed(("C", "R", "S")):
        divs[d] = div
        div *= sp[d][1]
    return divs


def _eval_decode(expr: str, sp, ch: int, lane: int) -> int:
    """Evaluate an emitted `map_*` expression in Python.

    The chunk digits are COUNTER REGISTERS, not expressions of `ch`
    (BOTTLENECK_LOG #88) -- the generator replaced `(ch / 3) % 16` with a ripple
    counter because that divide was the critical path. Substituting the closed
    form here is what pins the two together: if the counter chain ever stops
    being `(ch / div) % mod`, the emitted decode stops matching reduction_tap
    and these tests fail.
    """
    import re as _re
    divs = _chunk_divs(sp)
    out = expr
    for d in ("C", "R", "S"):
        # single slash: the Verilog-to-Python `/` -> `//` pass below rewrites
        # it, and inserting `//` here would be doubled into `////`.
        out = _re.sub(rf"\bchd_{d.lower()}\b",
                      f"(({ch} / {divs[d]}) % {sp[d][1]})", out)
    out = _re.sub(r"\bch\b", str(ch), out)
    out = _re.sub(r"\blane\b", str(lane), out)
    return eval(out.replace("/", "//"))

WL_EX12 = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}
MAPPING_12x8 = """
DRAM ----------> R: 3, C: 16, M: 8, Q: 56, P: 56
SACols --------> M: 8
SARows --------> S: 3, C: 4
"""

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
    """The emitted Verilog and the host permutation must share one definition.

    They used to share it via ROW_C / ROW_R / S_TMP localparams, which encoded
    one particular SARows arrangement. The decode is now mixed-radix over the
    mapping's own factors, so the check is that the emitted expressions
    reproduce reduction_tap() exactly -- a stronger property than matching three
    constants.
    """
    import re
    from codegen.data_layout import reduction_tap, split_reduction
    v = gen_feeder_struct(MP.rows, MP.cols, mapping=MP)
    assert "localparam MAPPED = 1;" in v
    ex = dict(re.findall(r"wire \[31:0\] map_([crs]) = (.+?);", v))
    assert set(ex) == {"c", "r", "s"}, ex
    sp = split_reduction(MP)
    n_chunk = sp["C"][1] * sp["R"][1] * sp["S"][1]
    for ch in range(n_chunk):
        for r in range(MP.rows):
            got = tuple(_eval_decode(ex[k], sp, ch, r) for k in "crs")
            assert got == reduction_tap(MP, ch, r), (ch, r, got)


def test_dataflow_model_reproduces_a_convolution():
    """The model must agree with a direct convolution, or it cannot arbitrate."""
    import random
    from codegen.dataflow_model import run, compare
    from codegen.data_layout import permute_weights
    random.seed(3)
    M, Cc, Rk, Sk, P, Q = 8, 8, 3, 3, 4, 4
    H, W = P + Rk - 1, Q + Sk - 1
    rows, cols = 12, 8
    n_chunk, n_mb = (Cc * Rk * Sk) // rows, M // cols
    inp = [random.uniform(-1, 1) for _ in range(Cc * H * W)]
    wt = [random.uniform(-1, 1) for _ in range(M * Cc * Rk * Sk)]
    golden = []
    for m in range(M):
        for p in range(P):
            for q in range(Q):
                a = 0.0
                for c in range(Cc):
                    for r in range(Rk):
                        for s in range(Sk):
                            a += inp[(c*H + p+r)*W + q+s] * wt[((m*Cc + c)*Rk + r)*Sk + s]
                golden.append(a)
    wmap = permute_weights(wt, MP, M, Cc, Rk, Sk, rows, n_chunk)
    got = run(MP, inp, wmap, M=M, Cc=Cc, Rk=Rk, Sk=Sk, P=P, Q=Q, H=H, W=W,
              rows=rows, cols=cols, n_chunk=n_chunk, n_mb=n_mb)
    res = compare(got, golden, rel=1e-4)
    assert res["ok"], res


def test_decode_generalises_to_any_sarows_assignment():
    """Which reduction dim sits in the rows is the MAPPING's choice.

    Removing the fictional BRAM level made FactorFlow move S into the rows and R
    into time, exactly inverting the previous arrangement. A decode hardcoded to
    one of them silently computes a different mapping (BOTTLENECK_LOG #69).
    """
    import re
    from codegen.data_layout import reduction_tap, split_reduction
    from codegen.systolic.mesh import gen_feeder_struct
    with_bram = parse("""
DRAM ----------> Q: 4, P: 7
BRAM ----------> S: 3, C: 16, M: 8, Q: 14, P: 8
SACols --------> M: 8
SARows --------> C: 4, R: 3
""", WL)
    no_bram = parse("""
DRAM ----------> R: 3, C: 16, M: 8, Q: 56, P: 56
SACols --------> M: 8
SARows --------> S: 3, C: 4
""", WL)
    for m in (with_bram, no_bram):
        assert m.rows == 12 and m.cols == 8
        sp = split_reduction(m)
        n_chunk = sp["C"][1] * sp["R"][1] * sp["S"][1]
        taps = {reduction_tap(m, ch, r) for ch in range(n_chunk) for r in range(m.rows)}
        assert len(taps) == 64 * 3 * 3, "mapping must cover every reduction tap once"

        # The emitted Verilog must reproduce the Python decode exactly.
        v = gen_feeder_struct(m.rows, m.cols, mapping=m)
        ex = dict(re.findall(r"wire \[31:0\] map_([crs]) = (.+?);", v))
        for ch in range(n_chunk):
            for r in range(m.rows):
                got = tuple(_eval_decode(ex[k], sp, ch, r) for k in "crs")
                assert got == reduction_tap(m, ch, r), (ch, r, got)


def test_a_unit_factor_decodes_to_zero_not_the_index():
    # The first emitter returned the raw index when a factor was 1, disagreeing
    # with the Python decode on 573 of 576 taps.
    from codegen.systolic.mesh import gen_feeder_struct
    m = parse("""
DRAM ----------> R: 3, C: 16, M: 8, Q: 56, P: 56
SACols --------> M: 8
SARows --------> S: 3, C: 4
""", WL)
    import re
    from codegen.data_layout import reduction_tap, split_reduction
    v = gen_feeder_struct(m.rows, m.cols, mapping=m)
    ex = dict(re.findall(r"wire \[31:0\] map_([crs]) = (.+?);", v))
    sp = split_reduction(m)
    # S has row factor 3 and TIME factor 1, so its chunk digit must contribute
    # nothing at all. The old form of this test asserted the literal string
    # "map_r = (ch % 3) * 1 + 0;", which the counter chain rewrote and which
    # said nothing about the semantics anyway. Evaluate it instead: the row
    # index must be the only thing that moves S.
    assert {_eval_decode(ex["s"], sp, ch, 0) for ch in range(sp["C"][1] * sp["R"][1])} == {0}, \
        "S has a unit time factor, so no chunk may change its tap at row 0"
    n_chunk = sp["C"][1] * sp["R"][1] * sp["S"][1]
    for ch in range(n_chunk):
        for r in range(m.rows):
            got = tuple(_eval_decode(ex[k], sp, ch, r) for k in "crs")
            assert got == reduction_tap(m, ch, r), (
                f"unit factors must decode to 0, not the index: ch={ch} row={r} "
                f"gave {got}, reduction_tap says {reduction_tap(m, ch, r)}")


# ---------------------------------------------------------------------------
# Lane de-duplication (plan Stage 2). Grouping the wrong rows together feeds
# the mesh another row's activations, which a golden comparison can only report
# as "wrong numbers somewhere", so the derivation is pinned here against
# reduction_tap -- the same single-definition discipline as #57.
# ---------------------------------------------------------------------------
def test_fetch_groups_matches_the_taps_it_claims_to_share():
    from codegen.data_layout import fetch_groups, reduction_tap, split_reduction
    m = parse(MAPPING_12x8, WL_EX12)
    n_chunk = 1
    for _, t in split_reduction(m).items():
        n_chunk *= t[1]
    got = fetch_groups(m, m.rows, n_chunk)
    assert got is not None, "the shipped mapping must be groupable"
    group_of, delta_of, leaders, ng = got

    assert ng == 4, f"12 rows with S=3 in the rows give 4 groups, got {ng}"
    # Every claim the grouping makes must hold in EVERY chunk.
    for ch in range(n_chunk):
        for r in range(m.rows):
            lead = leaders[group_of[r]]
            c_r, rk_r, s_r = reduction_tap(m, ch, r)
            c_l, rk_l, s_l = reduction_tap(m, ch, lead)
            assert (c_r, rk_r) == (c_l, rk_l), (
                f"ch={ch} row {r} grouped with {lead} but their (c,rk) differ")
            assert s_r - s_l == delta_of[r], (
                f"ch={ch} row {r} offset is {s_r - s_l}, grouping says {delta_of[r]}")
    assert all(delta_of[leaders[g]] == 0 for g in range(ng)), "a leader's offset must be 0"


def test_fetch_groups_refuses_a_mapping_it_cannot_group():
    """With S temporal instead of spatial every row has s=0, so all 12 rows
    share (c,rk) only if they also share c -- they do not, so grouping must
    return one group per row rather than silently merge them."""
    from codegen.data_layout import fetch_groups, split_reduction
    m = parse("""
DRAM ----------> S: 3, C: 16, M: 8, Q: 56, P: 56
SACols --------> M: 8
SARows --------> R: 3, C: 4
""", WL_EX12)
    n_chunk = 1
    for _, t in split_reduction(m).items():
        n_chunk *= t[1]
    got = fetch_groups(m, m.rows, n_chunk)
    assert got is not None
    _, delta_of, _, ng = got
    assert ng == m.rows, (
        f"rows carrying R and C share no window, so NG must be {m.rows}, got {ng}")
    assert set(delta_of.values()) == {0}, "ungroupable rows must all have offset 0"


# ---------------------------------------------------------------------------
# The decode must hold at the geometries stage 2 actually builds, not only at
# the two that happened to ship. Added 2026-10-17 alongside E7 (a second
# workload) and E8 (6x32, a row count no build has ever used): both were
# checked this way BEFORE their 4-8 h links, which is the only pre-build
# correctness evidence available for a shape with no fixture.
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("label,wl,mapping_text", [
    # E7: a different workload on the shipped 12x16 geometry. C:32 at DRAM
    # instead of C:16, which is the one thing that changes in the RTL.
    ("e7a_128c128_28", {"M": 128, "C": 128, "P": 28, "Q": 28, "R": 3, "S": 3},
     "DRAM ----------> M: 8, C: 32\n"
     "BRAM ----------> R: 3, Q: 28, P: 28\n"
     "SACols --------> M: 16\n"
     "SARows --------> S: 3, C: 4\n"),
    # E8: ex12 on SIX rows. Halves the psum chain and doubles the columns.
    ("e8_ex12_6x32", {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3},
     "DRAM ----------> R: 3, C: 32, M: 2, Q: 56, P: 56\n"
     "SACols --------> M: 32\n"
     "SARows --------> S: 3, C: 2\n"),
])
def test_the_emitted_decode_matches_reduction_tap_at_new_geometries(
        label, wl, mapping_text):
    import re
    from codegen.systolic.mesh import gen_feeder_struct
    from codegen.data_layout import reduction_tap, split_reduction

    m = parse(mapping_text, wl)
    v = gen_feeder_struct(m.rows, m.cols, mapping=m, K=8, wt_pipeline=True)
    ex = dict(re.findall(r"wire \[31:0\] map_([crs]) = (.+?);", v))
    assert set(ex) == {"c", "r", "s"}, ex
    sp = split_reduction(m)
    n_chunk = (wl["C"] * wl["R"] * wl["S"]) // m.rows
    for ch in range(n_chunk):
        for r in range(m.rows):
            got = tuple(_eval_decode(ex[k], sp, ch, r) for k in "crs")
            assert got == reduction_tap(m, ch, r), (
                f"{label}: ch={ch} row={r} RTL decodes {got}, "
                f"reduction_tap says {reduction_tap(m, ch, r)}")
