"""FactorFlow's row-split target: the chain-reduction knob reduce {drain, chain} (stage 1, 2026-12-18).

    python -m pytest tests/stage1/factorflow/test_rowsplit_chain.py

reduce = chain (gen_grp --chain): groups 1..G-1 add the running sum of groups 0..g-1 at their tree root and
forward it; only the last group reaches the drains (one input). What is pinned: the default (drain) prices
every older point unchanged, the chain's cycles and resources are its measured constants (CHAIN_*:
module tests, OOC), and legality refuses every chain point that was not generated and run (or failed).
"""
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from design_flow.targets import rowsplit as T  # noqa: E402

R1 = dict(M=64, C=64, P=8, Q=8, R=3, S=3)
L7 = dict(M=64, C=128, P=7, Q=7, R=3, S=3)
G8 = dict(M=128, C=128, P=8, Q=8, R=3, S=3)
R1C = dict(precision="fp32", groups=4, cols=8, block_W=16, line=1, wline=1, masters_per_afeed=2,
           p_w=1, stream_last=False, pe="vendor", clock_mhz=100, release="2024.10", link_bits=0,
           grp_ctrl="nd", reduce="chain")
L7C = dict(R1C, groups=8, block_W=10, wline=8, masters_per_afeed=1, p_w=8, linear=True, wline_count=1)
G8C = dict(R1C, groups=8, line=2, wline=16, masters_per_afeed=1, p_w=4, wline_count=1)


def test_the_default_is_drain_and_prices_every_older_point_unchanged():
    p = dict(R1C)
    p.pop("reduce")
    assert T.knob(p, "reduce") == "drain" and "reduce" not in T.point_params(p)
    assert T.predict(p, R1) == T.predict(dict(p, reduce="drain"), R1)
    assert T.resources(p, R1) == T.resources(dict(p, reduce="drain"), R1)
    assert T.key(p) == T.key(dict(p, reduce="drain")) and not T.key(p).endswith("/chain")
    assert "chain" in T.params(R1)["reduce"] and "drain" in T.params(R1)["reduce"]


@pytest.mark.parametrize("ch,why", [
    (dict(grp_ctrl="nested"), "needs grp_ctrl nd"),
    (dict(link_bits=128), "link_bits 128"),
    (dict(stream_last=True), "stream_last"),
    (dict(pe="bambu"), "pe = bambu"),
    (dict(groups=1, p_w=1), "one group"),
    (dict(block_W=32), "never ran"),           # the one-input drain at 4 accumulator words a beat FAILED
    (dict(release="2026.11"), "2024.10 only"),
])
def test_the_chain_is_refused_where_it_was_not_run(ch, why):
    wl = R1 if ch.get("block_W") != 32 else dict(R1, P=8, Q=8)
    assert why in (T.legal(dict(R1C, **ch), wl) or "")


def test_the_chain_is_legal_where_it_ran():
    for p, wl in ((R1C, R1), (L7C, L7), (G8C, G8), (dict(R1C, block_W=8), R1)):
        assert T.legal(p, wl) is None, T.legal(p, wl)


def test_factorflow_prices_the_chain_as_measured():
    d, c = T.predict(dict(R1C, reduce="drain"), R1), T.predict(R1C, R1)
    assert c["grp_pass"] - d["grp_pass"] == d["blocks"] * T.CHAIN_BLOCK_CYCLES
    assert c["chain_fill"] == T.CHAIN_START_HOP_CYCLES + 2 * (c["grp_pass"] / c["blocks"] + T.CHAIN_HOP_CYCLES)
    assert c["n_tail"] == pytest.approx(d["n_tail"] + c["chain_fill"]) and c["drain_inputs"] == 1
    rd, rc = T.resources(dict(R1C, reduce="drain"), R1), T.resources(R1C, R1)
    ops = T.OPERATORS["vendor"]
    assert rc["dsp"] - rd["dsp"] == 3 * 8 * ops["add"][1]          # one more adder a chained column
    sz = T.module_sizes(R1C, R1)
    assert sz["grpc"][0] - sz["grp"][0] == pytest.approx(8 * (T.chain_grp_lut_col(16) + ops["add"][0]))
    assert T.chain_grp_lut_col(16) == pytest.approx((31_103 - 16_445) / 8)          # OOC, r1c
    assert sz["drain"][2] == 32 and T.module_sizes(dict(R1C, reduce="drain"), R1)["drain"][2] == 16




def test_the_chain_evidence_is_cosim_only_at_the_group_counts_that_ran():
    for G, tag in ((4, "cosim"), (8, "cosim"), (2, "model")):
        p = dict(R1C, groups=G)
        if T.legal(p, R1) is None:
            assert T.evidence(p, R1)["reduce"] == tag, (G, T.evidence(p, R1)["reduce"])
