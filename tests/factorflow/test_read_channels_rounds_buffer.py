"""FactorFlow, read channels: the two optional fields the targets use (model.py).

`rounds` states the busiest port's blocking rounds instead of assuming an even,
whole-transaction share; `buffer_words` bounds how far a run-ahead channel can
fetch while a stalling channel holds the consumer. Checked by hand on a toy
level, independent of any target.
"""
import types

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
from model import readChannelsLatency


def level(in_reads, w_reads):
    lv = types.SimpleNamespace(in_reads=in_reads, w_reads=w_reads, out_reads=0,
                               read_bandwidth=1e9, temporal_iterations=1)
    lv.getDrain = lambda: 0
    return lv


ACT = {"name": "act", "operands": ["in"], "bandwidth": 1e9, "words_per_txn": 10, "ports": 2,
       "extra_latency": 5.0, "stalls_consumer": True}
WT = {"name": "wt", "operands": ["w"], "bandwidth": 1.0, "words_per_txn": 4, "ports": 1,
      "extra_latency": 5.0, "stalls_consumer": False}


def test_rounds_replace_the_even_share():
    lv = level(1000, 0)
    # even share: 1000/(10*2) = 50 rounds x 5 = 250 on top of compute 300
    assert readChannelsLatency(lv, [ACT], 1, 300) == 550
    # the busiest port does 70 rounds: 300 + 70 x 5
    assert readChannelsLatency(lv, [dict(ACT, rounds=70)], 1, 300) == 650
    # rounds are a total over the level, like its reads: per tile they are divided too
    assert readChannelsLatency(lv, [dict(ACT, rounds=70)], 2, 150) == 150 + 35 * 5


def test_unbounded_run_ahead_is_unchanged():
    lv = level(1000, 400)
    # weights 400 + 100 x 5 = 900 > activations 550: as before, without buffer_words
    assert readChannelsLatency(lv, [ACT, WT], 1, 300) == 900
    assert lv.read_channel_cycles == {"act": 550, "wt": 900}


def test_a_bounded_buffer_waits_out_the_stall_beyond_its_fill():
    lv = level(1000, 400)
    # weights alone 900 cycles for 400 words (2.25 a word); the stall is 250. A 40-word
    # buffer fills in 90 cycles, then the channel waits 160: 900 + 160 = 1,060
    assert readChannelsLatency(lv, [ACT, dict(WT, buffer_words=40)], 1, 300) == 1060
    # a buffer that holds more than the stall's worth never waits
    assert readChannelsLatency(lv, [ACT, dict(WT, buffer_words=400)], 1, 300) == 900
    # no stalling channel: nothing to wait for
    assert readChannelsLatency(lv, [dict(WT, buffer_words=1)], 1, 300) == 900


def test_the_consumer_still_works_after_the_last_words():
    lv = level(1000, 400)
    # 900 cycles for the weights, and the 70 of the step that starts then; the 40 words of the buffer still fill in 90
    assert readChannelsLatency(lv, [ACT, dict(WT, after_last=70)], 1, 300) == 970
    assert readChannelsLatency(lv, [ACT, dict(WT, after_last=70, buffer_words=40)], 1, 300) == 1060 + 70
    # a total over the level: per tile it is divided, too
    assert readChannelsLatency(lv, [dict(WT, after_last=70)], 2, 150) == 450 + 35


def test_bounded_buffer_hidden_behind_compute_plus_stall():
    lv = level(1000, 40)
    # weights 40 + 10 x 5 = 90; buffer 4 words fills in 9, waits 241: 331 < 300 + 250
    assert readChannelsLatency(lv, [ACT, dict(WT, buffer_words=4)], 1, 300) == 550
    assert lv.read_channel_cycles["wt"] == 90 + 250 - 9
