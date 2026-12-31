"""The control slave of the linked kernel: a host that starts the next run as soon as it reads ap_ready, as XRT does with
queued runs, must never start one in the middle of another (found on the card, 2026-12-25)."""
import subprocess

from tests import common  # noqa: F401  (puts src on sys.path)
import machine
from vitis import kernel_ports

CORE = """
module top_level(input clock, input reset, input start_port, input cache_reset, input [31:0] dram_0, output m_axi_none, output reg done_port);
  assign m_axi_none = 0;
  reg [5:0] left = 0; reg lost = 0;                      // 40 cycles a run; one that is started again never ends
  always @(posedge clock) begin
    done_port <= 0;
    if (!reset) begin left <= 0; lost <= 0; end
    else if (start_port) begin if (left != 0) lost <= 1; left <= 40; end
    else if (left != 0 && !lost) begin left <= left - 1; if (left == 1) done_port <= 1; end
  end
endmodule
"""
HOST = """
module host(input clk);
  reg [15:0] t = 0; reg awv = 0, wv = 0, arv = 0; reg [7:0] starts = 0, dones = 0; reg [31:0] wdata = 1;
  wire awr, wr, arr, rv, bv, done; wire [31:0] rd; wire [1:0] rr, br; reg started = 0;
  panda dut(.ap_clk(clk), .ap_rst_n(t > 4), .ap_done(done), .ap_ready(), .cache_reset(1'b0),
    .s_axi_control_AWVALID(awv), .s_axi_control_AWREADY(awr), .s_axi_control_AWADDR(8'h0), .s_axi_control_WVALID(wv),
    .s_axi_control_WREADY(wr), .s_axi_control_WDATA(wdata), .s_axi_control_WSTRB(4'hf), .s_axi_control_BVALID(bv),
    .s_axi_control_BREADY(1'b1), .s_axi_control_BRESP(br), .s_axi_control_ARVALID(arv), .s_axi_control_ARREADY(arr),
    .s_axi_control_ARADDR(8'h0), .s_axi_control_RVALID(rv), .s_axi_control_RREADY(1'b1), .s_axi_control_RDATA(rd),
    .s_axi_control_RRESP(rr));
  always @(posedge clk) begin
    t <= t + 1;
    if (done) dones <= dones + 1;
    if (awv && awr) awv <= 0;
    if (wv && wr) wv <= 0;
    if (arv && arr) arv <= 0;
    if (t > 10 && !awv && !wv && !arv && !rv) begin
      if (!started) begin awv <= 1; wv <= 1; starts <= starts + 1; started <= 1; end
      else if (!bv) arv <= 1;
    end
    if (rv && (rd[3] | rd[1])) started <= starts == 4;   // ready (or done): the next start; the fourth is the last
    if (t == 2000) begin $display("starts %0d dones %0d", starts, dones); $finish; end
  end
endmodule
"""


def test_a_queued_start_waits_for_the_end_of_the_run(tmp_path):
    (tmp_path / "all.v").write_text("`timescale 1ns/1ps\n" + kernel_ports.wrapper([("output", "", "m_axi_none")], 1) + kernel_ports.control_slave(1)
                                    + CORE + HOST)
    (tmp_path / "main.cpp").write_text('#include "Vhost.h"\nint main() { Vhost h; while (!Verilated::gotFinish()) { h.clk = !h.clk; h.eval(); } }\n')
    subprocess.run([machine.fact("verilator"), "--cc", "--exe", "--build", "-Wno-fatal", "--top-module", "host", "all.v", "main.cpp"],
                   cwd=tmp_path, check=True, capture_output=True)
    out = subprocess.run([tmp_path / "obj_dir" / "Vhost"], capture_output=True, text=True, timeout=60).stdout
    assert "starts 4 dones 4" in out


def test_a_bank_above_4_gb_gets_the_rest_of_its_address():
    signals = [(d, w, f"m_axi_gmem{i}_{n}") for i in range(3) for d, w, n in (("output", "[31:0]", "araddr"), ("output", "[31:0]", "awaddr"), ("output", "", "arvalid"))]
    before = kernel_ports.wrapper(signals, 3)
    assert kernel_ports.wrapper(signals, 3, [0, 5, 7]) == before                 # the first eight banks: nothing changes
    text = kernel_ports.wrapper(signals, 3, [2, 8, 31])
    for line in ("output [31:0] m_axi_gmem0_araddr", "output [63:0] m_axi_gmem1_araddr", ".m_axi_gmem1_araddr(m_axi_gmem1_araddr[31:0])",
                 "assign m_axi_gmem1_araddr[63:32] = 32'd1;", "assign m_axi_gmem2_awaddr[63:32] = 32'd3;", ".m_axi_gmem2_arvalid(m_axi_gmem2_arvalid)"):
        assert text.count(line) == 1, line
    assert "m_axi_gmem0_araddr[63:32]" not in text
