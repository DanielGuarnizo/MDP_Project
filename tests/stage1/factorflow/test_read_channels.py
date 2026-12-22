"""FactorFlow, model extension used by stage 1: per-operand read channels (model.py).

A toy two-operand stream checked against the formula by hand, so the extension
is verified on its own and not only through the calibration.
"""
import types

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
from model import readChannelsLatency


def level(in_reads, w_reads, read_bandwidth=1e9):
    lv = types.SimpleNamespace(in_reads=in_reads, w_reads=w_reads, out_reads=0,
                               read_bandwidth=read_bandwidth, temporal_iterations=1)
    lv.getDrain = lambda: 0
    return lv


CH_IN = {"name": "act", "operands": ["in"], "bandwidth": 10.0, "words_per_txn": 10,
         "ports": 2, "extra_latency": 5.0, "stalls_consumer": True}
CH_W = {"name": "wt", "operands": ["w"], "bandwidth": 1.0, "words_per_txn": 4,
        "ports": 1, "extra_latency": 5.0, "stalls_consumer": False}


def test_stalling_channel_adds_its_waiting_to_compute():
    lv = level(1000, 0)
    # transfer 1000/10 = 100 < compute 300, so 300 + (1000/(10*2)) * 5 = 550
    assert readChannelsLatency(lv, [CH_IN], 1, 300) == 550
    assert lv.read_channel_cycles == {"act": 550}


def test_run_ahead_channel_binds_only_when_slowest():
    lv = level(1000, 100)
    # weights: 100/1 + (100/4) * 5 = 225 < activations 550 -> hidden
    assert readChannelsLatency(lv, [CH_IN, CH_W], 1, 300) == 550
    lv = level(1000, 400)
    # weights: 400 + 100 * 5 = 900 > 550 -> the weights bind
    assert readChannelsLatency(lv, [CH_IN, CH_W], 1, 300) == 900


def test_operands_without_a_channel_keep_the_shared_bandwidth():
    lv = level(1000, 500, read_bandwidth=1.0)
    # only `in` has a channel; 500 weight words at 1 word/cycle = 500 < 550
    assert readChannelsLatency(lv, [CH_IN], 1, 300) == 550
    lv = level(1000, 800, read_bandwidth=1.0)
    assert readChannelsLatency(lv, [CH_IN], 1, 300) == 800
