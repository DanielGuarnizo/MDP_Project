"""The simulation's layer (target.check_layer): the same accelerator, on a layer small enough to simulate."""
import json
import re

import pytest

from . import common  # noqa: F401  (puts FactorFlow on sys.path)
import design_space as D
from targets.rowsplit import target as T
from targets.rowsplit.cost import core

BOARD = T.board("alveo-u55c")
V = dict(precision="fp32", pe="vendor", grp_coalesce=True, grp_zero_reset=True)
ND = dict(V, grp_ctrl="nd")
FLOW = dict(V, groups=8, cols=7, block_W=2, line=1, wline=8, masters_per_afeed=1, p_w=8, stream_last=True, grp_ctrl="flow",
            drain_body="flow", linear=True, wline_count=1, grp_lut_adders=9)
CASES = {
    "64": ((64, 64, 56, 56, 3, 3), dict(ND, groups=4, cols=8, block_W=16, line=2, wline=1, masters_per_afeed=2, p_w=1, stream_last=True, drain_body="lean")),
    "128": ((128, 128, 28, 28, 3, 3), dict(ND, groups=8, cols=7, block_W=8, line=2, wline=4, masters_per_afeed=1, p_w=1, stream_last=True, drain_body="lean", wline_count=1)),
    "128 two chunks": ((128, 128, 28, 28, 3, 3), dict(ND, groups=4, cols=8, block_W=8, line=1, wline=4, masters_per_afeed=2, p_w=1, stream_last=False, wline_count=1)),
    "512 flow": ((512, 512, 7, 7, 3, 3), FLOW),
    "128 flow": ((128, 128, 28, 28, 3, 3), dict(FLOW, groups=4, cols=10, line=4, wline=4, p_w=1)),
    "512 chain": ((512, 512, 7, 7, 3, 3), dict(ND, groups=4, cols=8, block_W=16, line=1, wline=8, masters_per_afeed=2, p_w=2, stream_last=False, reduce="chain")),
    "512 two sets, eight chunks": ((512, 512, 7, 7, 3, 3), dict(FLOW, groups=4, cols=9, m_groups=2, line=16, wline=32, afeed_memory="copies",
                                                                unit_cycles=5)),
    "128 another split": ((128, 128, 28, 28, 3, 3), dict(FLOW, groups=6, cols=4, m_groups=2, split="2x1x3", p_w=4, p_out=2)),
    "taps split": ((48, 32, 30, 20, 3, 3), dict(ND, groups=6, cols=8, block_W=8, line=1, wline=1, masters_per_afeed=2, p_w=1, stream_last=False)),
}
# What a spec says about the LAYER: its size, how often each loop runs, the host's data and the prediction. Everything else is
# the accelerator and must not differ.
OF_THE_LAYER = re.compile(
    r"^\.(workload|schedule|host_buffers|predicted|index_map|mapping)\b"
    r"|^\.modules\[\]\.(instances|variants)\[\]\.(chunks|pairs|local_pairs)"
    r"|^\.modules\[\]\.params\.(P|H|n_mb|n_pos|n_pass|passes_per_group|chunks_per_group|buffer_words|raw_beats_per_master|stream_words"
    r"|linear_positions|segments|remainder_positions|blocks_per_pass|flush_pairs|accumulator_words|output_beats_per_group|beats"
    r"|lead_words|leading_words|skip_beats|words_per_pass)$"
    r"|^\.array\.rows_split$")


def differences(a, b, p=""):
    if isinstance(a, dict) and isinstance(b, dict):
        return {x for k in {*a, *b} for x in (differences(a[k], b[k], f"{p}.{k}") if k in a and k in b else {f"{p}.{k}"})}
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return {x for u, v in zip(a, b) for x in differences(u, v, p + "[]")}
    return set() if a == b else {p}


@pytest.mark.parametrize("name", CASES)
def test_the_check_layer_is_the_same_accelerator(name):
    dims, p = CASES[name]
    wl = D.parse_layer(dict(zip("MCPQRS", dims)))
    assert T.legal(p, wl) is None
    small, rule = T.check_layer(p, wl)
    assert T.legal(p, small) is None and "smallest layer" in rule
    assert all(small[k] <= wl[k] for k in wl) and all(small[k] == wl[k] for k in "QRS")
    a, b = (json.loads(json.dumps(T.spec(p, w, BOARD, chosen_for=wl))) for w in (wl, small))
    assert {d for d in differences(a, b) if not OF_THE_LAYER.search(d)} == set()
    # it exercises what the full layer does: more than one output-channel group and pass
    ca, cb = core(p, wl, 100), core(p, small, 100)
    for k in ("n_mb", "ppg", "nch", "blocks", "out_beats"):
        assert min(ca[k], 2) == min(cb[k], 2), k
    assert small != wl
    assert T.hw_channels(wl["M"], T.out_cols(p)) - wl["M"] == T.hw_channels(small["M"], T.out_cols(p)) - small["M"]
    # within the time a simulation may take, or the smallest layer that still checks this accelerator, which says so
    hours = T.check_hours(p, small)
    assert small == wl or f"about {hours:.1f} hours in xsim" in rule
    if hours > T.CHECK_HOURS and small != wl:
        assert "no smaller layer checks the same accelerator" in rule
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(T, "CHECK_HOURS", 0.0)
            assert T.check_layer(p, wl)[0] == small


def test_a_layer_that_is_already_small_is_kept():
    p = dict(ND, groups=2, cols=8, block_W=8, line=1, wline=1, masters_per_afeed=1, p_w=1, stream_last=False)
    wl = D.parse_layer(dict(M=16, C=32, P=8, Q=8, R=3, S=3))
    assert T.check_layer(p, wl)[0] == wl
