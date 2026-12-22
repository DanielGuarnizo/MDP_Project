"""Stage 1, mapping: FactorFlow returns the loop nest the generator builds."""
import pytest

from .common import S1, WORKLOADS, config_for, ff_map


@pytest.mark.parametrize("wl", sorted(WORKLOADS))
def test_structure_for_every_paper_workload(template, board, wl):
    c = config_for(template, board, WORKLOADS[wl], "fp32", 16, 32, 8)
    _, rec = ff_map(template, board, WORKLOADS[wl], c)
    assert S1.check_structure(S1.factors_of(rec), c, WORKLOADS[wl]) == []


def test_medium_mapping_in_full(template, board):
    c = config_for(template, board, WORKLOADS["medium"], "fp32", 16, 32, 16)
    _, rec = ff_map(template, board, WORKLOADS["medium"], c)
    f = S1.factors_of(rec)
    assert f["DRAM"] == {"M": 2, "C": 4, "R": 3, "S": 3}
    assert f["BRAM"] == {"P": 56, "Q": 56}
    assert f["SACols"] == {"M": 32} and f["SARows"] == {"C": 16}
    # Channel groups outermost, then the reduction in the host's expansion order.
    assert list(f["DRAM"]) == ["M", "C", "R", "S"]


def test_structure_check_catches_a_wrong_mapping(template, board):
    c = config_for(template, board, WORKLOADS["medium"], "fp32", 16, 32, 16)
    good = {"DRAM": {"M": 2, "C": 4, "R": 3, "S": 3}, "BRAM": {"P": 56, "Q": 56},
            "SACols": {"M": 32}, "SARows": {"C": 16}}
    assert S1.check_structure(good, c, WORKLOADS["medium"]) == []
    for level, bad in (("SACols", {"M": 16}), ("SARows", {"C": 8}),
                       ("BRAM", {"P": 56, "Q": 28}),
                       ("DRAM", {"M": 2, "C": 4, "R": 3, "S": 3, "P": 2})):
        assert S1.check_structure({**good, level: bad}, c, WORKLOADS["medium"]), level
