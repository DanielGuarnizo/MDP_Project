"""What the row-split hardware costs (targets/rowsplit/cost.py): every term against the measurement it comes from, a
simulation or a synthesis of one module or of a small kernel. The whole designs are in test_results.py."""
import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
from targets.rowsplit import cost as K
from targets.rowsplit import floorplan
from targets.rowsplit import target as T
from targets.rowsplit.hardware import link_words, positions


def L(*dims):
    return dict(zip("MCPQRS", dims))


R1, L7 = L(64, 64, 8, 8, 3, 3), L(64, 64, 7, 7, 3, 3)
L64, L128, L512 = L(64, 64, 56, 56, 3, 3), L(128, 128, 28, 28, 3, 3), L(512, 512, 7, 7, 3, 3)
BASE = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2, p_w=1, stream_last=False,
            pe="vendor")
FLOW = dict(BASE, groups=8, cols=7, block_W=2, wline=8, p_w=8, wline_count=1, stream_last=True, grp_ctrl="flow", linear=True,
            drain_body="flow", grp_coalesce=True, grp_zero_reset=True, grp_lut_adders=9)


def core(p, wl):
    return K.core(p, wl, 100)


# ------------------------------------------------------------------ cycles: the compute group and the links
def test_a_pass_of_a_compute_group():
    """Module simulations: a block costs 3 cycles more than its positions (nd: 1), the pass's head a cycle a column and 1
    (nd: 3); every further word of a block 1; a chained block 2."""
    for cols in (2, 4, 8):
        p = dict(BASE, cols=cols)
        assert core(p, R1)["grp_pass"] == 4 * (16 + 3) + cols + 1
        assert core(dict(p, grp_ctrl="nd"), R1)["grp_pass"] == 4 * (16 + 1) + cols + 3
        assert core(dict(p, grp_ctrl="nd", grp_fuse_write=True), R1)["grp_pass"] == 4 * 16 + cols + 3
        assert core(dict(p, link_bits=128), R1)["grp_pass"] == 4 * (16 + 3 + 3) + cols + 1
        assert core(dict(p, grp_ctrl="nd", reduce="chain"), R1)["grp_pass"] == 4 * (16 + 1 + 2) + cols + 3
    # the position flow: nothing beside its positions but the drain's 4 output beats and the end of each of the 36 passes
    assert core(FLOW, L512)["grp_pass"] == 50 and core(FLOW, L512)["pass_t"] == pytest.approx(50 + (2 * 4 + 3) / 36)


# Small kernels simulated whole (Verilator, memory latency 21, every output exact): the span of a link's writes / passes
PASSES = [("128-bit links, 8 groups", L(128, 128, 8, 8, 3, 3), dict(groups=8, line=2, wline=16, masters_per_afeed=1, p_w=8, link_bits=128,
                                                                    grp_ctrl="nd", wline_count=1), (17_883 - 1_674) / 144),
          ("160-bit links, linear", L(64, 128, 7, 7, 3, 3), dict(groups=8, block_W=10, wline=8, masters_per_afeed=1, p_w=8, link_bits=160,
                                                                 grp_ctrl="nd", linear=True, wline_count=1), (8_916 - 2_367) / 72),
          ("whole links, linear", L7, dict(block_W=10, wline=8, p_w=4, grp_ctrl="nd", linear=True, wline_count=1), (5_938 - 1_197) / 72)]


@pytest.mark.parametrize("name, wl, change, measured", PASSES, ids=[x[0] for x in PASSES])
def test_the_pass_of_a_simulated_kernel(name, wl, change, measured):
    c = core({**BASE, **change}, wl)
    assert c["pass_t"] == pytest.approx(measured, rel=0.005) and (c["pass_t"] == c["drain_pass"]) == ("links, linear" not in name or "160" in name)


@pytest.mark.parametrize("k, rate", K.AFEED_RATE.items())
def test_the_feeders_rate_goes_through_its_measurements(k, rate):
    assert K.afeed_rate(k) == pytest.approx(rate, rel=1e-12)
    assert K.afeed_rate(2) > K.afeed_rate(4) > K.afeed_rate(8) > K.afeed_rate(14) > 1


@pytest.mark.parametrize("cols, W, measured", [(4, 16, 15_382), (4, 8, 15_382), (8, 16, 10_028)])
def test_kernels_that_the_activation_feeder_paces(cols, W, measured):
    p = dict(BASE, groups=2, cols=cols, block_W=W, wline=4, p_w=2, grp_ctrl="nd")
    assert K.simulated_cycles(p, L(16, 32, 16, 16, 3, 3), 21) == pytest.approx(measured, rel=0.011)


def test_linear_positions_remove_the_padding():
    grid, linear = core(dict(BASE, grp_ctrl="nd"), L7), core(dict(BASE, grp_ctrl="nd", linear=True, block_W=50), L7)
    assert (grid["n_pos"], linear["n_pos"]) == (64, 50) and linear["pass_t"] < grid["pass_t"]


# ------------------------------------------------------------------ cycles: the weight feeders
# The feeder simulated alone: steady cycles a beat by (beats a pass, beats of a request, latency of the memory)
FEEDER = {(8, 1, 21): 25.25, (8, 1, 43): 47.25, (8, 2, 21): 15.75, (8, 2, 43): 26.75, (8, 4, 21): 9.5, (8, 4, 43): 15.0,
          (8, 8, 21): 6.375, (8, 8, 43): 9.125, (8, 16, 21): 4.8125, (8, 16, 43): 6.1875, (8, 32, 21): 4.0312, (8, 32, 43): 4.7188,
          (8, 64, 21): 3.6406, (8, 64, 43): 3.9844, (16, 1, 21): 25.125, (16, 4, 21): 9.375, (16, 4, 43): 14.875, (16, 8, 43): 9.0,
          (16, 16, 21): 4.6875, (32, 4, 21): 9.3125, (32, 4, 43): 14.8125}


@pytest.mark.parametrize("beats, line, latency", FEEDER)
def test_the_weight_feeder_alone(beats, line, latency):
    """The simulation's memory at latency L answers a request in L + 2 of the model's cycles."""
    p = dict(BASE, groups=1, cols=beats, wline=line)
    assert K.weight_beat_cycles(p, latency + 2) == pytest.approx(FEEDER[beats, line, latency], abs=0.3 if line == 1 else 1e-3)


def test_the_weight_path_is_divided_among_the_feeders():
    one = core(BASE, R1)
    for n in (2, 4):
        c = core(dict(BASE, p_w=n), R1)
        assert c["n_w_own"] == pytest.approx(one["n_w_own"] / n) and (c["n_comp"], c["n_load"]) == (one["n_comp"], one["n_load"])


def test_the_weights_wait_for_a_load_longer_than_their_fifos():
    c = core(BASE, L64)
    assert c["n_w"] > c["n_w_own"] and c["n_main"] == c["n_comp"] + c["n_load"]                      # the passes bind
    c = core(dict(BASE, groups=1, cols=16), L(512, 512, 8, 8, 3, 3))
    assert c["n_main"] == pytest.approx(c["n_w_own"] + c["n_load"] - c["prefetch"])                  # the weights do


# ------------------------------------------------------------------ cycles: the drains
def test_a_drain_gets_the_adders_to_keep_up():
    assert core(BASE, L64)["drain_adders"] == 8
    c = core(dict(BASE, groups=72, cols=1), L128)
    assert c["drain_adders"] == -(-72 * 784 // (c["pass_t"] * K.DRAIN_ADDER_EFFICIENCY)) > 8
    assert core(dict(BASE, link_bits=128), L128)["drain_adders"] >= core(BASE, L128)["drain_adders"]


def test_the_lean_drain_takes_two_cycles_an_iteration():
    lean = dict(BASE, grp_ctrl="nd", drain_body="lean")
    for W, beat in ((8, 6), (16, 10), (10, 11)):
        c = core(dict(lean, block_W=W, linear=W == 10), L512 if W == 10 else L128)
        assert c["drain_pass"] == c["blocks"] * beat and c["drain_adders"] == 8
    # one word of 4 positions: an iteration a word, and the word's own read
    assert core(dict(lean, link_bits=128), L128)["drain_pass"] == 784 / 4 * 4
    assert core(dict(lean, reduce="chain"), L128)["drain_adders"] == 2


def test_the_narrow_words_of_a_drain_by_its_inputs():
    for bits, word in K.NARROW_DRAIN_WORD.items():
        got = [K.narrow_word_cycles(bits, n) for n in (2, 4, 6, 8, 16)]
        assert got == pytest.approx([word - 2, word - 2, word, word, word + 2])


def test_the_output_tail():
    """Written after the passes: every output beat of a column costs the same; during them: only what the last pass
    does not cover, once while the FIFOs hold a group's outputs and for every group beyond that."""
    after, during = K.predict(BASE, L128, 100), K.predict(dict(BASE, stream_last=True), L128, 100)
    assert after["n_tail"] == pytest.approx(16 * 8 * 49 * K.WRITE_CYCLES)
    assert during["n_tail"] == pytest.approx(16 * max(0, 8 * 49 * K.WRITE_CYCLES - during["pass_t"]))
    small = K.predict(dict(BASE, stream_last=True), R1, 100)
    assert small["n_tail"] == pytest.approx(max(0, 8 * 4 * K.WRITE_CYCLES - small["pass_t"]))
    chained = K.predict(dict(BASE, grp_ctrl="nd", reduce="chain"), R1, 100)
    assert chained["n_tail"] == pytest.approx(8 * 8 * 4 * K.WRITE_CYCLES + 20 + 2 * (19 + 12))


# ------------------------------------------------------------------ resources
def test_the_modules_against_their_synthesis():
    """Of whole kernels, adders included: (what differs from BASE, kind, LUTs, how close)."""
    nd = dict(grp_ctrl="nd")
    for change, kind, lut, near in (
            (dict(stream_last=True), "drain", 9_444, .03), (dict(groups=8, cols=4, stream_last=True), "drain", 17_164, .03),
            (dict(block_W=8, **nd), "drain", 5_394, .03), (dict(stream_last=True, drain_body="lean", **nd), "drain", 4_334, .03),
            ({}, "afeed", 6_225, .01), (dict(line=2), "afeed", 7_798, .01)):
        assert K.module_sizes({**BASE, **change}, L128)[kind][0] == pytest.approx(lut, rel=near), (kind, change)
    chained, plain = (K.module_sizes(dict(BASE, grp_ctrl="nd", reduce=r), R1) for r in ("chain", "drain"))
    assert chained["grpc"][0] - plain["grp"][0] == pytest.approx(8 * ((31_103 - 16_445) / 8 + 237))
    assert chained["grpc"][1] - plain["grp"][1] == 8 * 2
    assert K.module_sizes(FLOW, L512)["afeed"][:3] == (4_928, 0, 64)


def test_what_a_longer_pass_adds_to_the_flow():
    """The drain's sums wait in shift registers. Synthesised alone, a drain of 4 inputs at 25, 392 and 1,568 position pairs a pass
    (shift-register LUTs, registers). The group and its pacer stay the same."""
    p, wls = dict(FLOW, groups=4, p_w=4), (L512, L128, L64)
    drain = [K.module_sizes(p, wl)["drain"] for wl in wls]
    for i, srl, ff in ((1, 832, 2_453), (2, 3_136, 3_629)):
        assert drain[i][0] - drain[0][0] == srl - 64 and drain[i][1:3] == drain[0][1:3]
        assert drain[i][3] == pytest.approx(ff, rel=0.05)
    short, long = (K.module_sizes(p, wl)["grp"] for wl in (L512, L64))
    assert short == long


def test_the_weight_feeders_cache_costs_memory_or_registers():
    p = dict(BASE, wline=16, p_w=8, groups=8)
    a, b = (K.whole_device(dict(p, wline_count=n), L512) for n in (4, 1))
    assert a["bram"] - b["bram"] == 8 * 16 * 8 and core(p, L512)["n_w"] == core(dict(p, wline_count=1), L512)["n_w"]
    four, one = K.whole_device(dict(BASE, p_w=4), L128), K.whole_device(BASE, L128)
    assert four["lut"] - one["lut"] == pytest.approx(3 * (K.WFEED_LUT[1][0] + K.PLATFORM_LUT_PER_PORT + K.TOP_LUT_PER_PORT))
    assert (four["bundles"], four["bram"]) == (one["bundles"] + 3, one["bram"])


def test_narrow_links_take_less():
    a, b = (K.module_sizes(dict(BASE, link_bits=x), L128) for x in (0, 128))
    assert b["drain"][0] < a["drain"][0] and b["grp"][0] - a["grp"][0] == pytest.approx(8 * K.GRP_NARROW_LUT)
    assert K.fifo_lut(512) - K.fifo_lut(128) == pytest.approx(384 * 296 / 512)


def test_a_memory_takes_its_blocks():
    assert [K.bank_bram(n) for n in (1, 360, 900, 1_800, 2_048, 2_049, 5_000)] == [32, 32, 32, 32, 32, 64, 128]


# ------------------------------------------------------------------ the clock
def test_the_clock_follows_the_levels_of_the_adder_loop():
    nd = dict(BASE, grp_ctrl="nd")
    merged = dict(nd, grp_coalesce=True, grp_zero_reset=True, drain_body="lean")
    assert [K.mux_levels(p) for p in (nd, merged, FLOW)] == [{"group": 2, "drain": 3}, {"group": 1, "drain": 2}, {"group": 0, "drain": 0}]
    periods = [1000 / K.clock_of(p, L128) for p in (nd, merged, FLOW)]
    assert periods == pytest.approx([7.52 + 2 * 0.85 + 0.75, 7.52 + 0.85 + 0.75, 7.52 + 0.75])
    assert K.clock_of(dict(nd, pe="bambu"), L128) < K.clock_of(nd, L128)
    assert [K.asked_mhz(p, L128) for p in (nd, merged, FLOW)] == [90, 100, 110], "the step still reached if the law is wrong by its error"


def test_the_array_waits_for_the_outputs_its_ports_cannot_write_in_a_pass():
    """After every group of output channels but the last, which is in the tail anyway; nothing when the FIFOs hold them."""
    p = dict(FLOW, cols=8)
    c, group = K.core(p, L128, 100), 8 * 49 * K.WRITE_CYCLES
    assert group > c["pass_t"] > group / 2
    tails = [K.tail(dict(p, p_out=n), L128, c) for n in (1, 2)]
    assert tails[0] - tails[1] == pytest.approx((c["n_mb"] - 1) * (group - c["pass_t"]) + group / 2)
    small = dict(L128, P=14, Q=14)
    c = K.core(p, small, 100)
    assert K.tail(p, small, c) - K.tail(dict(p, p_out=2), small, c) == pytest.approx(8 * c["out_beats"] * K.WRITE_CYCLES / 2)


def test_an_output_port_costs_a_merge_a_writer_and_a_channel():
    p = dict(FLOW, cols=16)
    one, two = (K.whole_device(dict(p, p_out=n), L128) for n in (1, 2))
    assert two["bundles"] == one["bundles"] + 1 and (two["bram"], two["dsp"]) == (one["bram"], one["dsp"])
    assert two["lut"] - one["lut"] == pytest.approx(K.WRITER_LUT + K.fifo_lut(512) + K.PLATFORM_LUT_PER_PORT + K.TOP_LUT_PER_PORT)
    assert "do not divide" in T.legal(dict(p, cols=15, p_out=2), L128) and T.legal(dict(p, p_out=2), L128) is None


def test_every_port_of_the_input_feeder_has_its_own_cache():
    one, two = (K.module_sizes(dict(FLOW, line=4, masters_per_afeed=m), L128)["afeed"] for m in (1, 2))
    assert two[2] - one[2] == 4 * K.LINE_BRAM and two[0] > one[0] and two[3] > one[3]
    a, b = (K.module_sizes(dict(FLOW, line=1, masters_per_afeed=m), L128)["afeed"][2] for m in (1, 2))
    assert a == b, "a request of one beat keeps nothing"


def test_a_model_uses_nothing_but_the_structure():
    """The same point gives the same numbers, whatever was asked for before."""
    first = (K.predict(FLOW, L512, 110), K.resources(FLOW, L512), floorplan.place(FLOW, L512)["regions"])
    for p, wl in ((BASE, L64), (dict(BASE, stream_last=True), L128)):
        K.predict(p, wl, 100), K.resources(p, wl), floorplan.place(p, wl)
    floorplan._place.cache_clear()
    assert first == (K.predict(FLOW, L512, 110), K.resources(FLOW, L512), floorplan.place(FLOW, L512)["regions"])
