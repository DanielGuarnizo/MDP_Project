"""The link with registers: every word arrives once and in order, whatever the writer and the reader do, and the FIFO never overflows."""
import subprocess

import pytest

import tests.bambu.common  # noqa: F401  (the path to src/)
import machine
from bambu import assemble

BENCH = """module bench(input clock, input reset, input wish, input take, output reg bad, output reg [31:0] got, output reg [5:0] most);
  reg [31:0] sent; wire w_full_n, w_empty_n; wire [31:0] w_dout; wire [31:0] w_din = sent;
  wire w_write = wish & w_full_n; wire w_read = take & w_empty_n;
%s
  always @(posedge clock) if (!reset) begin sent <= 0; got <= 0; bad <= 0; most <= 0; end else begin
    if (w_write) sent <= sent + 1;
    if (w_read) begin got <= got + 1; if (w_dout != got) bad <= 1; end
    if (sent - got > 63) bad <= 1;
    if (w_i.words > most) most <= w_i.words;
  end
endmodule
"""
MAIN = """#include "Vbench.h"
#include <cstdio>
#include <cstdlib>
int main() {
  for (int pw = 1; pw <= 8; pw += 1) for (int pr = 1; pr <= 8; pr += 1) {
    Vbench b; srand(pw * 9 + pr); b.reset = 0;
    for (int t = 0; t < 40000; t++) {
      if (t == 20) b.reset = 1;
      bool stop = (t / 3000) % 4 == 3;
      b.wish = rand() % 8 < pw; b.take = !stop && rand() % 8 < pr;
      b.clock = 0; b.eval(); b.clock = 1; b.eval();
    }
    printf("%d %d bad=%d got=%u most=%d\\n", pw, pr, b.bad, b.got, b.most);
  }
}
"""


@pytest.mark.parametrize("regions", [[0, 1], [2, 1, 0]])
def test_every_word_arrives_once_and_in_order(tmp_path, regions):
    lines = assemble._far({"from": "a.o", "to": "b.i", "depth": 32, "regions": regions}, "w", 32)
    (tmp_path / "bench.v").write_text(assemble.FAR.read_text() + BENCH % "\n".join(lines))
    (tmp_path / "main.cpp").write_text(MAIN)
    done = subprocess.run(f"{machine.fact('verilator')} --cc --exe --build -Wno-fatal -Wno-lint -Wno-style --top-module bench bench.v main.cpp "
                          f"&& ./obj_dir/Vbench", shell=True, cwd=tmp_path, capture_output=True, text=True)
    rows = [dict(x.split("=") for x in line.split()[2:]) for line in done.stdout.splitlines() if "bad=" in line]
    assert len(rows) == 64, done.stderr[-800:]
    assert all(r["bad"] == "0" and int(r["most"]) <= 31 for r in rows)
    assert max(int(r["most"]) for r in rows) >= 24                  # a reader that stops leaves the FIFO nearly full
    assert int(rows[-1]["got"]) > 0.7 * 40000                       # a word a cycle, but for the reader's stops
