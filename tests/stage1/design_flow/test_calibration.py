"""Stage 1, latency: FactorFlow on the template's architecture against the card.

Calibration points (the model's one fitted constant comes from D and B):
  D  fp32, uncached          1,232,335 / 1,256,780 / 1,263,225 cycles at 65 / 70 / 75 MHz
  B  fp32, 8-beat cache      470,640 cycles at 60 MHz
Held out:
  i8c32ww8  int8, uncached   534,400 cycles at 100 MHz (5.344 ms)
  A  fp32, 16-beat cache     pinned at 402,194 before its board run; it then ran at
                             7.639 ms with the clock patched to 60 MHz (458,340 cycles,
                             +14.0%) -- and 7.683 ms at 55 MHz, so if the patch did not
                             apply the cycles are 420,145 (+4.5%). EITHER WAY OUTSIDE the
                             3.1% the fitted designs reach (engineering log F220).
"""
import dataclasses

import pytest

from .common import S1, WORKLOADS, config_for, ff_map

BOARD_CYCLES = {
    ("fp32", 1): [1_232_335, 1_256_780, 1_263_225],
    ("fp32", 8): [470_640],
    ("int8", 1): [534_400],
}
A_PREDICTION = 402_194


def ff(template, board, prec, line, rows=16, cols=32, wl="medium"):
    c = config_for(template, board, WORKLOADS[wl], prec, rows, cols, line)
    return ff_map(template, board, WORKLOADS[wl], c)


@pytest.mark.parametrize("key", sorted(BOARD_CYCLES))
def test_latency_matches_the_card(template, board, key):
    _, rec = ff(template, board, *key)
    for measured in BOARD_CYCLES[key]:
        assert abs(rec["latency"] / measured - 1) <= S1.MODEL_ERROR, (rec["latency"], measured)


def test_design_A_prediction_is_pinned(template, board):
    _, rec = ff(template, board, "fp32", 16)
    assert round(rec["latency"]) == A_PREDICTION


def test_dram_traffic_is_the_hardware_s(template, board):
    """Host-expanded stream: n_pass x n_pos x rows activation words, each weight
    once, each output once -- exactly what the feeders and the writer move."""
    _, rec = ff(template, board, "fp32", 8)
    dram = rec["levels"][0]
    assert (dram["reads"]["in"], dram["reads"]["w"], dram["writes"]["out"]) == \
        (3_612_672, 36_864, 200_704)


def test_memory_round_trips_are_what_separates_the_card_from_cosim(template, board):
    """Same configuration on a board whose round trip costs no more than cosim's:
    FactorFlow drops to the co-simulated feeder floor."""
    cosim_board = dataclasses.replace(board, txn_latency=template.COSIM_TXN_LATENCY)
    c = config_for(template, cosim_board, WORKLOADS["medium"], "fp32", 16, 32, 8)
    _, rec = ff_map(template, cosim_board, WORKLOADS["medium"], c)
    assert round(rec["latency"]) == 349_274          # afeed cosim, line 8


def test_design_A_held_out_miss_is_recorded(template, board):
    """The one fp32 held-out point missed: 402,194 predicted against 420,145 (55 MHz)
    to 458,340 (60 MHz) measured. Kept as a test so the miss cannot be forgotten
    while the README quotes the fitted designs' 3.1%."""
    _, rec = ff(template, board, "fp32", 16)
    low, high = 7.683e-3 * 55e6, 7.639e-3 * 60e6
    assert rec["latency"] < low and (low / rec["latency"] - 1) > S1.MODEL_ERROR
    assert round(high / rec["latency"] - 1, 2) == 0.14
