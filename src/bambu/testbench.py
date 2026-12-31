"""The testbench of a whole kernel: one memory behind every AXI master, loaded with the layer's data, and the kernel's
output compared word by word with the output it must write (input_data/, from the C generator).

It runs in Verilator and in xsim. It counts the cycles from the reset to the kernel's done, and per input master the
read requests and the beats they ask for. It stops when the memories stay idle for IDLE cycles: the kernel hangs.

A layer in strips takes a start for each, with the addresses of its data. The host needs hundreds of cycles between two of them, the testbench GAP."""
import pathlib
import re

import numpy as np

from steps import need

IDLE = 200_000
GAP = 20                    # cycles, not counted
# the signals the memory has (axi_memory.v); the kernel's other inputs are tied to 0
MEMORY = ("arid", "araddr", "arlen", "arvalid", "arcache", "arready", "rid", "rdata", "rresp", "rlast", "rvalid", "rready",
          "awid", "awaddr", "awvalid", "awready", "wdata", "wstrb", "wlast", "wvalid", "wready", "bid", "bresp", "bvalid", "bready")


def write(folder, kernel, data, bundles, outputs=1, strips=None):
    """folder: where the simulators run; kernel: the Verilog of top_level; data: the layer's input_data; bundles: the
    number of AXI masters, the last `outputs` of them the output's. strips: {"count", "bytes": of each buffer, from one strip to the next, and those with data}."""
    count, part = (strips["count"], strips["bytes"]) if strips else (1, None)
    first = bundles - outputs
    words = {k: _hex(data / f"dram_{k}.bin", folder / f"memory{k}.hex") for k in range(first)}
    words.update({k: _hex(data / f"golden_dram_{k}.bin", folder / f"golden{k}.hex") for k in range(first, bundles)})
    total = sum(words[k] for k in range(first, bundles))
    m = re.search(r"^module top_level\((.*?)\);(.*?)^endmodule", kernel, re.S | re.M)
    declared = {name: (direction, int(high) + 1 if high else 1) for direction, high, name in
                re.findall(r"^  (input|output) (?:\[(\d+):0\] )?(\w+);", m.group(2), re.M)}
    axi = [p for p in declared if p.startswith("m_axi_")]
    need({int(re.match(r"m_axi_gmem(\d+)_", p).group(1)) for p in axi} == set(range(bundles)),
         f"the kernel's AXI masters are not the design's {bundles}")
    V = ["`timescale 1ns/1ps", "module testbench(input clock);", f"  localparam WORDS = {total};",
         "  reg [31:0] t = 0;", "  always @(posedge clock) t <= t + 1;",
         "  wire reset = t >= 10;", "  reg again = 0;", "  wire start = t == 11 || again;", "  wire done_port;"]
    for p in axi:
        direction, bits = declared[p]
        V.append(f"  wire [{bits - 1}:0] {p};")
        if direction == "input" and p.split("_", 3)[3] not in MEMORY:
            V.append(f"  assign {p} = 0;")
    for k in range(bundles):
        init = f"memory{k}.hex" if k < first else ""
        V.append(f'  axi_memory #(.WORDS({max(words[k] + 4096, 8192)}), .INIT("{init}")) memory{k} (.clock(clock), .reset(reset),\n    '
                 + ", ".join(f".{s}(m_axi_gmem{k}_{s})" for s in MEMORY) + ");")
    if strips:
        V.append("  reg [31:0] strip = 0, gap = 0;")
    V.append("  top_level kernel (.clock(clock), .reset(reset), .start_port(start), .done_port(done_port), .cache_reset(1'b0),\n    "
             + ",\n    ".join([f".dram_{k}(strip * 32'd{part[k][0]})" if strips else f".dram_{k}(32'd0)" for k in range(bundles)] + [f".{p}({p})" for p in axi]) + ");")
    V.append("  integer " + ", ".join(f"requests{k} = 0, beats{k} = 0" for k in range(first)) + ";")
    V.append("  always @(posedge clock) if (reset) begin")
    V += [f"    if (m_axi_gmem{k}_arvalid && m_axi_gmem{k}_arready) begin requests{k} <= requests{k} + 1; "
          f"beats{k} <= beats{k} + m_axi_gmem{k}_arlen + 1; end" for k in range(first)]
    V.append("  end")
    moves = [f"(m_axi_gmem{k}_rvalid && m_axi_gmem{k}_rready)" for k in range(first)] \
        + [f"(m_axi_gmem{k}_wvalid && m_axi_gmem{k}_wready)" for k in range(first, bundles)]
    report = "\n".join(f'        $display("MASTER {k} requests=%0d beats=%0d buffer={words[k] // 16}", requests{k} / run, beats{k} / run);'
                       for k in range(first))
    golden = "\n".join(f"  reg [31:0] golden{k} [0:{words[k] - 1}];\n  initial $readmemh(\"golden{k}.hex\", golden{k});"
                       for k in range(first, bundles))
    compare = "\n".join(f"""        for (i = 0; i < {words[k]}; i = i + 1)
          if (memory{k}.mem[i] !== golden{k}[i]) begin
            wrong = wrong + 1;
            if (wrong <= 8) $display("MISMATCH buffer {k} word %0d: %h, expected %h", i, memory{k}.mem[i], golden{k}[i]);
          end""" for k in range(first, bundles))
    # what lies between the outputs of two strips is not written: it keeps the zeros of the start
    data_of = lambda k: f" if (i % {part[k][0] // 4} < {part[k][1] // 4})" if strips else ""         # noqa: E731
    wipe = "\n".join(f"        for (i = 0; i < {words[k]}; i = i + 1){data_of(k)} memory{k}.mem[i] = 32'hdeadbeef;" for k in range(first, bundles))
    # the end of a strip starts the next one
    next_strip = f"""
    if (done_port && strip != {count - 1}) begin finished <= 0; gap <= {GAP}; strip <= strip + 1; end
    if (gap != 0) gap <= gap - 1;
    if (gap == 1) again <= 1;""" if strips else ""
    V.append(f"""  // done_port is a one-cycle pulse. The memory still takes the last writes after it: wait 1,000 cycles.
{golden}
  reg finished = 0;
  integer cycles = 0, idle = 0, after = 0, wrong = 0, run = 1, starts = 1, i;
  initial if (!$value$plusargs("STARTS=%d", starts)) starts = 1;
  wire moved = {" || ".join(moves)};
  always @(posedge clock) if (reset) begin
    again <= 0;
    if (done_port) finished <= 1;{next_strip}
    if (!finished) begin
      cycles <= cycles + 1;
      idle <= moved ? 0 : idle + 1;
      if (idle == {IDLE}) begin
        $display("RESULT hangs: no memory traffic for {IDLE} cycles, at cycle %0d", cycles);
        $finish;
      end
    end else begin
      after <= after + 1;
      if (after == 1000) begin
{compare}
{report}
        if (wrong != 0 || run == starts) begin
          $display("RESULT words=%0d wrong=%0d cycles=%0d starts=%0d", WORDS, wrong, cycles{f" - {GAP * (count - 1)}" if strips else ""}, run);
          $finish;
        end
        // start it again without a reset, as the host does: what a run leaves behind must not reach the next one
{wipe}
        run = run + 1;
        finished <= 0; after <= 0; cycles <= 0; idle <= 0; again <= 1;{" strip <= 0;" if strips else ""}
      end
    end
  end
endmodule""")
    (folder / "testbench.v").write_text("\n".join(V) + "\n")
    (folder / "clock.v").write_text("`timescale 1ns/1ps\nmodule clock;       // xsim's top: drives the testbench's clock\n"
                                    "  reg c = 0;\n  always #2 c = ~c;\n  testbench t(.clock(c));\nendmodule\n")
    return total


def _hex(source: pathlib.Path, target: pathlib.Path) -> int:
    """A buffer as one 32-bit word a line -> the number of words."""
    a = np.frombuffer(source.read_bytes(), "<u4")
    target.write_text("\n".join(f"{v:08x}" for v in a) + "\n")
    return len(a)
