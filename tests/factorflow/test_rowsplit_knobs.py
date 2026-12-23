"""FactorFlow's row-split target: the 2026-12-17 parameters and measured inputs.

    python -m pytest tests/factorflow/test_rowsplit_knobs.py

Integrated from the three measured 512-ch prototypes (/scratch/dguarnizo/polar_512, F267):
  wpath  the weight feeder's line law and OOC prices (wline 1/4/8/16/32), and line_count 1 (the
         line in registers, 0 RAMB36) as the point parameter wline_count {4, 1}
  blk    the grp's block control grp_ctrl {nested, nd}: W+3 -> W+1 cycles a block, -160 LUT a column
  padw   linear positions (linear {False, True}): no 7x7 grid padding; the measured pass head
         (cols + 1, not 2 x cols), the drain LUT at G = 8; weight double buffering not reachable
plus the afeed rate at K = 8 (the blk fixtures, +4.3%) and the link widths that were RUN.
What is pinned: each knob's default prices and builds every older point unchanged, each new value
is priced from its measurement, and legality refuses what was never generated and run.
"""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "FactorFlow"))
from targets.rowsplit import target as T  # noqa: E402

L = lambda t: dict(zip(("M", "C", "P", "Q", "R", "S"), t))   # noqa: E731
R1 = L((64, 64, 8, 8, 3, 3))
L64, L128, L512 = L((64, 64, 56, 56, 3, 3)), L((128, 128, 28, 28, 3, 3)), L((512, 512, 7, 7, 3, 3))
L7 = L((64, 64, 7, 7, 3, 3))
BASE = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2, p_w=1,
            stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0)


# ---------------------------------------------------------------- defaults: older points unchanged
@pytest.mark.parametrize("wl,kw", [(R1, {}), (L64, dict(stream_last=True)), (L64, dict(line=2, stream_last=True)),
                                   (L128, dict(stream_last=True))])
def test_a_point_without_the_new_parameters_is_the_default_point(wl, kw):
    p = dict(BASE, **kw)
    q = dict(p, **T.KNOB_DEFAULTS)
    assert T.predict(p, wl)["cycles"] == T.predict(q, wl)["cycles"]
    assert T.resources(p, wl) == T.resources(q, wl)
    assert T.key(p) == T.key(q) and "/nd" not in T.key(q)
    assert T.build_spec(p, wl, T.board("alveo-u55c")) == T.build_spec(q, wl, T.board("alveo-u55c"))
    assert all(k not in T.point_params(q) for k in T.KNOB_DEFAULTS)


def test_the_card_points_still_predict_their_card_cycles():
    """rso and s2n1 calibrate the stream tail: their prediction stays their card run."""
    assert T.predict(dict(BASE, stream_last=True), L64)["cycles"] == pytest.approx(336_400, abs=0.01)
    assert T.predict(dict(BASE, stream_last=True), L128)["cycles"] == pytest.approx(318_020, abs=0.01)


# ---------------------------------------------------------------- the compute stage's pass
def test_the_pass_head_is_one_cycle_a_column_plus_one_and_nd_two_more():
    """padw P5/P7 (grp module cosims): blocks x (W+3) + cols + 1; blk B17: nd blocks x (W+1) + cols + 3."""
    for cols in (2, 4, 8):
        c = T.core(dict(BASE, cols=cols), R1)
        assert c["grp_pass"] + c["c_wl"] == 4 * (16 + 3) + cols + 1
        n = T.core(dict(BASE, cols=cols, grp_ctrl="nd"), R1)
        assert n["grp_pass"] + n["c_wl"] == 4 * (16 + 1) + cols + 3


def test_nd_is_cheaper_by_its_measured_lut_and_only_on_2410():
    a, b = T.resources(BASE, L128), T.resources(dict(BASE, grp_ctrl="nd"), L128)
    assert a["lut"] - b["lut"] == pytest.approx(160 * 4 * 8, abs=1)
    assert T.legal(dict(BASE, grp_ctrl="nd", release="2026.11"), L128)
    assert T.legal(dict(BASE, grp_ctrl="bogus"), L128)
    assert T.params(L128)["grp_ctrl"] == list(T.GRP_CTRL_OFFERED)


def test_the_k8_afeed_rate_reproduces_the_blk_fixtures():
    """The nd fixtures of polar_512/blk are afeed-paced; the fitted K = 8 rate puts FF within 1.1% of
    every one, and K = 14 (56x56, 28x28) is the measured rate it always was."""
    base = dict(BASE, line=1, wline=4, p_w=2, grp_ctrl="nd", groups=2)
    for layer, shape, cyc in T.AFEED_K8_FIXTURES:
        wl = L(tuple(map(int, layer.split(","))))
        assert T.fixture_cycles(dict(base, **shape), wl, 21) == pytest.approx(cyc, rel=0.011)
    assert T.afeed_rate(14) == pytest.approx(T.AFEED_RATE_MEASURED[14], abs=1e-12)
    assert T.afeed_rate(8) == pytest.approx(T.AFEED_RATE_K8, abs=1e-12)
    old = T.AFEED_RATE_A + T.AFEED_RATE_B / 8
    assert 1.03 < T.AFEED_RATE_K8 / old < 1.05            # the "+4.5%" of blk/NOTE.md


# ---------------------------------------------------------------- the drain
def test_the_drain_price_is_the_fit_of_its_measurements():
    for body, rel in (("stream", 0.001), ("dump", 0.13)):      # dump: two measurement methods (in-kernel and alone)
        for g, w, v in T.DRAIN_LUT_POINTS[body]:
            assert T.shipped_drain_lut(g, w, body == "stream") == pytest.approx(v, rel=rel), (body, g, w)
    # what the builds synthesized to, adders included: s2n1, g8c4free, g4c8w8free and g4c8w16lean
    for p, wl, lut in ((dict(BASE, stream_last=True), L128, 9_444), (dict(BASE, groups=8, cols=4, stream_last=True), L128, 17_164),
                       (dict(BASE, block_W=8, grp_ctrl="nd"), L128, 5_394),
                       (dict(BASE, stream_last=True, grp_ctrl="nd", drain_body="lean"), L128, 4_334)):
        assert T.module_sizes(p, wl)["drain"][0] == pytest.approx(lut, rel=0.03)


# ---------------------------------------------------------------- the weight line cache
# The integration's composed fixtures (polar_integ/fx, FactorFlow pinned -> stage 2 -> Bambu 2024.10 ->
# Verilator, latency 21, every output exact): the pass FactorFlow prices against the span of a grp->drain
# link's writes / passes. g8 and l7n are drain-limited (their links full 33-37% of the run), l7w grp-bound.
FX_PASSES = [
    ("g8", L((128, 128, 8, 8, 3, 3)), dict(groups=8, cols=8, block_W=16, line=2, wline=16, masters_per_afeed=1,
     p_w=8, link_bits=128, grp_ctrl="nd", wline_count=1), (17_883 - 1_674) / 144),
    ("l7n", L((64, 128, 7, 7, 3, 3)), dict(groups=8, cols=8, block_W=10, line=1, wline=8, masters_per_afeed=1,
     p_w=8, link_bits=160, grp_ctrl="nd", linear=True, wline_count=1), (8_916 - 2_367) / 72),
    ("l7w", L7, dict(groups=4, cols=8, block_W=10, line=1, wline=8, masters_per_afeed=2, p_w=4,
     grp_ctrl="nd", linear=True, wline_count=1), (5_938 - 1_197) / 72),
]


@pytest.mark.parametrize("name,wl,kw,measured", FX_PASSES, ids=[x[0] for x in FX_PASSES])
def test_the_pass_reproduces_the_integration_fixtures(name, wl, kw, measured):
    p = dict(BASE, **kw)
    assert T.legal(p, wl) is None
    c = T.core(p, wl)
    assert c["pass_t"] == pytest.approx(measured, rel=0.005)
    assert (c["pass_t"] == c["drain_pass"]) == (name != "l7w")


def test_the_narrow_drain_word_period_by_tree_depth():
    assert T.drain_word_cycles(128, 8) == T.DRAIN_WORD_CYCLES_G8[128]
    assert T.drain_word_cycles(160, 6) == T.DRAIN_WORD_CYCLES_G8[160]      # depth 3 too
    assert T.drain_word_cycles(128, 4) == pytest.approx(T.DRAIN_WORD_CYCLES_G8[128] - 2.00)
    assert T.drain_word_cycles(128, 2) == T.drain_word_cycles(128, 4)      # never below depth 2
    assert T.drain_word_cycles(128, 16) == pytest.approx(T.DRAIN_WORD_CYCLES_G8[128] + 2.00)
    # 4 groups at 128 b, W 16: the drain's 4 words fit under the grp's block (c16n: grp-bound)
    c = T.core(dict(BASE, link_bits=128), L((64, 64, 16, 16, 3, 3)))
    assert c["drain_pass"] < c["grp_pass"] + c["c_wl"] == c["pass_t"]
    # wide links carry no drain term (never backpressured: r1nd, g64s, l7w probes)
    assert T.core(dict(BASE), R1)["drain_pass"] == 0.0


def test_line_count_one_is_free_of_bram_and_priced_from_its_ooc():
    p = dict(BASE, wline=16, p_w=8, groups=8)
    a, b = T.resources(p, L512), T.resources(dict(p, wline_count=1), L512)
    assert a["bram"] - b["bram"] == 8 * 16 * 8                     # 8 feeders x 16 slots x 8 RAMB36
    assert b["lut"] - a["lut"] == pytest.approx(T.WFEED_IN_KERNEL * 8 * (3_282 - 3_040), abs=1)
    assert T.predict(p, L512)["cycles"] == T.predict(dict(p, wline_count=1), L512)["cycles"]
    assert T.legal(dict(BASE, wline_count=1), L512)            # wline 1: nothing to size
    assert "wline_count" in T.evidence(dict(p, wline_count=1), L512)


def test_the_weight_line_law():
    """b = 3 + 2/NB + 2/wline (wline >= 2), wpath: lw4 at NB 8 is 3.75, lw16 3.375."""
    assert T.weight_beat_cycles(4, 8) == pytest.approx(3.75)
    assert T.weight_beat_cycles(16, 8) == pytest.approx(3.375)
    assert T.weight_beat_cycles(1, 8) == 2.0


# ---------------------------------------------------------------- linear positions
def test_linear_positions_are_offered_only_where_the_grid_is_padded():
    assert T.params(L7)["linear"] == [False, True] and T.params(L512)["linear"] == [False, True]
    assert T.params(L64)["linear"] == [False] and T.params(L128)["linear"] == [False]


@pytest.mark.parametrize("W,npos", [(50, 50), (10, 50), (52, 52), (26, 52), (16, 64), (8, 56)])
def test_linear_positions_round_to_even_then_to_whole_blocks(W, npos):
    p = dict(BASE, block_W=W, linear=True)
    assert T.positions(p, L7) == npos
    c = T.core(p, L7)
    assert c["n_pos"] == npos and c["afeed_k"] == 14 and c["nbo"] == -(-npos // 16)


def test_linear_removes_the_padding_cycles():
    pad = T.core(dict(BASE, grp_ctrl="nd"), L7)                    # 7x7 -> 8x8 grid, 4 blocks of 16
    lin = T.core(dict(BASE, grp_ctrl="nd", linear=True, block_W=50), L7)
    assert pad["n_pos"] == 64 and lin["n_pos"] == 50
    assert lin["grp_pass"] + lin["c_wl"] == 51 + 8 + 3
    assert lin["pass_t"] < pad["pass_t"]


def test_linear_legality():
    assert T.legal(dict(BASE, linear=True, block_W=50, stream_last=True), L7) is None   # one block a pass
    assert "one block" in T.legal(dict(BASE, linear=True, block_W=10, stream_last=True), L7)
    assert "2Q" in T.legal(dict(BASE, linear=True, block_W=16), L((64, 64, 9, 9, 3, 3)))
    assert T.legal(dict(BASE, linear=True, block_W=50, release="2026.11"), L7)


# ---------------------------------------------------------------- link widths: only what was run
@pytest.mark.parametrize("lb", [32, 64, 96, 256, 512])
def test_a_link_width_never_run_is_refused(lb):
    """Review 2026-12-17: legal() accepted any multiple of 32 dividing 32W."""
    assert "never in a composed fixture" in T.legal(dict(BASE, link_bits=lb), R1)


def test_each_width_only_with_the_layout_it_ran_with():
    assert T.legal(dict(BASE, link_bits=128), R1) is None
    assert T.legal(dict(BASE, link_bits=160, block_W=40), L((64, 64, 10, 8, 3, 3)))   # grid: never run
    assert T.legal(dict(BASE, link_bits=160, linear=True, block_W=50), L7) is None
    assert T.legal(dict(BASE, link_bits=160, linear=True, block_W=16), L7)            # 512 / 160 not whole
    assert T.params(L7)["link_bits"] == list(T.LINK_BITS)


def test_the_new_parameters_reach_the_key_and_the_point():
    p = dict(BASE, grp_ctrl="nd", linear=True, block_W=50, link_bits=160, wline=16, wline_count=1)
    assert T.key(p).endswith("/link160/nd/lin/lc1")
    q = T.point_params(p)
    assert (q["grp_ctrl"], q["linear"], q["wline_count"]) == ("nd", True, 1)
