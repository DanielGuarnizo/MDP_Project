"""Stage 1, the row-split pipe template (rsp80 / rsn / rsl) against what was built and run.

Fit points (two constants: the memory round latency and the tail per output beat), one
session (cert_rs_1106_1810, hacc-u55c-03):
  rsp80  8c4s/W16/line1/wline1  352,112 cycles (4.4014 ms x 80 MHz)
  rsl    8c4s/W16/line2/wline1  335,370 cycles (4.7910 ms x 70 MHz: it routed at 13.468 ns)
rsl had been predicted at 321,304 cycles (4.016 ms at 80 MHz) by the one-point model, which
put the whole overhead on the loader: at 70 MHz that model said 4.576 ms, the card 4.791.
Reproduced without fitting:
  rsn    same RTL as rsp80 but the FIFO output mux: 353,056 cycles, routed LUT 511,627,
         BRAM 582, DSP 2,116
Held out, pinned here BEFORE its board run:
  s2rs   stage2 layer, 8c4s/W16/line4/wline4: 307,348 cycles = 3.842 ms at 80 MHz
"""
import pytest

from .common import LAYERS, ff_map

RSP80_CARD_CYCLES = 352_112
RSN_CARD_CYCLES = 353_056
RSL_CARD_CYCLES_70MHZ = 335_370
S2RS_PREDICTION = 307_348


def cfg(rowsplit, board, layer, cols=8, stages=4, block=16, line=1, wline=1):
    configs, excluded = rowsplit.legal_configs(LAYERS[layer], "fp32", board)
    return next(c for c in configs
                if (c.cols, c.stages, c.block, c.line, c.wline) == (cols, stages, block, line, wline))


def card(rowsplit, board, layer, c):
    _, rec = ff_map(rowsplit, board, LAYERS[layer], c)
    return rec, rec["latency"] + rowsplit.fixed_cycles(c, LAYERS[layer], board)


def test_rsp80_is_reproduced(rowsplit, board):
    _, cycles = card(rowsplit, board, "stage1", cfg(rowsplit, board, "stage1"))
    assert abs(cycles / RSP80_CARD_CYCLES - 1) < 1e-4
    assert round(cycles / rowsplit.clock_mhz() / 1e3, 3) == 4.401


def test_rsl_at_its_70_mhz_is_reproduced(rowsplit, board, monkeypatch):
    """The second fit point: rsl ran at 70 MHz (latency fixed in ns, XRT fixed in us)."""
    monkeypatch.setattr(type(rowsplit), "CLOCK_MHZ", 70.0)
    _, cycles = card(rowsplit, board, "stage1", cfg(rowsplit, board, "stage1", line=2))
    assert abs(cycles / RSL_CARD_CYCLES_70MHZ - 1) < 1e-4


def test_rsn_is_within_half_a_percent(rowsplit, board):
    """rsn changed no cycle, so the fit must hold for it as measured (run-to-run spread)."""
    _, cycles = card(rowsplit, board, "stage1", cfg(rowsplit, board, "stage1"))
    assert abs(cycles / RSN_CARD_CYCLES - 1) < 0.005


def test_s2rs_prediction_is_pinned(rowsplit, board):
    _, cycles = card(rowsplit, board, "stage2", cfg(rowsplit, board, "stage2", line=4, wline=4))
    assert round(cycles) == S2RS_PREDICTION


def test_dram_traffic_is_the_hardware_s(rowsplit, board):
    """The input is loaded ONCE into the afeeds' buffers; every weight once; every output once."""
    rec, _ = card(rowsplit, board, "stage1", cfg(rowsplit, board, "stage1"))
    dram = rec["levels"][0]
    assert (dram["reads"]["in"], dram["reads"]["w"], dram["writes"]["out"]) == \
        (58 * 58 * 64, 36_864, 200_704)


def test_resources_reproduce_rsn_and_rsl(rowsplit, board):
    rsn = rowsplit.resources(cfg(rowsplit, board, "stage1"), LAYERS["stage1"], board)["need"]
    assert (rsn["bram"], rsn["dsp"]) == (582, 2_116)
    assert abs(rsn["lut"] / 511_627 - 1) < 0.01
    rsl = rowsplit.resources(cfg(rowsplit, board, "stage1", line=2), LAYERS["stage1"], board)["need"]
    assert rsl["bram"] == 710                      # rsl placed: 710
    assert abs(rsl["lut"] / 514_545 - 1) < 0.01    # rsl placed: 514,545


def test_the_loop_nest_is_the_generator_s(rowsplit, board):
    c = cfg(rowsplit, board, "stage2", block=56, line=2, wline=4)
    rec, _ = card(rowsplit, board, "stage2", c)
    f = {lv["name"]: dict(lv.get("factors", {})) for lv in rec["levels"]}
    assert f["DRAM"] == {"M": 16} and f["ABuf"] == {"C": 2, "R": 3, "S": 3}
    assert f["Acc"] == {"P": 28, "Q": 28}
    assert f["SACols"] == {"M": 8} and f["SARows"] == {"C": 64}
    assert rowsplit.check_structure(f, c, LAYERS["stage2"]) == []
    for level, bad in (("SACols", {"M": 4}), ("ABuf", {"R": 3, "S": 3}), ("Acc", {"P": 28})):
        assert rowsplit.check_structure({**f, level: bad}, c, LAYERS["stage2"]), level


def test_stage2_weight_feeder_margin(rowsplit, board):
    """288 passes x 32 weight beats. With the card's measured round (263.5 ns) a single-beat
    feeder needs ~213K cycles (2.00 cycles a beat over the round, priced like the loader's
    round: the composed fixture's R1), under the ~273K of compute: it does NOT bind, with ~22%
    to spare (the one-point model, at 41.7 cycles a round, said it bound). A 4-beat cache
    cuts it to ~82K."""
    rec, _ = card(rowsplit, board, "stage2", cfg(rowsplit, board, "stage2"))
    ch = rec["levels"][0]["read_channel_cycles"]
    assert 0.75 < ch["weights"] / 272_736 < 0.85
    rec4, _ = card(rowsplit, board, "stage2", cfg(rowsplit, board, "stage2", wline=4))
    assert rec4["levels"][0]["read_channel_cycles"]["weights"] < 0.4 * ch["weights"]


def test_stage4_is_refused_with_its_reason(rowsplit, board):
    configs, excluded = rowsplit.legal_configs(LAYERS["stage4"], "fp32", board)
    assert configs == [] and any("P*Q = 49" in r for r in excluded)


def test_every_extrapolation_is_named(rowsplit, board):
    c = cfg(rowsplit, board, "stage2", block=56, line=2, wline=4)
    text = " ".join(c.extrapolations)
    assert "W=56" in text and "line-2" in text and "weight cache line 4" in text
    assert cfg(rowsplit, board, "stage1").extrapolations == []
