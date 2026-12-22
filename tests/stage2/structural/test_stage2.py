"""Stage 2: a stage-1 mapping bundle becomes a buildable deploy.

THE ONE TEST THAT MATTERS
  `test_the_golden_reproduces_the_shipped_ex12_byte_for_byte` reads the
  SHIPPED `dram_in.bin` and `dram_w.bin` -- the exact bytes the board ran
  bit-exactly -- and recomputes `golden_out.bin`. Byte equality there is what
  licenses generating data for a workload nobody has ever run: it pins the psum
  accumulation order, the `reduction_tap` decode, the weight permutation and
  every derived scalar at once, against hardware rather than against itself.

  The golden must be BIT-exact, not close: the harness compares with `cmp`, so
  a sum in a different order is a reported mismatch on a correct run.
"""
from __future__ import annotations

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from codegen.ff_mapping import parse                       # noqa: E402
from codegen import stage2                                 # noqa: E402

np = pytest.importorskip("numpy")

DEPLOY = pathlib.Path("/home/dguarnizo/workspace/deploy")
SHIPPED = DEPLOY / "systolic_m16wd"
BASE = DEPLOY / "systolic_nb_fix"

EX12 = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}
EX12_MAP = """
DRAM ----------> R: 3, C: 16, M: 4, Q: 56, P: 56
SACols --------> M: 16
SARows --------> S: 3, C: 4
"""

_needs_shipped = pytest.mark.skipif(
    not (SHIPPED / "input_data/golden_out.bin").exists(),
    reason="shipped systolic_m16wd input_data absent")


def _ex12():
    return parse(EX12_MAP, EX12)


# ── the scalars ────────────────────────────────────────────────────────────

def test_derived_scalars_match_the_shipped_accel_config():
    """These are kernel ARGUMENTS. A wrong one does not crash -- it computes a
    different convolution and reports itself fine, which is why they are
    checked against the config of a design that ran bit-exactly rather than
    against the formulas that produced them."""
    d = stage2.derived(_ex12())
    assert (d["H"], d["W"]) == (58, 58)
    assert d["Crs"] == 576 and d["n_pos"] == 3136
    assert d["n_chunk"] == 48 and d["n_mb"] == 4 and d["n_pass"] == 192
    assert d["n_w"] == 12


@pytest.mark.skipif(not (BASE / "accel_config.json").exists(),
                    reason="baseline deploy absent")
def test_accel_config_sets_every_scalar_and_buffer_from_the_mapping():
    base = json.loads((BASE / "accel_config.json").read_text())
    cfg = stage2.accel_config(_ex12(), base)
    sizes = {b["name"]: b["size_bytes"] for b in cfg["buffers"]}
    assert sizes == {"dram_in": 861_184, "dram_w": 147_456, "dram_out": 802_816}
    vals = {s["name"]: s["value"] for s in cfg["scalars"]}
    for k, v in (("H", 58), ("W", 58), ("P", 56), ("Q", 56), ("Rk", 3),
                 ("Sk", 3), ("Crs", 576), ("n_mb", 4), ("n_chunk", 48),
                 ("n_pass", 192), ("n_pos", 3136), ("n", 3136), ("n_w", 12)):
        assert vals[k] == v, k
    # the HACC shell contract must be carried over, not re-derived
    for b in cfg["buffers"]:
        orig = next(x for x in base["buffers"] if x["name"] == b["name"])
        assert b["axi_bundle"] == orig["axi_bundle"]
        assert b["group_id"] == orig["group_id"]


@pytest.mark.skipif(not (BASE / "accel_config.json").exists(),
                    reason="baseline deploy absent")
def test_a_scalar_the_baseline_lacks_is_an_error_not_a_silent_omission():
    """Omitting a scalar leaves the baseline's ex12 value in place, so the
    design would compute the wrong shape and say nothing."""
    base = json.loads((BASE / "accel_config.json").read_text())
    base["scalars"] = [s for s in base["scalars"] if s["name"] != "Crs"]
    with pytest.raises(ValueError, match="Crs"):
        stage2.accel_config(_ex12(), base)


# ── the golden ─────────────────────────────────────────────────────────────

@_needs_shipped
def test_the_golden_reproduces_the_shipped_ex12_byte_for_byte():
    m = _ex12()
    d = stage2.derived(m)
    inp = np.frombuffer((SHIPPED / "input_data/dram_in.bin").read_bytes(),
                        dtype=np.float32).reshape(d["C"], d["H"], d["W"])
    wm = np.frombuffer((SHIPPED / "input_data/dram_w.bin").read_bytes(),
                       dtype=np.float32).reshape(d["M"], d["Crs"])
    want = (SHIPPED / "input_data/golden_out.bin").read_bytes()
    assert stage2.golden(m, inp, wm).tobytes() == want, \
        "the accumulation order no longer matches the hardware's"


@_needs_shipped
def test_the_shipped_vectors_make_the_arithmetic_EXACT():
    """MEASURED, and it narrows what the board result proves.

    The shipped vectors hold only EIGHT distinct values each -- inputs on a
    0.25 grid, weights on a 0.125 grid -- so every product is a multiple of
    2^-5 and every partial sum stays under 2^9. float32 has 24 mantissa bits,
    so nothing ever rounds: summing the taps pairwise, in reverse, or in
    float64 and casting all give BYTE-IDENTICAL output.

    So "byte-identical to golden" on the board tests addressing, the lane
    decode and the weight layout -- the class that produced #58's 510/512
    mismatch -- but NOT floating-point associativity. Stated here so the claim
    is not read as stronger than it is, and so that stage 2 keeping the same
    quantisation is a deliberate choice rather than an accident.
    """
    m = _ex12()
    d = stage2.derived(m)
    inp = np.frombuffer((SHIPPED / "input_data/dram_in.bin").read_bytes(),
                        dtype=np.float32)
    wgt = np.frombuffer((SHIPPED / "input_data/dram_w.bin").read_bytes(),
                        dtype=np.float32)
    # the quantisation stage 2 reproduces
    assert np.unique(inp).size == 8 and np.unique(wgt).size == 8
    assert np.allclose(np.unique(inp), stage2.IN_STEP * np.arange(1, 9))
    assert np.allclose(np.unique(wgt), stage2.W_STEP * np.arange(1, 9))
    # and the consequence: order cannot change the result
    ex = stage2.check_exact(m)
    assert ex["exact"] and ex["mantissa_bits_needed"] < 24
    want = np.frombuffer((SHIPPED / "input_data/golden_out.bin").read_bytes(),
                         dtype=np.float32)
    from codegen.data_layout import reduction_tap
    rows, n_chunk = d["rows"], d["n_chunk"]
    inp3 = inp.reshape(d["C"], d["H"], d["W"])
    wm = wgt.reshape(d["M"], d["Crs"])
    terms = np.empty((rows * n_chunk, d["M"], d["P"], d["Q"]), dtype=np.float32)
    for ch in range(n_chunk):
        for r in range(rows):
            c_in, rk, s = reduction_tap(m, ch, r)
            terms[ch * rows + r] = (wm[:, ch * rows + r].reshape(-1, 1, 1)
                                    * inp3[c_in, rk:rk + d["P"],
                                           s:s + d["Q"]].reshape(1, d["P"], d["Q"]))
    for label, got in (("pairwise", terms.sum(axis=0)),
                       ("reversed", terms[::-1].cumsum(axis=0, dtype=np.float32)[-1]),
                       ("float64", terms.sum(axis=0, dtype=np.float64).astype(np.float32))):
        assert np.array_equal(got.reshape(-1), want), \
            f"{label} differs, so the arithmetic is NOT exact after all"


def test_a_workload_too_large_for_exact_sums_is_refused():
    """If partial sums round, a byte-for-byte golden comparison stops being a
    correctness test and starts depending on the RTL's rounding matching this
    script's -- which has never been checked. Refuse instead."""
    m = _ex12()
    big = dict(m.workload, C=1 << 20)       # Crs far past the 24-bit budget
    object.__setattr__(m, "workload", big) if hasattr(m, "__slots__") else None
    m.workload = big
    ex = stage2.check_exact(m)
    assert not ex["exact"] and ex["mantissa_bits_needed"] > 24
    with pytest.raises(ValueError, match="mantissa bits"):
        stage2.write_input_data(m, "/tmp/should-not-be-written")


@_needs_shipped
def test_permute_weights_refuses_a_mapping_that_does_not_tile_the_reduction():
    """A mapping that double-counts a tap computes a plausible but wrong
    convolution. `permute_weights` raises instead, and stage 2 relies on it."""
    from codegen.data_layout import permute_weights
    m = _ex12()
    d = stage2.derived(m)
    flat = [0.0] * (d["M"] * d["Crs"])
    permute_weights(flat, m, d["M"], d["C"], d["Rk"], d["Sk"],
                    d["rows"], d["n_chunk"])          # the real one is fine
    with pytest.raises(ValueError):
        permute_weights(flat, m, d["M"], d["C"], d["Rk"], d["Sk"],
                        d["rows"], d["n_chunk"] - 1)  # misses taps


# ── a workload that has never been built ───────────────────────────────────

@pytest.mark.slow
def test_a_second_workload_generates_self_consistent_data(tmp_path):
    """E7's workload: same MAC count and same 12x16 mesh as ex12, different
    shape. The golden cannot be checked against hardware -- nothing has run it
    -- so what is checked is that the mapping tiles the reduction exactly and
    that the bytes are the size the kernel will be told to read."""
    wl = {"M": 128, "C": 128, "P": 28, "Q": 28, "R": 3, "S": 3}
    m = parse("""
DRAM ----------> M: 8, C: 32
BRAM ----------> R: 3, Q: 28, P: 28
SACols --------> M: 16
SARows --------> S: 3, C: 4
""", wl)
    assert (m.rows, m.cols) == (12, 16)
    d = stage2.derived(m)
    assert d["n_chunk"] == 96 and d["n_mb"] == 8 and d["n_pass"] == 768
    assert (d["H"], d["W"]) == (30, 30) and d["Crs"] == 1152
    info = stage2.write_input_data(m, tmp_path, seed=1)
    assert info["dram_in"] == 128 * 30 * 30 * 4
    assert info["dram_w"] == 128 * 1152 * 4
    assert info["golden_out"] == 128 * 28 * 28 * 4
    for f in ("dram_in.bin", "dram_w.bin", "golden_out.bin"):
        assert (tmp_path / f).stat().st_size == info[f.split(".")[0]]
    # the same MAC count as ex12, which is what makes it a clean comparison
    assert m.workload["M"] * m.workload["C"] * 28 * 28 * 9 == 115_605_504


def test_golden_agrees_with_the_reference_dataflow_model_at_a_new_row_count():
    """Cross-check at E8's SIX-row shape, which no build has ever used.

    `stage2.golden` vectorises over (m, p, q) for speed; `dataflow_model.run`
    is the project's reference and walks the hardware's loop nest explicitly
    (mb, ch, position, column, row). They share `reduction_tap`, so agreement
    does not prove the tap decode -- but it does prove the vectorisation, which
    is the part that is mine. A direct convolution is the third opinion, and it
    shares nothing with either.

    Small analogue of 6x32: C=2, R=1, S=3 gives Crs = 6 = rows, so n_chunk = 1
    and the whole thing is 3,072 MACs -- cheap enough for the reference model's
    pure-Python loops, which would not finish on ex12's 115M.
    """
    wl = {"M": 32, "C": 2, "P": 4, "Q": 4, "R": 1, "S": 3}
    m = parse("""
DRAM ----------> Q: 4, P: 4
SACols --------> M: 32
SARows --------> S: 3, C: 2
""", wl)
    assert m.rows == 6 and m.cols == 32
    d = stage2.derived(m)
    assert d["n_chunk"] == 1 and d["n_mb"] == 1

    from codegen.data_layout import permute_weights
    from codegen.dataflow_model import run as dfrun

    rng = np.random.default_rng(7)
    inp = (stage2.IN_STEP * rng.integers(1, 9, size=(d["C"], d["H"], d["W"]))
           ).astype(np.float32)
    wf = (stage2.W_STEP * rng.integers(1, 9,
                                       size=(d["M"], d["C"], d["Rk"], d["Sk"]))
          ).astype(np.float32)
    wm_list = permute_weights(wf.reshape(-1).tolist(), m, d["M"], d["C"],
                              d["Rk"], d["Sk"], d["rows"], d["n_chunk"])
    wm = np.asarray(wm_list, dtype=np.float32).reshape(d["M"], d["Crs"])

    mine = stage2.golden(m, inp, wm).reshape(-1)

    ref = np.asarray(dfrun(m, inp.reshape(-1).tolist(), wm_list,
                           M=d["M"], Cc=d["C"], Rk=d["Rk"], Sk=d["Sk"],
                           P=d["P"], Q=d["Q"], H=d["H"], W=d["W"],
                           rows=d["rows"], cols=d["cols"],
                           n_chunk=d["n_chunk"], n_mb=d["n_mb"]),
                     dtype=np.float32)
    assert np.array_equal(mine, ref), "vectorisation disagrees with the reference"

    direct = np.zeros((d["M"], d["P"], d["Q"]), dtype=np.float32)
    for mm in range(d["M"]):
        for c in range(d["C"]):
            for r in range(d["Rk"]):
                for s_ in range(d["Sk"]):
                    direct[mm] += wf[mm, c, r, s_] * inp[c, r:r + d["P"],
                                                         s_:s_ + d["Q"]]
    assert np.array_equal(mine, direct.reshape(-1)), "not the same convolution"


# ── DRAM traffic and the E6 beat predictions ───────────────────────────────

def _ff_dram(txt):
    import re
    r = re.search(r"^DRAM:\s+(\d+) In_R, (\d+) W_R, (\d+) Our_R", txt, re.M)
    w = re.search(r"^\s+0 In_W, 0 W_W, (\d+) Out_W", txt, re.M)
    return {"In_R": int(r.group(1)), "W_R": int(r.group(2)),
            "Our_R": int(r.group(3)), "Out_W": int(w.group(1))}


@pytest.mark.parametrize("bundle", [
    "/scratch/dguarnizo/stage1/e7a",
    "/scratch/dguarnizo/stage1/e8_6x32",
    "/scratch/dguarnizo/e5/vgg_conv1_1",
])
def test_dram_traffic_matches_factorflows_own_mops_table(bundle):
    """Two independent models of the same quantity, agreeing exactly.

    `stage2.dram_traffic` derives the DRAM word counts from the hardware's loop
    structure; FactorFlow's "Final MOPs per memory level" comes from its own
    search over an architecture description. They share no code. Exact agreement
    on three workloads of different shape (12x16, 6x32, 9x8) is what licenses
    using either to predict the other -- and it is the software half of the I-3
    check that E6 completes on the card.
    """
    b = pathlib.Path(bundle)
    if not (b / "FF_output.txt").exists():
        pytest.skip(f"{bundle} absent")
    m = stage2.load_mapping(str(b))
    got = stage2.dram_traffic(m)
    want = _ff_dram((b / "FF_output.txt").read_text())
    for k in ("In_R", "W_R", "Out_W", "Our_R"):
        assert got[k] == want[k], (k, got[k], want[k])


def test_activation_traffic_falls_as_one_over_cols():
    """`rows` cancels out of In_R, so the mesh shape trades DRAM activation
    traffic against the drain's per-column cost. Pinned because that trade-off
    is the thing the mesh search resolves, and because only one side of it was
    priced before E4."""
    base = dict(EX12)
    tr = {}
    for rows, cols, mp in ((12, 16, "DRAM ----------> R: 3, C: 16, M: 4, Q: 56, P: 56\n"
                                    "SACols --------> M: 16\nSARows --------> S: 3, C: 4\n"),
                           (6, 32, "DRAM ----------> R: 3, C: 32, M: 2, Q: 56, P: 56\n"
                                   "SACols --------> M: 32\nSARows --------> S: 3, C: 2\n")):
        m = parse(mp, base)
        assert (m.rows, m.cols) == (rows, cols)
        tr[cols] = stage2.dram_traffic(m)["In_R"]
    # doubling the columns halves the activation traffic
    assert tr[16] == 2 * tr[32], tr
    # and the closed form holds
    crs = base["C"] * base["R"] * base["S"]
    assert tr[16] == base["M"] * crs * base["P"] * base["Q"] // 16


def test_the_beat_model_reproduces_the_MEASURED_counters():
    """E6, MEASURED on hacc-u55c-03 2026-10-17, three cycles, all bit-exact.

        ax_rd_beats 215,040    ax_w_beats 6,144    ax_wr_beats 12,544

    My first model predicted 150,528 / 3,072 / 200,704 -- all three wrong, and
    all three wrong by a CLEAN factor, which is what made them diagnostic:

      * writes: 200,704/16. The drain PACKS (`packed_writeback`, #90). I had
        taken "single-word transactions" from the AXI-sideband comment, which
        describes the hazard the cache bits fix, not the drain.
      * weights: 2x. `wt_pipeline` (#117) issues TWO ARs per column, which
        `gen_feeder_struct`'s own comment states plainly.
      * reads: one window per fetch group PER P-ROW, spanning Q+S-1 = 58 words,
        and 58 words at an arbitrary beat offset costs ceil(58/16)+1 = 5 beats.

    This test pins the measurement, not the model: if the formula is changed it
    must still land on these three integers.
    """
    m = parse("DRAM ----------> R: 3, C: 16, M: 4, Q: 56, P: 56\n"
              "SACols --------> M: 16\nSARows --------> S: 3, C: 4\n", dict(EX12))
    b = stage2.predicted_axi_beats(m)
    assert b["fetch_groups"] == 4 and b["rows_per_fetch"] == 3
    assert (b["ax_rd_beats"], b["ax_w_beats"], b["ax_wr_beats"]) == \
        (215_040, 6_144, 12_544), b
    assert b["span_words"] == 58 and b["beats_per_row"] == 5


def test_the_feeder_wastes_a_quarter_of_its_read_bandwidth_on_alignment():
    """MEASURED consequence of the above, and a target nothing had quantified.

    At ex12 the feeder MOVES 3,440,640 words to deliver 2,494,464 useful ones.
    Memory records the feeder as a limiter -- 6.46 words/cycle against the 12
    the mesh wants -- and this says **27.5% of what it does fetch is alignment
    waste**, invisible until there was a beat counter to see it.
    """
    m = parse("DRAM ----------> R: 3, C: 16, M: 4, Q: 56, P: 56\n"
              "SACols --------> M: 16\nSARows --------> S: 3, C: 4\n", dict(EX12))
    b = stage2.predicted_axi_beats(m)
    assert b["useful_words"] == 2_494_464
    assert b["moved_words"] == 3_440_640
    assert 0.72 < b["read_efficiency"] < 0.73


# ── every deploy's golden, checked against an INDEPENDENT convolution ──────

_DEPLOY_GOLDENS = [
    ("systolic_m16ax", None),                               # E6, ex12 12x16
    ("systolic_e7a", "/scratch/dguarnizo/stage1/e7a"),      # E7, 12x16
    ("systolic_e8_6x32", "/scratch/dguarnizo/stage1/e8_6x32"),   # E8, 6x32
    ("systolic_e8b_8x16", "/scratch/dguarnizo/stage1/e8b_8x16"),  # E8 fallback
    ("systolic_vgg11_9x8", "/scratch/dguarnizo/e5/vgg_conv1_1"),  # 9x8, not built
]


@pytest.mark.slow
@pytest.mark.parametrize("name,bundle", _DEPLOY_GOLDENS)
def test_a_deploys_golden_equals_a_direct_convolution(name, bundle):
    """The last correctness check available before the card.

    `stage2.golden` sums in the HARDWARE's order; a direct convolution sums in a
    different order and shares no code with it. The test vectors are quantised
    (inputs on a 0.25 grid, weights on 0.125) so every partial sum is exactly
    representable in float32 and the two MUST agree bit for bit. When they do, a
    byte mismatch on the board cannot be blamed on the golden -- which is the
    whole point of checking before a 4-8 h build is measured.

    Reconstructing `w_full` by inverting `reduction_tap` also proves the weight
    permutation is a BIJECTION: if two taps mapped to one slot the reconstruction
    would lose a weight and the convolution would not match.
    """
    d_ = DEPLOY / name
    if not (d_ / "input_data/golden_out.bin").exists():
        pytest.skip(f"{name} absent")
    if bundle is None:
        m = _ex12()
    else:
        if not pathlib.Path(bundle, "FF_output.txt").exists():
            pytest.skip(f"{bundle} absent")
        m = stage2.load_mapping(bundle)
    d = stage2.derived(m)
    from codegen.data_layout import reduction_tap

    inp = np.frombuffer((d_ / "input_data/dram_in.bin").read_bytes(),
                        dtype=np.float32).reshape(d["C"], d["H"], d["W"])
    wm = np.frombuffer((d_ / "input_data/dram_w.bin").read_bytes(),
                       dtype=np.float32).reshape(d["M"], d["Crs"])
    gold = np.frombuffer((d_ / "input_data/golden_out.bin").read_bytes(),
                         dtype=np.float32)
    assert stage2.check_exact(m)["exact"], "without exactness the orders may differ"

    wf = np.zeros((d["M"], d["C"], d["Rk"], d["Sk"]), dtype=np.float32)
    for ch in range(d["n_chunk"]):
        for r in range(d["rows"]):
            c_in, rk, s_ = reduction_tap(m, ch, r)
            wf[:, c_in, rk, s_] = wm[:, ch * d["rows"] + r]
    direct = np.zeros((d["M"], d["P"], d["Q"]), dtype=np.float32)
    for c in range(d["C"]):
        for r in range(d["Rk"]):
            for s_ in range(d["Sk"]):
                direct += (wf[:, c, r, s_].reshape(-1, 1, 1)
                           * inp[c, r:r + d["P"], s_:s_ + d["Q"]
                                 ].reshape(1, d["P"], d["Q"]))
    assert np.array_equal(direct.reshape(-1), gold), \
        f"{name}: golden disagrees with a direct convolution"
