"""Simulate `sfeed` alone and assert its output stream AND its cycle budget.

WHY THIS IS SEPARATE FROM THE COMPOSED TESTBENCH
  The composed sim needs 2 h 16 m for 612 K cycles because it elaborates 104
  floating-point cores and ROWS*COLS nineteen-deep delay lines. At the real
  spatial extent the feeder needs ~9 M cycles, i.e. ~34 h, so the fetch path --
  98.3% of the runtime -- could not be measured where it matters. `sfeed` alone
  runs in seconds.

WHAT MAKES IT SAFE TO HOLD AN FSM RESTRUCTURE AGAINST
  The memories are SELF_ID (`mem[a] == a`), so every emitted word carries its own
  address and the scoreboard is independent of timing: it checks WHICH words come
  out and in what order, never when. Expected addresses come from the Python tap
  table, the same discipline as gen_structural_probe (BOTTLENECK_LOG #57).

  Performance is an assertion too. mesh.py once documented the serialised fill as
  "~2x off the ideal"; it was 26x, and nothing checked the prediction (#82).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from codegen.ff_mapping import parse  # noqa: E402
from codegen.systolic.gen_tb import gen_feeder_tb  # noqa: E402
from codegen.systolic.mesh import gen_axi_slave, gen_feeder_struct  # noqa: E402

WL = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}

# The mapping the bit-exact bitstream implements: no BRAM level, so FactorFlow
# put S in the rows and R in time (#69).
MAPPING_TEXT = """
DRAM ----------> R: 3, C: 16, M: 8, Q: 56, P: 56
SACols --------> M: 8
SARows --------> S: 3, C: 4
"""

VIVADO_SETUP = "/tools/Xilinx/Vivado/2024.2/settings64.sh"
needs_xsim = pytest.mark.skipif(
    not Path(VIVADO_SETUP).exists(), reason="Vivado/xsim not available")


def _run(tmp: Path, *, arcache: str, outstanding: int, latency: int = 100,
         backpressure: int = 0, budget: int = 0, P: int = 8, Q: int = 8,
         strict_4k: int = 0, K: int = 1) -> dict:
    tmp.mkdir(parents=True, exist_ok=True)
    m = parse(MAPPING_TEXT, WL)
    assert (m.rows, m.cols) == (12, 8)
    (tmp / "sfeed.v").write_text(
        gen_feeder_struct(m.rows, m.cols, mapping=m, K=K))
    (tmp / "axi_mem.v").write_text(gen_axi_slave("axi_mem", 512, latency))
    (tmp / "tb_sfeed.sv").write_text(gen_feeder_tb(
        m.rows, m.cols, m, P=P, Q=Q, H=P + 2, W=Q + 2, Rk=3, Sk=3,
        n_mb=1, n_chunk=48, Crs=576, latency=latency, outstanding=outstanding,
        arcache=arcache, backpressure=backpressure, cycle_budget=budget,
        strict_4k=strict_4k))

    script = (f"source {VIVADO_SETUP} >/dev/null 2>&1 && "
              "xvlog sfeed.v axi_mem.v >/dev/null 2>&1 && "
              "xvlog -sv tb_sfeed.sv >/dev/null 2>&1 && "
              "xelab -debug off tb_sfeed -s fsim -timescale 1ns/1ps >/dev/null 2>&1 && "
              "xsim fsim -R")
    out = subprocess.run(["bash", "-lc", script], cwd=tmp, capture_output=True,
                         text=True, timeout=1800).stdout
    got = {"raw": out, "verdict": "PASS" if "FEEDER PASS" in out else "FAIL"}
    for key, pat in (("mismatches", r"mismatches=(\d+)"),
                     ("words", r"words=(\d+)/"),
                     ("cyc_round", r"cyc/round=(\d+)"),
                     ("max_out", r"max_outstanding=(\d+)"),
                     ("drain_stall", r"drain_stall=(\d+)"),
                     ("cross_act", r"4KB_crossings act=(\d+)"),
                     ("cross_wt", r"4KB_crossings act=\d+ wt=(\d+)")):
        mt = re.search(pat, out)
        if mt:
            got[key] = int(mt.group(1))
    return got


@needs_xsim
def test_the_feeder_emits_exactly_the_mapping_s_word_stream(tmp_path):
    r = _run(tmp_path, arcache="4'b0011", outstanding=16)
    assert r["verdict"] == "PASS", r["raw"][-3000:]
    assert r["mismatches"] == 0
    # 12 lanes x n_mb*n_chunk*P*Q = 12 * 1*48*8*8
    assert r["words"] == 12 * 48 * 8 * 8


@needs_xsim
def test_the_mesh_never_backpressures_the_feeder(tmp_path):
    """The plan's kill condition: if the consumer were the limiter, feeder work
    would be pointless. Measured zero, and it must stay zero."""
    r = _run(tmp_path, arcache="4'b0011", outstanding=16)
    assert r["drain_stall"] == 0, "the mesh now stalls the feeder -- re-plan"


@needs_xsim
def test_ar_issue_is_pipelined_across_all_lanes(tmp_path):
    """The feeder must issue every lane's AR before waiting. If this regresses to
    1, the fill has been re-serialised -- which is the 26x defect.

    The bound is a range, not 12, because the 4 KB split issues a SECOND burst
    for any lane whose fetch straddles a page edge: 12 lanes give 12 ARs plus one
    per crossing lane, so ROWS <= max_outstanding <= 2*ROWS. It reads 15 here --
    i.e. three of the twelve lanes cross, which is the same three bursts that
    used to be illegal (#84). Pinning the old exact 12 would have made a
    correctness fix look like a regression.
    """
    r = _run(tmp_path, arcache="4'b0011", outstanding=16)
    assert 12 <= r["max_out"] <= 24, (
        f"max_outstanding={r['max_out']}; expected ROWS..2*ROWS. Below 12 the "
        "fill has been re-serialised; above 24 a lane is issuing more than two "
        "bursts, so the split bound is wrong")


@needs_xsim
def test_non_modifiable_bursts_cost_what_stage0_claims(tmp_path):
    """ARCACHE is worth ~5.9x, and splitting changes timing but never data.

    Undriven AR sidebands synthesise to ARCACHE=0000 (Device Non-bufferable, so
    non-modifiable), which forbids the interconnect from width-converting a
    multi-beat burst -- and the Vitis path must convert 512->256 bit for HBM, so
    it splits every burst into single beats (#82).
    """
    fast = _run(tmp_path / "fast", arcache="4'b0011", outstanding=16)
    slow = _run(tmp_path / "slow", arcache="4'b0000", outstanding=16)
    assert fast["mismatches"] == 0 and slow["mismatches"] == 0, \
        "splitting a burst must not change the data"
    ratio = slow["cyc_round"] / fast["cyc_round"]
    assert ratio > 3.0, (
        f"non-modifiable bursts cost only {ratio:.2f}x; either the fixture stopped "
        "modelling the split or the feeder stopped using multi-beat bursts")


@needs_xsim
def test_backpressure_does_not_drop_or_duplicate_a_word(tmp_path):
    """A fixture that cannot deassert full_n cannot test backpressure, and that is
    how a dropped element survived in the old standalone TB (sfeed.v:108-113)."""
    r = _run(tmp_path, arcache="4'b0011", outstanding=16, backpressure=1)
    assert r["mismatches"] == 0, r["raw"][-3000:]
    assert r["words"] == 12 * 48 * 8 * 8, "words lost or duplicated under backpressure"


@needs_xsim
def test_cycles_per_round_stays_within_budget(tmp_path):
    """The ratchet. 267 cyc/round is what Stage 0 achieves at P=Q=8 with a
    latency-overlapping fixture; allow 15% headroom. A stage that silently
    re-serialises the fill fails here rather than on the board four hours later.
    """
    r = _run(tmp_path, arcache="4'b0011", outstanding=16, budget=310)
    assert r["verdict"] == "PASS", r["raw"][-2000:]
    assert r["cyc_round"] <= 310, f"{r['cyc_round']} cyc/round exceeds the 310 budget"


@needs_xsim
def test_no_burst_crosses_a_4kb_page(tmp_path):
    """AXI4 forbids a burst crossing a 4 KB page; the shipped bitstream did it.

    ~6.2% of activation bursts and 1.6% of weight bursts crossed -- roughly 16,160
    illegal bursts per run. The feeder now splits at the page edge, and STRICT_4K
    makes the slave $finish on a crossing rather than merely count it, so this
    cannot regress into a passing run with a warning in the log (#84).
    """
    r = _run(tmp_path, arcache="4'b0011", outstanding=16, strict_4k=1)
    assert r["verdict"] == "PASS", r["raw"][-3000:]
    assert "cross_act" in r, "the fixture stopped counting 4KB crossings"
    assert r["cross_act"] == 0, f"{r['cross_act']} activation bursts cross a page"
    assert r["cross_wt"] == 0, f"{r['cross_wt']} weight bursts cross a page"
    assert r["mismatches"] == 0, "splitting at the page edge changed the data"
    assert r["words"] == 12 * 48 * 8 * 8


@needs_xsim
@pytest.mark.parametrize("K", [2, 4])
def test_run_ahead_is_faster_and_still_bit_exact(tmp_path, K):
    """K>1 must buy cycles WITHOUT changing a single emitted word.

    The whole justification for splitting the feeder into an issue engine and a
    receive engine is that memory latency can then be paid for row p+1 while
    row p drains. If a K>1 build is not faster, the decoupling did not happen;
    if it is faster but the stream changed, the ring is mis-indexed. Both have
    occurred: the first decoupled version scrambled beat-to-lane assignment at
    the pass boundary, and the first K=2 run deadlocked (#86).
    """
    base = _run(tmp_path / "k1", arcache="4'b0011", outstanding=64, K=1)
    fast = _run(tmp_path / f"k{K}", arcache="4'b0011", outstanding=64, K=K)
    assert base["verdict"] == "PASS" and fast["verdict"] == "PASS", fast["raw"][-2500:]
    # Identical trace: run-ahead reorders WHEN, never WHAT.
    assert fast["words"] == base["words"] == 12 * 48 * 8 * 8
    assert fast["mismatches"] == 0
    assert fast["cyc_round"] < base["cyc_round"], (
        f"K={K} gives {fast['cyc_round']} cyc/round vs K=1's {base['cyc_round']}; "
        "the issue engine is not running ahead -- check that F_REQ advances to "
        "the next row instead of waiting for data")
    # More rows in flight means more requests in flight; that is the mechanism.
    assert fast["max_out"] > base["max_out"], (
        "K>1 did not raise outstanding requests, so nothing is overlapping")


@needs_xsim
def test_k1_is_the_single_buffer_reference(tmp_path):
    """K=1 must stay behaviourally the pre-split feeder, to the cycle.

    This is what makes the restructure auditable: any future change to the ring
    that moves K=1 has changed the baseline the K>1 numbers are measured against.
    267-269 cyc/round at P=Q=8 is the single-buffer cost (#83, #85).
    """
    r = _run(tmp_path, arcache="4'b0011", outstanding=64, K=1)
    assert r["verdict"] == "PASS", r["raw"][-2000:]
    assert r["mismatches"] == 0
    assert 264 <= r["cyc_round"] <= 274, (
        f"K=1 is {r['cyc_round']} cyc/round, not the ~269 single-buffer "
        "reference -- the K=1 path is no longer the pre-split behaviour")
