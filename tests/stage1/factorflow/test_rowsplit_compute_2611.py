"""The compute stage of a Bambu 2026.11 build, as the row-split target prices it (Phase C review,
major 3: FactorFlow under-predicted the few-column fixtures by 2.4-2.5x).

    python -m pytest tests/stage1/factorflow/test_rowsplit_compute_2611.py

THE CAUSE. The target priced a W-position block at W + 3 cycles: Bambu 2024.10's grp, measured on
the card and in cosim (F228, F229). Every Bambu 2026.11 grp HLS log instead reports, for the
position loop, "minII=2 maxII=7 Loop pipelining not possible for loop (BB7)": one iteration
(two positions, AFEED_PACK) is a 7-state schedule run back to back, about 3.5 cycles a position
against 1.19. It is not a few-column effect: the schedule is the same at 2, 4, 8 and 16 columns,
W 8, 16 and 32, pe vendor and bambu. The 8-column fixtures (R1, R3, s2n1 8x8) were all bound by
the weight feeder, which hid it; the 2- and 4-column ones are compute-bound and showed it.

THE MEASUREMENT. The composed fixture with every inter-module FIFO instrumented
(/scratch/dguarnizo/polar_d/d3/probe/probe.sh; Bambu 2026.11, Verilator, axi_mem latency 21):
the afeed -> grp FIFO is full most of the run and the grp -> drain FIFOs never are, so the grp
is the limiter, and the span of a grp -> drain FIFO's writes (one per block per pass) gives the
grp's own rate. Fitted per block (W/2) x 7 + b and per pass + c (GRP_*_2611 in rowsplit.py).

Every measured number below is a literal with its run; when the run is on this machine the test
also reads it back, so a literal cannot drift from its file.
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

S = "/scratch/dguarnizo"
D3 = f"{S}/polar_d/d3/pts"
# every fixture here is a Bambu 2026.11 run: the release is named (the flow's default is 2024.10)
BASE = dict(precision="fp32", line=1, masters_per_afeed=2, p_w=1, pe="vendor", clock_mhz=100,
            release=RS.RELEASE_2611)


def _wl(M, C, P, Q, R, Sd):
    return dict(M=M, C=C, P=P, Q=Q, R=R, S=Sd, N=1, Pstride=1, Qstride=1, Rdilation=1, Sdilation=1)


def _read(path, pattern):
    if not os.path.exists(path):
        return None
    m = re.search(pattern, open(path, errors="replace").read())
    return m.group(1) if m else None


# ---------------------------------------------------------------- Bambu's own schedule report
GRP_LOGS = [                     # (stage-2 dir, groups x cols, W, pe)
    (f"{S}/polar_c/review/k1top/s2", "2g2c", 16, "vendor"),
    (f"{S}/polar_c/review/g2c4/s2", "2g4c", 16, "vendor"),
    (f"{S}/polar_a/s2/r1", "4g8c", 16, "vendor"),
    (f"{S}/polar_a/s2/r2", "6g8c", 16, "bambu"),
    (f"{S}/polar_a/s2/r3", "3g16c", 16, "vendor"),
    (f"{S}/polar_c/pad/p2/s2", "4g8c", 8, "vendor"),
    (f"{D3}/x1_w8/s2", "2g2c", 8, "vendor"),
    (f"{D3}/x2_w32/s2", "2g2c", 32, "vendor"),
    (f"{D3}/x3_2g8c/s2", "2g8c", 16, "vendor"),
]


@pytest.mark.parametrize("d,shape,W,pe", GRP_LOGS, ids=[f"{s}_W{w}_{p}" for _, s, w, p in GRP_LOGS])
def test_every_2611_grp_runs_its_position_loop_unpipelined_in_7_states(d, shape, W, pe):
    log = f"{d}/v_grp/hls.log"
    if not os.path.exists(log):
        pytest.skip(f"{log} not on this machine")
    t = open(log, errors="replace").read()
    assert "Loop pipelining not possible for loop (BB7)" in t
    assert int(re.search(r"maxII=(\d+)\s*\n\s*Loop pipelining not possible for loop \(BB7\)", t).group(1)) \
        == RS.GRP_ITER_CYCLES_2611


# ---------------------------------------------------------------- the grp's own rate, probed
# (dir, layer, point, grp -> drain FIFO writes, first write, last write): probe.sh's FIFOPROBE line
# of f_grp0_o0__drain0_s0 (one write per block per pass, plus the last pass's pipeline-drain block)
PROBED = [
    ("k1top", f"{S}/polar_c/review/k1top/s2", (64, 64, 8, 8, 1, 1),
     dict(BASE, groups=2, cols=2, block_W=16, wline=4, stream_last=True), 257, 1669, 16706),
    ("x1_w8", f"{D3}/x1_w8/s2", (64, 64, 8, 8, 1, 1),
     dict(BASE, groups=2, cols=2, block_W=8, wline=4, stream_last=False), 513, 1641, 17190),
    ("x2_w32", f"{D3}/x2_w32/s2", (64, 64, 8, 8, 1, 1),
     dict(BASE, groups=2, cols=2, block_W=32, wline=4, stream_last=False), 129, 1725, 16506),
    ("x3_2g8c", f"{D3}/x3_2g8c/s2", (64, 256, 8, 8, 1, 1),
     dict(BASE, groups=2, cols=8, block_W=16, wline=4, stream_last=True), 257, 6475, 21890),
]


@pytest.mark.parametrize("name,d,layer,p,writes,first,last", PROBED, ids=[x[0] for x in PROBED])
def test_the_grp_rate_is_the_probed_one(name, d, layer, p, writes, first, last):
    run = f"{d}/probe/sim/vl/run.log"
    got = _read(run, r"f_grp0_o0__drain0_s0_i wblk=\d+ rblk=\d+ full=\d+ empty=\d+ writes=(\d+ first_w=\d+ last_w=\d+)")
    if got is not None:
        assert got == f"{writes} first_w={first} last_w={last}", run
    c = RS.core(p, _wl(*layer))
    measured_pass = (last - first) / (writes - 1) * c["blocks"]
    assert writes - 1 == c["n_pass"] * c["blocks"]
    assert c["pass_t"] == pytest.approx(measured_pass, rel=0.02)


# ---------------------------------------------------------------- whole fixtures, few columns
# (name, RESULT/run log, layer, point, fixture cycles): Verilator, latency 21, bit-exact each
FIXTURES = [
    ("k1top 2g2c", f"{S}/polar_c/review/k1top/s2/fixture/RESULT.txt", (64, 64, 8, 8, 1, 1),
     dict(BASE, groups=2, cols=2, block_W=16, wline=4, stream_last=True), 16_728),
    ("g2c4 2g4c padded", f"{S}/polar_c/review/g2c4/s2/fixture/RESULT.txt", (32, 64, 7, 7, 3, 3),
     dict(BASE, groups=2, cols=4, block_W=16, wline=4, stream_last=True), 36_726),
    ("c4 pick 4g2c padded", f"{S}/polar_c/c4/pick/s2/fixture/RESULT.txt", (32, 64, 7, 7, 3, 3),
     dict(BASE, groups=4, cols=2, block_W=16, wline=4, stream_last=True), 35_183),
    ("k1c256 2g2c", f"{S}/polar_b/review/k1c256/fixture/RESULT.txt", (64, 256, 8, 8, 1, 1),
     dict(BASE, groups=2, cols=2, block_W=16, wline=4, stream_last=True), 66_648),
    ("s128 4g2c", f"{S}/polar_b/s2/s128/fixture/RESULT.txt", (128, 128, 8, 8, 3, 3),
     dict(BASE, groups=4, cols=2, block_W=16, wline=4, stream_last=True), 273_314),
    ("x1 2g2c W8", f"{D3}/x1_w8/s2/probe/sim/vl/run.log", (64, 64, 8, 8, 1, 1),
     dict(BASE, groups=2, cols=2, block_W=8, wline=4, stream_last=False), 17_226),
    ("x2 2g2c W32", f"{D3}/x2_w32/s2/probe/sim/vl/run.log", (64, 64, 8, 8, 1, 1),
     dict(BASE, groups=2, cols=2, block_W=32, wline=4, stream_last=False), 16_547),
    ("x3 2g8c", f"{D3}/x3_2g8c/s2/probe/sim/vl/run.log", (64, 256, 8, 8, 1, 1),
     dict(BASE, groups=2, cols=8, block_W=16, wline=4, stream_last=True), 21_936),
]


@pytest.mark.parametrize("name,res,layer,p,cycles", FIXTURES, ids=[x[0] for x in FIXTURES])
def test_few_column_fixtures_are_predicted(name, res, layer, p, cycles):
    got = _read(res, r"TOP RTL: outputs=\d+ mismatches=0 cycles=(\d+)")
    if got is not None:
        assert int(got) == cycles, res
    model = RS.fixture_cycles(p, _wl(*layer), 21)
    assert model == pytest.approx(cycles, rel=0.05), f"model {model:,.0f} vs fixture {cycles:,}"
    old = RS.fixture_cycles(dict(p, release=RS.RELEASE_2410), _wl(*layer), 21)
    # the 2024.10 rate under-predicts every one: 2.1-2.9x at 2-4 columns (the review's 2.4-2.5x),
    # 1.5x at 8 columns (x3), where the old model had the weight feeder binding instead
    assert cycles / old > 1.5


def test_the_2410_compute_stage_is_unchanged():
    """The card regressions run on Bambu 2024.10's (W + 3)-cycle block."""
    p = dict(BASE, groups=4, cols=8, block_W=16, wline=1, stream_last=True, release=RS.RELEASE_2410)
    c = RS.core(p, _wl(64, 64, 56, 56, 3, 3))
    assert c["grp_pass"] == c["blocks"] * (16 + RS.BLOCK_OVERHEAD)
