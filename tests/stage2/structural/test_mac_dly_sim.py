"""The drain's adder, SIMULATED: does the result arrive at exactly `lat`?

WHY THIS TEST EXISTS
  `tests/test_pe_bambu.py` pins the latency budget structurally -- it checks
  that `MAC_LATENCY + EXTRA == lat` and that no hold register reappears. Those
  are the right guards, but both rest on `MAC_LATENCY` being the MAC's real
  latency. That constant was wrong once (recorded as 2, measured 3), and a
  structural test cannot tell: it would happily confirm `2 + 17 == 19` while
  the hardware delivered at 20.

  So this test asks Bambu for the MAC and asks xsim when the answer appears.
  It is the experiment that actually found the bug, kept.

WHAT THE BUG LOOKED LIKE
  The drain writes `acc{c}[kdl{c}[LAT-1]] <= sum{c}` unconditionally on
  `vsr{c}[LAT-1]`, i.e. exactly `lat` cycles after the `take` that presented
  the operands. One cycle late pairs every result with the wrong position, and
  nothing reports an error: the composed fixture delivered all 4,096 outputs
  and 4,094 were wrong, at the right order of magnitude (309.5 against an
  expected 355.6).

COST
  One Bambu run (~1 min) plus a few seconds of xsim. Skipped where either tool
  is missing.
"""
from __future__ import annotations

import pathlib
import re
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from codegen.systolic.mesh import (  # noqa: E402
    MAC_LATENCY,
    bambu_mac_cmd,
    gen_mac_c,
    gen_mac_dly,
)

VIVADO_SETUP = "/tools/Xilinx/Vivado/2024.2/settings64.sh"
BAMBU = pathlib.Path(bambu_mac_cmd("/tmp")[0])

needs_tools = pytest.mark.skipif(
    not (pathlib.Path(VIVADO_SETUP).exists() and BAMBU.exists()),
    reason="needs both Bambu and Vivado/xsim",
)

# Operands chosen so the expected result is exact in float32 and distinctive:
# 2.0 + 3.0 * 1.0 = 5.0.
PSUM, A, W, EXPECT = "40000000", "40400000", "3F800000", "40a00000"

# `start` is asserted during this cycle; the trace runs well past lat.
START_CYCLE = 5
LAT = 19

TB = f"""`timescale 1ns/1ps
module tb;
  reg clock = 0, reset = 0, start = 0;
  reg [31:0] psum = 0, a = 0, w = 32'h{W};
  wire done; wire [31:0] res;
  integer cyc = 0;
  mac_dly #(.LAT({LAT})) u (.clock(clock), .reset(reset), .start_port(start),
      .psum(psum), .a(a), .w(w), .done_port(done), .return_port(res));
  always #5 clock = ~clock;
  always @(posedge clock) cyc <= cyc + 1;
  // Trace EVERY cycle. Keying the sample off `done_port` is what made an
  // earlier bench measure its own skew instead of the DUT's latency.
  always @(posedge clock)
    if (cyc >= {START_CYCLE} && cyc <= {START_CYCLE + LAT + 8})
      $display("TRACE cyc=%0d res=%h done=%b", cyc, res, done);
  initial begin
    reset = 0; repeat (4) @(posedge clock);
    @(posedge clock); #1 reset = 1;
    // Operands are applied 1ns AFTER the edge and HELD. Driving them at zero
    // delay races the DUT's own sampling and reads as a broken datapath.
    #1 psum = 32'h{PSUM}; a = 32'h{A}; start = 1;
    @(posedge clock); #1 start = 0;
    repeat ({LAT + 12}) @(posedge clock);
    $finish;
  end
endmodule
"""


def _trace(tmp: pathlib.Path) -> dict[int, tuple[str, str]]:
    """Build the MAC with Bambu, simulate, return {cycle: (res, done)}."""
    (tmp / "mac.c").write_text(gen_mac_c())
    r = subprocess.run(bambu_mac_cmd(str(tmp)), cwd=str(tmp),
                       capture_output=True, text=True, timeout=1800)
    assert (tmp / "mac.v").exists(), (
        "Bambu did not produce mac.v:\n" + r.stdout[-2000:] + r.stderr[-2000:])

    (tmp / "mac_dly.v").write_text(gen_mac_dly(LAT))
    (tmp / "tb.v").write_text(TB)
    script = (f"source {VIVADO_SETUP} >/dev/null 2>&1 && "
              "xvlog mac.v mac_dly.v >/dev/null 2>&1 && "
              "xvlog -sv tb.v >/dev/null 2>&1 && "
              "xelab -debug off tb -s t >/dev/null 2>&1 && "
              "xsim t -runall")
    s = subprocess.run(["bash", "-lc", script], cwd=str(tmp),
                       capture_output=True, text=True, timeout=1800)
    out = {}
    for m in re.finditer(r"TRACE cyc=(\d+) res=([0-9a-fA-F]+) done=(\d)",
                         s.stdout):
        out[int(m.group(1))] = (m.group(2).lower(), m.group(3))
    assert out, f"no trace produced:\n{s.stdout[-3000:]}{s.stderr[-2000:]}"
    return out


@needs_tools
def test_the_result_lands_exactly_lat_cycles_after_the_start(tmp_path):
    """`return_port` must carry the answer on cycle `start + lat`, not later.

    This is the whole contract. `lat` late by one mis-pairs every accumulation
    the drain performs, silently.
    """
    tr = _trace(tmp_path)
    want = START_CYCLE + LAT
    assert want in tr, f"cycle {want} not in the trace ({sorted(tr)[:3]}...)"
    res, _ = tr[want]
    assert res == EXPECT, (
        f"at start+{LAT} the adder reads {res}, expected {EXPECT}; "
        f"trace around it: "
        + ", ".join(f"{c}:{tr[c][0]}" for c in range(want - 2, want + 3)
                    if c in tr))


@needs_tools
def test_it_is_not_there_one_cycle_early(tmp_path):
    """The complement: at `start + lat - 1` the answer must NOT yet be present.

    Without this, a wrapper that delivers EARLY would pass the test above --
    and early is just as wrong, in the other direction.
    """
    tr = _trace(tmp_path)
    early = START_CYCLE + LAT - 1
    assert early in tr
    assert tr[early][0] != EXPECT, (
        f"the result is already present at start+{LAT - 1}; the data path is "
        f"shorter than the drain budgets")


@needs_tools
def test_the_valid_and_the_data_arrive_together(tmp_path):
    """`done_port` must be asserted on the same cycle the data is right.

    The drain ignores `done_port`, but the PE's path does not, and a wrapper
    whose valid leads its data by a cycle is a trap for the next user. An
    earlier bench keyed its sample off `done_port` and so measured this skew
    rather than the latency.
    """
    tr = _trace(tmp_path)
    want = START_CYCLE + LAT
    res, done = tr[want]
    assert res == EXPECT
    assert done == "1", f"data is right at start+{LAT} but done_port is {done}"


@needs_tools
def test_the_measured_mac_latency_is_the_constant_the_generator_uses(tmp_path):
    """MAC_LATENCY must equal what Bambu actually produces.

    Derived from the same trace: with EXTRA = lat - MAC_LATENCY padding stages,
    the result appearing at start+lat means the MAC itself took MAC_LATENCY.
    If Bambu changes, this fails here rather than in a board result.
    """
    tr = _trace(tmp_path)
    extra = int(re.search(r"localparam EXTRA = (\d+);",
                          gen_mac_dly(LAT)).group(1))
    assert MAC_LATENCY + extra == LAT
    # the arrival cycle confirms the split is real, not just arithmetic
    assert tr[START_CYCLE + LAT][0] == EXPECT
