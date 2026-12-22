"""Simulate `sdrain` alone and assert WHERE every output word lands, and what
it costs in AXI write transactions.

WHY THIS EXISTS
  Every feeder result in BOTTLENECK_LOG #85-#88 rests on a standalone fixture
  that runs in seconds and checks the trace independently of timing. The drain
  had no equivalent: its only check was the composed simulation at 2 h 16 m,
  which is what let "~2x off ideal" stand while it was 26x (#82) and let three
  of eight columns ship with the wrong weights (#80). #89 identifies the drain's
  write path as the next wall -- one 64-byte AXI transaction per 4-byte word --
  so the instrument comes before the fix.

WHAT MAKES IT SAFE TO HOLD A REWRITE AGAINST
  Column c's psum stream carries `pos*COLS + c + 1`, so each accumulated value
  states which (position, column) produced it, and the expected address is
  computed in Python from the layout rather than read back out of the RTL. A
  wrong address and a wrong value are therefore distinguishable.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "src"))

from codegen.systolic.gen_tb import gen_drain_tb, gen_fp_mac_int_stub  # noqa: E402
from codegen.systolic.mesh import gen_axi_slave, gen_drain_struct  # noqa: E402

VIVADO_SETUP = "/tools/Xilinx/Vivado/2024.2/settings64.sh"
needs_xsim = pytest.mark.skipif(
    not Path(VIVADO_SETUP).exists(), reason="Vivado/xsim not available")

# n_pos must exceed the fp_mac latency (19) or an accumulator entry is read
# again before its result lands -- the drain itself refuses that and says so.
COLS, P, Q, N_POS = 8, 8, 8, 32


def _run(tmp: Path, *, n_mb: int = 1, n_chunk: int = 2, n_pos: int = N_POS,
         bp_aw: int = 0, budget: int = 0, dram_out: int = 0,
         psum_all: bool = False, batch_guard: bool = False) -> dict:
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / "sdrain.v").write_text(gen_drain_struct(COLS, batch_guard=batch_guard))
    (tmp / "fp_mac.v").write_text(gen_fp_mac_int_stub())
    (tmp / "axi_mem.v").write_text(gen_axi_slave("axi_mem", 512, 20))
    (tmp / "tb_sdrain.sv").write_text(gen_drain_tb(
        COLS, P=P, Q=Q, n_mb=n_mb, n_chunk=n_chunk, n_pos=n_pos,
        dram_out=dram_out, bp_aw=bp_aw, cycle_budget=budget,
        psum_all=psum_all))

    script = (f"source {VIVADO_SETUP} >/dev/null 2>&1 && "
              "xvlog sdrain.v fp_mac.v axi_mem.v >/dev/null 2>&1 && "
              "xvlog -sv tb_sdrain.sv >/dev/null 2>&1 && "
              "xelab -debug off tb_sdrain -s dsim -timescale 1ns/1ps >/dev/null 2>&1 && "
              "xsim dsim -R")
    out = subprocess.run(["bash", "-lc", script], cwd=tmp, capture_output=True,
                         text=True, timeout=2400).stdout
    got = {"raw": out, "verdict": "PASS" if "SDRAIN PASS" in out else "FAIL"}
    for key, pat in (("words", r"words=(\d+)/"),
                     ("mismatches", r"mismatches=(\d+)"),
                     ("cycles", r"cycles=(\d+)"),
                     ("aw", r"aw=(\d+)"),
                     ("w_beats", r"w_beats=(\d+)"),
                     ("live", r"live_words=(\d+)"),
                     ("strobe_pct", r"strobe_efficiency_pct=(\d+)")):
        m = re.search(pat, out)
        if m:
            got[key] = int(m.group(1))
    return got


@needs_xsim
def test_every_output_word_reaches_its_own_address(tmp_path):
    r = _run(tmp_path)
    assert r["verdict"] == "PASS", r["raw"][-3000:]
    assert r["mismatches"] == 0
    assert r["words"] == N_POS * COLS


@needs_xsim
def test_accumulation_spans_every_chunk_and_batch(tmp_path):
    """More chunks must not change the result, and a second mb must not reuse
    the first one's accumulators -- S_NEXT resets k and ch but not acc, so a
    missing reset of the addend select would double every value."""
    r = _run(tmp_path, n_mb=2, n_chunk=3)
    assert r["verdict"] == "PASS", r["raw"][-3000:]
    assert r["mismatches"] == 0
    assert r["words"] == N_POS * COLS * 2


@needs_xsim
def test_backpressure_on_aw_drops_nothing(tmp_path):
    """A slave that always accepts cannot expose a dropped or duplicated beat,
    and that is exactly how the feeder's dropped element survived (#83)."""
    r = _run(tmp_path, bp_aw=1)
    assert r["verdict"] == "PASS", r["raw"][-3000:]
    assert r["mismatches"] == 0
    assert r["live"] == N_POS * COLS, "words lost or duplicated under backpressure"


@needs_xsim
def test_an_unaligned_output_base_still_lands_correctly(tmp_path):
    """awaddr is `(wr_word & ~15) << 2` with a per-word strobe, so a base that
    is not 64-byte aligned exercises the strobe shift rather than the address."""
    r = _run(tmp_path, dram_out=4 * 7)
    assert r["verdict"] == "PASS", r["raw"][-3000:]
    assert r["mismatches"] == 0


@needs_xsim
def test_writes_are_packed_into_full_lines(tmp_path):
    """One full-strobe transaction per 16 words, not one per word.

    This asserted the DEFECT first -- 1.000 transactions per word at 6% strobe,
    3.648 cycles per word -- so that fixing it would fail loudly rather than go
    unnoticed. It did (#90), and these are the numbers it was replaced with.
    A regression to one transaction per word fails here in seconds instead of
    costing a 4.5 h build.
    """
    r = _run(tmp_path)
    assert r["verdict"] == "PASS", r["raw"][-3000:]
    words = N_POS * COLS
    assert r["mismatches"] == 0
    assert r["aw"] == words // 16, (
        f"{r['aw']} transactions for {words} words; packed should be "
        f"{words // 16}. Back at {words} means the loop interchange reverted")
    assert r["strobe_pct"] == 100, (
        f"strobe efficiency {r['strobe_pct']}%, not 100% -- a line is going out "
        "with dead lanes, so the gather is not filling it")
    assert r["live"] == words, "a packed line dropped or duplicated a word"


@needs_xsim
def test_a_column_length_that_is_not_a_multiple_of_the_line(tmp_path):
    """n_pos % 16 != 0 and an unaligned base, which the per-word form handles
    trivially and a PACKED form does not: a partial line must be strobed down to
    exactly the words that belong to its column, or it corrupts the neighbouring
    column's output. Kept here so the packing has to satisfy it (#90).
    """
    r = _run(tmp_path, n_pos=29, dram_out=4 * 5)
    assert r["verdict"] == "PASS", r["raw"][-3000:]
    assert r["mismatches"] == 0
    assert r["live"] == 29 * COLS


# ---------------------------------------------------------------------------
# #143: the mb-transition deadlock that cost both depth-32 bitstreams (#142),
# reproduced offline and then fixed.
#
# `take[c]` is gated only on `empty_n`, never on `ch[c] < n_chunk`, so a column
# that has finished this mb's chunks keeps consuming and eats the NEXT mb's
# psums. The slower columns then run dry, `all_done` never asserts and the
# drain sits in S_ACC forever -- exactly what the board counters showed:
# d_acc 100%, d_next 1, d_done 0, writeback frozen at one mb's worth.
#
# The shipped design survives only because the feeder is throttled 240
# cycles/pass by the undersized north weight FIFO, so the mesh has not yet
# produced the next mb's psums. Deepen that FIFO (w_edge_depth=32) and the bug
# fires on hardware. These two tests make that offline and permanent.
# ---------------------------------------------------------------------------
@needs_xsim
def test_a_mesh_that_runs_ahead_deadlocks_the_unguarded_drain(tmp_path):
    """The bug. Offer every mb's psums at once and the drain never finishes."""
    r = _run(tmp_path, n_mb=2, n_chunk=3, psum_all=True, batch_guard=False)
    assert r["verdict"] == "FAIL"
    assert "never finished" in r["raw"], r["raw"][-2000:]


@needs_xsim
def test_the_batch_guard_fixes_it(tmp_path):
    """The fix. Same stimulus, `take` additionally gated on ch < n_chunk."""
    r = _run(tmp_path, n_mb=2, n_chunk=3, psum_all=True, batch_guard=True)
    assert r["verdict"] == "PASS", r["raw"][-3000:]
    assert r["mismatches"] == 0


@needs_xsim
def test_the_guard_changes_nothing_when_the_mesh_cannot_run_ahead(tmp_path):
    """No regression: with the per-batch stimulus both variants agree."""
    off = _run(tmp_path / "off", n_mb=2, n_chunk=3, batch_guard=False)
    on = _run(tmp_path / "on", n_mb=2, n_chunk=3, batch_guard=True)
    assert off["verdict"] == "PASS" and on["verdict"] == "PASS"
    assert off["words"] == on["words"]
    assert off["mismatches"] == 0 and on["mismatches"] == 0
