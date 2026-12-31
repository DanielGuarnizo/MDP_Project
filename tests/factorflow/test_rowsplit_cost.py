"""What the row-split hardware costs (targets/rowsplit/cost.py): every term against the measurement it comes from, a
simulation or a synthesis of one module or of a small kernel. The whole designs are in test_results.py."""
import itertools
import json
import pathlib

import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
from targets.rowsplit import cost as K
from targets.rowsplit import floorplan
from targets.rowsplit import flow as F
from targets.rowsplit import hardware as HW
from targets.rowsplit import target as T
from targets.rowsplit.hardware import link_words, positions
from tests.results.builds import weight_copies_lut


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
    assert K.simulated_cycles(p, L(16, 32, 16, 16, 3, 3), 21) == pytest.approx(measured, abs=240), "all but the start of the pipelines"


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


def test_a_writer_waits_for_its_loop_or_for_the_memory():
    """The writer simulated alone: cycles a beat by (beats an iteration, writes it leaves unconfirmed, the memory's latency)."""
    alone = {(8, 16, 0): 2.24, (8, 16, 30): 2.24, (8, 16, 40): 2.80, (8, 16, 46): 3.17, (8, 16, 60): 4.04, (8, 16, 100): 6.53,
             (4, 16, 30): 2.49, (4, 16, 46): 3.18, (2, 16, 40): 2.99, (2, 16, 60): 4.06, (1, 16, 46): 4.00,
             (8, 32, 57): 2.24, (8, 32, 100): 3.25}
    for (step, writes, latency), measured in alone.items():
        assert K.write_cycles(dict(write_outstanding=writes), 1024 + step % 8, latency) == pytest.approx(measured, rel=0.03)


def test_the_output_tail():
    """Written after the passes: every output beat of a column costs the same; during them: only what the last pass
    does not cover."""
    after, during = K.predict(BASE, L128, 100), K.predict(dict(BASE, stream_last=True), L128, 100)
    each = K.write_cycles(BASE, 16 * 8 * 49, after["t_write"])
    assert after["n_tail"] == pytest.approx(16 * 8 * 49 * each)
    assert during["n_tail"] == pytest.approx(max(0, 8 * 49 * each - during["pass_t"])), "the FIFOs hold what the other groups leave"
    chained = K.predict(dict(BASE, grp_ctrl="nd", reduce="chain"), R1, 100)
    assert chained["n_tail"] == pytest.approx(8 * 8 * 4 * each + 20 + 2 * (19 + 12))


# the flow's feeder with aligned memories, alone, 3,364 pixels: {(form, ports, beats of a request): (LUT, registers, block
# RAM, cycles of the load at a memory latency of 29)}
FLOW_FEEDER = {("copies", 1, 1): (1_741, 3_043, 114, 114_388), ("copies", 1, 4): (2_285, 7_185, 114, 41_221),
               ("copies", 1, 16): (4_117, 19_514, 114, 20_443), ("copies", 1, 32): (7_017, 35_945, 114, 16_994),
               ("copies", 2, 4): (2_922, 11_870, 114, 20_635), ("copies", 2, 16): (6_622, 36_528, 114, 10_252),
               ("parity", 1, 4): (4_344, 9_728, 57, 39_539), ("parity", 1, 16): (6_199, 22_057, 57, 18_761),
               ("parity", 2, 4): (4_883, 13_913, 57, 20_635), ("parity", 2, 16): (8_583, 38_571, 57, 10_252)}


@pytest.mark.parametrize("form, measured", FLOW_FEEDER.items(), ids=str)
def test_the_flows_feeder(form, measured):
    memory, ports, line = form
    p = dict(FLOW, groups=4, cols=8, wline=1, wline_count=4, p_w=1, masters_per_afeed=ports, line=line, afeed_memory=memory)
    lut, dsp, bram, ff = K.module_sizes(p, L64)["afeed"]
    assert (dsp, bram) == (0, measured[2]) and lut == pytest.approx(measured[0], rel=0.05) and ff == pytest.approx(measured[1], rel=0.03)
    load = K.core(p, L64, 29 / (K.ROUND_LATENCY_NS * 1e-3))["n_load"]
    assert load == pytest.approx(measured[3], rel=0.01), "the first word leaves some 60 cycles after the load"


# the feeders of the designs of L512, L64 and L128 for 1, 2 and 4 sets, routed alone: outputs: (LUT, registers)
FEEDER_OUTPUTS = {"copies": {1: (3_552, 11_250), 2: (3_561, 11_257), 4: (3_581, 11_263)},
                  "parity": {1: (9_817, 38_488), 2: (9_827, 38_495), 4: (10_864, 38_501)},
                  "parity, two ports": {1: (15_738, 71_435), 2: (15_748, 71_442), 4: (16_784, 71_448)}}


@pytest.mark.parametrize("form", FEEDER_OUTPUTS)
def test_a_feeder_for_several_sets(form):
    """An output more costs its control wires: the data is one register for all."""
    runs, memory = FEEDER_OUTPUTS[form], form.split(",")[0]
    p = dict(FLOW, cols=2, p_w=1, masters_per_afeed=1 + ("two" in form), line=8 if memory == "copies" else 32, afeed_memory=memory)
    one = K.module_sizes(p, L512)["afeed"]
    for sets, measured in runs.items():
        size = K.module_sizes(dict(p, m_groups=sets), L512)["afeed"]
        assert size[1:3] == one[1:3]
        assert size[0] - one[0] == pytest.approx(measured[0] - runs[1][0], abs=10)
        assert size[3] - one[3] == pytest.approx(measured[1] - runs[1][1], abs=5)


# with N pairs of positions on the columns, one port, requests of 32 beats, each synthesised alone: {(form, N,
# layer): (LUT, registers, block RAM)}
WIDE_FEEDER = {("parity", 2, "128"): (12_199, 39_460, 58), ("copies", 2, "128"): (7_957, 33_736, 114),
               ("copies", 4, "128"): (10_220, 33_875, 228)}


@pytest.mark.parametrize("form, measured", WIDE_FEEDER.items(), ids=str)
def test_the_feeder_of_several_pairs_a_word(form, measured):
    memory, N, layer = form
    p = dict(FLOW, groups=4, p_w=4, cols=16 // N, col_positions=N, masters_per_afeed=1, line=32, afeed_memory=memory)
    lut, _, bram, ff = K.module_sizes(p, {"64": L64, "128": L128}[layer])["afeed"]
    assert bram == measured[2] and lut == pytest.approx(measured[0], rel=0.02) and ff == pytest.approx(measured[1], rel=0.01)


def test_the_gap_after_a_row_makes_the_turn_of_a_word_smaller():
    """Four pairs a word, the ports in loaders of their own, routed alone: with every turn 17,067 LUTs, 12,893 registers and 116
    block RAM; with a gap after each row, which leaves 3 turns, 10,864, 12,732 and 116."""
    p = dict(FLOW, groups=4, p_w=4, cols=4, col_positions=4, masters_per_afeed=1, line=16, afeed_memory="parity", port_loaders=True)
    assert (HW.row_gap(p, L64), HW.turns(p, L64)) == (6, 3)
    lut, _, bram, ff = K.module_sizes(p, L64)["afeed"]
    assert bram == 116 and lut == pytest.approx(10_864, rel=0.02) and ff == pytest.approx(12_732, rel=0.05)
    assert K._afeed(p, 58 * 58, 8)[0] - 122 - 2_378 == pytest.approx(17_067, rel=0.02)
    assert HW.row_gap(dict(p, col_positions=2, cols=8), L64) == 0                    # 3 turns of 4 places save no level


# groups of 16 columns, 5-cycle units, synthesised alone: {(channels, pairs of positions, layer): (LUT, registers)}. The registers of
# the multipliers' operands apart: Vivado merges equal ones in some groups (11,296, 16,384 and 4,096 are left of 16,384), which isn't explained
GROUPS = {(16, 1, "128"): (86_060, 114_887 - 11_296), (8, 2, "128"): (84_534, 109_728 - 16_384), (4, 4, "64"): (83_635, 95_405 - 4_096)}


@pytest.mark.parametrize("shape, measured", GROUPS.items(), ids=str)
def test_a_group_whose_columns_share_weights(shape, measured):
    cols, N, layer = shape
    p = dict(FLOW, groups=4, p_w=4, cols=cols, col_positions=N, unit_cycles=5, grp_lut_adders=3)
    lut, dsp, _, ff = K.module_sizes(p, {"64": L64, "128": L128}[layer])["grp"]
    assert dsp == 896 and lut + weight_copies_lut(p) - K.PACER_LUT - K.fifo_lut(512) == pytest.approx(measured[0], rel=0.025)
    assert ff - K.PACER_FF - 16_384 == pytest.approx(measured[1], rel=0.015)


@pytest.mark.parametrize("change, wl, measured", [
    (dict(groups=4, cols=8, col_positions=2, p_w=1, unit_cycles=3, grp_lut_adders=3), L128, (79_715, 896)),
    (dict(groups=1, cols=10, m_groups=4, p_w=4, unit_cycles=5, grp_lut_adders=0), L512, (46_115, 620))], ids=str)
def test_a_group_without_copies_of_its_weights(change, wl, measured):
    """As it has been generated since 2026-12-29, synthesised alone: its units, and almost nothing beside them."""
    lut, dsp, _, _ = K.module_sizes(dict(FLOW, **change), wl)["grp"]
    assert dsp == measured[1] and lut - K.PACER_LUT - K.fifo_lut(512) == pytest.approx(measured[0], rel=0.02)


# ---- a pass that adds its products in one operation (src/generator/fused_sum.py), each module synthesised alone at 4.5 ns
FUSED = dict(FLOW, wline=1, wline_count=4, port_loaders=True, port_streams=True, fused_sum=True, unit_cycles=1, grp_lut_adders=0)
# {(channels, pairs of positions, lanes with a DSP less for two columns): (LUT, registers, DSP)}
FUSED_GROUPS = {(4, 1, 0): (8_818, 11_321, 96), (8, 1, 0): (16_448, 20_035, 192), (14, 1, 0): (26_797, 32_029, 336), (8, 1, 16): (28_457, 23_443, 128),
                (8, 2, 0): (31_559, 31_061, 384), (4, 4, 0): (33_671, 31_577, 384)}
# {(inputs, positions, bits of its output word, words that say if they count, sums in block RAM): (LUT, registers)}
FUSED_DRAINS = {(1, 50, 512, False, False): (778, 2_435), (2, 50, 64, False, False): (885, 1_279), (2, 50, 512, False, False): (907, 2_725),
                (4, 50, 512, False, False): (1_211, 3_284), (8, 50, 512, False, False): (1_821, 4_401), (16, 50, 512, False, False): (2_927, 6_634),
                (2, 1_568, 64, False, False): (2_415, 2_046), (4, 50, 64, True, False): (1_226, 1_876), (4, 50, 128, True, False): (1_226, 2_139),
                (4, 50, 512, True, False): (1_426, 2_901), (8, 50, 64, True, False): (1_812, 2_995), (4, 1_568, 64, True, False): (2_755, 2_732),
                (4, 50, 64, True, True): (1_135, 1_860), (4, 1_568, 64, True, True): (1_136, 1_861)}


@pytest.mark.parametrize("shape, measured", FUSED_GROUPS.items(), ids=str)
def test_a_group_that_adds_in_one_operation(shape, measured):
    """Its LUTs hold one function each (sums and choices of six inputs): the placer pairs none of them, where it pairs PAIRED_LUT of the
    others, so the law gives the kernel, whose total loses that share, so many more."""
    cols, N, lanes = shape
    p = dict(FUSED, groups=4, p_w=4, cols=cols, col_positions=N, fused_lut_lanes=lanes)
    lut, dsp, _, ff = K.module_sizes(p, L64)["grp"]
    assert dsp == measured[2] and (lut - K.PACER_LUT - K.fifo_lut(512)) * (1 - K.PAIRED_LUT) == pytest.approx(measured[0], rel=0.03)
    assert ff - K.PACER_FF == pytest.approx(measured[1], rel=0.03)


@pytest.mark.parametrize("shape, measured", FUSED_DRAINS.items(), ids=str)
def test_a_drain_that_rounds_once(shape, measured):
    inputs, n_pos, bits, marked, blocks = shape
    p = dict(FUSED, groups=inputs, port_loaders=marked, port_streams=marked, drains_per_word=512 // bits, drain_blocks=blocks)
    lut, ff = K._drain_lut(p, n_pos), K._drain_ff(p, n_pos)
    if marked:
        lut, ff = lut + K.DRAIN_VALID_LUT[0] + K.DRAIN_VALID_LUT[1] * (bits - 64), ff + K.DRAIN_VALID_FF[0] + K.DRAIN_VALID_FF[1] * (bits - 64)
    assert lut == pytest.approx(measured[0], rel=0.05, abs=60) and ff == pytest.approx(measured[1], rel=0.06, abs=95)


# ---- the ports as streams. The feeders with the rewrites of the flow: {(form, pairs of positions, ports, outputs, layer): (LUT, registers)}
STREAM_FEEDERS = {("copies", 1, 1, 1, "64"): (1_669, 2_945), ("copies", 1, 2, 1, "64"): (1_687, 3_465), ("copies", 1, 1, 3, "64"): (1_684, 2_955),
                  ("copies", 2, 1, 1, "64"): (1_365, 810), ("copies", 4, 1, 1, "128"): (2_647, 965), ("parity", 1, 1, 1, "64"): (2_692, 4_982),
                  ("parity", 2, 1, 1, "64"): (5_456, 4_886), ("parity", 4, 1, 1, "64"): (10_812, 9_156)}


@pytest.mark.parametrize("form, measured", STREAM_FEEDERS.items(), ids=str)
def test_a_feeder_whose_ports_are_streams(form, measured):
    memory, N, ports, sets, layer = form
    p = dict(FUSED, groups=4, p_w=4, cols=16 // N, col_positions=N, masters_per_afeed=ports, m_groups=sets, line=1, afeed_memory=memory)
    lut, _, _, ff = K.module_sizes(p, {"64": L64, "128": L128}[layer])["afeed"]
    assert lut == pytest.approx(measured[0], rel=0.02) and ff == pytest.approx(measured[1], rel=0.02)


# the merge that makes a memory word of the drains' words: {(drains, drains a word): (LUT, registers)}
STREAM_MERGES = {(8, 8): (867, 1_098), (16, 8): (1_671, 2_145), (22, 8): (1_589, 2_916), (16, 4): (2_198, 4_178)}


@pytest.mark.parametrize("shape, measured", STREAM_MERGES.items(), ids=str)
def test_the_merge_of_a_port_that_is_a_stream(shape, measured):
    cols, share = shape
    lut, dsp, bram, ff = K.module_sizes(dict(FUSED, groups=4, p_w=4, cols=cols, drains_per_word=share), L64)["merge"]
    assert (dsp, bram) == (0, 0) and lut == pytest.approx(measured[0], rel=0.03) and ff == pytest.approx(measured[1], rel=0.015)


# the feeder that deals a port's beats to its groups, with the module that asks for them: {(groups, columns): (LUT, registers)}
STREAM_WEIGHTS = {(2, 8): (901, 1_143), (2, 10): (668, 1_163), (4, 6): (1_223, 1_185), (4, 10): (1_303, 1_265), (4, 20): (1_553, 1_465), (8, 8): (2_481, 1_389)}
REQUESTS = 97, 106


@pytest.mark.parametrize("shape, measured", STREAM_WEIGHTS.items(), ids=str)
def test_a_weight_feeder_whose_port_is_a_stream(shape, measured):
    groups, cols = shape
    p = dict(FUSED, groups=groups, p_w=1, cols=cols, col_positions=1)
    lut, dsp, bram, ff = K.module_sizes(p, L128)["wfeed"]
    fifos = K.fifo_lut(K.REQUEST_BITS) + K.fifo_lut(512), 2 * K.FIFO_FF
    assert (dsp, bram) == (0, 0) and ff - fifos[1] == pytest.approx(measured[1] + REQUESTS[1], abs=8)
    assert lut - fifos[0] == pytest.approx(measured[0] + REQUESTS[0], abs=20 if shape != (2, 8) else 240)


# whole flow kernels after their synthesis: what differs from FLOW, the layer, (LUT, registers)
KERNELS = [(dict(cols=10, grp_lut_adders=3, line=8, wline=4, p_w=2, p_out=2), L128, (581_850, 388_232)),
           (dict(groups=4, cols=10, grp_lut_adders=6, line=8, wline=4, p_w=1, unit_cycles=3), L128, (303_695, 310_259)),
           (dict(groups=2, cols=7, m_groups=3, grp_lut_adders=9, line=8, wline=16, p_w=6, unit_cycles=5, port_loaders=True, link_registers=True,
                 afeed_memory="parity"), L512, (349_338, 548_463))]


@pytest.mark.parametrize("change, wl, measured", KERNELS, ids=str)
def test_whole_kernels_after_synthesis(change, wl, measured):
    p = dict(FLOW, masters_per_afeed=1, afeed_memory="copies", write_outstanding=32); p.update(change)
    d = K.whole_device(p, wl)
    copies = p["groups"] * p.get("m_groups", 1) * weight_copies_lut(p)
    assert d["lut"] / (1 - K.PAIRED_LUT) + copies - K.platform_lut(d["bundles"]) == pytest.approx(measured[0], rel=0.015)
    assert d["ff"] - K.PLATFORM_FF - K.PLATFORM_FF_PER_PORT * d["bundles"] == pytest.approx(measured[1], rel=0.02)


def test_the_memory_of_whole_words():
    assert [K.word_bram(n) for n in (324, 648, 1_024, 1_800, 3_364, 5_000)] == [14.5, 14.5, 14.5, 28.5, 57, 114]


# whole flow kernels simulated: columns and output ports, output channels, (read latency, write latency): cycles
KERNELS = {(13, 1, 52): {(21, 0): 39_388, (100, 0): 118_692, (29, 29): 42_325, (29, 57): 43_211, (29, 100): 44_931},
           (8, 2, 24): {(21, 0): 31_514, (100, 0): 66_796, (29, 29): 33_343, (29, 57): 33_371, (29, 100): 33_808}}


@pytest.mark.parametrize("shape, runs", KERNELS.items(), ids=str)
def test_flow_kernels_with_a_memory_that_confirms_writes_late(shape, runs):
    cols, ports, M = shape
    p = dict(FLOW, groups=2, cols=cols, line=4, wline=1, wline_count=4, masters_per_afeed=1, p_w=1, p_out=ports)
    wl = L(M, 32, 28, 28, 3, 3)
    for (read, write), measured in runs.items():
        c = dict(K.core(p, wl, read / (K.ROUND_LATENCY_NS * 1e-3)), t_write=write)
        assert c["n_main"] + K.tail(p, wl, c) + common.whole_first_pass(p, wl) == pytest.approx(measured, rel=0.026)


# the adders of a flow drain that src/bambu/pipeline_units.py gives registers inside, by the drain's inputs: compiled by Bambu
LATE_ADDERS = {2: 2, 4: 4, 6: 8, 8: 8, 12: 14, 16: 16, 18: 20, 24: 26, 32: 32, 36: 38}


def test_the_slow_levels_of_a_drains_tree():
    """The first level's adders, one an input (two positions), and the last two where a level with an odd number of sums
    carries one up to them. A kernel with 6 inputs is wrong in simulation if only the first level is counted."""
    for n, adders in LATE_ADDERS.items():
        assert F.slow_levels(n) == (1 if adders == n else 2) and adders - n in (0, 2)
        assert F.late(n, 5) == 10 + 4 * F.slow_levels(n) and F.late(n, 1) == 0
    assert F.slow_levels(1) == 0 and F.late(1, 5) == 10
    assert not [n for n in (3, 5, 7, 9, 14, 22) if F.slow_levels(n) is not None], "one adder of a level would be late, the others not"


# small kernels with sets of output channels, and with a split of its own: parameters, layer, the cycles in Verilator at a
# read latency of 21 and of 100
SETS_FLOW = dict(FLOW, p_w=1, afeed_memory="copies", grp_lut_adders=0)
SLOW = dict(unit_cycles=5, grp_lut_adders=3)
SETS = {"two sets": (dict(groups=2, cols=2, m_groups=2), (8, 64, 7, 7, 3, 3), 4_280, 12_099),
        "two sets, slow units": (dict(SLOW, groups=2, cols=2, m_groups=2, p_w=2, p_out=2), (7, 64, 7, 7, 3, 3), 4_304, 11_493),
        "three sets": (dict(SLOW, groups=4, cols=1, m_groups=3, p_w=4, masters_per_afeed=1, line=2, afeed_memory="parity"),
                       (6, 64, 6, 7, 3, 3), 2_060, 4_983),
        "six groups, slow units": (dict(SLOW, groups=6, cols=1, p_w=3), (2, 64, 7, 7, 3, 3), 3_116, 10_305),
        "two sets, chunks and columns of the kernel split": (dict(SLOW, groups=6, cols=2, m_groups=2, split="2x1x3", p_w=3, p_out=2),
                                                             (8, 64, 7, 7, 3, 3), 3_118, 10_307),
        "the rows split": (dict(groups=3, cols=2, split="1x3x1", p_w=3), (4, 48, 7, 7, 3, 3), 4_550, 15_294)}


@pytest.mark.parametrize("name", SETS)
def test_flow_kernels_with_sets_and_splits(name):
    q, dims, near, far = SETS[name]
    p, wl = {**SETS_FLOW, **q}, L(*dims)
    assert T.legal(p, wl) is None
    before = common.whole_first_pass(p, wl)
    assert T.simulated_cycles(p, wl, 21) + before == pytest.approx(near, rel=0.02)
    assert T.simulated_cycles(p, wl, 100) + before == pytest.approx(far, rel=0.02)


# whole kernels with N pairs of positions on the columns, simulated (Verilator, no registers at the ports): what differs from
# WIDE, the layer, {memory latency: cycles}
WIDE = dict(FLOW, groups=2, p_w=1, grp_lut_adders=3, unit_cycles=5, masters_per_afeed=1, afeed_memory="parity")
WIDE_KERNELS = [
    (dict(groups=4, cols=2, col_positions=2, masters_per_afeed=2, unit_cycles=1), L(4, 64, 7, 7, 3, 3), {21: 1_975, 100: 6_399}),
    (dict(groups=4, cols=2, col_positions=2, masters_per_afeed=2), L(4, 64, 7, 7, 3, 3), {21: 2_003, 100: 6_427}),
    (dict(cols=2, col_positions=2, line=32), L(4, 32, 14, 14, 3, 3), {21: 3_153, 100: 3_975}),
    (dict(cols=3, col_positions=2, line=8, afeed_memory="copies"), L(5, 32, 9, 8, 3, 3), {21: 1_596, 100: 2_838}),
    (dict(cols=4, col_positions=2, line=8, wline=64, p_w=2, p_out=2), L(8, 64, 7, 7, 3, 3), {21: 2_485, 100: 4_776})]


@pytest.mark.parametrize("change, wl, runs", WIDE_KERNELS, ids=str)
def test_kernels_whose_columns_share_the_positions(change, wl, runs):
    for latency, measured in runs.items():
        p = dict(WIDE, **change)
        assert T.simulated_cycles(p, wl, latency) + common.whole_first_pass(p, wl) == pytest.approx(measured, rel=0.013)


# ------------------------------------------------------------------ resources
# small kernels that add a pass's products in one operation, their ports streams, simulated (Verilator): the design of
# tests/generator/specs, {memory latency: cycles}
STREAMED_KERNELS = {"fused_streams_on_columns": {21: 2_223, 100: 2_381}, "fused_streams_for_two_sets": {21: 2_135, 100: 2_293}}


@pytest.mark.parametrize("name", STREAMED_KERNELS)
def test_kernels_whose_ports_are_streams(name):
    spec = json.loads((pathlib.Path(__file__).parents[1] / "generator" / "specs" / f"{name}.json").read_text())
    for latency, measured in STREAMED_KERNELS[name].items():
        assert T.simulated_cycles(spec["point"]["params"], spec["workload"], latency) == pytest.approx(measured, rel=0.015)


# and kernels whose groups and drains have one state: nothing waits between their passes, and what the model misses is a few cycles once
ONE_STATE_KERNELS = {"one_state_for_two_sets": {21: 844, 100: 1_002}, "one_state_in_a_single_pass": {21: 178, 100: 336}, "one_state_with_lut_lanes": {21: 1_125, 100: 1_283},
                     "one_state_with_two_drains_a_word": {21: 457, 100: 615}, "one_state_with_a_drain_a_word": {21: 181, 100: 339},
                     "one_state_ports_for_two_sets": {21: 384, 100: 542}, "one_state_ports_in_a_single_pass": {21: 150, 100: 308},
                     "one_state_ports_with_lut_lanes": {21: 1_090, 100: 1_248}, "one_state_ports_not_shared": {21: 931, 100: 1_089},
                     "one_state_ports_with_a_drain_a_word": {21: 161, 100: 319}, "one_state_ports_with_four_chunks": {21: 3_870, 100: 4_028}}


@pytest.mark.parametrize("name", ONE_STATE_KERNELS)
def test_kernels_of_one_state(name):
    spec = json.loads((pathlib.Path(__file__).parents[1] / "generator" / "specs" / f"{name}.json").read_text())
    for latency, measured in ONE_STATE_KERNELS[name].items():
        assert T.simulated_cycles(spec["point"]["params"], spec["workload"], latency) == pytest.approx(measured, abs=32)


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
    assert four["lut"] - one["lut"] == pytest.approx((1 - K.PAIRED_LUT) * 3 * (K.WFEED_LUT[1][0] + K.PLATFORM_LUT_PER_PORT + K.TOP_LUT_PER_PORT))
    assert (four["bundles"], four["bram"]) == (one["bundles"] + 3, one["bram"])


def test_narrow_links_take_less():
    a, b = (K.module_sizes(dict(BASE, link_bits=x), L128) for x in (0, 128))
    assert b["drain"][0] < a["drain"][0] and b["grp"][0] - a["grp"][0] == pytest.approx(8 * K.GRP_NARROW_LUT)
    assert K.fifo_lut(512) - K.fifo_lut(128) == pytest.approx(384 * 296 / 512)


def test_pixels_in_halves_take_fewer_registers_and_wires():
    """Half the registers on their links, and the groups of a feeder share those on the way; a feeder's words wait beside it in as many registers
    and LUTs as a word has bits. No cycle more."""
    p = dict(FLOW, groups=4, cols=8, m_groups=4, link_registers=True)
    whole, halves = (dict(p, narrow_pixels=x) for x in (False, True))
    a, b = (K.whole_device(x, L128) for x in (whole, halves))
    assert a["ff"] - b["ff"] == pytest.approx(16 * 1026 * 14 / 9 - 4 * 514 * K.link_registers(4) - 4 * (1024 + K.HALVES_FF))
    assert b["lut"] - a["lut"] == pytest.approx((1 - K.PAIRED_LUT) * 4 * (1024 + K.HALVES_LUT)) and b["bram"] == a["bram"]
    assert core(whole, L128) == core(halves, L128)
    assert floorplan.routing_of(floorplan.place(halves, L128))["wiring"] < floorplan.routing_of(floorplan.place(whole, L128))["wiring"]


@pytest.mark.parametrize("readers", [1, 2, 4])
def test_the_registers_on_the_way_are_those_of_every_place_of_the_ends(readers):
    places = [(w, *r) for w in range(3) for r in itertools.product(range(3), repeat=readers)]
    counted = [max(x) - min(x) + 1 if len(set(x)) > 1 else 0 for x in places]
    assert K.link_registers(readers) == pytest.approx(sum(counted) / len(places))


def test_a_group_that_asks_for_its_weights_has_no_pacer():
    """It saves the pacer and its FIFO for every group; the weights' port reads a pass of zeros more."""
    p = dict(FLOW, groups=4, cols=8, m_groups=4, port_loaders=True, port_streams=True, line=1, wline=1)
    paced, asks = (dict(p, weights_on_demand=x) for x in (False, True))
    a, b = (K.whole_device(x, L128) for x in (paced, asks))
    assert a["lut"] - b["lut"] == pytest.approx((1 - K.PAIRED_LUT) * 16 * (K.PACER_LUT + K.fifo_lut(512) - K.ASK_LUT))
    assert a["ff"] - b["ff"] == pytest.approx(16 * (K.PACER_FF - K.ASK_FF)) and b["bram"] == a["bram"]
    a, b = (core(x, L128) for x in (paced, asks))
    assert b["n_w_own"] - a["n_w_own"] == pytest.approx(a["n_w_own"] / a["n_pass"]) and b["n_comp"] == a["n_comp"]


def test_a_memory_takes_its_blocks():
    assert [K.bank_bram(n) for n in (1, 360, 900, 1_800, 2_048, 2_049, 5_000)] == [32, 32, 32, 32, 32, 64, 128]


# ------------------------------------------------------------------ the clock
def test_the_clock_follows_the_levels_of_the_adder_loop():
    nd = dict(BASE, grp_ctrl="nd")
    merged = dict(nd, grp_coalesce=True, grp_zero_reset=True, drain_body="lean")
    assert [K.mux_levels(p) for p in (nd, merged, FLOW)] == [{"group": 2, "drain": 3}, {"group": 1, "drain": 2}, {"group": 0, "drain": 0}]
    periods = [1000 / K.clock_of(p, L128) for p in (nd, merged, FLOW)]
    assert periods == pytest.approx([7.52 + 2 * 0.85 + 0.52, 7.52 + 0.85 + 0.52, 7.52 + 0.52])
    assert K.clock_of(dict(nd, pe="bambu"), L128) < K.clock_of(nd, L128)
    assert [K.asked_mhz(p, L128) for p in (nd, merged, FLOW)] == [100, 110, 120], "the card's step below the predicted clock"
    assert K.asked_mhz(dict(FLOW, slower=3), L128) == 105


# whole kernels of groups that add their products in one operation, routed without the shell: (columns of a group, one state): ns
FUSED_KERNELS = {(8, False): 3.423, (32, False): 3.813, (8, True): 3.272, (11, True): 3.400, (13, True): 3.292}
SHELL_NS = 0.10                # what the same kernels take more beside it: three complete builds, tests/results/README.md


def test_the_current_grows_with_the_macs_a_second():
    """From what the card draws with an idle kernel, the current grows with the MACs a second: twice the PEs at half the clock draw the same.
    A MAC costs least where all products are added in one operation, in a loop of one state."""
    p, twice = dict(FLOW, groups=4, p_w=4), dict(FLOW, groups=8, p_w=4)
    assert K.core_milliamps(0) == 12_200 and K.core_milliamps(20_000) == 32_200
    assert K.kernel_milliamps(twice, 100) == pytest.approx(K.kernel_milliamps(p, 200)) == pytest.approx(102 * 4 * 7 * 16 * 200 / 850)
    assert K.kernel_milliamps(p, 200) > K.kernel_milliamps({**p, "fused_sum": True}, 200) > K.kernel_milliamps({**p, "fused_sum": True, "one_state": True}, 200)
    mhz = K.asked_mhz(p, L64)
    assert K.whole_device(p, L64)["milliamps"] == K.core_milliamps(K.kernel_milliamps(p, mhz))


def test_the_clock_of_kernels_that_add_their_products_in_one_operation():
    for (cols, one), ns in FUSED_KERNELS.items():
        p = dict(FUSED, cols=cols, one_state=one, link_registers=True)
        assert 1000 / K.clock_of(p, L128) == pytest.approx(ns + SHELL_NS, rel=0.025), (cols, one)


def test_drains_that_share_a_memory_word_send_parts_of_it():
    """The same outputs over links of 512/n bits: no drain fills a whole word, and the merge only places the parts."""
    n_pos, cols = 50, 21
    p = {n: dict(FLOW, cols=cols, drains_per_word=n) for n in (1, 2, 4, 8)}
    assert {n: HW.output_words(p[n], n_pos) for n in p} == {1: (512, 4, 21), 2: (256, 7, 11), 4: (128, 13, 6), 8: (64, 25, 3)}
    sizes = {n: K.module_sizes(p[n], L128) for n in p}
    # placed and routed alone with 21 drains: 10,884, 10,857, 5,471 and 2,777 registers
    assert [sizes[n]["merge"][3] for n in p] == pytest.approx([10_884, 10_857, 5_471, 2_777], rel=0.06)
    # a drain, against one that fills whole words: 512, 768 and 896 registers less
    assert [sizes[1]["drain"][3] - sizes[n]["drain"][3] for n in p] == [0, 512, 768, 896]
    lut = [K.resources(p[n], L128)["lut"] for n in p]
    assert lut == sorted(lut, reverse=True) and len(set(lut)) == 4


def test_the_array_waits_for_the_outputs_its_ports_cannot_write():
    """After every group of output channels but the last, whose writes are in the tail anyway: for what the FIFOs can't hold
    beyond the last pass, or because the port needs longer for a group than its passes take."""
    p = dict(FLOW, cols=32, write_outstanding=16)
    c = K.core(p, L128, 100)
    each = K.write_cycles(p, 128 * 49, c["t_write"])
    group, held = 32 * 49 * each, 32 * 32 * each
    assert group - held > c["pass_t"] and group < c["ppg"] * c["pass_t"]
    tails = [K.tail(dict(p, p_out=n), L128, c) for n in (1, 4)]
    last = c["pass_t"] + K.drain_cycles(p, c["n_col"], 1) - c["drain_pass"]             # all the writes of a group are in its last pass
    assert tails[0] - tails[1] == pytest.approx((c["n_mb"] - 1) * (group - held - last) + 3 / 4 * group)
    crowded = dict(c, ppg=1)
    assert K.tail(p, L128, crowded) - K.tail(p, L128, c) == pytest.approx((c["n_mb"] - 1) * (held + last - c["pass_t"])), \
        "the port writes without a pause"
    assert K.tail(dict(p, write_outstanding=32), L128, c) < tails[0]


def test_an_output_port_costs_a_merge_a_writer_and_a_channel():
    p = dict(FLOW, cols=16)
    one, two = (K.whole_device(dict(p, p_out=n), L128) for n in (1, 2))
    assert two["bundles"] == one["bundles"] + 1 and (two["bram"], two["dsp"]) == (one["bram"], one["dsp"])
    assert two["lut"] - one["lut"] == pytest.approx((1 - K.PAIRED_LUT) * (K.WRITER_LUT + K.fifo_lut(512) + K.PLATFORM_LUT_PER_PORT + K.TOP_LUT_PER_PORT))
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
