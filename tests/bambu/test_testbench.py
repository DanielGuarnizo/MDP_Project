"""The testbench of a whole kernel (src/bambu/testbench.py), around a kernel that copies one beat from its first buffer to its second."""
import numpy as np
import pytest

import tests.common  # noqa: F401  (src/ on the import path)

import machine
import steps
from bambu import simulate

PORTS = {"clock": "input", "reset": "input", "start_port": "input", "done_port": "output", "cache_reset": "input", "dram_0": "input [31:0]", "dram_1": "input [31:0]",
         "m_axi_gmem0_araddr": "output [31:0]", "m_axi_gmem0_arlen": "output [7:0]", "m_axi_gmem0_arcache": "output [3:0]", "m_axi_gmem0_arvalid": "output",
         "m_axi_gmem0_arready": "input", "m_axi_gmem0_rdata": "input [511:0]", "m_axi_gmem0_rvalid": "input", "m_axi_gmem0_rready": "output",
         "m_axi_gmem1_awaddr": "output [31:0]", "m_axi_gmem1_awvalid": "output", "m_axi_gmem1_awready": "input", "m_axi_gmem1_wdata": "output [511:0]",
         "m_axi_gmem1_wstrb": "output [63:0]", "m_axi_gmem1_wlast": "output", "m_axi_gmem1_wvalid": "output", "m_axi_gmem1_wready": "input",
         "m_axi_gmem1_bvalid": "input", "m_axi_gmem1_bready": "output"}
COPY = "module top_level(" + ", ".join(PORTS) + ");\n" + "".join(f"  {kind} {name};\n" for name, kind in PORTS.items()) + """
  reg [2:0] state;
  reg [511:0] beat;
  assign m_axi_gmem0_araddr = dram_0, m_axi_gmem0_arlen = 0, m_axi_gmem0_arcache = 4'b1111, m_axi_gmem0_arvalid = state == 1, m_axi_gmem0_rready = state == 2;
  assign m_axi_gmem1_awaddr = dram_1, m_axi_gmem1_awvalid = state == 3, m_axi_gmem1_wdata = beat, m_axi_gmem1_wstrb = ~64'd0, m_axi_gmem1_wlast = 1;
  assign m_axi_gmem1_wvalid = state == 4, m_axi_gmem1_bready = state == 5, done_port = state == 6;
  always @(posedge clock)
    if (!reset) state <= 0;
    else case (state)
      0: if (start_port) state <= 1;
      1: if (m_axi_gmem0_arready) state <= 2;
      2: if (m_axi_gmem0_rvalid) begin beat <= m_axi_gmem0_rdata; state <= 3; end
      3: if (m_axi_gmem1_awready) state <= 4;
      4: if (m_axi_gmem1_wready) state <= 5;
      5: if (m_axi_gmem1_bvalid) state <= 6;
      default: state <= 0;
    endcase
endmodule
"""


def _simulated(tmp_path, count, kernel=COPY):
    """`count` beats, each in 4 KB of its own (a single one: a layer without strips) -> the results at the two latencies."""
    try:
        machine.fact("verilator")
    except steps.Refused as e:
        pytest.skip(str(e))
    data, step = tmp_path / f"data{count}", 4096 if count > 1 else 64
    data.mkdir()
    beats = np.zeros((count, step // 4), "<u4")
    beats[:, :16] = np.random.default_rng(3).integers(1, 1 << 32, (count, 16))
    for name in ("dram_0", "golden_dram_1"):
        (data / f"{name}.bin").write_bytes(beats.tobytes())
    folder = tmp_path / f"simulation{count}"
    words = simulate.prepare(folder, kernel, [], data, 2, 1, {"count": count, "bytes": [[step, 64]] * 2} if count > 1 else None)
    assert words == beats.size
    return simulate.verilator(folder)


def test_every_strip_is_a_start_with_its_own_part_of_the_buffers(tmp_path):
    one, three = (_simulated(tmp_path, n) for n in (1, 3))
    assert [r["memory_latency"] for r in three] == list(simulate.LATENCIES)
    for a, b in zip(one, three):
        assert abs(b["cycles"] - 3 * a["cycles"]) <= 6, "the time between two strips is the host's, not the kernel's"
    assert "strip" not in (tmp_path / "simulation1" / "testbench.v").read_text()


def test_a_kernel_that_leaves_a_strip_out_is_wrong(tmp_path):
    with pytest.raises(steps.Refused, match="the kernel is wrong"):
        _simulated(tmp_path, 3, COPY.replace("m_axi_gmem1_awaddr = dram_1", "m_axi_gmem1_awaddr = 0"))
