"""The FIFO between two modules behaves as Bambu's own in every cycle, whatever its writer and its reader do."""
import subprocess

import pytest

import tests.bambu.common  # noqa: F401  (the path to src/)
import machine
from bambu import assemble

# Bambu 2024.10's, as it writes it into a kernel with `#pragma HLS dataflow`
BAMBU = """module bambu_fifo #(parameter QUEUESIZE_LOG=2, BITSIZE_din=1, BITSIZE_dout=1) (input clock, input reset, input write, input read,
  input [BITSIZE_din-1:0] din, output empty_n, output full_n, output [BITSIZE_dout-1:0] dout);
  reg [QUEUESIZE_LOG-1:0] read_idx, write_idx;
  reg [BITSIZE_din-1:0] circ_fifo [0:((1<<QUEUESIZE_LOG)-1)];
  assign full_n = ((write_idx + 1'b1) == read_idx) ? 1'b0 : 1'b1;
  assign empty_n = (write_idx == read_idx) ? 1'b0 : 1'b1;
  assign dout = (write_idx == read_idx) ? 'd0 : circ_fifo[read_idx];
  always @(posedge clock )
    if (reset == 1'b0) begin read_idx <= 'd0; write_idx <= 'd0; end
    else begin
      if (write == 1'b1 && full_n) begin circ_fifo[write_idx] <= din; write_idx <= write_idx + 1'b1; end
      if (read == 1'b1 && empty_n) read_idx <= read_idx + 1'b1;
    end
endmodule
module bench(input clock, input reset, input write, input read, output reg bad, output reg [31:0] full, output reg [31:0] empty);
  reg [15:0] din; wire [15:0] a, b; wire ae, be, af, bf;
  bambu_fifo #(.QUEUESIZE_LOG(%(log)d), .BITSIZE_din(16), .BITSIZE_dout(16)) x(clock, reset, write, read, din, ae, af, a);
  dataflow_fifo #(.QUEUESIZE_LOG(%(log)d), .BITSIZE_din(16), .BITSIZE_dout(16)) y(clock, reset, write, read, din, be, bf, b);
  always @(posedge clock) if (!reset) begin bad <= 0; din <= 1; full <= 0; empty <= 0; end else begin
    if (write) din <= din * 5 + 3;
    if (ae != be || af != bf || (ae && a != b)) bad <= 1;
    full <= full + !af; empty <= empty + !ae;
  end
endmodule
"""
MAIN = """#include "Vbench.h"
#include <cstdio>
#include <cstdlib>
int main() {
  for (int w = 1; w <= 8; w++) for (int r = 1; r <= 8; r++) {
    Vbench b; srand(w * 9 + r); b.reset = 0;
    for (int t = 0; t < 20000; t++) {
      if (t == 20 || t == 9020) b.reset = 1;
      if (t == 9000) b.reset = 0;
      b.write = rand() % 8 < w; b.read = rand() % 8 < r;
      b.clock = 0; b.eval(); b.clock = 1; b.eval();
    }
    printf("bad=%d full=%u empty=%u\\n", b.bad, b.full, b.empty);
  }
}
"""


@pytest.mark.parametrize("log", [2, 3, 5])
def test_the_fifo_is_bambus_cycle_for_cycle(tmp_path, log):
    (tmp_path / "bench.v").write_text(assemble.FIFO.read_text() + BAMBU % {"log": log})
    (tmp_path / "main.cpp").write_text(MAIN)
    done = subprocess.run(f"{machine.fact('verilator')} --cc --exe --build -Wno-fatal -Wno-lint -Wno-style --top-module bench bench.v main.cpp "
                          f"&& ./obj_dir/Vbench", shell=True, cwd=tmp_path, capture_output=True, text=True)
    rows = [dict(x.split("=") for x in line.split()) for line in done.stdout.splitlines() if "bad=" in line]
    assert len(rows) == 64, done.stderr[-800:]
    assert all(r["bad"] == "0" for r in rows)
    assert max(int(r["full"]) for r in rows) > 5000 and max(int(r["empty"]) for r in rows) > 5000
