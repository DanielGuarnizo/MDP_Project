"""The row-split target's resource model for Bambu 2026.11 (release "2026.11"; the flow's release is 2024.10 since 2026-11-18).

    python -m pytest tests/stage1/factorflow/test_rowsplit_resources_2611.py

Calibrated on the two 2026.11 builds (rowsplit.py SYNTH_2611): s2n1_b2611 (512 MACs, ROUTED at
620,335 LUT whole device, 100.95 MHz) and g8c8_b2611 (1,024 MACs, kernel synthesis 976,016 LUT,
FAILED placement). What must hold: the whole-device price reproduces the routed s2n1 exactly
(the anchor), the module sum reproduces BOTH synthesized kernels, the failed build bounds the
space ('failed' evidence: FactorFlow never maps it), and the 2024.10 model is untouched.
"""
import os
import re
import sys

import pytest

from .common import REPO

SRC = os.path.join(REPO, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
from design_flow.targets import rowsplit as RS                  # noqa: E402

L128 = dict(M=128, C=128, P=28, Q=28, R=3, S=3, N=1, Pstride=1, Qstride=1, Rdilation=1, Sdilation=1)
BOARD = RS.BOARDS["alveo-u55c"]
HIER = {"s2n1": "/scratch/dguarnizo/polar_d/d4/s2n1_b2611_hier.rpt",
        "g8c8": "/scratch/dguarnizo/calib2611/g8c8_b2611_hier.rpt"}
ROUTED = "/scratch/dguarnizo/dRP3/s2n1_b2611/build/vpp/reports/link/imp/impl_1_full_util_routed.rpt"


def _hier(path):
    """{instance: (total LUT, RAMB36 + RAMB18/2, DSP)} of report_utilization -hierarchical."""
    out = {}
    for line in open(path, errors="replace"):
        f = [x.strip() for x in line.split("|")]
        if len(f) > 12 and f[3].isdigit():
            out[f[1]] = (int(f[3]), float(f[8]) + float(f[9]) / 2, int(f[11]))
    return out


@pytest.mark.parametrize("name", ["s2n1", "g8c8"])
def test_the_calibration_literals_are_the_reports(name):
    if not os.path.exists(HIER[name]):
        pytest.skip(f"{HIER[name]} not on this machine")
    h, k = _hier(HIER[name]), RS.SYNTH_2611[name]
    assert h["ulp_panda_1_0"] == (k["kernel"][0], k["kernel"][2], k["kernel"][1])
    G = k["G"]
    grp = sum(v[0] for n, v in h.items() if re.fullmatch(r"grp\d+_i", n)) / G
    drain = sum(v[0] for n, v in h.items() if re.fullmatch(r"drain\d+_i", n)) / k["cols"]
    afeed = sum(v[0] for n, v in h.items() if re.fullmatch(r"afeed\d+_i", n)) / G
    assert (round(grp, 1), round(drain, 1), round(afeed, 1)) == (k["grp"][0], k["drain"][0], k["afeed"][0])
    assert (h["wfeed_i"][0], h["merge_i"][0], h["writer_i"][0]) == (k["wfeed"][0], k["merge"][0], k["writer"][0])


def test_the_routed_s2n1_b2611_is_the_anchor():
    r = RS.resources(RS._S2N1_2611, L128)
    assert r == {"lut": 620_335, "dsp": 2_116, "bram": 568, "bundles": 10}
    if os.path.exists(ROUTED):
        t = open(ROUTED).read()
        assert re.search(r"\| CLB LUTs\s+\|\s+620335 \|", t) and re.search(r"\| Block RAM Tile\s+\|\s+568 \|", t)


@pytest.mark.parametrize("name,p", [("s2n1", RS._S2N1_2611),
                                    ("g8c8", dict(RS._G8C8_2611))])
def test_the_module_sum_reproduces_both_synthesized_kernels(name, p):
    k = RS.SYNTH_2611[name]["kernel"]
    raw = RS._resources_raw_2611(p, L128, BOARD)
    assert raw["lut"] - BOARD.shell["lut"] == pytest.approx(k[0], rel=0.005)
    assert raw["bram"] - BOARD.shell["bram"] == pytest.approx(k[2], abs=1)


def test_2611_prices_more_than_2410_where_it_was_measured():
    """F255's '+4.5%' compared the 2026.11 kernel SYNTHESIS with the 2024.10 ROUTED device;
    routed against routed, s2n1 is +28.6%, and the g8c8 shape +37% over the old price."""
    old = RS.resources(dict(RS._S2N1_2611, release=RS.RELEASE_2410), L128)["lut"]
    assert RS.resources(RS._S2N1_2611, L128)["lut"] / 482_418 == pytest.approx(1.286, abs=0.001)
    assert RS.resources(RS._G8C8_2611, L128)["lut"] / RS.resources(
        dict(RS._G8C8_2611, release=RS.RELEASE_2410), L128)["lut"] > 1.3
    assert old == 487_202                         # the 2024.10 model is the one the card regressions use


def test_the_failed_g8c8_bounds_the_space():
    assert RS.evidence(RS._G8C8_2611, L128)["routing"] == "failed"
    assert RS.FAILED_2611["lut"] == RS.resources(RS._G8C8_2611, L128)["lut"]
    assert RS.evidence(RS._S2N1_2611, L128)["routing"] == "measured"
    # the next size down (8 groups x 4 cols) is not failed by it
    assert RS.evidence(dict(RS._G8C8_2611, cols=4), L128)["routing"] != "failed"
