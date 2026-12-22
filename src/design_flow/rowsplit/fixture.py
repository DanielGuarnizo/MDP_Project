#!/usr/bin/env python3
"""Composed RTL fixture of a row-split kernel: the WHOLE assembled kernel against the bit-exact
golden, at a layer small enough to simulate.

    fixture.py <stage-2 dir> <out dir> [--verilog1 DIR] [--latency 40] [--seed 3]
    fixture.py <verilog1 dir> <out dir> --M --C --P --Q --R --S [--cols 8] [--stages 4]   (legacy)

Everything comes from stage 2's record (stage2.json): the layer, the row groups' (chunk, tap)
pairs, the masters per afeed, the weight feeders (p_w) and the AXI bundles of the topology. Buffers and golden come from
host_data.buffers(), so the fixture and the board share one layout and THE CONTRACT's
accumulation order. Everything between the AXI ports is the assembled kernel (Bambu modules
+ dataflow_fifo); the AXI slaves (codegen.systolic.mesh.gen_axi_slave) model a memory
LATENCY in cycles and up to 16 outstanding requests -- one slave per bundle, any number.

Slave names: input bundle i is instance `in<i>`; the one output bundle is instance `mem9`
in every fixture, because the Verilator harness (/scratch/dguarnizo/ffsim64/vl/to_vl.py,
run by build_run.sh) reads the result from `mem9.mem` (it was written for the 10-bundle
4 x 8 kernel, whose output is bundle 9). tb_rp2.v also runs in xsim as it is.
The legacy form (no contract in the stage-2 record) is the 4 x 8 kernel's layout: `stages`
groups of one chunk each, 2 masters per afeed.
"""
import argparse, json, sys, re, pathlib, numpy as np
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent))                  # src/
sys.path.insert(0, str(HERE))
from codegen.systolic.mesh import gen_axi_slave
from host_data import buffers, hw_layer, legacy_pairs, pad_input, pad_input_lin

ap = argparse.ArgumentParser()
ap.add_argument("src", help="stage-2 dir (stage2.json), or a verilog1 dir with the legacy flags")
ap.add_argument("out")
for d_ in ("M", "C", "P", "Q", "R", "S"):
    ap.add_argument(f"--{d_}", type=int)
ap.add_argument("--cols", type=int, default=8); ap.add_argument("--stages", type=int, default=4)
ap.add_argument("--verilog1", help="assembled kernel (default <stage-2 dir>/verilog1)")
ap.add_argument("--latency", type=int, default=40); ap.add_argument("--seed", type=int, default=3)
ap.add_argument("--max-cycles", type=int, default=2_000_000)
A = ap.parse_args()
SRC, OUT = pathlib.Path(A.src), pathlib.Path(A.out); OUT.mkdir(parents=True, exist_ok=True)
rec = json.loads((SRC / "stage2.json").read_text()) if (SRC / "stage2.json").exists() else None
if rec and "params" in rec:
    wl, pr = rec["workload"], rec["params"]
    M, C, P, Q, R, S = (wl[k] for k in ("M", "C", "P", "Q", "R", "S"))
    COLS, MASTERS, P_W = pr["cols"], pr["masters_per_afeed"], pr.get("p_w", 1)
    GP = pr["group_pairs"]
    LIN = rec["derived"]["n_pos"] if pr.get("linear") else 0   # linear positions (polar_512/padw)
    FLOW = pr.get("grp_ctrl") == "flow"
    RED = pr.get("reduce", "drain")     # the group partials: the drain's tree or the chain's fold
    V = pathlib.Path(A.verilog1) if A.verilog1 else SRC / "verilog1"
    NB_TOPO = len(rec["topology"]["bundles"])
else:
    if A.M is None:
        sys.exit("no contract in the stage-2 record: give --M --C --P --Q --R --S (legacy form)")
    M, C, P, Q, R, S = A.M, A.C, A.P, A.Q, A.R, A.S
    COLS, MASTERS, P_W = A.cols, 2, 1
    GP = legacy_pairs(C, R, S, A.stages)
    LIN = 0
    FLOW = False
    RED = "drain"
    V = pathlib.Path(A.verilog1) if A.verilog1 else \
        SRC / "verilog1" if (SRC / "verilog1" / "top_level.v").exists() else SRC
    NB_TOPO = A.stages * MASTERS + 2
LAT = A.latency
H, W = P + R - 1, Q + S - 1
rng = np.random.default_rng(A.seed)
x = rng.uniform(-1, 1, (C, H, W)).astype(np.float32)
w = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
if LIN:                         # linear positions: zero rows appended, the golden in linear order
    x = pad_input_lin(x, P, Q, R, S, LIN)
elif hw_layer(P, Q) != (P, Q):  # padded grid: the buffers and the golden are the padded layer's
    x = pad_input(x, P, Q, R, S)

def hexwords(b):   # bytes -> one 32-bit little-endian word per line
    a = np.frombuffer(b, dtype="<u4")
    return "\n".join(f"{v:08x}" for v in a) + "\n"
named, gold, _ = buffers(x, w, COLS, group_pairs=GP, masters=MASTERS, p_w=P_W, linear=LIN, reduce=RED, flow=FLOW)
NIN = len(named) - 1                     # input bundles: the afeeds' masters + the p_w weight feeders
OUTB = NIN                               # the output bundle is the last one (the writer)
assert len(named) == NB_TOPO, (len(named), NB_TOPO)
bufs = {i: named[f"dram_{i}"] for i in range(NIN)}
OUT_WORDS = len(gold) // 4
for i, b in bufs.items():
    (OUT / f"mem{i}.hex").write_text(hexwords(b))
(OUT / "golden.hex").write_text(hexwords(gold))

# ---- ports of the assembled top
t = (V / "top_level.v").read_text(errors="ignore")
m = re.search(r"^module top_level\s*\((.*?)\);", t, re.S | re.M)
ports = [p.strip() for p in m.group(1).replace("\n", " ").split(",") if p.strip()]
def decl(p):
    mm = re.search(r"\b(input|output)\s*(\[(\d+):0\])?\s*" + re.escape(p) + r"\s*;", t)
    return mm.group(1), (int(mm.group(3)) + 1 if mm.group(3) else 1)
SL = ["arid", "araddr", "arlen", "arsize", "arburst", "arvalid", "arcache", "arready",
      "rid", "rdata", "rresp", "rlast", "rvalid", "rready",
      "awid", "awaddr", "awlen", "awsize", "awburst", "awvalid", "awready",
      "wdata", "wstrb", "wlast", "wvalid", "wready", "bid", "bresp", "bvalid", "bready"]
L = ["`timescale 1ns/1ps", "module tb_rp2;", f"  localparam OUT_WORDS = {OUT_WORDS};",
     "  reg clock = 0, reset = 0, start_port = 0;", "  always #2 clock = ~clock;", "  wire done_port;"]
conn = []
for p in ports:
    d, wd = decl(p)
    if p in ("clock", "reset", "start_port", "done_port"):
        continue
    mm = re.match(r"m_axi_gmem(\d+)_(\w+)$", p)
    if mm:
        i, sgn = int(mm.group(1)), mm.group(2)
        L.append(f"  wire [{wd-1}:0] g{i}_{sgn};")
        if d == "input" and sgn not in SL:
            L.append(f"  assign g{i}_{sgn} = 0;")
        conn.append(f".{p}(g{i}_{sgn})")
    elif re.match(r"dram_\d+$", p):
        conn.append(f".{p}(32'd0)")
    elif p == "cache_reset":
        conn.append(f".{p}(1'b0)")
    else:
        conn.append(f".{p}()")
nmem = 1 + max(int(re.match(r"m_axi_gmem(\d+)_", p).group(1)) for p in ports if p.startswith("m_axi_gmem"))
assert nmem == NIN + 1, f"assembled top has {nmem} AXI bundles, the topology {NIN + 1}"
sizes = {i: len(bufs[i]) // 4 for i in range(NIN)}; sizes[OUTB] = OUT_WORDS
INST = {i: f"in{i}" for i in range(NIN)}; INST[OUTB] = "mem9"
L.append(f"  // AXI slaves: input bundle i = in<i>, output bundle {OUTB} = mem9 (the name the Verilator harness reads)")
for i in range(NIN + 1):
    init = f'"mem{i}.hex"' if i < NIN else '""'
    words = max(sizes[i] + 4096, 8192)
    L.append(f"  axi_mem #(.WORDS({words}), .INIT({init}), .LATENCY({LAT}), .OUTSTANDING(16)) {INST[i]} (.clock(clock), .reset(reset),")
    L.append("    " + ", ".join(f".{s}(g{i}_{s})" for s in SL) + ");")
L.append("  top_level dut (.clock(clock), .reset(reset), .start_port(start_port), .done_port(done_port),")
L.append("    " + ",\n    ".join(conn) + ");")
L.append("""
  initial begin reset = 0; start_port = 0; #41 reset = 1; #4 start_port = 1; #4 start_port = 0; end
  reg [31:0] gold [0:OUT_WORDS-1];
  integer i, bad, cycles, rd, wr;
  always @(posedge clock) if (reset) begin
    if (g0_arvalid && g0_arready) rd <= rd + 1;
    if (g{OUTB}_awvalid && g{OUTB}_awready) wr <= wr + 1;
  end
  initial begin rd = 0; wr = 0; end
  // done_port is a ONE-CYCLE pulse in Bambu's top: latch it, or a finished run reads as a timeout
  reg done_seen = 0;
  always @(posedge clock) if (done_port) done_seen <= 1;
  // per-bundle read counters (read them before sizing anything: a fixture cannot tell whether
  // a burst happens unless it counts it): AR handshakes, beats asked (sum of arlen + 1), R beats,
  // and the cycle of the bundle's last R beat
{AXICNT}
  reg ax_shown = 0;   // printed once done is latched (an always block: to_vl.py keeps it)
  always @(posedge clock) if (done_seen && !ax_shown) begin
    ax_shown <= 1;
{AXIPRINT}
  end
  initial begin
    $readmemh("golden.hex", gold);
    cycles = 0; wait (reset);
    while (!done_seen && cycles < {MAXC}) begin
      @(posedge clock); cycles = cycles + 1;
      if (cycles % 20000 == 0) $display("  progress cycle=%0d afeed0_reads=%0d out_writes=%0d", cycles, rd, wr);
    end
    repeat (200) @(posedge clock);
    if (!done_seen) begin $display("TOP RTL TIMEOUT after %0d cycles", cycles); $display("TOP RTL FAIL"); $finish; end
    bad = 0;
    for (i = 0; i < OUT_WORDS; i = i + 1)
      if (mem9.mem[i] !== gold[i]) begin bad = bad + 1;
        if (bad <= 8) $display("MISMATCH out[%0d] got=%h exp=%h", i, mem9.mem[i], gold[i]); end
    $display("TOP RTL: outputs=%0d mismatches=%0d cycles=%0d", OUT_WORDS, bad, cycles);
    if (bad == 0) $display("TOP RTL PASS"); else $display("TOP RTL FAIL");
    $finish;
  end
endmodule""".replace("{OUTB}", str(OUTB)).replace("{MAXC}", str(A.max_cycles))
         .replace("{AXICNT}", "\n".join(
             f"  integer ax{i}_ar = 0, ax{i}_beats = 0, ax{i}_r = 0, ax{i}_last = 0, ax{i}_first = -1, "
             f"ax{i}_q1 = 0, ax{i}_q3 = 0;\n"
             f"  always @(posedge clock) if (reset) begin\n"
             f"    if (g{i}_arvalid && g{i}_arready) begin ax{i}_ar <= ax{i}_ar + 1; "
             f"ax{i}_beats <= ax{i}_beats + g{i}_arlen + 1; if (ax{i}_first < 0) ax{i}_first <= cycles; end\n"
             f"    if (g{i}_rvalid && g{i}_rready) begin ax{i}_r <= ax{i}_r + 1; ax{i}_last <= cycles;"
             f" if (ax{i}_r == {len(bufs[i]) // 256}) ax{i}_q1 <= cycles;"
             f" if (ax{i}_r == {3 * len(bufs[i]) // 256}) ax{i}_q3 <= cycles; end\n"
             f"  end" for i in range(NIN)))
         .replace("{AXIPRINT}", "\n".join(
             f'    $display("AXI bundle {i}: ar=%0d beats=%0d r=%0d last_r_cycle=%0d first_ar_cycle=%0d '
             f'r_quartile1_cycle=%0d r_quartile3_cycle=%0d (of {len(bufs[i]) // 64} buffer beats)", '
             f"ax{i}_ar, ax{i}_beats, ax{i}_r, ax{i}_last, ax{i}_first, ax{i}_q1, ax{i}_q3);"
             for i in range(NIN))))
(OUT / "tb_rp2.v").write_text("\n".join(L) + "\n")
# The memory latency is also a run-time plusarg (+LAT=<cycles>, default LATENCY = --latency): one
# Verilator build then measures several latencies (2026-12-15, wpath).
ax = gen_axi_slave("axi_mem", dw=512, latency=LAT)
for old, new in (("now + LATENCY;", "now + LAT_RT;"), ("rlat <= LATENCY[15:0];", "rlat <= LAT_RT[15:0];"),
                 ("\n    localparam AR_Q = 128;", '\n    integer LAT_RT;\n    initial if (!$value$plusargs("LAT=%d", '
                  'LAT_RT)) LAT_RT = LATENCY;\n    localparam AR_Q = 128;')):
    assert ax.count(old) == 1, old
    ax = ax.replace(old, new)
(OUT / "axi_mem.v").write_text(ax)
print(f"fixture in {OUT}: {len(GP)} groups x {len(GP[0])} pairs, cols {COLS}, out words {OUT_WORDS}, "
      f"{NIN + 1} AXI slaves, mem sizes {sizes}, latency {LAT}")
