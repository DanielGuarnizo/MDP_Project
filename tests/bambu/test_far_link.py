"""The links with registers and those whose words go over in pieces: every word arrives once and in order, whatever the writer and the reader do, and
the FIFO never overflows. And the FIFO of a module to itself, whose words come back after as many others as it holds."""
import subprocess

import pytest

import tests.bambu.common  # noqa: F401  (the path to src/)
import machine
from bambu import assemble

BENCH = """module bench(input clock, input reset, input wish, input take, output reg bad, output reg [31:0] got, output reg [5:0] most);
  reg [31:0] sent; wire w_full_n, w_empty_n; wire [BITS-1:0] w_dout; wire [BITS-1:0] w_din = word(sent);
  function [BITS-1:0] word(input [31:0] n); integer i; for (i = 0; i < BITS / 32; i = i + 1) word[32*i+:32] = n * 32'h9e3779b1 ^ i; endfunction
  wire w_write = wish; wire w_read = take & w_empty_n;        // a writer pushes whether there is room or not: only then the word is taken
%s
  always @(posedge clock) if (!reset) begin sent <= 0; got <= 0; bad <= 0; most <= 0; end else begin
    if (w_write & w_full_n) sent <= sent + 1;
    if (w_read) begin got <= got + 1; if (w_dout != word(got)) bad <= 1; end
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


def _run(folder, verilog, main):
    (folder / "bench.v").write_text(verilog)
    (folder / "main.cpp").write_text(main)
    done = subprocess.run(f"{machine.fact('verilator')} --cc --exe --build -Wno-fatal -Wno-lint -Wno-style --top-module bench bench.v main.cpp "
                          f"&& ./obj_dir/Vbench", shell=True, cwd=folder, capture_output=True, text=True)
    return [dict(x.split("=") for x in line.split() if "=" in x) for line in done.stdout.splitlines() if "bad=" in line], done.stderr[-800:]


@pytest.mark.parametrize("bits, link", [(32, {"regions": [0, 1]}), (32, {"regions": [2, 1, 0]}), (64, {"pieces": 2}), (64, {"pieces": 2, "regions": [0, 1]}),
                                        (128, {"pieces": 4, "regions": [2, 1, 0]}), (512, {"pieces": 8, "regions": [0, 1, 2]})])
def test_every_word_arrives_once_and_in_order(tmp_path, bits, link):
    pieces = link.get("pieces", 1)
    lines = assemble._far({"from": "a.o", "to": "b.i", "depth": 32, **link}, "w", bits, ["reset"] * max(1, len(link.get("regions", ()))))
    rows, error = _run(tmp_path, assemble.FAR.read_text() + BENCH.replace("BITS", str(bits)) % "\n".join(lines), MAIN)
    assert len(rows) == 64, error
    assert all(r["bad"] == "0" and int(r["most"]) <= 31 for r in rows)
    assert max(int(r["most"]) for r in rows) >= 23                  # a reader that stops leaves the FIFO nearly full
    assert int(rows[-1]["got"]) > 0.7 * 40000 / pieces              # a word every so many cycles, but for the reader's stops


BURST = """module bench(input clock, input reset, input wish, input take, output reg bad, output reg [31:0] got, output reg [5:0] most);
  reg [31:0] sent, got_b; reg [1:0] state; reg [6:0] later;
  function [63:0] word(input [31:0] n); word = {n * 32'h9e3779b1, ~n}; endfunction
%s
  assign w_din = word(sent);
  assign w_write = state < 2 && (wish || state == 1);       // a loop of four cycles that writes in the first two, and waits there for room
  assign w_p_full_n = a_full_n & b_full_n;
  assign a_read = take & a_empty_n;
  assign b_read = later[6] & b_empty_n;                     // the second reader does some cycles later what the first one does
  always @(posedge clock) if (!reset) begin sent <= 0; got <= 0; got_b <= 0; bad <= 0; most <= 0; state <= 0; end else begin
    later <= {later[5:0], take};
    if (w_write & w_full_n) sent <= sent + 1;
    if (state >= 2 || w_write & w_full_n) state <= state + 1;
    if (a_read) begin got <= got + 1; if (a_dout != word(got)) bad <= 1; end
    if (b_read) begin got_b <= got_b + 1; if (b_dout != word(got_b)) bad <= 1; end
    if (sent - got > 63 || sent - got_b > 63) bad <= 1;
    if (a_i.words > most) most <= a_i.words;
    if (b_i.words > most) most <= b_i.words;
  end
endmodule
"""


@pytest.mark.parametrize("regions, registers", [((None, [0, 1]), 2), (([1, 0], [1, 2]), 3), (([0, 1, 2], [0, 1]), 3), (([0, 1, 2], [0, 1, 2]), 3)])
def test_bursts_reach_every_reader_in_halves(tmp_path, regions, registers):
    lines, shared = assemble._sender("w", 64, 0, "reset"), set()
    for name, passed in zip("ab", regions):
        link = {"from": "f.o", "to": f"{name}.i", "depth": 32, "pieces": 2, "burst": 2, **({"regions": passed} if passed else {})}
        lines += assemble._reader(link, name, "w", 64, {r: "reset" for r in passed or ()}, "reset", shared)
    assert sum("link_ahead" in x for x in lines) == registers          # one in each region they pass, not one for each reader
    rows, error = _run(tmp_path, assemble.FAR.read_text() + BURST % "\n".join(lines), MAIN)
    assert len(rows) == 64, error
    assert all(r["bad"] == "0" and int(r["most"]) <= 31 for r in rows)
    assert int(rows[-1]["got"]) > 0.98 * 40000 * 3 / 4 / 2      # the readers rest for a quarter of the time; else a word goes over every two cycles


LEVELS = """module bench(input clock, input reset, input wish, input take, output reg bad, output reg [31:0] got, output reg [5:0] most);
  reg [31:0] sent, got_b; reg room; reg [2:0] on; reg [6:0] later; wire [63:0] w_din; wire w_write, w_full_n;
  function [63:0] word(input [31:0] n); word = {n * 32'h9e3779b1, ~n}; endfunction
%s
  assign w_din = word(sent);
  assign w_write = on[2];                                   // what is in the levels of a loop of one state comes out, whatever the FIFOs say
  assign w_full_n = a_full_n & b_full_n;
  assign a_read = take & a_empty_n;
  assign b_read = later[6] & b_empty_n;
  always @(posedge clock) if (!reset) begin sent <= 0; got <= 0; got_b <= 0; bad <= 0; most <= 0; room <= 0; on <= 0; later <= 0; end else begin
    later <= {later[5:0], take}; room <= w_full_n; on <= {on[1:0], room & wish};
    if (w_write) sent <= sent + 1;
    if (a_read) begin got <= got + 1; if (a_dout != word(got)) bad <= 1; end
    if (b_read) begin got_b <= got_b + 1; if (b_dout != word(got_b)) bad <= 1; end
    if (sent - got > 63 || sent - got_b > 63) bad <= 1;
    if (a_i.words > most) most <= a_i.words;
    if (b_i.words > most) most <= b_i.words;
  end
endmodule
"""


@pytest.mark.parametrize("regions, registers", [((None, [0, 1]), 2), ((None, None), 0), (([1, 0], [1, 2]), 3), (([0, 1, 2], [0, 1, 2]), 3)])
def test_a_writer_of_one_state_reaches_every_reader_with_a_word_a_cycle(tmp_path, regions, registers):
    lines, shared = [], set()
    for name, passed in zip("ab", regions):
        link = {"from": "f.o", "to": f"{name}.i", "depth": 32, "burst": 1, "ahead": 5, **({"regions": passed} if passed else {})}
        lines += assemble._reader(link, name, "w", 64, {r: "reset" for r in passed or ()}, "reset", shared)
    assert sum("link_ahead" in x for x in lines) == registers
    rows, error = _run(tmp_path, assemble.FAR.read_text() + LEVELS % "\n".join(lines), MAIN)
    assert len(rows) == 64, error
    assert all(r["bad"] == "0" and int(r["most"]) <= 31 for r in rows)
    assert int(rows[-1]["got"]) > 0.98 * 40000 * 3 / 4


TOGETHER = """module bench(input clock, input reset, input wish, input take, output reg bad, output reg [31:0] got, output reg [5:0] most);
  reg [31:0] sent, got_b; reg [6:0] later;
  function [255:0] word(input [31:0] n); word = {4{n * 32'h9e3779b1, ~n}}; endfunction
%s
  assign w_din = word(sent);
  assign w_write = wish & w_full_n;                         // it gives a word only when every reader has room
  assign {into}_full_n = a_full_n & b_full_n;
  assign a_read = take & a_empty_n;
  assign b_read = later[6] & b_empty_n;
  always @(posedge clock) if (!reset) begin sent <= 0; got <= 0; got_b <= 0; bad <= 0; most <= 0; later <= 0; end else begin
    later <= {later[5:0], take};
    if (w_write) sent <= sent + 1;
    if (a_read) begin got <= got + 1; if (a_dout != word(got)) bad <= 1; end
    if (b_read) begin got_b <= got_b + 1; if (b_dout != word(got_b)) bad <= 1; end
    if (sent - got > 63 || sent - got_b > 63) bad <= 1;
    if (a_i.words > most) most <= a_i.words;
    if (b_i.words > most) most <= b_i.words;
  end
endmodule
"""


@pytest.mark.parametrize("pieces", [1, 2, 4, 8])
@pytest.mark.parametrize("regions, registers", [((None, [0, 1]), 2), ((None, None), 0), (([1, 0], [1, 2]), 3), (([0, 1, 2], [0, 1, 2]), 3)])
def test_the_words_of_a_writer_reach_all_that_take_them_together(tmp_path, regions, registers, pieces):
    """The weights of the groups that compute the same output channels in several rows of the output."""
    lines = assemble._sender("w", 256, pieces, "reset") if pieces > 1 else ["  wire [255:0] w_din; wire w_write, w_full_n;"]
    shared = set()
    for name, passed in zip("ab", regions):
        link = {"from": "f.o", "to": f"{name}.i", "depth": 32, "together": True, **({"pieces": pieces} if pieces > 1 else {}), **({"regions": passed} if passed else {})}
        lines += assemble._reader(link, name, "w", 256, {r: "reset" for r in passed or ()}, "reset", shared)
    assert sum("link_ahead" in x for x in lines) == registers
    rows, error = _run(tmp_path, assemble.FAR.read_text() + TOGETHER.replace("{into}", "w_p" if pieces > 1 else "w") % "\n".join(lines), MAIN)
    assert len(rows) == 64, error
    assert all(r["bad"] == "0" and int(r["most"]) <= 31 for r in rows)
    assert int(rows[-1]["got"]) > 0.95 * 40000 * 3 / 4 / pieces


STORED = """module bench(input clock, input reset, input wish, input take, output reg bad, output reg [31:0] got, output reg [5:0] most);
  reg [9:0] here; reg [31:0] mix; reg [9:0] p1, p2, p3; reg [2:0] on;
  function [63:0] word(input [9:0] n); word = {n * 32'h9e3779b1, ~{22'd0, n}}; endfunction
%s
  assign w_write = wish && here < 600;
  assign w_to = here;
  assign w_din = w_write ? word(here) : 64'd0;
  assign w_from = take ? here - 1 : mix[31:8] %% here;      // the one that was written a cycle before, or any
  always @(posedge clock) if (!reset) begin here <= 0; mix <= 1; got <= 0; bad <= 0; most <= 0; on <= 0; end else begin
    here <= here + w_write; mix <= mix * 32'd1103515245 + 12345;
    p1 <= w_from; p2 <= p1; p3 <= p2; on <= {on[1:0], here > 0};
    if (on[2]) begin got <= got + 1; if (w_dout != word(p3)) bad <= 1; end
  end
endmodule
"""


def test_a_pixel_can_be_read_in_the_cycle_after_it_was_written(tmp_path):
    lines = assemble._stored({"from": "f.store", "to": "f.look", "width_bits": 64, "depth": 600, "stored": 600}, "w", 10)
    rows, error = _run(tmp_path, assemble.STORE.read_text() + STORED % "\n".join(lines), MAIN)
    assert len(rows) == 64, error
    assert all(r["bad"] == "0" and int(r["got"]) > 39_000 for r in rows)


ASKED = """module bench(input clock, input reset, input wish, input take, output reg bad, output reg [31:0] got, output reg [31:0] none);
  reg [31:0] sent; reg [2:0] state; reg asks; wire w_full_n, w_empty_n, w_read; wire [63:0] w_dout; wire [63:0] w_din = {~sent, sent | 32'h80000000};
  wire w_write = wish & w_full_n; wire w_soon;
%s
  // a loop made by Bambu: in the first cycle of its state LATE it writes the bit of its next read, in state 1 it reads, as soon as it can
  reg first, ahead; wire in_read = state == 1, in_ask = state == LATE;
  assign q_write = first & (state == 0 | in_ask); assign q_din = state == 0 ? 1'b1 : ahead; assign g_read = in_read & g_empty_n;
  wire move = !in_read | g_empty_n;
  always @(posedge clock) if (!reset) begin sent <= 0; got <= 0; none <= 0; bad <= 0; state <= 0; first <= 1; asks <= 1; ahead <= 0; end else begin
    if (w_write) sent <= sent + 1;
    first <= move;
    if (move) state <= state == 0 ? 1 : state == 1 ? 2 : 1;
    if (in_read & ~asks & ~g_empty_n) bad <= 1;                // a read that takes no word waits for none
    if (g_read) begin
      if (asks) begin got <= got + 1; if (g_dout != {~got, got | 32'h80000000}) bad <= 1; end
      else begin none <= none + 1; if (g_dout[31:0] != 0) bad <= 1; end
    end
    if (state == 2) begin asks <= ahead; ahead <= take; end
  end
endmodule
"""


@pytest.mark.parametrize("late", [1, 2])
@pytest.mark.parametrize("link", [{}, {"regions": [0, 1]}, {"pieces": 2}])
def test_a_reader_gets_a_word_only_where_it_asks_for_one(tmp_path, link, late):
    """Whether it writes the bit of its next read in the state of the read before or in the one between them."""
    link = {"from": "a.o", "to": "b.i", "depth": 32, "on_demand": "q", **link}
    fifo = assemble._far(link, "w", 64, ["reset"] * max(1, len(link.get("regions", ())))) if len(link) > 4 else [
        f"  dataflow_fifo #(.QUEUESIZE_LOG(5), .BITSIZE_din(64), .BITSIZE_dout(64)) w_i (.clock(clock), .reset(reset), .din(w_din), .write(w_write),",
        f"    .full_n(w_full_n), .dout(w_dout), .read(w_read), .empty_n(w_empty_n){assemble._soon(link, 'w')});"]
    verilog = "".join(f.read_text() for f in (assemble.FAR, assemble.FIFO, assemble.ON_DEMAND))
    rows, error = _run(tmp_path, verilog + ASKED.replace("LATE", str(late)) % "\n".join(fifo + assemble._on_demand("w", "g", "q", 64, "reset")),
                       MAIN.replace("most=%d", "none=%d").replace("b.most", "b.none"))
    assert len(rows) == 64, error
    assert all(r["bad"] == "0" and int(r["got"]) > 1000 for r in rows) and min(int(r["none"]) for r in rows[:7]) > 1000


HELD = """module bench(input clock, input reset, input move, output reg bad, output reg [31:0] got);
  wire [63:0] dout; reg [31:0] sent;
  held_fifo #(.LOG(6), .BITS(64), .HELD(44)) f (.clock(clock), .reset(reset), .din({~sent, sent}), .write(move & later), .full_n(),
    .dout(dout), .read(move), .empty_n());
  reg later;                      // the module writes a word for each one it reads, some cycles later
  always @(posedge clock) if (!reset) begin sent <= 0; got <= 0; bad <= 0; later <= 0; end else begin
    later <= 1;
    if (move & later) sent <= sent + 1;
    if (move) begin got <= got + 1; if (got >= 44 && dout != {~(got - 44), got - 44}) bad <= 1; end
  end
endmodule
"""
HELD_MAIN = """#include "Vbench.h"
#include <cstdio>
#include <cstdlib>
int main() {
  for (int p = 1; p <= 8; p++) {
    Vbench b; srand(p); b.reset = 0;
    for (int t = 0; t < 20000; t++) {
      if (t == 20) b.reset = 1;
      b.move = t > 23 && rand() % 8 < p;
      b.clock = 0; b.eval(); b.clock = 1; b.eval();
    }
    printf("bad=%d got=%u\\n", b.bad, b.got);
  }
}
"""


def test_the_words_a_module_keeps_come_back_in_their_order(tmp_path):
    rows, error = _run(tmp_path, assemble.HELD.read_text() + HELD, HELD_MAIN)
    assert len(rows) == 8 and all(r["bad"] == "0" and int(r["got"]) > 2000 for r in rows), (rows, error)
