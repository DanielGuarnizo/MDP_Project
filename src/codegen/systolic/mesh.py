"""
Structural systolic-mesh generator.

WHY THIS EXISTS
---------------
Our HLS-only path is unroutable, and we measured exactly why. At 256 PE the
generated design fits the U55C comfortably (LUT 41.6%, BRAM 15.9%, DSP 3.1%) but
Vivado refuses to route it:

    ERROR: [VPL 35-5] Design is not routable as its vertical wire utilization
                      is 86.85 %.

Root cause, confirmed five independent ways (docs/BOTTLENECK_LOG.md #22): the
generated C computes "N independent products" in which every lane subscripts the
same shared on-chip arrays. That needs a global crossbar -- 1,493,843 mux signals
at 4096 PE, `total_area_muxes=inf`, and `Datapath_i` occupying 79-97% of every
congested window.

A systolic mesh removes the crossbar by construction. Each PE talks only to its
neighbours, so wiring per PE is O(1) in the mesh size rather than O(N):

      w (weights) enter NORTH, flow south
                |    |    |
      a  --> [PE]-[PE]-[PE] -->   activations enter WEST, flow east
      a  --> [PE]-[PE]-[PE] -->
                |    |    |
              partial sums drain SOUTH

Bambu generates the PE with real FIFO handshake ports (verified: pe.v exposes
a_in_{dout,empty_n,read}, a_out_{din,full_n,write}, ...), but Bambu has no
DATAFLOW construct and `--top-fname` is singular, so the COMPOSITION must be
ours. That is desirable here: the interconnect is the thing that must be
controlled, not delegated to a scheduler.

The mesh shape comes straight from FactorFlow: the product of the SACols factors
is the column count, the product of the SARows factors is the row count. For
ex12_u55c_routable that is SACols(Q:2,M:8)=16 by SARows(C:8,M:2)=16 = 256 PEs.
"""
from __future__ import annotations
from typing import List
import re


def _fifo_module(name: str = "sfifo") -> str:
    """A small synchronous FIFO, depth configurable, standard empty_n/full_n handshake.

    Depth matters: a systolic chain stalls if a FIFO is shallower than the
    downstream PE's pipeline latency. AutoSA's own conv design drops to II=32
    when its accumulator rotation is shallower than the FP add chain; the same
    rule applies to inter-PE channels.
    """
    return f"""
// ---------------------------------------------------------------------------
// {name}: synchronous FIFO with empty_n/full_n handshake, matching the port
// convention Bambu emits for `#pragma HLS interface port=X mode=fifo`.
// ---------------------------------------------------------------------------
module {name} #(parameter WIDTH = 32, parameter DEPTH = 4, parameter AW = 2) (
    input  wire              clock,
    input  wire              reset,
    input  wire [WIDTH-1:0]  din,
    input  wire              write,
    output wire              full_n,
    output wire [WIDTH-1:0]  dout,
    input  wire              read,
    output wire              empty_n
);
    reg [WIDTH-1:0] mem [0:DEPTH-1];
    reg [AW:0]      count;
    reg [AW-1:0]    rptr, wptr;

    assign full_n  = (count != DEPTH);
    assign empty_n = (count != 0);
    assign dout    = mem[rptr];

    always @(posedge clock) begin
        if (!reset) begin
            count <= 0; rptr <= 0; wptr <= 0;
        end else begin
            if (write && full_n)  begin mem[wptr] <= din; wptr <= wptr + 1'b1; end
            if (read  && empty_n) begin                   rptr <= rptr + 1'b1; end
            if      (write && full_n && !(read && empty_n)) count <= count + 1'b1;
            else if (read && empty_n && !(write && full_n)) count <= count - 1'b1;
        end
    end
endmodule
"""


def gen_mesh(rows: int, cols: int, pe_module: str = "pe",
             width: int = 32, fifo_depth: int = 4,
             psum_seed_internal: bool = True, pe_lat: int = 19,
             w_edge_depth: int = 0) -> str:
    """Emit a structural `systolic_mesh` of rows x cols weight-stationary PEs.

    DATAFLOW (derived from FactorFlow's mapping, not chosen arbitrarily):
      FF places a REDUCTION dim spatially across rows (SARows carries C:8), so the
      rows of a column each produce a partial product of the SAME output. Those
      partials must be summed, which the mesh does by flowing partial sums down
      each column and accumulating at every hop:

          w     load north->south, then held stationary in each PE
          a     flows west->east   (activations)
          psum  flows north->south, accumulating: psum_out = psum_in + a*w
          completed sums drain at the SOUTH edge

    Three independent chains, each neighbour-only. Every channel is a FIFO so
    adjacent PEs decouple and no global schedule is needed -- that decoupling is
    what keeps wiring local and is why this routes (230 MHz, zero congested
    windows) where the broadcast design was refused at 86.85% vertical wire use.
    """
    aw = max(1, (fifo_depth - 1).bit_length())
    # WEST-EDGE INPUT FIFOS ARE SIZED TO THE CHAIN'S OWN LATENCY (#99).
    #
    # The feeder writes all ROWS lanes on ONE cycle, gated on the AND of every
    # lane's room. A position needs rows*LAT cycles to traverse the psum chain,
    # during which rows 1..ROWS-1 cannot consume -- they are waiting on a
    # partial sum from above. Their input FIFOs fill, ONE full FIFO drops
    # a_ready for all of them, and row 0 starves: measured on the board at 69
    # cycles per output position, and in the composed fixture at 68.2 with row
    # 0's FIFO empty 98.6% of the time and `stall` never asserted.
    #
    # Throughput collapses to about depth/(rows*LAT). Sizing these twelve FIFOs
    # to cover the traversal removes it entirely -- the feeder's stall goes to
    # 0% and cost per position falls 68.2 -> 14.2. Deepening the other 304
    # FIFOs adds nothing (measured: identical), so only these are widened.
    edge_depth = 1 << max(aw, (rows * pe_lat - 1).bit_length())
    edge_aw = max(1, (edge_depth - 1).bit_length())
    # NORTH-EDGE WEIGHT FIFOS ARE UNDERSIZED BY CONSTRUCTION (#138).
    #
    # `S_WPUSH` pushes ROWS weights per column per pass, gated on the AND of
    # every column's `full_n`. At DEPTH=4 with ROWS=12 it MUST block after the
    # fourth, every pass, and then advances only as the PEs drain -- the board
    # counters measure `f_wpush` at 252.6 cycles/pass against the 12 the state
    # is designed to take, which is 48,508 cycles = 6.5% of the run.
    #
    # The composed fixture reports 12/pass (#125, #128), so it CANNOT see this:
    # it is the same blindness that made the drain fixture price dead states
    # (#137). #125's "285 unidentified cycles/pass, and it is memory latency"
    # was this stall, not latency.
    #
    # w_edge_depth=0 keeps the historical output byte for byte; a positive value
    # widens only the 16 north-edge weight FIFOs, which is the exact analogue of
    # the west-edge activation change above that bought the project's 45x.
    w_edge = w_edge_depth if w_edge_depth > 0 else fifo_depth
    w_edge_aw = max(1, (w_edge - 1).bit_length())
    L: List[str] = [
        "// AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.",
        f"// Weight-stationary systolic mesh {rows}x{cols} = {rows*cols} PEs, {width}-bit.",
        "// a: west->east   w: north->south (load, then stationary)   psum: north->south (accumulating)",
        "// Rationale + measurements: docs/BOTTLENECK_LOG.md findings #22, #25, #26.",
        "`timescale 1ns/1ps",
        _fifo_module("sfifo"),
        "",
        "module systolic_mesh #(",
        f"    parameter WIDTH = {width},",
        f"    parameter DEPTH = {fifo_depth}",
        ") (",
        "    input  wire clock,",
        "    input  wire reset,",
        "    input  wire start_port,",
        "    input  wire [31:0] n_w,",
        "    input  wire [31:0] n,",
        "    input  wire [31:0] n_pass,",
    ]
    for r in range(rows):
        L += [f"    input  wire [WIDTH-1:0] a_west_{r}_din,",
              f"    input  wire             a_west_{r}_write,",
              f"    output wire             a_west_{r}_full_n,"]
    for c in range(cols):
        L += [f"    input  wire [WIDTH-1:0] w_north_{c}_din,",
              f"    input  wire             w_north_{c}_write,",
              f"    output wire             w_north_{c}_full_n,",
              *([] if psum_seed_internal else [
                  f"    input  wire [WIDTH-1:0] psum_north_{c}_din,",
                  f"    input  wire             psum_north_{c}_write,",
                  f"    output wire             psum_north_{c}_full_n,"]),
              f"    output wire [WIDTH-1:0] psum_south_{c}_dout,",
              f"    output wire             psum_south_{c}_empty_n,",
              f"    input  wire             psum_south_{c}_read,"]
    L += ["    output wire done_port", ");", ""]

    # channels: a[r][0..cols], w[0..rows][c], psum[0..rows][c]
    for r in range(rows):
        for c in range(cols + 1):
            L += [f"    wire [WIDTH-1:0] a_{r}_{c}_dout, a_{r}_{c}_din;",
                  f"    wire a_{r}_{c}_empty_n, a_{r}_{c}_full_n, a_{r}_{c}_read, a_{r}_{c}_write;"]
    for r in range(rows + 1):
        for c in range(cols):
            L += [f"    wire [WIDTH-1:0] w_{r}_{c}_dout, w_{r}_{c}_din;",
                  f"    wire w_{r}_{c}_empty_n, w_{r}_{c}_full_n, w_{r}_{c}_read, w_{r}_{c}_write;",
                  f"    wire [WIDTH-1:0] p_{r}_{c}_dout, p_{r}_{c}_din;",
                  f"    wire p_{r}_{c}_empty_n, p_{r}_{c}_full_n, p_{r}_{c}_read, p_{r}_{c}_write;"]
    L.append("")

    # edges
    for r in range(rows):
        L += [f"    assign a_{r}_0_din   = a_west_{r}_din;",
              f"    assign a_{r}_0_write = a_west_{r}_write;",
              f"    assign a_west_{r}_full_n = a_{r}_0_full_n;",
              f"    assign a_{r}_{cols}_read = 1'b1;   // east spill drained"]
    for c in range(cols):
        L += [f"    assign w_0_{c}_din   = w_north_{c}_din;",
              f"    assign w_0_{c}_write = w_north_{c}_write;",
              f"    assign w_north_{c}_full_n = w_0_{c}_full_n;",
              f"    assign w_{rows}_{c}_read = 1'b1;   // weight chain spill drained",
              *([
                  # Every pass seeds the psum chain with ZERO, so streaming those
                  # values in from the feeder is pure waste: it was one third of
                  # everything the feeder emitted, and the feeder's emission rate
                  # is the bottleneck once the AXI cache lands (#44). Drive the
                  # north edge from a constant instead -- always ready, never
                  # empty, costs nothing.
                  f"    assign p_0_{c}_din   = {{WIDTH{{1'b0}}}};",
                  f"    assign p_0_{c}_write = p_0_{c}_full_n;",
              ] if psum_seed_internal else [
                  f"    assign p_0_{c}_din   = psum_north_{c}_din;",
                  f"    assign p_0_{c}_write = psum_north_{c}_write;",
                  f"    assign psum_north_{c}_full_n = p_0_{c}_full_n;"]),
              f"    assign psum_south_{c}_dout    = p_{rows}_{c}_dout;",
              f"    assign psum_south_{c}_empty_n = p_{rows}_{c}_empty_n;",
              f"    assign p_{rows}_{c}_read      = psum_south_{c}_read;"]
    L.append("")

    for r in range(rows):
        for c in range(cols + 1):
            # column 0 is the west edge, where the feeder writes. Non-edge
            # FIFOs keep the DEPTH *parameter* so the module stays
            # parameterisable; only the edge is pinned to a literal.
            _d, _a = ((str(edge_depth), edge_aw) if c == 0 else ("DEPTH", aw))
            L.append(f"    sfifo #(.WIDTH(WIDTH), .DEPTH({_d}), .AW({_a})) fa_{r}_{c} (.clock(clock), .reset(reset), "
                     f".din(a_{r}_{c}_din), .write(a_{r}_{c}_write), .full_n(a_{r}_{c}_full_n), "
                     f".dout(a_{r}_{c}_dout), .read(a_{r}_{c}_read), .empty_n(a_{r}_{c}_empty_n));")
    for r in range(rows + 1):
        for c in range(cols):
            _wd, _wa = ((str(w_edge), w_edge_aw) if (r == 0 and w_edge_depth > 0)
                        else ("DEPTH", aw))
            L.append(f"    sfifo #(.WIDTH(WIDTH), .DEPTH({_wd}), .AW({_wa})) fw_{r}_{c} (.clock(clock), .reset(reset), "
                     f".din(w_{r}_{c}_din), .write(w_{r}_{c}_write), .full_n(w_{r}_{c}_full_n), "
                     f".dout(w_{r}_{c}_dout), .read(w_{r}_{c}_read), .empty_n(w_{r}_{c}_empty_n));")
            L.append(f"    sfifo #(.WIDTH(WIDTH), .DEPTH(DEPTH), .AW({aw})) fp_{r}_{c} (.clock(clock), .reset(reset), "
                     f".din(p_{r}_{c}_din), .write(p_{r}_{c}_write), .full_n(p_{r}_{c}_full_n), "
                     f".dout(p_{r}_{c}_dout), .read(p_{r}_{c}_read), .empty_n(p_{r}_{c}_empty_n));")
    L.append("")
    L.append(f"    wire [{rows*cols-1}:0] pe_done;")
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            # n_w must SHRINK by one per row. pe.c keeps w_in[0] and forwards
            # w_in[1..n_w-1], so a PE in row r is handed rows-r weights and
            # passes rows-r-1 south. Wiring the same n_w to every PE starves the
            # column: row 1 would wait for a weight row 0 never sends. This
            # deadlocks in simulation but routes perfectly, so only an RTL run
            # catches it (docs/BOTTLENECK_LOG.md #32).
            L.append(f"    {pe_module} pe_{r}_{c} (.clock(clock), .reset(reset), .start_port(start_port), .n_w(n_w - 32'd{r}), .n(n), .n_pass(n_pass),")
            L.append(f"        .a_in_dout(a_{r}_{c}_dout), .a_in_empty_n(a_{r}_{c}_empty_n), .a_in_read(a_{r}_{c}_read),")
            L.append(f"        .w_in_dout(w_{r}_{c}_dout), .w_in_empty_n(w_{r}_{c}_empty_n), .w_in_read(w_{r}_{c}_read),")
            L.append(f"        .psum_in_dout(p_{r}_{c}_dout), .psum_in_empty_n(p_{r}_{c}_empty_n), .psum_in_read(p_{r}_{c}_read),")
            L.append(f"        .a_out_din(a_{r}_{c+1}_din), .a_out_full_n(a_{r}_{c+1}_full_n), .a_out_write(a_{r}_{c+1}_write),")
            L.append(f"        .w_out_din(w_{r+1}_{c}_din), .w_out_full_n(w_{r+1}_{c}_full_n), .w_out_write(w_{r+1}_{c}_write),")
            L.append(f"        .psum_out_din(p_{r+1}_{c}_din), .psum_out_full_n(p_{r+1}_{c}_full_n), .psum_out_write(p_{r+1}_{c}_write),")
            L.append(f"        .done_port(pe_done[{idx}]));")
    L += ["", "    assign done_port = &pe_done;", "endmodule", ""]
    return "\n".join(L)


def mesh_shape_from_mapping(tiling: dict) -> tuple:
    """(rows, cols) from FactorFlow's spatial levels.

    SACols factors give the column count, SARows the row count -- FF already
    decided the spatial assignment, so the mesh shape is read off, not chosen.
    """
    import math
    cols = math.prod(tiling.get("SACols", {}).values()) or 1
    rows = math.prod(tiling.get("SARows", {}).values()) or 1
    return rows, cols


def _distributor(name: str, fanout: int, width: int = 32) -> str:
    """Round-robin one stream into `fanout` edge FIFOs.

    The feeder produces a single ordered stream; the mesh needs one FIFO per row
    (activations) or per column (weights, psum seeds). A counter routes
    successive elements to successive edges. This is a few LUTs and keeps the
    feeder simple -- the alternative, one feeder per edge, would cost `fanout`
    AXI masters.
    """
    aw = max(1, (fanout - 1).bit_length())
    L = [f"module {name} #(parameter WIDTH = {width}) (",
         "    input  wire clock, input  wire reset,",
         "    input  wire [WIDTH-1:0] din, input wire write, output wire full_n,"]
    for i in range(fanout):
        L.append(f"    output wire [WIDTH-1:0] o{i}_din, output wire o{i}_write, input wire o{i}_full_n,")
    L[-1] = L[-1].rstrip(',')
    L += [");", f"    reg [{aw}:0] sel;",
          "    always @(posedge clock) if (!reset) sel <= 0;",
          f"        else if (write && full_n) sel <= (sel == {fanout-1}) ? 0 : sel + 1'b1;"]
    for i in range(fanout):
        L += [f"    assign o{i}_din   = din;",
              f"    assign o{i}_write = write && (sel == {i});"]
    conds = " : ".join([f"(sel == {i}) ? o{i}_full_n" for i in range(fanout)])
    L += [f"    assign full_n = {conds} : 1'b1;", "endmodule", ""]
    return "\n".join(L)


def _collector(name: str, fanin: int, width: int = 32) -> str:
    """Round-robin `fanin` edge FIFOs into one stream, for the drain."""
    aw = max(1, (fanin - 1).bit_length())
    L = [f"module {name} #(parameter WIDTH = {width}) (",
         "    input  wire clock, input wire reset,",
         "    output wire [WIDTH-1:0] dout, output wire empty_n, input wire read,"]
    for i in range(fanin):
        L.append(f"    input wire [WIDTH-1:0] i{i}_dout, input wire i{i}_empty_n, output wire i{i}_read,")
    L[-1] = L[-1].rstrip(',')
    L += [");", f"    reg [{aw}:0] sel;",
          "    always @(posedge clock) if (!reset) sel <= 0;",
          f"        else if (read && empty_n) sel <= (sel == {fanin-1}) ? 0 : sel + 1'b1;"]
    dsel = " : ".join([f"(sel == {i}) ? i{i}_dout" for i in range(fanin)])
    esel = " : ".join([f"(sel == {i}) ? i{i}_empty_n" for i in range(fanin)])
    L += [f"    assign dout    = {dsel} : {{WIDTH{{1'b0}}}};",
          f"    assign empty_n = {esel} : 1'b0;"]
    for i in range(fanin):
        L.append(f"    assign i{i}_read = read && (sel == {i});")
    L += ["endmodule", ""]
    return "\n".join(L)

_FIFO_EDGE_PREFIXES = ("a_west", "w_north", "ps_north", "ps_south")
_V95_DECL = re.compile(r'^\s*(input|output)\s+(\[[^\]]*\]\s*)?([A-Za-z_][A-Za-z_0-9]*)\s*;', re.M)


def _parse_ports(path: str, top: str) -> "List[tuple]":
    """Read the Verilog-95 port declarations of module `top` inside a Bambu file.

    The module must be located by name, not by "everything before the first
    endmodule": Bambu emits its component library FIRST and the top LAST, so
    slicing at the first endmodule parses a library module instead and picks up
    parameterised widths like [BITSIZE_out1-1:0] that mean nothing at the top.

    We promote the AXI masters verbatim rather than retyping them -- Bambu
    chooses the id/user widths from --channels-number and the bus settings, so a
    hand-written copy would silently drift the next time those change.
    """
    src = open(path).read()
    m = re.search(r'^module\s+' + re.escape(top) + r'\s*[(#]', src, re.M)
    if m is None:
        raise ValueError(f"module {top!r} not found in {path}")
    body = src[m.start():]
    e = body.find("endmodule")
    body = body[:e] if e != -1 else body
    seen, uniq = set(), []
    for d, rng, name in _V95_DECL.findall(body):
        if name in seen:
            continue
        seen.add(name)
        uniq.append((d, (rng or "").strip(), name))
    return uniq


def gen_conv_top(rows: int, cols: int, feeder_v: str, drain_v: str,
                 width: int = 32, top_name: str = "conv_top") -> str:
    """Complete accelerator: feeder (HBM->FIFO) + systolic mesh + drain (FIFO->HBM).

    Everything stays inside our own flow. FactorFlow chooses the mapping, our
    codegen emits the PE / feeder / drain C, Bambu compiles each one to RTL with
    m_axi and FIFO interfaces, and this function composes them structurally.
    The AXI masters are promoted to the top so the existing HACC wrapper
    consumes this exactly as it consumes today's top_level.v.

    `top_name` exists because the HACC packaging flow requires the top module
    to be called `top_level`; renaming the file afterwards would desynchronise
    it from the instantiations. The default keeps the standalone name.

    The feeder produces one ordered stream per tensor; the mesh needs one FIFO
    per edge, so a round-robin distributor fans each stream out and a collector
    funnels the south edge back. That costs a handful of LUTs and keeps the
    feeder to three AXI masters instead of 3*N.
    """
    fports = _parse_ports(feeder_v, "feeder")
    dports = _parse_ports(drain_v, "drain")

    def is_edge(n):
        return any(n.startswith(p + "_") for p in _FIFO_EDGE_PREFIXES)

    skip = {"clock", "reset", "start_port", "done_port", "cache_reset"}
    top, taken = [], set()
    for d, rng, n in fports + dports:
        if n in skip or is_edge(n) or n in taken:
            continue
        taken.add(n)
        top.append((d, rng, n))

    # Ports are emitted in Bambu's Verilog-95 style -- a bare name list, then
    # separate `input [31:0] foo;` declarations -- because the HACC packaging
    # flow parses exactly that shape (HACC/hacc_gen/parser.py), and it is the
    # same shape we parse OUT of feeder.v and drain.v. ANSI-style headers parse
    # as zero scalar args and zero AXI bundles, silently.
    # cache_reset is driven by the HACC wrapper (panda_wrapper.v instantiates the
    # top with it), because Bambu's AXI cache needs it. Tying it off internally
    # and leaving it off the port list makes Vivado fail the LINK, not the
    # packaging: "named port connection 'cache_reset' does not exist".
    # It is 1-bit, so the scalar-arg parser (which matches `input [31:0]`) does
    # not mistake it for a kernel argument.
    fixed = [("input", "", "clock"), ("input", "", "reset"),
             ("input", "", "start_port"), ("output", "", "done_port"),
             ("input", "", "cache_reset"),
             ("input", "[31:0]", "n_w"), ("input", "[31:0]", "n"),
             ("input", "[31:0]", "n_pass")]
    allp = fixed + top

    L = ["// AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.",
         f"// {top_name}: feeder -> {rows}x{cols} systolic mesh -> drain.",
         "// Rationale and measurements: docs/BOTTLENECK_LOG.md findings #22-#28.",
         f"// --clock-period={4.0}",
         "`timescale 1ns/1ps",
         _distributor("dist_rows", rows, width),
         _distributor("dist_cols", cols, width),
         _collector("coll_cols", cols, width),
         f"module {top_name}(" + ",\n  ".join(n for _, _, n in allp) + ");"]
    L.append("  // IN")
    for d, rng, n in allp:
        if d == "input":
            L.append(f"  input {rng + ' ' if rng else ''}{n};")
    L.append("  // OUT")
    for d, rng, n in allp:
        if d == "output":
            L.append(f"  output {rng + ' ' if rng else ''}{n};")

    # ---- internal FIFO edges -------------------------------------------------
    L.append("    // feeder -> distributor")
    for s in ("fa", "fw"):
        L += [f"    wire [{width-1}:0] {s}_din; wire {s}_write; wire {s}_full_n;"]
    for tag, cnt in (("aw", rows), ("wn", cols)):
        for i in range(cnt):
            L.append(f"    wire [{width-1}:0] {tag}{i}_din; wire {tag}{i}_write; wire {tag}{i}_full_n;")
    for i in range(cols):
        L.append(f"    wire [{width-1}:0] ps{i}_dout; wire ps{i}_empty_n; wire ps{i}_read;")
    L += [f"    wire [{width-1}:0] cs_dout; wire cs_empty_n; wire cs_read;",
          "    wire feeder_done, drain_done;",
          "    // Bambu asserts done_port as a ONE-CYCLE PULSE when the function",
          "    // returns. The feeder and the drain finish at different times, so",
          "    // ANDing the raw signals can never be true and done_port stays low",
          "    // forever even though every output has been written. Latch each.",
          "    reg fd_done_q, dr_done_q;",
          "    // Clear on start, not only on reset. A Vitis kernel must be",
          "    // re-runnable: latching done until the next reset made XRT see every",
          "    // run after the first complete instantly (0.135 ms) and the host read",
          "    // back stale HBM, which looked exactly like real output data",
          "    // (BOTTLENECK_LOG #53).",
          "    always @(posedge clock) begin",
          "        if (!reset) begin fd_done_q <= 1'b0; dr_done_q <= 1'b0; end",
          "        else if (start_port) begin fd_done_q <= 1'b0; dr_done_q <= 1'b0; end",
          "        else begin",
          "            if (feeder_done) fd_done_q <= 1'b1;",
          "            if (drain_done)  dr_done_q <= 1'b1;",
          "        end",
          "    end",
          "    assign done_port = fd_done_q & dr_done_q;"]

    def hookup(inst, mod, cnt, tag, pfx, out=False):
        a = [f"    {mod} #(.WIDTH({width})) {inst} (.clock(clock), .reset(reset),"]
        if out:
            a.append(f"        .dout(cs_dout), .empty_n(cs_empty_n), .read(cs_read),")
            for i in range(cnt):
                a.append(f"        .i{i}_dout(ps{i}_dout), .i{i}_empty_n(ps{i}_empty_n), .i{i}_read(ps{i}_read),")
        else:
            a.append(f"        .din({pfx}_din), .write({pfx}_write), .full_n({pfx}_full_n),")
            for i in range(cnt):
                a.append(f"        .o{i}_din({tag}{i}_din), .o{i}_write({tag}{i}_write), .o{i}_full_n({tag}{i}_full_n),")
        a[-1] = a[-1].rstrip(',')
        a.append("    );")
        return a

    L += hookup("u_dist_a", "dist_rows", rows, "aw", "fa")
    L += hookup("u_dist_w", "dist_cols", cols, "wn", "fw")
    L += hookup("u_coll", "coll_cols", cols, "", "", out=True)

    # ---- feeder --------------------------------------------------------------
    f = ["    feeder u_feeder (.clock(clock), .reset(reset), .start_port(start_port),",
         "        .done_port(feeder_done), .cache_reset(cache_reset),",
         "        .a_west_din(fa_din), .a_west_write(fa_write), .a_west_full_n(fa_full_n),",
         "        .w_north_din(fw_din), .w_north_write(fw_write), .w_north_full_n(fw_full_n),"]
    for d, rng, n in fports:
        if n in skip or is_edge(n):
            continue
        f.append(f"        .{n}({n}),")
    f[-1] = f[-1].rstrip(',')
    f.append("    );")
    L += f

    # ---- mesh ----------------------------------------------------------------
    m = [f"    systolic_mesh #(.WIDTH({width})) u_mesh (.clock(clock), .reset(reset),",
         "        .start_port(start_port), .n_w(n_w), .n(n), .n_pass(n_pass),"]
    for i in range(rows):
        m.append(f"        .a_west_{i}_din(aw{i}_din), .a_west_{i}_write(aw{i}_write), .a_west_{i}_full_n(aw{i}_full_n),")
    for i in range(cols):
        m.append(f"        .w_north_{i}_din(wn{i}_din), .w_north_{i}_write(wn{i}_write), .w_north_{i}_full_n(wn{i}_full_n),")
        m.append(f"        .psum_south_{i}_dout(ps{i}_dout), .psum_south_{i}_empty_n(ps{i}_empty_n), .psum_south_{i}_read(ps{i}_read),")
    m[-1] = m[-1].rstrip(',')
    m.append("    );")
    L += m

    # ---- drain ---------------------------------------------------------------
    dr = ["    drain u_drain (.clock(clock), .reset(reset), .start_port(start_port),",
          "        .done_port(drain_done), .cache_reset(cache_reset),",
          "        .ps_south_dout(cs_dout), .ps_south_empty_n(cs_empty_n), .ps_south_read(cs_read),"]
    for d, rng, n in dports:
        if n in skip or is_edge(n):
            continue
        dr.append(f"        .{n}({n}),")
    dr[-1] = dr[-1].rstrip(',')
    dr.append("    );")
    L += dr

    L += ["endmodule", ""]
    return "\n".join(L)


def namespace_modules(src_path: str, out_path: str, prefix: str, keep_top: str) -> int:
    """Rename every module in a Bambu output except `keep_top`, adding `prefix`.

    Bambu emits its whole component library (MUX_GATE, register_STD,
    MinimalAXI4AdapterSingleBeat, ...) into EVERY generated file, because
    `--top-fname` is singular and each run is self-contained. Composing several
    kernels therefore collides: feeder.v and drain.v share 27 module names, and
    feeder.v shares 31 with pe.v. Vivado rejects duplicate definitions, and
    silently keeping "the first one" would be worse -- the copies are emitted
    with different baked-in parameters per kernel.

    Namespacing each file sidesteps both. The top keeps its name so existing
    instantiations (systolic_mesh instantiates `pe`) still resolve.
    """
    src = open(src_path).read()
    names = [n for n in set(re.findall(r'^module\s+([A-Za-z_][A-Za-z_0-9]*)', src, re.M))
             if n != keep_top]
    for n in sorted(names, key=len, reverse=True):
        src = re.sub(r'\b' + re.escape(n) + r'\b', prefix + n, src)
    open(out_path, 'w').write(src)
    return len(names)


def gen_mac_c() -> str:
    """The PE datapath as C, for Bambu. This is the whole arithmetic source.

    Loop-free ON PURPOSE. Bambu refuses to pipeline anything that is not a DAG:
        error -> A pipelined function should always generate a DAG
    and a loop over blocking FIFO reads is exactly what makes a PE non-DAG --
    which is why six earlier attempts to make Bambu produce the PE ended at II=8
    (#35, #36). The loop lives in the fabric; Bambu gets only the multiply-add.
    """
    return """/* AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.
 * The systolic PE's datapath. Compiled by Bambu with:
 *   --top-fname=mac --pipelining=mac,__float
 * MEASURED II=1, 453 LUT / 225 FF / 2 DSP, 4.444 ns path (~225 MHz).
 */
float mac(float psum, float a, float w) { return psum + a * w; }
"""


def bambu_mac_cmd(out_dir: str, bambu: str = None, device: str = None,
                  clock_ns: float = 4.0) -> list:
    """The exact Bambu invocation that turns `gen_mac_c()` into `mac.v`.

    Kept here, next to the C it compiles, so the command is part of the
    generator rather than folk knowledge in a shell script. `--pipelining` is
    the load-bearing flag: without it Bambu emits a 16-state FSM at II>1 and the
    mesh runs at a fraction of rate.
    """
    bambu = bambu or "/home/dguarnizo/workspace/panda-install/bin/bambu"
    device = device or "xcu55c-2Lfsvh2892-VVD"
    return [bambu, "--top-fname=mac", "--generate-interface=MINIMAL",
            "--compiler=I386_GCC8", f"--clock-period={clock_ns}",
            f"--device-name={device}", "-O3", "--range-analysis-mode=skip",
            "--pipelining=mac,__float", "mac.c"]


# The Bambu `mac`'s latency, start_port -> return_port valid. MEASURED, not
# inferred: 3 cycles (tb3, /scratch/dguarnizo/mac_dly_lat). Do NOT re-derive it
# by counting `done_port` pulses under back-to-back starts -- that measures the
# initiation interval (1) and reads as 2.
MAC_LATENCY = 3


def gen_mac_dly(lat: int = 19, width: int = 32) -> str:
    """The Bambu `mac` padded to a fixed latency, for the DRAIN only.

    WHY. The drain accumulates by read-modify-write on its accumulator BRAM:
    read `acc[pos]`, add the incoming psum, write back. `fp_mac`'s 19-cycle
    latency gave that loop a wide hazard window, and the drain's `vsr`/address
    bookkeeping is sized by it. Bambu's MAC returns in 2 cycles, which closes
    the window: a second psum for the same position can read a stale addend
    before the first write lands. MEASURED consequence -- the composed fixture
    delivered all 4,096 outputs and 4,091 of them were wrong.

    Padding is deliberate over re-engineering the drain. The drain's timing is
    validated silicon behaviour (oc116 ran byte-exact); changing its hazard
    logic to suit a faster adder is a much larger risk than spending 17 register
    stages. The PE keeps the short latency, which is where it matters: 192
    instances and the psum-chain fill.

    `done_port` is padded by the SAME number of stages as the data, so the two
    stay aligned. The drain leaves `done_port` unconnected and samples
    `return_port` at `t_take + LAT` off its own `vsr`, so it is the DATA path
    that has to be exactly `lat`.

    THE MAC'S CONTRACT, MEASURED (tb3, /scratch/dguarnizo/mac_dly_lat)
      start during cycle 5 -> `done_port` during cycle 8 with `return_port`
      already carrying the right answer: **latency 3**, and `return_port` HOLDS
      that value for every later idle cycle (traced to cycle 30).

      Both halves correct an earlier reading. The latency was recorded as 2
      because it was inferred from counting `done` pulses over 24 back-to-back
      starts -- which measures the INITIATION INTERVAL and says nothing about
      latency. And `return_port` was believed undefined between results, so this
      wrapper grew a hold register; holding a signal that already holds cost one
      cycle, put the data at `lat + 1` while the valid stayed at `lat`, and that
      one cycle is what made the composed fixture read 309.5 where it wanted
      355.6 -- right magnitude, contributions lost.
    """
    # Budget: MAC_LATENCY cycles in the Bambu MAC plus EXTRA delay stages, and
    # nothing else -- no hold register. The total must equal `lat`, the latency
    # the drain's `vsr` and address bookkeeping assume. An off-by-one here
    # mis-pairs every accumulation.
    extra = max(0, lat - MAC_LATENCY)
    return f"""// AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.
// Bambu `mac` padded from its measured 2-cycle latency to {lat}, for the drain.
`timescale 1ns/1ps
module mac_dly #(parameter WIDTH = {width}, parameter LAT = {lat}) (
    input  wire clock, input wire reset, input wire start_port,
    input  wire [WIDTH-1:0] psum, input wire [WIDTH-1:0] a, input wire [WIDTH-1:0] w,
    output wire done_port, output wire [WIDTH-1:0] return_port
);
    wire [WIDTH-1:0] raw_c; wire raw_done;
    mac u_mac (.clock(clock), .reset(reset), .start_port(start_port),
               .psum(psum), .a(a), .w(w),
               .done_port(raw_done), .return_port(raw_c));
    // NO hold register. Bambu's `return_port` holds its last result across idle
    // cycles by itself (MEASURED, tb3), exactly as the Xilinx fp_mac did, so
    // re-holding it only adds a cycle the drain does not budget for.
    wire [WIDTH-1:0] raw = raw_c;
    localparam EXTRA = {extra};
    generate if (EXTRA == 0) begin : g_nodly
        assign return_port = raw; assign done_port = raw_done;
    end else begin : g_dly
        reg [WIDTH-1:0] dl [0:EXTRA-1];
        reg [EXTRA-1:0] vl;
        integer i;
        always @(posedge clock) begin
            if (!reset) begin
                vl <= {{EXTRA{{1'b0}}}};
                for (i = 0; i < EXTRA; i = i + 1) dl[i] <= {{WIDTH{{1'b0}}}};
            end else begin
                dl[0] <= raw; vl <= {{vl[EXTRA-2:0], raw_done}};
                for (i = 1; i < EXTRA; i = i + 1) dl[i] <= dl[i-1];
            end
        end
        assign return_port = dl[EXTRA-1];
        assign done_port   = vl[EXTRA-1];
    end endgenerate
endmodule
"""


def gen_pe_bambu(width: int = 32, skid: int = 8) -> str:
    """A weight-stationary PE at II=1 whose ARITHMETIC COMES FROM BAMBU.

    WHY THIS WORKS WHERE SIX EARLIER ATTEMPTS DID NOT
      `gen_pe_fp`'s docstring records that Bambu cannot pipeline a PE, over six
      attempts (#35, #36), its PE running at II=8. That is still true -- but all
      six kept the LOOP and the BLOCKING FIFO I/O inside the Bambu function, and
      Bambu's pipeliner refuses anything that is not a DAG, in those words:

          error -> A pipelined function should always generate a DAG

      So give Bambu only the arithmetic and keep the loop in the fabric:

          float mac(float psum, float a, float w) { return psum + a * w; }

      with `--pipelining=mac,__float`. MEASURED 2026-10-17, xcu55c-fsvh2892-2L-e:
      `Is a DAG: T`, **II = 1** (24 back-to-back starts -> 24 done pulses),
      **453 LUT / 225 FF / 2 DSP**, and Vivado closes 110 MHz with **4.628 ns**
      slack (4.444 ns path, ~225 MHz capable). Against the `fp_mac` IP it
      replaces: **half the DSPs** and no vendor IP in the datapath.

    TWO THINGS THE IP GAVE US FOR FREE AND BAMBU DOES NOT
      1. `fp_mac` has `aclken`, so the PE froze coherently on backpressure.
         Bambu's `mac` has NO clock enable: its pipeline advances regardless.
         `fire` already requires `!stall`, so no new work starts during a stall,
         but work already in flight still completes DURING it. Hence the skid.
      2. `fp_mac`'s latency is a known constant (19), so validity could be
         tracked with a shift register. Bambu's is not a contract. My first
         version guessed it and paired `return_port` with a LAT-deep shift
         register: **18 of 32 psums came out wrong under backpressure, and
         changing LAT from 2 to 3 to 4 changed nothing** -- the tell that the
         wrapper was sampling a signal it had no right to. Validity now comes
         from the MAC's own `done_port`, which Bambu does guarantee, and the
         matching activation rides a FIFO popped by the same signal. That makes
         the PE correct whatever latency Bambu picks on a future run.

      Neither fault would surface without backpressure, which is why
      `tb_pe.v` injects it at ~35% duty. #125 cost 444 board outputs to a bug
      that passed every stall-free fixture byte-identically.
    """
    idxw = max(1, (skid - 1).bit_length())
    return f"""// AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.
// Weight-stationary PE, II=1. Arithmetic from Bambu (`mac`); fabric from here.
`timescale 1ns/1ps
module pe #(parameter WIDTH = {width}) (
    input  wire clock, input wire reset, input wire start_port,
    input  wire [31:0] n_w, input wire [31:0] n, input wire [31:0] n_pass,
    input  wire [WIDTH-1:0] a_in_dout,    input  wire a_in_empty_n,    output wire a_in_read,
    input  wire [WIDTH-1:0] w_in_dout,    input  wire w_in_empty_n,    output wire w_in_read,
    input  wire [WIDTH-1:0] psum_in_dout, input  wire psum_in_empty_n, output wire psum_in_read,
    output wire [WIDTH-1:0] a_out_din,    input  wire a_out_full_n,    output wire a_out_write,
    output wire [WIDTH-1:0] w_out_din,    input  wire w_out_full_n,    output wire w_out_write,
    output wire [WIDTH-1:0] psum_out_din, input  wire psum_out_full_n, output wire psum_out_write,
    output wire done_port
);
    localparam S_IDLE = 2'd0, S_LOADW = 2'd1, S_STREAM = 2'd2, S_DONE = 2'd3;
    localparam SKID = {skid};
    reg [1:0]  state;
    reg [31:0] w, wcnt, icnt, ocnt, pcnt;

    wire stall = !psum_out_full_n || !a_out_full_n;

    wire load_first = (state == S_LOADW) && (wcnt == 32'd0) && w_in_empty_n;
    wire load_fwd   = (state == S_LOADW) && (wcnt != 32'd0) && w_in_empty_n && w_out_full_n;
    assign w_in_read   = load_first || load_fwd;
    assign w_out_din   = w_in_dout;
    assign w_out_write = load_fwd;

    // ---- in-flight bookkeeping ------------------------------------------
    wire [WIDTH-1:0] mac_result;
    wire res_valid;                      // == the MAC's done_port
    reg  [{idxw}:0] inflight;            // starts issued but not yet returned

    // Bound the in-flight set so the skid can always absorb a stall.
    wire room = (inflight < (SKID - 2));
    wire fire = (state == S_STREAM) && !stall && room
                && a_in_empty_n && psum_in_empty_n && (icnt < n);
    assign a_in_read    = fire;
    assign psum_in_read = fire;

    always @(posedge clock) begin
        if (!reset) inflight <= 0;
        else if (fire && !res_valid) inflight <= inflight + 1'b1;
        else if (!fire && res_valid) inflight <= inflight - 1'b1;
    end

    // The activation that belongs with each result, popped by the same signal.
    reg [WIDTH-1:0] afifo [0:SKID-1];
    reg [{idxw}:0] af_wr, af_rd;
    always @(posedge clock) begin
        if (!reset) begin af_wr <= 0; af_rd <= 0; end
        else begin
            if (fire)      begin afifo[af_wr[{idxw}-1:0]] <= a_in_dout; af_wr <= af_wr + 1'b1; end
            if (res_valid) af_rd <= af_rd + 1'b1;
        end
    end
    wire [WIDTH-1:0] a_match = afifo[af_rd[{idxw}-1:0]];

    // ---- skid: holds results that arrive while the output is blocked -----
    reg [WIDTH-1:0] sk_p [0:SKID-1];
    reg [WIDTH-1:0] sk_a [0:SKID-1];
    reg [{idxw}:0] sk_wr, sk_rd;
    wire sk_ne = (sk_wr != sk_rd);

    // Drain the skid before any new result, or psums would leave out of order.
    wire pop  = sk_ne && !stall;
    wire pass = res_valid && !stall && !sk_ne;
    wire push = res_valid && !pass;

    always @(posedge clock) begin
        if (!reset) begin sk_wr <= 0; sk_rd <= 0; end
        else begin
            if (push) begin
                sk_p[sk_wr[{idxw}-1:0]] <= mac_result;
                sk_a[sk_wr[{idxw}-1:0]] <= a_match;
                sk_wr <= sk_wr + 1'b1;
            end
            if (pop) sk_rd <= sk_rd + 1'b1;
        end
    end

    assign psum_out_din   = pop ? sk_p[sk_rd[{idxw}-1:0]] : mac_result;
    assign a_out_din      = pop ? sk_a[sk_rd[{idxw}-1:0]] : a_match;
    assign psum_out_write = pass || pop;
    assign a_out_write    = pass || pop;

    // ---- the Bambu-generated arithmetic ---------------------------------
    mac u_mac (
        .clock(clock), .reset(reset), .start_port(fire),
        .psum(psum_in_dout), .a(a_in_dout), .w(w),
        .done_port(res_valid), .return_port(mac_result)
    );

    always @(posedge clock) begin
        if (!reset) begin
            state <= S_IDLE; w <= 0; wcnt <= 0; icnt <= 0; ocnt <= 0; pcnt <= 0;
        end else begin
            case (state)
            S_IDLE:  if (start_port) state <= S_LOADW;
            S_LOADW: begin
                if (load_first) begin w <= w_in_dout; wcnt <= wcnt + 32'd1; end
                else if (load_fwd)    wcnt <= wcnt + 32'd1;
                if ((load_first || load_fwd) && (wcnt + 32'd1 >= n_w)) state <= S_STREAM;
            end
            S_STREAM: begin
                if (fire) icnt <= icnt + 32'd1;
                if (psum_out_write) begin
                    ocnt <= ocnt + 32'd1;
                    // One PASS = one weight load then `n` positions, and the mesh
                    // runs `n_pass` of them per kernel call. Counters reset for
                    // the next pass; only after n_pass passes is the PE done.
                    //
                    // I DROPPED THIS when first writing this generator, taking
                    // `pcnt` for vestigial because `S_DONE` looked empty. It is
                    // load-bearing: without it the PE halts after ONE pass, the
                    // mesh stops feeding the drain, the drain never collects its
                    // n_chunk chunks and the whole design deadlocks. MEASURED:
                    // the composed fixture stalled at act_reads=96, out_writes=0
                    // after 900,000 cycles, while the original PE completed all
                    // 4,096 outputs in 70,403.
                    if (ocnt + 32'd1 >= n) begin
                        if (pcnt + 32'd1 >= n_pass) state <= S_DONE;
                        else begin
                            state <= S_LOADW;
                            pcnt  <= pcnt + 32'd1;
                            wcnt  <= 0; icnt <= 0; ocnt <= 0;
                        end
                    end
                end
            end
            S_DONE: ;
            endcase
        end
    end
    assign done_port = (state == S_DONE);
endmodule
"""


def gen_pe_fp(lat: int = 19, width: int = 32) -> str:
    """A weight-stationary PE at II=1, built around the device's pipelined float MAC.

    WHY NOT BAMBU HERE: Bambu cannot pipeline a function that does blocking FIFO
    I/O -- the wait states put cycles and phi nodes in the STG and the pipeliner
    refuses (docs/BOTTLENECK_LOG.md #35, six distinct attempts). Its PE runs at
    II=8, so the 256-PE mesh delivers 30.1 of 256 MACs/cycle. Unrolling the body
    made it WORSE (#36): Bambu serialises the extra MACs onto one multiplier.

    So the PE datapath is generated the same way the interconnect already is.
    The arithmetic is the `floating_point` FMA core, which is the device's own
    primitive -- the same core Vitis HLS instantiates underneath -- configured
    Full_Usage / NonBlocking / Rate=1: latency 19, initiation interval 1.

    The whole PE freezes on backpressure through `aclken`, so a stall never
    corrupts in-flight data and the output FIFOs cannot overflow. Ports match
    Bambu's FIFO convention exactly, so the mesh generator is unchanged.
    """
    L = [f"""// AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.
// Weight-stationary systolic PE at II=1.
// The timescale is required: the floating_point core carries one, and xsim
// refuses a design that mixes modules with and without.
`timescale 1ns/1ps
//   w  loads north->south once, then stays put
//   a  flows west->east
//   psum flows north->south:  psum_out = psum_in + a*w
module pe #(parameter WIDTH = {width}, parameter LAT = {lat}) (
    input  wire clock, input wire reset, input wire start_port,
    input  wire [31:0] n_w, input wire [31:0] n, input wire [31:0] n_pass,
    input  wire [WIDTH-1:0] a_in_dout,    input  wire a_in_empty_n,    output wire a_in_read,
    input  wire [WIDTH-1:0] w_in_dout,    input  wire w_in_empty_n,    output wire w_in_read,
    input  wire [WIDTH-1:0] psum_in_dout, input  wire psum_in_empty_n, output wire psum_in_read,
    output wire [WIDTH-1:0] a_out_din,    input  wire a_out_full_n,    output wire a_out_write,
    output wire [WIDTH-1:0] w_out_din,    input  wire w_out_full_n,    output wire w_out_write,
    output wire [WIDTH-1:0] psum_out_din, input  wire psum_out_full_n, output wire psum_out_write,
    output wire done_port
);
    localparam S_IDLE = 2'd0, S_LOADW = 2'd1, S_STREAM = 2'd2, S_DONE = 2'd3;
    reg [1:0]  state;
    reg [31:0] w, wcnt, icnt, ocnt, pcnt;

    // One stall for the whole PE: if either output FIFO is full, nothing moves.
    wire stall = !psum_out_full_n || !a_out_full_n;

    // ---- phase 1: take our stationary weight, forward the rest south --------
    wire load_first = (state == S_LOADW) && (wcnt == 32'd0) && w_in_empty_n;
    wire load_fwd   = (state == S_LOADW) && (wcnt != 32'd0) && w_in_empty_n && w_out_full_n;
    assign w_in_read   = load_first || load_fwd;
    assign w_out_din   = w_in_dout;
    assign w_out_write = load_fwd;

    // ---- phase 2: stream activations, accumulate the column's partial sum ---
    wire fire = (state == S_STREAM) && !stall && a_in_empty_n && psum_in_empty_n && (icnt < n);
    assign a_in_read    = fire;
    assign psum_in_read = fire;

    // The activation is forwarded east LAT cycles later so it stays paired with
    // the partial sum it was multiplied into. The delay line and the valid
    // shift register advance under the same enable as the MAC.
    reg [LAT-1:0]    vsr;
    reg [WIDTH-1:0]  adl [0:LAT-1];
    integer j;
    always @(posedge clock) begin
        if (!reset) begin
            vsr <= {{LAT{{1'b0}}}};
        end else if (!stall) begin
            vsr <= {{vsr[LAT-2:0], fire}};
            adl[0] <= a_in_dout;
            for (j = 1; j < LAT; j = j + 1) adl[j] <= adl[j-1];
        end
    end

    wire                 vout = vsr[LAT-1] && !stall;
    wire [WIDTH-1:0]     mac_result;
    assign psum_out_din   = mac_result;
    assign psum_out_write = vout;
    assign a_out_din      = adl[LAT-1];
    assign a_out_write    = vout;

    // Operation 0 selects A*B+C on the FMA core.
    fp_mac u_mac (
        .aclk(clock), .aclken(!stall),
        .s_axis_a_tvalid(fire), .s_axis_a_tdata(a_in_dout),
        .s_axis_b_tvalid(fire), .s_axis_b_tdata(w),
        .s_axis_c_tvalid(fire), .s_axis_c_tdata(psum_in_dout),
        .s_axis_operation_tvalid(fire), .s_axis_operation_tdata(8'd0),
        .m_axis_result_tvalid(), .m_axis_result_tdata(mac_result)
    );

    always @(posedge clock) begin
        if (!reset) begin
            state <= S_IDLE; w <= 0; wcnt <= 0; icnt <= 0; ocnt <= 0; pcnt <= 0;
        end else begin
            case (state)
            S_IDLE:  if (start_port) state <= S_LOADW;
            S_LOADW: begin
                if (load_first) begin w <= w_in_dout; wcnt <= wcnt + 32'd1; end
                else if (load_fwd)    wcnt <= wcnt + 32'd1;
                if ((load_first || load_fwd) && (wcnt + 32'd1 >= n_w)) state <= S_STREAM;
            end
            S_STREAM: begin
                if (fire) icnt <= icnt + 32'd1;
                if (vout) begin
                    ocnt <= ocnt + 32'd1;
                    // One PASS = one weight load followed by `n` positions. The
                    // mesh runs n_pass of them per kernel call, so weights load
                    // n_chunk*n_mb times rather than once per output position
                    // (144 vs 12,544 for ex12). Counters reset for the next pass.
                    if (ocnt + 32'd1 >= n) begin
                        if (pcnt + 32'd1 >= n_pass) state <= S_DONE;
                        else begin
                            state <= S_LOADW;
                            pcnt  <= pcnt + 32'd1;
                            wcnt  <= 0; icnt <= 0; ocnt <= 0;
                        end
                    end
                end
            end
            default: ;
            endcase
        end
    end

    assign done_port = (state == S_DONE);
endmodule
"""]
    return "\n".join(L)


def gen_axi_slave(name: str = "axi_mem", dw: int = 512, latency: int = 0) -> str:
    """A minimal AXI4 slave backed by a memory array, for simulating the top.

    WHY THIS IS NEEDED
      The mesh is verified standalone and the dataflow in C, but feeder + mesh +
      drain had NEVER been simulated as one unit -- and that seam is precisely
      where the bugs were (docs/BOTTLENECK_LOG.md #42). Simulating the composed
      top needs something on the other side of the three AXI masters.

    WIDTH
      `dw` must match the masters. With the AXI cache enabled Bambu emits
      512-bit ports, so one beat carries 16 float words; the backing store stays
      word-addressed and a beat assembles/selects 16 of them. A width mismatch
      here would silently read zeros rather than fail loudly.

      LATENCY
      `latency` inserts that many cycles between AR acceptance and the first
      beat. This is NOT cosmetic: with latency 0 the first board run was 32x
      slower than simulation predicted AND produced misaligned results, because
      a fixture that answers in one cycle hides both the cost of a serialised
      fill and any timing-dependent misalignment (BOTTLENECK_LOG #53). Real HBM
      is ~100+ cycles. Always simulate with a realistic value before believing a
      cycle count or a PASS.
    """
    wpb = dw // 32                      # 32-bit words per beat
    sel = (wpb - 1).bit_length()
    return f"""
// ---------------------------------------------------------------------------
// {name}: AXI4 slave test fixture, {dw}-bit data ({wpb} words per beat).
// ---------------------------------------------------------------------------
`timescale 1ns/1ps
module {name} #(parameter WORDS = 65536, parameter INIT = "",
                parameter LATENCY = {latency}, parameter SELF_ID = 0,
                parameter STRICT_4K = 0, parameter OUTSTANDING = 1) (
    input  wire         clock, input wire reset,
    input  wire [5:0]   arid,   input wire [31:0] araddr, input wire [7:0] arlen,
    input  wire [2:0]   arsize, input wire [1:0]  arburst, input wire arvalid,
    input  wire [3:0]   arcache,
    output wire         arready,
    output reg  [5:0]   rid,    output reg [{dw-1}:0] rdata, output reg [1:0] rresp,
    output reg          rlast,  output reg rvalid,          input  wire rready,
    input  wire [5:0]   awid,   input wire [31:0] awaddr, input wire [7:0] awlen,
    input  wire [2:0]   awsize, input wire [1:0]  awburst, input wire awvalid,
    output wire         awready,
    input  wire [{dw-1}:0] wdata, input wire [{dw//8-1}:0] wstrb, input wire wlast,
    input  wire         wvalid, output wire wready,
    output reg  [5:0]   bid,    output reg [1:0] bresp, output reg bvalid,
    input  wire         bready
);
    reg [31:0] mem [0:WORDS-1];
    integer gi;
    initial begin
        // SELF_ID makes every word carry its own address, so a feeder's output
        // stream can be checked for misrouting without a convolution golden --
        // the value IS the expected address.
        for (gi = 0; gi < WORDS; gi = gi + 1) mem[gi] = SELF_ID ? gi : 32'h0;
        if (INIT != "") $readmemh(INIT, mem);
    end

    // ---- read channel -----------------------------------------------------
    // AR queue: AXI returns beats for a given ID in order, so a simple FIFO of
    // accepted requests reproduces real behaviour and lets a master overlap
    // latency across lanes.
    // Deep enough that the QUEUE is never the limiter and OUTSTANDING is the
    // only knob: a decoupled issue engine at K=4 wants ~48 requests in flight.
    localparam AR_Q = 128;
    reg [31:0] q_addr [0:AR_Q-1];
    reg [8:0]  q_len  [0:AR_Q-1];
    reg [5:0]  q_id   [0:AR_Q-1];
    reg [3:0]  q_cache[0:AR_Q-1];
    // OUTSTANDING read overlap. The first version had ONE read server: every
    // queued request paid LATENCY in series, so N outstanding requests cost N*L
    // and "multiple outstanding" was unmeasurable -- a fixture cannot test a
    // property it does not model. Measured consequence: the feeder issues all 12
    // lane ARs up front (max_outstanding=12) yet simulation showed 1,213 idle
    // cycles per round, i.e. 12 serialised latencies. Recording each request's
    // due time AT ENQUEUE lets their latencies overlap, which is what real HBM
    // does. OUTSTANDING=1 reproduces the old behaviour so hardware can be
    // bracketed rather than guessed (BOTTLENECK_LOG #82).
    reg [31:0] q_due  [0:AR_Q-1];
    reg [31:0] now;
    // NO in_flight COUNTER. It was incremented on enqueue and decremented at
    // burst end from the SAME always block, so when the two coincided the
    // increment was lost; after enough coincidences the counter underflowed
    // 0 -> 255, `255 < OUTSTANDING` went false, and arready stayed low for
    // ever. The feeder then sat in F_REQ with arvalid high until the cycle
    // limit -- a fixture deadlock that looked exactly like an RTL deadlock,
    // and one that could only fire above OUTSTANDING requests, i.e. never at
    // K=1 (BOTTLENECK_LOG #86). Outstanding is now DERIVED: entries still
    // queued, plus the one being served.
    // ARCACHE[1] is the Modifiable bit. A NON-modifiable multi-beat burst may not
    // be width-converted by an interconnect, and the Vitis path must convert this
    // master down to the HBM port width -- so it splits the burst into single
    // beats, each paying full latency. Leaving the sidebands undriven (hence
    // ARCACHE = 0000) is what made the real design 26x slower than its ideal
    // (BOTTLENECK_LOG #82). Modelling it here is what makes that measurable
    // offline instead of only on the board.
    reg        rsplit;
    integer    cross4k;
    // 7-bit pointers over a 128-entry queue, so `q_wr - q_rd` is the exact
    // occupancy modulo AR_Q with no conditional and no second counter.
    reg [6:0]  q_wr, q_rd;
    wire       q_empty = (q_wr == q_rd);
    wire       q_full  = ((q_wr + 7'd1) == q_rd);
    wire [6:0] q_cnt   = q_wr - q_rd;
    reg        rbusy;
    reg [31:0] raddr;                 // byte address
    reg [8:0]  rbeats;
    reg [5:0]  rid_q;
    reg [15:0] rlat;                  // cycles left before the first beat
    wire [7:0] in_flight = {{1'b0, q_cnt}} + {{7'd0, rbusy}};
    integer    b;

    assign arready = !q_full && (in_flight < OUTSTANDING[7:0]);

    always @(posedge clock) begin
        if (!reset) begin
            rbusy <= 0; rvalid <= 0; rlast <= 0; rresp <= 0; rsplit <= 0;
            cross4k <= 0; now <= 0;
            q_wr <= 0; q_rd <= 0;
        end else begin
            now <= now + 1;
            // Enqueue on the HANDSHAKE, not on arvalid alone. arready is
            // `!q_full && in_flight < OUTSTANDING`, so once OUTSTANDING is
            // reached arready drops while the master keeps arvalid asserted --
            // and `arvalid && !q_full` then queued the same request once per
            // cycle. It cost 15 duplicate bursts and 30 phantom beats in the
            // first K=2 run, which shifted beat-to-lane assignment and looked
            // exactly like an RTL bug in the feeder. It could only ever fire
            // above OUTSTANDING requests, which is why every K=1 measurement
            // was clean (BOTTLENECK_LOG #86).
            if (arvalid && arready) begin
                if (araddr[{(dw//8-1).bit_length()-1}:0] != 0) begin
                    $display("AXI_MEM ERROR: unaligned read addr=0x%08x (needs {dw//8}-byte alignment)", araddr);
                    $finish;
                end
                // AXI4: a burst may not cross a 4 KB boundary. The alignment
                // guard above was added for #53; this is the same class of gap.
                if ((araddr[11:0] + ((arlen + 1) << {(dw//8-1).bit_length()})) > 4096) begin
                    // COUNT, do not abort. AXI4 forbids this and the shipped
                    // design does it on 6.2% of activation bursts and 1.6% of
                    // weight bursts, so aborting would make the fixture unusable
                    // for measuring anything else. STRICT_4K=1 turns it into a
                    // hard stop once the split lands (BOTTLENECK_LOG #82).
                    cross4k <= cross4k + 1;
                    if (cross4k == 0)
                        $display("AXI_MEM WARNING %m: burst crosses 4KB: addr=0x%08x len=%0d (counting, not aborting)", araddr, arlen);
                    if (STRICT_4K) begin
                        $display("AXI_MEM ERROR %m: 4KB crossing with STRICT_4K set");
                        $finish;
                    end
                end
                q_addr[q_wr] <= araddr; q_len[q_wr] <= arlen + 1; q_id[q_wr] <= arid;
                q_cache[q_wr] <= arcache;
                q_due[q_wr]  <= now + LATENCY;   // timers overlap
                q_wr <= (q_wr + 1) % AR_Q;
            end
            if (!rbusy && !q_empty && now >= q_due[q_rd]) begin
                rbusy  <= 1; raddr <= q_addr[q_rd]; rbeats <= q_len[q_rd];
                rid_q  <= q_id[q_rd];
                rsplit <= !q_cache[q_rd][1] && (q_len[q_rd] > 9'd1);
                q_rd   <= (q_rd + 1) % AR_Q;
                rvalid <= 0; rlat <= 16'd0;
            end else if (rbusy && rlat != 0) begin
                // rvalid MUST drop while re-paying latency. Leaving it asserted
                // with rready tied high makes the master consume the same beat
                // once per cycle -- 7,680 corrupted words before this line.
                rlat <= rlat - 1; rvalid <= 0; rlast <= 0;
            end else if (rbusy && (!rvalid || rready)) begin
                if (rbeats != 0) begin
                    // One beat carries {wpb} consecutive words, little-endian.
                    for (b = 0; b < {wpb}; b = b + 1)
                        rdata[b*32 +: 32] <= mem[(raddr >> 2) + b];
                    rid    <= rid_q;
                    rresp  <= 2'b00;
                    rlast  <= (rbeats == 1);
                    rvalid <= 1;
                    raddr  <= raddr + 32'd{dw//8};
                    rbeats <= rbeats - 1;
                    // split burst: each beat is its own transaction
                    if (rsplit && rbeats != 1) rlat <= LATENCY[15:0];
                end else begin
                    rvalid <= 0; rlast <= 0; rbusy <= 0;
                end
            end
        end
    end

    // ---- write channel ----------------------------------------------------
    reg        wbusy;
    reg [31:0] waddr;
    reg [5:0]  wid_q;
    integer    c;

    assign awready = !wbusy;
    assign wready  = wbusy;

    always @(posedge clock) begin
        if (!reset) begin
            wbusy <= 0; bvalid <= 0; bresp <= 0;
        end else begin
            if (bvalid && bready) bvalid <= 0;
            if (!wbusy && awvalid) begin
                wbusy <= 1; waddr <= awaddr; wid_q <= awid;
            end else if (wbusy && wvalid) begin
                // wstrb selects which words in the beat are live; a partial
                // line write-back must not clobber its neighbours.
                for (c = 0; c < {wpb}; c = c + 1)
                    if (wstrb[c*4]) mem[(waddr >> 2) + c] <= wdata[c*32 +: 32];
                waddr <= waddr + 32'd{dw//8};
                if (wlast) begin
                    wbusy <= 0; bid <= wid_q; bresp <= 2'b00; bvalid <= 1;
                end
            end
        end
    end
endmodule
"""


def _prod(xs):
    r = 1
    for x in xs:
        r *= x
    return r


def feeder_max_rows(dw: int = 512, width: int = 32) -> int:
    """The most mesh rows `gen_feeder_struct` can build: one beat per column.

    A column's weights are fetched as a SINGLE AXI beat, so the mesh can have
    at most `dw // width` rows -- 16 at the shipped 512-bit / fp32. Beyond that
    the weight path needs multi-beat column fills, which the feeder's FSM does
    not have, and `gen_feeder_struct` raises.

    This is exported because the limit has to be visible to the MAPPING stage.
    `plan.choose` ranks meshes by predicted cycles with no knowledge of the
    generator, and it picks row counts above this limit on ordinary workloads:
    MEASURED 2026-10-16, with stride 1, dilation 1, batch 1, fp32 --
    `M=64 C=3 P=224 Q=224 R=3 S=3` (VGG conv1_1) gets 27x8 and
    `M=64 C=3 P=112 Q=112 R=7 S=7` (a stride-1 ResNet stem) gets 49x4. Both
    were reported `RTL BUILDABLE` by stage 1 and would then have raised at
    generation time, which is the silent-wrong-answer class the acceptance bar
    forbids. `mapping_check.unbuildable_features` now calls this.
    """
    return dw // width


def gen_feeder_struct(rows: int, cols: int = None, width: int = 32, dw: int = 512,
                      bufw: int = 128, mapping=None, K: int = 1,
                      wt_pipeline: bool = False,
                      wt_preload: bool = False,
                      row_fuse: bool = False,
                      counters: bool = False) -> str:
    """Structural activation feeder: ROWS lanes, one element per lane per cycle.

    WHY BAMBU CANNOT DO THIS (docs/BOTTLENECK_LOG.md #35, #44)
      The mesh consumes ROWS activations PER CYCLE. Bambu's feeder emits one
      element per ~12.8 cycles through a single FIFO plus a round-robin
      distributor -- about 1/200th of what the mesh wants -- because it cannot
      pipeline a function that does blocking FIFO I/O. The AXI cache fixed the
      memory traffic (128x fewer reads) and moved cycles only 18%, which proved
      the emission rate, not bandwidth, is the wall.

    THE STRUCTURE
      For consecutive output positions every lane's address increments by 1, so
      each lane is a SEQUENTIAL stream and a {dw}-bit beat ({dw // 32} words)
      serves one lane for {dw // 32} cycles. ROWS lanes at one element per cycle
      therefore need exactly one beat per cycle -- one master is enough.

      Per output row p, each lane needs Q consecutive words starting at
          base = (c_in*H + p + rk)*W + s
      where (c_in, rk, s) decode the reduction index j = ch*ROWS + r. Those are
      walked incrementally at pass start (s++, wrap -> rk++, wrap -> c_in++)
      rather than divided, since Rk and Sk are runtime values.

      Beats are fetched at {dw // 8}-byte aligned addresses and the lane indexes
      `base % {dw // 32}` into its buffer, so no alignment constraint is imposed
      on the tensor layout.

    This first version serialises fill and drain per p (no double buffering):
    ~{dw // 32} * ROWS beats then Q cycles of streaming. That is ~2x off the
    ideal and still ~100x better than the Bambu feeder; double buffering and
    de-duplicating lanes that share a (c_in, rk) row are the next refinements.
    """
    cols = rows if cols is None else cols
    wpb = dw // 32
    _fg = None                              # set by the mapping branch below
    beat_lsb = (dw // 8 - 1).bit_length()   # byte-address LSB of a beat
    bpp = 4096 // (dw // 8)                 # beats per 4 KB AXI page
    pgw = max(bpp.bit_length(), 1)          # width that holds bpp itself
    # Pipelined weights use two single-beat ARs per column, so the burst length
    # is a constant and the 4 KB split case cannot arise (#117).
    wtlen = "8'd0" if (wt_pipeline or wt_preload) else "war_split ? 8'd0 : 8'd1"
    # WEIGHT PRELOAD (#124). Every weight is read exactly once
    # (Crs*M == n_pass*COLS*ROWS), so there is no reuse to win: the gain is
    # replacing 192 latency-exposed per-pass fetches with ONE contiguous load
    # into a BRAM mirror, then reading the mirror per pass.
    _wl = (mapping.workload if mapping is not None else
           {"M": 64, "C": 64, "R": 3, "S": 3})
    wt_words = _wl["M"] * _wl["C"] * _wl["R"] * _wl["S"]
    went = -(-wt_words // wpb)          # 512-bit entries, round up
    wab = max((went - 1).bit_length(), 1)
    wtstate = ""
    plstate = ("\n    localparam S_PL_ISSUE=13;" if wt_preload else "")
    _first_state = "S_PL_ISSUE" if wt_preload else "S_LANE"
    _pl_rst = ("\n                pl_iss <= 0; pl_rcv <= 0; wpl_done <= 1'b0;"
               if wt_preload else "")
    _pl_states = ("""
            // ---- WEIGHT PRELOAD (#124) ----------------------------------
            // One contiguous sweep of dram_w into the mirror, once. Issue and
            // collect run CONCURRENTLY: wrready is tied high so a returning
            // beat cannot be made to wait, and issue-then-collect would drop
            // the early ones -- the same trap as #117.
            S_PL_ISSUE: begin
                if ((pl_iss < %(went)s) && (!warvalid || warready)) begin
                    waraddr  <= (dram_w & ~32'd%(bmask)s) + {pl_iss, %(bsh)s'b0};
                    warvalid <= 1'b1;
                    pl_iss   <= pl_iss + 1'd1;
                end else if (warvalid && warready) warvalid <= 1'b0;
                if (wrvalid) begin
                    wmem[pl_rcv] <= wrdata;
                    if (pl_rcv + 1 >= %(went)s) begin
                        wpl_done <= 1'b1; state <= S_LANE;
                    end else pl_rcv <= pl_rcv + 1'd1;
                end
            end
""" % {"went": went, "bmask": dw//8 - 1, "bsh": (dw//8 - 1).bit_length()}) if wt_preload else ""
    pldecl = ("""
    // The weight mirror: one contiguous copy of dram_w, loaded once. Per pass
    // the feeder reads the ROWS words a column needs straight out of it, so no
    // pass pays a memory round trip for weights (#124).
"""
              f"    (* ram_style = \"block\" *) reg [{dw-1}:0] wmem [0:{went-1}];\n"
              f"    reg [{wab-1}:0] pl_iss, pl_rcv;   // preload issue / receive index\n"
              f"    reg [{dw-1}:0] wm_q0, wm_q1;      // the two beats a column straddles\n"
              f"    reg [{wab-1}:0] wm_a;             // mirror read address\n"
              "    reg        wpl_done;             // the mirror is loaded\n"
              f"    // the two mirror entries a column's ROWS words can straddle\n"
              f"    always @(posedge clock) begin\n"
              f"        wm_q0 <= wmem[wm_a];\n"
              f"        wm_q1 <= wmem[wm_a + 1'd1];\n"
              f"    end\n"
              f"    // word index inside the mirror, which starts at the beat dram_w\n"
              f"    // was aligned down to during the preload\n"
              f"    wire [31:0] wm_word = wbase - ((dram_w >> 2) & ~32'd{wpb-1});\n"
              f"    wire [{wab-1}:0] wm_beat = wm_word[{wab-1+(wpb-1).bit_length()}:{(wpb-1).bit_length()}];\n"
              f"    wire [{(wpb-1).bit_length()-1}:0] wm_off = wm_word[{(wpb-1).bit_length()-1}:0];"
              if wt_preload else "")
    wtrst = ("\n            wrcv <= 0; wbeat_i <= 0; wbeat_r <= 0; wiss_done <= 1'b0;"
             if wt_pipeline else "")
    _wtsub = {"beat_lsb": beat_lsb, "pgw": pgw, "bpp_1": bpp - 1,
              "offmsb": (wpb - 1).bit_length() - 1, "wpb": wpb,
              "dwb": dw // 8, "rows": rows, "cols": cols}
    wtstates = (("""            // Per-pass weights now come from the on-chip mirror: present the
            // two entries this column straddles, wait one cycle for the
            // registered BRAM read, then select its ROWS words. Three cycles a
            // column and NO memory round trip (#124).
            S_WFETCH: begin
                wm_a  <= wm_beat;
                woff  <= wm_off;
                state <= S_WWAIT;
            end

            S_WWAIT: state <= S_WSEL;   // wm_q0/wm_q1 are landing

            S_WSEL: begin
                for (wi = 0; wi < %(rows)s; wi = wi + 1)
                    wbuf[wcol*%(rows)s + wi] <=
                        ((woff + wi) < %(wpb)s) ? wm_q0[(woff + wi)*32 +: 32]
                                       : wm_q1[(woff + wi - %(wpb)s)*32 +: 32];
                wbase <= wbase + Crs;
                if (wcol + 1 >= %(cols)s) begin
                    wcol <= 0; wpush <= 0; state <= S_WPUSH;
                end else begin
                    wcol  <= wcol + 1;
                    state <= S_WFETCH;
                end
            end""" % {"rows": rows, "cols": cols, "wpb": wpb}) if wt_preload else ("            // ISSUE and COLLECT run CONCURRENTLY in one state. They must: with\n            // 32 requests in flight and a short round trip the first responses\n            // land while ARs are still going out, and `wrready` is tied high so\n            // a beat cannot be made to wait. Issue-then-collect in sequence\n            // dropped those early beats and hung with words=0 (#117).\n            // Two single-beat ARs per column, so no request can cross a 4 KB\n            // page and the war_split case (#84/#85) does not arise.\n            S_WFETCH: begin\n                if (!wiss_done && (!warvalid || warready)) begin\n                    if (wbeat_i == 0) begin\n                        waraddr      <= war_align;\n                        woff_q[wcol] <= wbase[%(offmsb)s:0];\n                        wbeat_i      <= 1;\n                        warvalid     <= 1'b1;\n                    end else begin\n                        waraddr  <= war_align + 32'd%(dwb)s;\n                        warvalid <= 1'b1;\n                        wbeat_i  <= 0;\n                        wbase    <= wbase + Crs;\n                        if (wcol + 1 >= %(cols)s) wiss_done <= 1'b1;\n                        else wcol <= wcol + 1;\n                    end\n                end else if (warvalid && warready) warvalid <= 1'b0;\n\n                if (wrvalid) begin\n                    for (wi = 0; wi < %(rows)s; wi = wi + 1) begin\n                        if (wbeat_r == 0) begin\n                            if (woff_q[wrcv] + wi < %(wpb)s)\n                                wbuf[wrcv*%(rows)s + wi] <= wrdata[(woff_q[wrcv] + wi)*32 +: 32];\n                        end else begin\n                            if (woff_q[wrcv] + wi >= %(wpb)s)\n                                wbuf[wrcv*%(rows)s + wi] <= wrdata[(woff_q[wrcv] + wi - %(wpb)s)*32 +: 32];\n                        end\n                    end\n                    if (wbeat_r == 1) begin\n                        wbeat_r <= 0;\n                        if (wrcv + 1 >= %(cols)s) begin\n                            wpush <= 0; wcol <= 0; wrcv <= 0;\n                            wbeat_i <= 0; wiss_done <= 1'b0;\n                            state <= S_WPUSH;\n                        end else wrcv <= wrcv + 1;\n                    end else wbeat_r <= 1;\n                end\n            end" if wt_pipeline else "            S_WFETCH: begin\n                waraddr  <= war_align;\n                war_split <= (war_align[11:%(beat_lsb)s] == %(pgw)s'd%(bpp_1)s);\n                woff     <= wbase[%(offmsb)s:0];\n                wbase    <= wbase + Crs;\n                wbeat    <= 0;\n                warvalid <= 1'b1;\n                state    <= S_WWAIT;\n            end\n\n            S_WWAIT: begin\n                if (warvalid && warready) warvalid <= 1'b0;\n                if (wrvalid) begin\n                    for (wi = 0; wi < %(wpb)s; wi = wi + 1)\n                        wraw[wbeat*%(wpb)s + wi] <= wrdata[wi*32 +: 32];\n                    if (wbeat == 1) begin\n                        wbeat <= 0;\n                        state <= S_WSEL;\n                    end else begin\n                        wbeat <= wbeat + 1;\n                        if (war_split) begin        // second page, second AR\n                            waraddr  <= waraddr + 32'd%(dwb)s;\n                            warvalid <= 1'b1;\n                        end\n                    end\n                end\n            end\n\n            // Copy the ROWS words this column needs out of the two-beat window.\n            S_WSEL: begin\n                for (wi = 0; wi < %(rows)s; wi = wi + 1)\n                    wbuf[wcol*%(rows)s + wi] <= wraw[woff + wi];\n                if (wcol + 1 >= %(cols)s) begin\n                    wcol <= 0; wpush <= 0; state <= S_WPUSH;\n                end else begin\n                    wcol  <= wcol + 1;\n                    state <= S_WFETCH;\n                end\n            end")) % _wtsub
    wtdecl = ("""    // WEIGHT AR PIPELINING (BOTTLENECK_LOG #117). The per-column weight fetch
    // was issue-one-and-block: S_WFETCH -> S_WWAIT -> S_WSEL -> S_WFETCH, COLS
    // times per pass, each waiting a full memory round trip. Measured: the
    // feeder's entire latency term IS those exposures -- slope 828 cyc per unit
    // latency at COLS=16 vs 438 at COLS=8, a 1.89x ratio against the 2.00x the
    // hypothesis predicts. Pipelined, every AR is issued first and only ONE
    // round trip is exposed per pass.
    // Two SINGLE-beat ARs per column instead of one 2-beat burst: a 64 B
    // aligned single beat cannot cross a 4 KB page, so the war_split case
    // (#84/#85) disappears rather than needing per-issue tracking.
"""
              f"    reg [31:0] woff_q [0:{cols-1}];   // per-column offset, recorded at issue\n"
              "    reg [31:0] wrcv;                  // column being received\n"
              "    reg [31:0] wbeat_i, wbeat_r;      // issue- and receive-side beat index\n"
              "    reg        wiss_done;             // all ARs for this pass are out\n") if wt_pipeline else ""
    # Run-ahead depth. K rows of activations may be in flight at once, so the
    # memory latency of row p+1 is paid while row p drains. K must be a power of
    # two: the ring address is a CONCATENATION of {slot, beat} rather than
    # slot*NB + beat, because arithmetic at an index site is the #80 bug class.
    if K < 1 or (K & (K - 1)):
        raise ValueError(f"K={K} must be a power of two (1, 2, 4, 8)")
    nb = bufw // wpb                        # beats held per row
    nbw = max((nb - 1).bit_length(), 1)     # beat index width
    wpbw = (wpb - 1).bit_length()           # word-within-beat index width
    kw = max((K - 1).bit_length(), 0)       # slot index width (0 when K == 1)
    # `used`/`filled` count 0..K INCLUSIVE, so they need K.bit_length() bits and
    # every literal must carry that width. Hardcoding `4'd{K}` made `4'd16` == 0
    # at K=16, so `used < 0` was never true, the fill engine never claimed a slot
    # and the feeder emitted NOTHING -- a silent hang, not an error (#114). This
    # is the `4'd16 is zero` bug class from #88, recurring in a second module.
    uw = max(K.bit_length(), 1)             # width of used/filled
    UD = f"{uw}'d"                          # correctly sized decimal literal
    # ROW FUSE (#125). Measured per row: DRAIN 56 (the work) + NEXT 1 + RWAIT
    # 1.58 at zero latency. NEXT and RWAIT are pure state transitions in the
    # common case (p+1 < P), so the row advance is folded into the last DRAIN
    # cycle and the drain goes straight into the next row when a slot is already
    # filled. The pass-boundary case still uses the full S_NEXT logic, so only a
    # `p+1>=P` compare and a two-way mux are added to the DRAIN path -- which is
    # the feeder's clock-critical path (#77), hence the OOC timing check.
    #
    # THE GUARD IS `filled > 1`, NOT `filled != 0` (#128). `d_rel` releases the
    # row being finished on this same cycle, so `filled` here still counts it:
    # at `filled == 1` the only ready row is the one just consumed, and taking
    # S_DRAIN reads `dslot+1` before the fill engine has written it. Measured on
    # the board as 444 outputs wrong, all at p=1, q=0..6, in every one of the 64
    # output channels -- a stale slot read at the first row transition of a pass,
    # whose 0.08-0.97% relative error slipped UNDER the host's 1e-2 tolerance and
    # was caught only by the bit-exact counter. The fixture cannot produce it:
    # its axi_mem returns at a constant latency, so once row 0 lands the rest
    # stream in behind it and `filled` is never exactly 1 at a row end.
    _drain_exit = ("""
                    if (p + 1 >= P) state <= S_NEXT;
                    else begin
                        p <= p + 1;
                        state <= (filled > """ + UD + """1) ? S_DRAIN : S_RWAIT;
                    end""" if row_fuse else "state <= S_NEXT;")
    # The ring address: no slot bits at all at K == 1, so the K=1 build is
    # exactly as wide as the single-buffer design it replaces.
    _ra = (lambda sl, bt: f"{{{sl}, {bt}}}") if kw else (lambda sl, bt: bt)
    ring_aw = kw + nbw
    slot_t = f"[{kw-1}:0] " if kw else ""
    # At K == 1 there is one slot, so the pointers are CONSTANTS. Declaring
    # them as 1-bit regs and incrementing them made every other row index
    # off_s[1] of a one-entry array: p = 0, 2, 4 read correctly and p = 1, 3, 5
    # read x, which is exactly half the words. kw bits wrap on their own for
    # K > 1 because K is a power of two.
    _slot_decl = (f"    reg {slot_t}islot, rslot, dslot;  "
                  "// slot being issued / received into / drained"
                  if kw else
                  "    wire islot = 1'b0, rslot = 1'b0, dslot = 1'b0;  // K=1: one slot")
    _islot_inc = "islot <= islot + 1'd1;" if kw else "// K=1: islot is constant"
    _rslot_inc = "rslot <= rslot + 1'd1;" if kw else "// K=1: rslot is constant"
    _dslot_inc = "if (d_rel) dslot <= dslot + 1'd1;" if kw else \
                 "// K=1: dslot is constant"
    _slot_rst = ("islot <= 0; rslot <= 0; dslot <= 0; " if kw else "")
    ab = (bufw - 1).bit_length()
    # Guarded like `ngw` and `ow` below: at rows=1 the bare
    # `(rows-1).bit_length()` is 0, so the part-select became `lane[-1:0]` and
    # Vivado rejected the module outright --
    #   ERROR: [Synth 8-523] part-select [-1:0] does not match declaration
    # MEASURED by the E4 sweep at 1x16 on 2026-10-17. A 1-row mesh is NOT
    # hypothetical: `plan.choose` picked 1x192 for MobileNet-XI on the E5
    # sweep and stage 1 called it BUILDABLE, so this was a reachable path from
    # an ordinary workload to RTL that does not synthesise. Same failure class
    # as the zero-width `0'd0` literal in `_zext` below (#88): a width
    # expression that is only valid above some size.
    _lanew = max((rows - 1).bit_length(), 1)
    _maxrows = feeder_max_rows(dw, width)
    if rows > _maxrows:
        raise ValueError(
            f"rows={rows} exceeds {_maxrows} words per {dw}-bit beat; a column's "
            f"weights would no longer fit one beat and the weight path would "
            f"need multi-beat fills.")
    L = [f"""// AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.
// Structural activation feeder: {rows} lanes, 1 element/lane/cycle.
`timescale 1ns/1ps

// ---------------------------------------------------------------------------
// sfeed_lane: K={K} output rows' worth of activations for one mesh row, stored
// AS BEATS and drained one word per cycle.
//
// WHY BEATS AND NOT WORDS. The previous version wrote {wpb} words per cycle
// into a {bufw}-entry word array and read it at an arbitrary index, so Vivado
// inferred {bufw}x{width} flops plus a {bufw}:1 multiplexer PER LANE -- about
// 49K FF and 17K LUT for {rows} of them, sitting in the clock-limiting region.
// A beat arrives whole, so storing it whole is one write of one {dw}-bit entry;
// the read then needs a {nb*K}:1 beat select and a {wpb}:1 word select inside
// it, which is a {wpb}:1 mux of 32-bit words instead of {bufw}:1.
//
// WHY THERE ARE K SLOTS. Memory latency, measured at 112.7 of the 260 cycles a
// lane-fill round costs, is only hidden if row p+1's request is issued while
// row p is still draining -- which needs somewhere to put row p+1's beats. K is
// that somewhere. K=1 is the single-buffer behaviour of the design this
// replaces, bit-for-bit, which is what makes the restructure verifiable.
//
// The ring address is {{slot, beat}}, a concatenation: `slot*NB + beat` would be
// arithmetic at an index site, and that is exactly the construct that shipped
// a silently wrong weight index in the bitstream (BOTTLENECK_LOG #80).
// ---------------------------------------------------------------------------
module sfeed_lane #(parameter WIDTH = {width}) (
    input  wire                  clock,
    input  wire                  reset,
    input  wire                  fill_we,       // one beat arriving
    input  wire {slot_t}         fill_slot,     // which run-ahead slot
    input  wire [{nbw-1}:0]              fill_beat,     // beat index within the row
    input  wire [{dw-1}:0]            fill_data,
    input  wire {slot_t}         rd_slot,       // slot the drain is reading
    input  wire [{ab-1}:0]              rd_word,       // base%{wpb} + q
    output wire [WIDTH-1:0]      rd_data
);
    reg [{dw-1}:0] bring [0:{K*nb-1}];
    always @(posedge clock)
        if (fill_we) bring[{_ra("fill_slot", "fill_beat")}] <= fill_data;

    wire [{nbw-1}:0]   rd_beat = rd_word[{ab-1}:{wpbw}];
    wire [{dw-1}:0] bsel    = bring[{_ra("rd_slot", "rd_beat")}];
    // {{word, 5'b0}} is word*32 written as a concatenation, so its width is
    // stated rather than inferred -- the +: part-select width is already fixed.
    assign rd_data = bsel[{{rd_word[{wpbw-1}:0], 5'b0}} +: 32];
endmodule
"""]

    # ---- the feeder top -----------------------------------------------------
    a_and = " & ".join(f"a{r}_full_n" for r in range(rows))
    w_and = " & ".join(f"w{c}_full_n" for c in range(cols))
    # Mapping-driven lane decode. Without a mapping the generator keeps the
    # flattened (C,R,S) walk, which is correct but implements a mapping of its
    # own choosing rather than one FactorFlow produced.
    if mapping is not None:
        from ..data_layout import split_reduction
        rd = mapping.levels.get("SARows", {})
        if _prod(rd.values()) != rows:
            raise ValueError(
                f"mapping SARows {rd} gives {_prod(rd.values())} rows, generator asked for {rows}")
        _split = split_reduction(mapping)
        # Row index -> per-dim, least significant last (matches Mapping.decode
        # and data_layout.reduction_tap). Which dim sits in the rows is the
        # mapping's choice: dropping the fictional BRAM level moved S into the
        # rows and R into time, inverting the previous arrangement, so this
        # cannot be hardcoded (BOTTLENECK_LOG #69).
        # Default every reduction dim to (divisor 1, modulus 1); SARows only
        # names the ones it carries, and which those are varies by mapping.
        _rowdec = {d: (1, 1) for d in ("C", "R", "S")}
        div = 1
        for d in reversed(list(rd)):
            _rowdec[d] = (div, rd[d])
            div *= rd[d]
        _chkdec, div = {}, 1
        for d in reversed(("C", "R", "S")):
            _chkdec[d] = (div, _split[d][1])
            div *= _split[d][1]
        _mapped = 1
        # Stage 2: rows whose taps agree on (c_in, rk) in every chunk read the
        # same memory window, displaced by their `s`. One burst then serves all
        # of them -- 12 fetches become 4 on the shipped mapping. The derivation
        # refuses rather than approximates, and a refusal simply means one
        # fetch per row, i.e. the Stage 1 behaviour.
        from ..data_layout import fetch_groups
        _n_chunk = 1
        for _d in ("C", "R", "S"):
            _n_chunk *= _split[_d][1]
        _fg = fetch_groups(mapping, rows, _n_chunk)
    else:
        _split = {d: (1, 1) for d in ("C", "R", "S")}
        _rowdec = _chkdec = {d: (1, 1) for d in ("C", "R", "S")}
        _mapped = 0

    # Grouping tables, all generation-time literals so nothing new is computed
    # in hardware. Without a groupable mapping every row is its own group,
    # which is exactly the pre-Stage-2 fetch path.
    if _fg is not None:
        _grp, _dlt, _lead, ng = _fg
    else:
        _grp = {r: r for r in range(rows)}
        _dlt = {r: 0 for r in range(rows)}
        _lead = list(range(rows))
        ng = rows
    dmax = max(_dlt.values())
    members = [[r for r in range(rows) if _grp[r] == g] for g in range(ng)]
    if nb * wpb < dmax + 1 + bufw - wpb:
        raise ValueError(f"lane buffer of {bufw} words cannot hold a group window")
    # off_s holds (group base % wpb) + delta, so it needs room for the offset
    # AND the largest in-group displacement.
    ow = max((wpb - 1 + dmax).bit_length(), 1)
    ngw = max((ng - 1).bit_length(), 1)

    def _zext(expr: str, have: int, want: int) -> str:
        """Zero-extend `expr` from `have` to `want` bits.

        Returns the expression UNCHANGED when no padding is needed: a literal
        pad of `0'd0` is a zero-width literal, which is not legal Verilog, and
        that is exactly what the ungrouped path emitted when ow == wpbw. Found
        by the sized-literal lint added for #88, not by a simulation -- xsim
        accepted it (BOTTLENECK_LOG #88).
        """
        if want < have:
            raise ValueError(f"cannot zero-extend {have} bits down to {want}")
        return expr if want == have else f"{{{want - have}'d0, {expr}}}"

    gmask_body = "".join(
        f"        {ngw}'d{g}: gmask = {rows}'b"
        + "".join("1" if _grp[r] == g else "0" for r in reversed(range(rows)))
        + f";   // rows {members[g]}\n"
        for g in range(ng))
    # Per GROUP: advance the window base. Per ROW: latch its own offset inside
    # that window, which is (base % wpb) + its delta.
    frow_body = "".join(
        f"                base_f[{g}] <= nbase_{g};\n" for g in range(ng)
    ) + "".join(
        f"                off_s_{r}[islot] <= noff_{r};\n" for r in range(rows))

    def _dec(idx, table, dim):
        """Mixed-radix digit, as a Verilog expression.

        A factor of 1 means the digit is always ZERO, not the raw index -- the
        first version returned the index and produced a decode that disagreed
        with the Python definition on 573 of 576 taps.
        """
        div, mod = table[dim]
        if mod == 1:
            return "0"
        e = idx if div == 1 else f"({idx} / {div})"
        return f"({e} % {mod})"
    # STAGE 4: the chunk decode becomes a COUNTER CHAIN, not a division.
    #
    # `(ch / 3) % 16` and `ch % 3` were the measured critical path -- ch_reg[4]
    # -> DSP_A_B_DATA/B[9], 7.101 ns over 31 logic levels, capping the design at
    # 134.9 MHz (#77, still the top path at K=1 after Stage 1/2). `ch` only ever
    # advances by one, so each digit is a counter with a wrap and the divider
    # disappears. The chain order is least-significant-first, matching
    # reduction_tap's `for d in reversed(REDUCTION)`.
    _chain = [d for d in reversed(("C", "R", "S")) if _chkdec[d][1] > 1]
    _dw = {d: max((_chkdec[d][1] - 1).bit_length(), 1) for d in ("C", "R", "S")}
    chain_decl = "\n".join(
        f"    reg [{_dw[d]-1}:0] chd_{d.lower()};"
        f"   // chunk digit for {d}, modulus {_chkdec[d][1]}"
        for d in _chain)
    chain_rst = " ".join(f"chd_{d.lower()} <= 0;" for d in _chain)

    def _chain_advance(indent: str) -> str:
        """Ripple the chunk digits by one, innermost first."""
        if not _chain:
            return ""
        # Compare against m-1, never m. A digit's register is clog2(m) bits
        # wide, so a literal of value m does NOT fit it: `4'd16` is four bits
        # holding 16, which truncates to 0, and `chd_c + 1 >= 4'd16` is then
        # always true -- the outer digit reset on every chunk and C never
        # advanced past 0. Same class as #80: a literal narrower than its own
        # value. m-1 fits by construction.
        out, pad = [], indent
        for i, d in enumerate(_chain):
            v, m = f"chd_{d.lower()}", _chkdec[d][1]
            out.append(f"{pad}if ({v} == {_dw[d]}'d{m - 1}) begin")
            out.append(f"{pad}    {v} <= 0;")
            pad += "    "
        # the outermost digit simply wraps; nothing carries past it
        for i, d in reversed(list(enumerate(_chain))):
            v = f"chd_{d.lower()}"
            pad = pad[:-4]
            out.append(f"{pad}end else {v} <= {v} + 1'd1;")
        return "\n".join(out)

    chain_step = _chain_advance("                ")

    def _chunk_digit(d):
        return f"chd_{d.lower()}" if _chkdec[d][1] > 1 else "0"

    decode_body = "\n".join(
        f"    wire [31:0] map_{d.lower()} = {_chunk_digit(d)} * {_split[d][0]}"
        f" + {_dec('lane', _rowdec, d)};"
        f"   // {d}: rows x{_split[d][0]}, time x{_split[d][1]}"
        for d in ("C", "R", "S"))
    L.append(f"""
// ---------------------------------------------------------------------------
// sfeed: walks passes -> output rows -> positions, filling then draining.
// ---------------------------------------------------------------------------
module sfeed #(parameter WIDTH = {width}) (
    input  wire clock, input wire reset, input wire start_port,
    output reg  done_port,
    input  wire [31:0] dram_in,                       // byte base address
    input  wire [31:0] H, input wire [31:0] W,
    input  wire [31:0] P, input wire [31:0] Q,
    input  wire [31:0] Rk, input wire [31:0] Sk,
    input  wire [31:0] n_mb, input wire [31:0] n_chunk,
    // AXI4 read-only master
    output wire [31:0] araddr, output reg arvalid, input wire arready,
    output wire [7:0]  arlen,  output wire [2:0] arsize, output wire [1:0] arburst,
    input  wire [{dw-1}:0] rdata, input wire rvalid, output wire rready, input wire rlast,
    // second read master: weights. A column's ROWS weights are CONSECUTIVE in
    // memory (addr = m*Crs + j, j = ch*ROWS + r), so one beat per column loads
    // a whole pass -- COLS beats instead of the Bambu feeder's ~3,277 cycles.
    input  wire [31:0] dram_w, input wire [31:0] Crs,
    output reg  [31:0] waraddr, output reg warvalid, input wire warready,
    output wire [7:0]  warlen, output wire [2:0] warsize, output wire [1:0] warburst,
    input  wire [{dw-1}:0] wrdata, input wire wrvalid, output wire wrready, input wire wrlast,
""")
    for r in range(rows):
        L.append(f"    output wire [WIDTH-1:0] a{r}_din, output reg a{r}_write, input wire a{r}_full_n,")
    for c in range(cols):
        L.append(f"    output wire [WIDTH-1:0] w{c}_din, output reg w{c}_write, input wire w{c}_full_n,")
    L[-1] = L[-1].rstrip(',')
    # One observer port, 4 bits wide. The counters themselves live in
    # state_hist so this module's logic is untouched (#136).
    if counters:
        L[-1] = L[-1] + ","
        L.append("    output wire [3:0] dbg_state")
    L.append(");")

    L.append(f"""
    assign arsize  = 3'd{(dw // 8 - 1).bit_length()};
    assign arburst = 2'b01;         // INCR
    assign rready  = 1'b1;

    // Encodings are UNCHANGED so the structural probe and the sim profiler keep
    // reading the same numbers. S_ROW's slot 5 is now S_RWAIT: the drain
    // engine waiting for a filled slot, i.e. exactly the memory latency that
    // run-ahead is meant to hide. 6 and 7 are retired -- those two states moved
    // into the fill engine below, which is the whole point of the split.
    localparam S_IDLE=0, S_LANE=1, S_WFETCH=2, S_WWAIT=3, S_WPUSH=4, S_RWAIT=5,
               S_DRAIN=8, S_NEXT=9, S_DONE=10, S_WSEL=11{wtstate};{plstate}
    reg [3:0]  state;

    // ---- the fill engine, K={K} rows of run-ahead -------------------------
    // It owns the AXI read-address channel and the lane ring; the drain engine
    // owns q and the mesh handshake. They meet at two small counters, so the
    // fill of row p+1 proceeds while row p is still streaming into the mesh.
    // ISSUE and RECEIVE are decoupled. A single engine that waited for row p's
    // last beat before issuing row p+1's requests paid the memory latency ONCE
    // PER ROW, which is why K=4 measured identically to K=2: more slots cannot
    // help if nothing uses them. The issue engine now runs ahead by up to K
    // rows while a pure counter chain places arriving beats, so latency is paid
    // once and then amortised, and the round cost falls to the larger of the
    // drain and the beat count.
    localparam F_IDLE=0, F_ROW=1, F_REQ=2;
    reg [1:0]  fstate;              // the ISSUE engine
    reg [31:0] fp;                  // its own output-row counter
    reg        fill_start;          // one pass's worth of rows is now fetchable
{_slot_decl}
    reg [{uw-1}:0]  used, filled;        // slots claimed by issue / ready for drain
    reg [31:0] mb, ch, p, q, beat, lane;
    reg [31:0] jc, jr, js;                       // running (c_in, rk, s)
    reg [31:0] c_in_r [0:{rows-1}];
    reg [31:0] rk_r   [0:{rows-1}];
    reg [31:0] s_r    [0:{rows-1}];
    reg [31:0] base_f [0:{ng-1}];                // window base, one per FETCH GROUP
    reg [31:0] lane_base [0:{rows-1}];           // base for p = 0, fixed per pass
    reg [31:0] mul_t;                            // split multiply, stage 1
    reg        mul_ph;                           // which half of the lane setup
    reg [31:0] nbeats;
    integer i;

    localparam MAPPED = {_mapped};

{chain_decl}

    // Weight side: one beat per column holds that column's ROWS weights in r
    // order, which is exactly what PE(0,c) consumes.
    // Two beats, because the ROWS words a column needs may straddle a beat
    // boundary -- EXCEPT when the first beat is the last one in a 4 KB page,
    // where AXI4 forbids the second. Then it goes as two single-beat bursts
    // (#84). The receive side already counts wbeat to 1 rather than watching
    // rlast, so it needs no change at all.
    reg        war_split;
{wtdecl}    assign warlen   = {wtlen};
    assign warsize  = 3'd{(dw // 8 - 1).bit_length()};
    assign warburst = 2'b01;
    assign wrready  = 1'b1;
    reg [WIDTH-1:0] wbuf [0:{cols * rows - 1}];
    reg [WIDTH-1:0] wraw [0:{2*wpb - 1}];   // two-beat fetch window
    reg [31:0] woff, wbeat;
    reg [31:0] wcol, wpush;
    reg [31:0] wbase;          // running weight word-address, per pass{pldecl}
    // mb_base holds (mb*COLS)*Crs incrementally. Written as a product it is a
    // runtime 32x32 multiply, because Crs is an s_axi_control scalar -- and it
    // was MEASURED as the critical path: ch_reg -> p_0_out/DSP_A_B_DATA_INST,
    // 31 logic levels, 7.101 ns, capping the design at 134.9 MHz post-synthesis
    // (BOTTLENECK_LOG #77). COLS is a literal, so the increment is a shift.
    reg [31:0] mb_base;
    wire [31:0] war_align = (wbase & ~32'd{wpb-1}) << 2;
    integer wi;

    // Advance ONLY when every lane can accept. The previous version advanced q
    // (and wpush) unconditionally and gated just the write strobe, so a full
    // FIFO silently DROPPED an element and the mesh then waited forever for
    // data that was never re-sent. The standalone testbench tied full_n high,
    // so it could not have found this -- a fixture that cannot exert
    // backpressure cannot test backpressure.
    wire a_ready = {a_and};
    wire w_ready = {w_and};

    // One BURST per lane, not one request per beat: a request-wait-request loop
    // spent ~4 cycles per beat where a burst streams them back to back. This is
    // also what real HBM wants.

    // Mapping decode, mixed-radix over the mapping's own factors, combinational
    // so it is available in the SAME cycle it is latched.
{decode_body}
    wire [31:0] cur_jc = MAPPED ? map_c : jc;
    wire [31:0] cur_jr = MAPPED ? map_r : jr;
    wire [31:0] cur_js = MAPPED ? map_s : js;

    reg [31:0] ar_lane, r_lane;          // issue pointer and receive pointer
    reg        ar_split;                 // 0 = first/only burst, 1 = remainder
    wire [31:0] cur_base = base_f[ar_lane[{ngw-1}:0]];
    wire [31:0] cur_align = {{cur_base[31:{(wpb-1).bit_length()}], {(wpb-1).bit_length()}'d0}};
    // 4 KB SPLIT (BOTTLENECK_LOG #84). AXI4 forbids a burst crossing a 4 KB
    // page; the shipped bitstream crossed on 6.24% of activation bursts. The
    // page offset is a SIBLING of cur_align, not in series with it: both read
    // cur_base directly, so this adds one 6-bit subtract and a mux to the AR
    // path and nothing to the address path's depth.
    //
    // ar_split=0 issues beats [0, ar_first), ar_split=1 the remainder. The
    // receive side counts beats to nbeats instead of watching rlast, so two
    // bursts land in the lane buffer exactly where one did.
    wire [31:0] cur_byte  = cur_align << 2;
    wire [{pgw-1}:0] page_left = {pgw}'d{bpp} - {{1'b0, cur_byte[11:{beat_lsb}]}};
    wire        ar_cross  = (nbeats > {{{32-pgw}'d0, page_left}});
    wire [7:0]  ar_first  = ar_cross ? {{{8-pgw}'d0, page_left}} : nbeats[7:0];
    assign arlen = (ar_split ? (nbeats[7:0] - ar_first) : ar_first) - 8'd1;
    // Combinational: with arvalid held high across back-to-back accepts, a
    // registered address lags the issue pointer by a cycle, so the slave
    // accepts the same burst twice and some lanes are never requested.
    assign araddr = ar_split ? (cur_byte + {{{32-8-beat_lsb}'d0, ar_first, {beat_lsb}'d0}})
                             : cur_byte;

    // COMBINATIONAL, not registered: sfeed_lane latches fill_data on the same
    // edge, so a registered index would pair beat n's index with beat n+1's
    // data. With single-beat requests that happened to work because rdata was
    // still held; with a burst it shifted every lane by exactly one beat.
    wire [{nbw-1}:0]   fill_beat_r = beat[{nbw-1}:0];
    // No state test: the receive path is always live. Beats arrive in the order
    // the issue engine requested them because every request carries arid = 0
    // and AXI orders read data within an ID, so (rslot, r_lane, beat) is a
    // counter chain rather than a lookup.
    //
    // ONE BEAT, SEVERAL ROWS (Stage 2). r_lane now indexes a fetch GROUP, not a
    // row, and the arriving beat is written into every row of that group: they
    // share the window and differ only by a word offset held in off_s. That is
    // what turns {rows} fetches per round into {ng} -- the AXI read traffic and
    // the request count both fall by {rows}/{ng}x, and with outstanding-request
    // depth as the binding constraint (#86) the request count is the one that
    // matters most.
    reg [{rows-1}:0] gmask;
    always @(*) case (r_lane[{ngw-1}:0])
{gmask_body}        default: gmask = {rows}'d0;
    endcase
    wire [{rows-1}:0] fill_we_r = rvalid ? gmask : {rows}'d0;

    // The fill/drain interlock, as three one-cycle pulses. `used` counts slots
    // the fill engine has claimed and the drain has not yet released; `filled`
    // counts slots whose last beat has landed. The fill engine may claim while
    // used < K, so at K=1 it blocks until the drain releases -- which is
    // precisely the single-buffer behaviour of the design this replaces.
    wire f_claim = (fstate == F_ROW) && (used < {UD}{K});
    wire f_done  = rvalid && (beat + 1 >= nbeats) && (r_lane + 1 >= {ng});
    wire d_rel   = (state == S_DRAIN) && a_ready && (q + 1 >= Q);
""")
    for g in range(ng):
        L.append(f"    wire [31:0] nbase_{g} = (fp == 0) ? lane_base[{_lead[g]}]"
                 f" : base_f[{g}] + W;")
    for r in range(rows):
        # declare before use: Verilog implicit nets would otherwise be inferred
        # 1-bit wide at the instantiation and silently truncate the index
        # off_s holds (window base % wpb) + this row's delta, per in-flight
        # slot. Only those {ow} bits are needed on the drain side, so run-ahead
        # costs ROWS*K*{ow} flops rather than ROWS*K*32 -- the full base stays
        # in the fill engine, one per group.
        L.append(f"    reg [{ow-1}:0] off_s_{r} [0:{K-1}];")
        L.append(f"    wire [{ow-1}:0] noff_{r} = "
                 f"{_zext(f'nbase_{_grp[r]}[{wpbw-1}:0]', wpbw, ow)}"
                 f" + {ow}'d{_dlt[r]};")
        L.append(f"    wire [{ab-1}:0] rd_word_{r} = "
                 f"{_zext(f'off_s_{r}[dslot]', ow, ab)} + q[{ab-1}:0];")
        L.append(f"    wire [WIDTH-1:0] l{r}_dout;")
        L.append(f"    sfeed_lane #(.WIDTH(WIDTH)) L{r} (.clock(clock), .reset(reset),")
        L.append(f"        .fill_we(fill_we_r[{r}]), .fill_slot(rslot),")
        L.append(f"        .fill_beat(fill_beat_r), .fill_data(rdata),")
        L.append(f"        .rd_slot(dslot), .rd_word(rd_word_{r}), .rd_data(l{r}_dout));")
        L.append(f"    assign a{r}_din = l{r}_dout;")
    L.append("")

    L.append(f"""
    always @(posedge clock) begin
        if (!reset) begin
            state <= S_IDLE; done_port <= 1'b0; arvalid <= 1'b0;
            for (i = 0; i < {rows}; i = i + 1) begin
                c_in_r[i] <= 0; rk_r[i] <= 0; s_r[i] <= 0;
                lane_base[i] <= 0;
            end
            mul_t <= 0; mul_ph <= 1'b0;
            mb <= 0; ch <= 0; p <= 0; q <= 0; beat <= 0; lane <= 0;
            mb_base <= 32'd0; {chain_rst}
            wcol <= 0; wpush <= 0; warvalid <= 1'b0; wbase <= 0;
            woff <= 0; wbeat <= 0; ar_lane <= 0; r_lane <= 0;{wtrst}
            ar_split <= 1'b0; war_split <= 1'b0;
            fstate <= F_IDLE; fp <= 0; fill_start <= 1'b0;
            {_slot_rst}used <= {UD}0; filled <= {UD}0;
            nbeats <= 0;
        end else begin
            case (state)
            S_IDLE: if (start_port) begin
                mb <= 0; ch <= 0; state <= {_first_state}; lane <= 0; mul_ph <= 1'b0;
                mb_base <= 32'd0; {chain_rst}
                fstate <= F_IDLE; used <= {UD}0; filled <= {UD}0;
                {_slot_rst}fill_start <= 1'b0;
                // j = ch*ROWS -> (c_in, rk, s), walked incrementally below
                jc <= 0; jr <= 0; js <= 0;{_pl_rst}
            end
{_pl_states}
            // Latch each lane's (c_in, rk, s) by walking j one step at a time.
            // Two cycles per lane so only ONE multiply is in flight at a time.
            // The old single-cycle form chained c_in*H and *W across all ROWS
            // lanes and was the critical path: DSP -> base_r at -3.205 ns
            // out-of-context, 27,950 failing endpoints (BOTTLENECK_LOG #50).
            // 2*ROWS cycles per pass is nothing against n_pos = P*Q of streaming.
            S_LANE: begin
                if (!mul_ph) begin
                    mul_t  <= cur_jc*H + cur_jr;         // stage 1: one multiply
                    mul_ph <= 1'b1;
                end else begin
                    lane_base[lane[{_lanew-1}:0]] <=
                        (dram_in >> 2) + mul_t*W + cur_js;   // stage 2: one multiply
                    c_in_r[lane[{_lanew-1}:0]] <= cur_jc;
                    rk_r  [lane[{_lanew-1}:0]] <= cur_jr;
                    s_r   [lane[{_lanew-1}:0]] <= cur_js;
                    mul_ph <= 1'b0;
                    if (MAPPED) begin
                        // decode is combinational above; nothing to advance
                    end else if (js + 1 >= Sk) begin
                        js <= 0;
                        if (jr + 1 >= Rk) begin jr <= 0; jc <= jc + 1; end
                        else jr <= jr + 1;
                    end else js <= js + 1;
                    if (lane + 1 >= {rows}) begin
                        // COLS and ROWS are literals, so mb*COLS and ch*ROWS are
                        // shifts; this leaves exactly one multiply, once per
                        // pass, with 2*ROWS cycles of setup to absorb it.
                        wbase <= (dram_w >> 2) + mb_base + ch*{rows};
                        lane <= 0; p <= 0; wcol <= 0; state <= S_WFETCH;
                    end else lane <= lane + 1;
                end
            end

            // One beat per column: addr = (mb*COLS + c)*Crs + ch*ROWS.
            // Same strength reduction as the activation path: wcol advances by
            // 1, so waraddr(wcol+1) - waraddr(wcol) = Crs exactly. A plain add
            // replaces the multiply, which was the critical path once the
            // activation side was fixed (u_sfeed/wcol_reg -> waraddr_reg).
            // Align the burst down and index `wbase % wpb` inside it. ROWS words
            // starting at an arbitrary offset can straddle two beats, so fetch
            // two and assemble.
{wtstates}

            // All COLS columns are pushed in PARALLEL, one weight each per
            // cycle: ROWS cycles for the whole pass.
            S_WPUSH: if (w_ready) begin
                if (wpush + 1 >= {rows}) begin
                    // Arm the fill engine for this pass's P rows and go wait
                    // for its first slot. dslot restarts with it, so fill and
                    // drain are in step without a pointer comparison.
                    wpush <= 0; p <= 0;
                    // +{dmax} for the widest in-group displacement, +1 for
                    // misalignment. Per ROW this would be {wpb}-word short at
                    // the top of the window and the last rows of a group would
                    // read past their data.
                    nbeats <= ((Q + {dmax} + {wpb-1}) / {wpb}) + 1;
                    fill_start <= 1'b1; state <= S_RWAIT;
                end else wpush <= wpush + 1;
            end

            // Wait for the fill engine to hand over a complete row. The time
            // spent here IS the memory latency that run-ahead hides: at K=1 it
            // is the whole of it (measured 112.7 of 260 cycles per round), and
            // every extra slot pays for one more row's worth of it in advance.
            S_RWAIT: if (filled != {UD}0) begin
                q <= 0; state <= S_DRAIN;
            end

            // Every lane emits its q-th element on the same cycle: this is the
            // whole point -- ROWS writes per cycle instead of one per 12.8.
            S_DRAIN: if (a_ready) begin
                if (q + 1 >= Q) begin q <= 0; {_drain_exit} end
                else q <= q + 1;
            end

            S_NEXT: begin
                if (p + 1 >= P) begin
                    p <= 0;
                    if (ch + 1 >= n_chunk) begin
                        ch <= 0; {chain_rst}
                        if (mb + 1 >= n_mb) state <= S_DONE;
                        else begin mb <= mb + 1; mb_base <= mb_base + Crs*{cols}; lane <= 0; jc <= 0; jr <= 0; js <= 0; mul_ph <= 1'b0; state <= S_LANE; end
                    end else begin
                        ch <= ch + 1; lane <= 0; mul_ph <= 1'b0; state <= S_LANE;
{chain_step}
                    end
                end else begin p <= p + 1; state <= S_RWAIT; end
            end

            S_DONE: done_port <= 1'b1;
            default: ;
            endcase

            // ---- fill engine --------------------------------------------
            // A SECOND case in the SAME always block, not a second always
            // block: fill_start and the slot counters are written from both
            // sides, and two always blocks driving one reg is a multiple-driver
            // error that xsim reports only as X propagation.
            case (fstate)
            F_IDLE: if (fill_start) begin
                fill_start <= 1'b0;
                fp <= 0; beat <= 0; r_lane <= 0;
                {_slot_rst}fstate <= F_ROW;
            end

            // Claim a ring slot and compute this row's base for every lane.
            // base(p+1) - base(p) = W exactly, because p appears only inside
            // the *W term, so this is a plain ADD with no multiplier on the
            // path. Only base % {wpb} is handed to the drain side.
            F_ROW: if (used < {UD}{K}) begin
{frow_body}                ar_lane <= 0; ar_split <= 1'b0;
                fstate <= F_REQ;
            end

            // Issue every lane's AR back to back; the slave queues them and
            // returns beats in order, so one latency covers all ROWS lanes.
            F_REQ: begin
                arvalid <= 1'b1;
                if (arvalid && arready) begin
                    if (!ar_split && ar_cross) begin
                        ar_split <= 1'b1;   // same lane, beats past the page edge
                    end else begin
                        ar_split <= 1'b0;
                        if (ar_lane + 1 >= {ng}) begin
                            // Row's requests are all out -- go straight to the
                            // NEXT row, do not wait for its data. Waiting here
                            // is what made the memory latency a PER-ROW cost
                            // (K=4 then measured identically to K=2, because
                            // more slots cannot help if nothing uses them).
                            // `used < K` is the only brake, and the fence at
                            // row P-1 keeps the issue engine inside the pass
                            // whose lane_base is valid.
                            arvalid <= 1'b0;
                            {_islot_inc}
                            if (fp + 1 >= P) fstate <= F_IDLE;
                            else begin fp <= fp + 1; fstate <= F_ROW; end
                        end else ar_lane <= ar_lane + 1;
                    end
                end
            end
            default: ;
            endcase

            // ---- receive engine: a counter chain, no states --------------
            // Beats arrive in the order the issue engine requested them
            // because every request carries arid = 0 and AXI orders read data
            // within an ID, so (rslot, r_lane, beat) needs no lookup.
            //
            // Count beats to nbeats -- do NOT watch rlast. A lane whose burst
            // crossed a 4 KB page arrives as TWO bursts, so it raises rlast
            // twice; advancing on rlast would hand the second half to the next
            // lane and shift every lane after it (BOTTLENECK_LOG #85).
            if (rvalid) begin
                beat <= beat + 1;
                if (beat + 1 >= nbeats) begin
                    beat <= 0;
                    if (r_lane + 1 >= {ng}) begin
                        r_lane <= 0; {_rslot_inc}
                    end else r_lane <= r_lane + 1;
                end
            end

            // Slot bookkeeping. Written as a case on the two pulses so that a
            // simultaneous claim and release is a no-op rather than relying on
            // the width of `used + claim - rel`.
            case ({{f_claim, d_rel}})
                2'b10: used <= used + {UD}1;
                2'b01: used <= used - {UD}1;
                default: ;
            endcase
            case ({{f_done, d_rel}})
                2'b10: filled <= filled + {UD}1;
                2'b01: filled <= filled - {UD}1;
                default: ;
            endcase
            {_dslot_inc}
        end
    end
""")
    for r in range(rows):
        L.append(f"    always @(*) a{r}_write = (state == S_DRAIN) && a_ready;")
    # The index MUST be an explicitly sized wire. Written inline as
    #     wbuf[{c}*{rows} + wpush[3:0]]
    # the LRM makes `{c}*{rows}` a 32-bit integer constant, so xsim indexes
    # correctly and every simulation passed -- but synthesis sized the adder to
    # the constant alone, so the index wrapped modulo the next power of two and
    # the column read from the start of wbuf. Only columns whose 12-entry window
    # crosses 16/32/64 were hit, which on a 12x8 mesh is exactly columns 1, 2
    # and 5: they silently used column 0's weights for their upper rows
    # (BOTTLENECK_LOG #80).
    iw = max((cols * rows - 1).bit_length(), 1)
    pw = max(1, (rows - 1).bit_length())
    for c in range(cols):
        L.append(f"    wire [{iw-1}:0] w{c}_idx = {iw}'d{c*rows} + "
                 f"{{{iw-pw}'b0, wpush[{pw-1}:0]}};")
        L.append(f"    assign w{c}_din = wbuf[w{c}_idx];")
        L.append(f"    always @(*) w{c}_write = (state == S_WPUSH) && w_ready;")
    # The observer assign must follow `state`'s declaration, which is far below
    # the port list -- Verilog-2001 has no forward references.
    if counters:
        L.append("    assign dbg_state = state;")
    L.append("endmodule")
    return "\n".join(L)



# The canonical counter order. The HOST reads one AXI-Lite address repeatedly and
# gets these in exactly this order, so this list is the wire protocol: append
# only, never reorder, or a board number silently becomes a different quantity.
STATE_COUNTERS = [
    "run",                                             # total cycles start->done
    "f_idle", "f_lane", "f_wfetch", "f_wwait", "f_wpush",
    "f_rwait", "f_drain", "f_next", "f_done", "f_wsel",
    "d_acc", "d_wb", "d_wb_w", "d_next", "d_done", "d_gstart", "d_gather",
    "w_idle", "w_gstart", "w_gather", "w_wb", "w_wb_w",
    # AXI BEAT counters (E6). Appended, never inserted: the readout order is a
    # wire protocol and anything before these keeps its index.
    "ax_rd_beats",      # gmem_0 R handshakes -- activation reads
    "ax_w_beats",       # gmem_1 R handshakes -- weight reads
    "ax_wr_beats",      # gmem_2 W handshakes -- output writes
]
_F_ENC = {"f_idle": 0, "f_lane": 1, "f_wfetch": 2, "f_wwait": 3, "f_wpush": 4,
          "f_rwait": 5, "f_drain": 8, "f_next": 9, "f_done": 10, "f_wsel": 11}
_D_ENC = {"d_acc": 0, "d_wb": 1, "d_wb_w": 2, "d_next": 3, "d_done": 4,
          "d_gstart": 5, "d_gather": 6}
_W_ENC = {"w_idle": 0, "w_gstart": 1, "w_gather": 2, "w_wb": 3, "w_wb_w": 4}


def gen_state_hist() -> str:
    """Per-FSM-state cycle counters, read out through ONE AXI-Lite address.

    WHY THIS EXISTS (docs/BOTTLENECK_LOG.md #136)
      541.3 cycles per pass are measured and only 280.5 are attributed; the
      remaining 261/pass is ~50,000 cycles, 31% of the gap over the compute
      floor, and it is the largest unexplained quantity in the design. Four
      successive RTL changes were rejected on the board, each costing 1.5-3.2%
      of the clock for under 1% of the cycles, because they were aimed by a
      fixture whose numbers have never transferred. This measures where the
      cycles actually go instead of guessing.

    WHY IT IS SAFE
      Every counter is an OBSERVER: it reads a state register and drives
      nothing. No datapath FSM changes, no new AXI master, no buffer resize.
      The readout costs ONE address and TWO wires through the kernel wrapper --
      `dbg_rd` in, `dbg_val` out -- because the read pointer advances on each
      AXI-Lite read rather than giving every counter its own address.

    WHY IT RESETS ON START, NOT ONLY ON RESET
      A Vitis kernel is re-runnable and XRT does not reset between runs (#53
      cost a day to the same mistake with the done latch), so counters that
      cleared only on `reset` would accumulate across runs and read as garbage
      that looks plausible.
    """
    n = len(STATE_COUNTERS)
    sel = (n - 1).bit_length()
    L = ["// AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.",
         "// state_hist: per-FSM-state cycle counters, read out through one address.",
         "`timescale 1ns/1ps",
         "module state_hist (",
         "    input  wire        clock, input wire reset,",
         "    input  wire        start_port, input wire busy,",
         "    input  wire [3:0]  f_state,",
         "    input  wire [2:0]  d_state, input wire [2:0] d_wstate,",
         "    // AXI beat handshakes, one per bundle (E6). These are OBSERVED:",
         "    // the counters read them and drive nothing.",
         "    input  wire        ax_rd_hs, input wire ax_w_hs, input wire ax_wr_hs,",
         "    input  wire        dbg_rd,",
         f"    output wire [31:0] dbg_val",
         ");",
         f"    reg [31:0] c [0:{n - 1}];",
         f"    reg [{max(sel - 1, 0)}:0]  ptr;",
         "    integer i;",
         "    // The pointer is the read protocol: it rewinds on start so the host",
         "    // always reads counter 0 first, and advances on the AXI-Lite read",
         "    // handshake. rdata is registered in the translator on that same",
         "    // handshake, so it captures the PRE-increment value.",
         "    always @(posedge clock) begin",
         "        if (!reset) begin",
         f"            for (i = 0; i < {n}; i = i + 1) c[i] <= 32'd0;",
         "            ptr <= 0;",
         "        end else if (start_port) begin",
         f"            for (i = 0; i < {n}; i = i + 1) c[i] <= 32'd0;",
         "            ptr <= 0;",
         "        end else begin",
         "            if (busy) begin",
         "                c[0] <= c[0] + 32'd1;"]
    for name, enc, sig, w in (("f", _F_ENC, "f_state", 4),
                              ("d", _D_ENC, "d_state", 3),
                              ("w", _W_ENC, "d_wstate", 3)):
        for cname, code in enc.items():
            idx = STATE_COUNTERS.index(cname)
            L.append(f"                if ({sig} == {w}'d{code}) c[{idx}] <= c[{idx}] + 32'd1;")
    L += ["            end",
          "            // Beat counters are NOT gated by `busy`. They are cleared on",
          "            // start_port and read after done, so an ungated count is the",
          "            // true total for the run -- and a read beat accepted in the",
          "            // same cycle `done_port` rises would otherwise be dropped,",
          "            // which is exactly the trailing traffic we want to see.",
          f"            if (ax_rd_hs) c[{STATE_COUNTERS.index('ax_rd_beats')}] <= "
          f"c[{STATE_COUNTERS.index('ax_rd_beats')}] + 32'd1;",
          f"            if (ax_w_hs)  c[{STATE_COUNTERS.index('ax_w_beats')}] <= "
          f"c[{STATE_COUNTERS.index('ax_w_beats')}] + 32'd1;",
          f"            if (ax_wr_hs) c[{STATE_COUNTERS.index('ax_wr_beats')}] <= "
          f"c[{STATE_COUNTERS.index('ax_wr_beats')}] + 32'd1;",
          "            if (dbg_rd) ptr <= ptr + 1'b1;",
          "        end",
          "    end",
          "    assign dbg_val = c[ptr];",
          "endmodule",
          ""]
    return "\n".join(L)

# The HACC shell's AXI master contract: 44 signals on each of three gmem
# bundles, 132 in all. This used to be recovered by PARSING the Bambu
# `feeder.v` and `drain.v` port lists, which made the RTL generator -- the path that ships
# -- depend on two files from the superseded Bambu pipeline just to learn an
# interface that is a constant of the platform (the list of gaps G33 / A06). The list is
# transcribed here verbatim, in the order that parse produced, and
# `tests/test_conv_top_axi.py` checks it against those files whenever they are
# present, so the transcription cannot silently drift from its source.
#
# Transcribed 2026-10-17. Byte-identity of the emitted top was verified at
# 12x16, 12x8, 6x32 and 3x64 against the parsing version, so this change moves
# no RTL.
HACC_AXI_PORTS = [
    # ---- m_axi_gmem_0 ----
    ('input', '', 'm_axi_gmem_0_awready'),
    ('input', '', 'm_axi_gmem_0_wready'),
    ('input', '[5:0]', 'm_axi_gmem_0_bid'),
    ('input', '[1:0]', 'm_axi_gmem_0_bresp'),
    ('input', '[0:0]', 'm_axi_gmem_0_buser'),
    ('input', '', 'm_axi_gmem_0_bvalid'),
    ('input', '', 'm_axi_gmem_0_arready'),
    ('input', '[5:0]', 'm_axi_gmem_0_rid'),
    ('input', '[511:0]', 'm_axi_gmem_0_rdata'),
    ('input', '[1:0]', 'm_axi_gmem_0_rresp'),
    ('input', '', 'm_axi_gmem_0_rlast'),
    ('input', '[0:0]', 'm_axi_gmem_0_ruser'),
    ('input', '', 'm_axi_gmem_0_rvalid'),
    # ---- m_axi_gmem_1 ----
    ('input', '', 'm_axi_gmem_1_awready'),
    ('input', '', 'm_axi_gmem_1_wready'),
    ('input', '[5:0]', 'm_axi_gmem_1_bid'),
    ('input', '[1:0]', 'm_axi_gmem_1_bresp'),
    ('input', '[0:0]', 'm_axi_gmem_1_buser'),
    ('input', '', 'm_axi_gmem_1_bvalid'),
    ('input', '', 'm_axi_gmem_1_arready'),
    ('input', '[5:0]', 'm_axi_gmem_1_rid'),
    ('input', '[511:0]', 'm_axi_gmem_1_rdata'),
    ('input', '[1:0]', 'm_axi_gmem_1_rresp'),
    ('input', '', 'm_axi_gmem_1_rlast'),
    ('input', '[0:0]', 'm_axi_gmem_1_ruser'),
    ('input', '', 'm_axi_gmem_1_rvalid'),
    # ---- m_axi_gmem_0 ----
    ('output', '[5:0]', 'm_axi_gmem_0_awid'),
    ('output', '[31:0]', 'm_axi_gmem_0_awaddr'),
    ('output', '[7:0]', 'm_axi_gmem_0_awlen'),
    ('output', '[2:0]', 'm_axi_gmem_0_awsize'),
    ('output', '[1:0]', 'm_axi_gmem_0_awburst'),
    ('output', '[0:0]', 'm_axi_gmem_0_awlock'),
    ('output', '[3:0]', 'm_axi_gmem_0_awcache'),
    ('output', '[2:0]', 'm_axi_gmem_0_awprot'),
    ('output', '[3:0]', 'm_axi_gmem_0_awqos'),
    ('output', '[3:0]', 'm_axi_gmem_0_awregion'),
    ('output', '[0:0]', 'm_axi_gmem_0_awuser'),
    ('output', '', 'm_axi_gmem_0_awvalid'),
    ('output', '[511:0]', 'm_axi_gmem_0_wdata'),
    ('output', '[63:0]', 'm_axi_gmem_0_wstrb'),
    ('output', '', 'm_axi_gmem_0_wlast'),
    ('output', '[0:0]', 'm_axi_gmem_0_wuser'),
    ('output', '', 'm_axi_gmem_0_wvalid'),
    ('output', '', 'm_axi_gmem_0_bready'),
    ('output', '[5:0]', 'm_axi_gmem_0_arid'),
    ('output', '[31:0]', 'm_axi_gmem_0_araddr'),
    ('output', '[7:0]', 'm_axi_gmem_0_arlen'),
    ('output', '[2:0]', 'm_axi_gmem_0_arsize'),
    ('output', '[1:0]', 'm_axi_gmem_0_arburst'),
    ('output', '[0:0]', 'm_axi_gmem_0_arlock'),
    ('output', '[3:0]', 'm_axi_gmem_0_arcache'),
    ('output', '[2:0]', 'm_axi_gmem_0_arprot'),
    ('output', '[3:0]', 'm_axi_gmem_0_arqos'),
    ('output', '[3:0]', 'm_axi_gmem_0_arregion'),
    ('output', '[0:0]', 'm_axi_gmem_0_aruser'),
    ('output', '', 'm_axi_gmem_0_arvalid'),
    ('output', '', 'm_axi_gmem_0_rready'),
    # ---- m_axi_gmem_1 ----
    ('output', '[5:0]', 'm_axi_gmem_1_awid'),
    ('output', '[31:0]', 'm_axi_gmem_1_awaddr'),
    ('output', '[7:0]', 'm_axi_gmem_1_awlen'),
    ('output', '[2:0]', 'm_axi_gmem_1_awsize'),
    ('output', '[1:0]', 'm_axi_gmem_1_awburst'),
    ('output', '[0:0]', 'm_axi_gmem_1_awlock'),
    ('output', '[3:0]', 'm_axi_gmem_1_awcache'),
    ('output', '[2:0]', 'm_axi_gmem_1_awprot'),
    ('output', '[3:0]', 'm_axi_gmem_1_awqos'),
    ('output', '[3:0]', 'm_axi_gmem_1_awregion'),
    ('output', '[0:0]', 'm_axi_gmem_1_awuser'),
    ('output', '', 'm_axi_gmem_1_awvalid'),
    ('output', '[511:0]', 'm_axi_gmem_1_wdata'),
    ('output', '[63:0]', 'm_axi_gmem_1_wstrb'),
    ('output', '', 'm_axi_gmem_1_wlast'),
    ('output', '[0:0]', 'm_axi_gmem_1_wuser'),
    ('output', '', 'm_axi_gmem_1_wvalid'),
    ('output', '', 'm_axi_gmem_1_bready'),
    ('output', '[5:0]', 'm_axi_gmem_1_arid'),
    ('output', '[31:0]', 'm_axi_gmem_1_araddr'),
    ('output', '[7:0]', 'm_axi_gmem_1_arlen'),
    ('output', '[2:0]', 'm_axi_gmem_1_arsize'),
    ('output', '[1:0]', 'm_axi_gmem_1_arburst'),
    ('output', '[0:0]', 'm_axi_gmem_1_arlock'),
    ('output', '[3:0]', 'm_axi_gmem_1_arcache'),
    ('output', '[2:0]', 'm_axi_gmem_1_arprot'),
    ('output', '[3:0]', 'm_axi_gmem_1_arqos'),
    ('output', '[3:0]', 'm_axi_gmem_1_arregion'),
    ('output', '[0:0]', 'm_axi_gmem_1_aruser'),
    ('output', '', 'm_axi_gmem_1_arvalid'),
    ('output', '', 'm_axi_gmem_1_rready'),
    # ---- m_axi_gmem_2 ----
    ('input', '', 'm_axi_gmem_2_awready'),
    ('input', '', 'm_axi_gmem_2_wready'),
    ('input', '[5:0]', 'm_axi_gmem_2_bid'),
    ('input', '[1:0]', 'm_axi_gmem_2_bresp'),
    ('input', '[0:0]', 'm_axi_gmem_2_buser'),
    ('input', '', 'm_axi_gmem_2_bvalid'),
    ('input', '', 'm_axi_gmem_2_arready'),
    ('input', '[5:0]', 'm_axi_gmem_2_rid'),
    ('input', '[511:0]', 'm_axi_gmem_2_rdata'),
    ('input', '[1:0]', 'm_axi_gmem_2_rresp'),
    ('input', '', 'm_axi_gmem_2_rlast'),
    ('input', '[0:0]', 'm_axi_gmem_2_ruser'),
    ('input', '', 'm_axi_gmem_2_rvalid'),
    ('output', '[5:0]', 'm_axi_gmem_2_awid'),
    ('output', '[31:0]', 'm_axi_gmem_2_awaddr'),
    ('output', '[7:0]', 'm_axi_gmem_2_awlen'),
    ('output', '[2:0]', 'm_axi_gmem_2_awsize'),
    ('output', '[1:0]', 'm_axi_gmem_2_awburst'),
    ('output', '[0:0]', 'm_axi_gmem_2_awlock'),
    ('output', '[3:0]', 'm_axi_gmem_2_awcache'),
    ('output', '[2:0]', 'm_axi_gmem_2_awprot'),
    ('output', '[3:0]', 'm_axi_gmem_2_awqos'),
    ('output', '[3:0]', 'm_axi_gmem_2_awregion'),
    ('output', '[0:0]', 'm_axi_gmem_2_awuser'),
    ('output', '', 'm_axi_gmem_2_awvalid'),
    ('output', '[511:0]', 'm_axi_gmem_2_wdata'),
    ('output', '[63:0]', 'm_axi_gmem_2_wstrb'),
    ('output', '', 'm_axi_gmem_2_wlast'),
    ('output', '[0:0]', 'm_axi_gmem_2_wuser'),
    ('output', '', 'm_axi_gmem_2_wvalid'),
    ('output', '', 'm_axi_gmem_2_bready'),
    ('output', '[5:0]', 'm_axi_gmem_2_arid'),
    ('output', '[31:0]', 'm_axi_gmem_2_araddr'),
    ('output', '[7:0]', 'm_axi_gmem_2_arlen'),
    ('output', '[2:0]', 'm_axi_gmem_2_arsize'),
    ('output', '[1:0]', 'm_axi_gmem_2_arburst'),
    ('output', '[0:0]', 'm_axi_gmem_2_arlock'),
    ('output', '[3:0]', 'm_axi_gmem_2_arcache'),
    ('output', '[2:0]', 'm_axi_gmem_2_arprot'),
    ('output', '[3:0]', 'm_axi_gmem_2_arqos'),
    ('output', '[3:0]', 'm_axi_gmem_2_arregion'),
    ('output', '[0:0]', 'm_axi_gmem_2_aruser'),
    ('output', '', 'm_axi_gmem_2_arvalid'),
    ('output', '', 'm_axi_gmem_2_rready'),
]


# The drain's non-AXI scalars, in the order the top declares them. Derived from
# `gen_drain_struct`'s own generated port list rather than from Bambu's drain,
# with the Bambu order kept as the expected value in the test above.
_DRAIN_SCALARS = ["dram_out", "n_mb", "n_chunk", "n_pos", "P", "Q"]


def gen_conv_top_struct(rows: int, cols: int, feeder_v: str = None,
                        drain_v: str = None,
                        width: int = 32, top_name: str = "conv_top",
                        struct_drain: bool = False,
                        counters: bool = False) -> str:
    """Accelerator with the STRUCTURAL feeder: sfeed -> mesh -> Bambu drain.

    Replaces both the Bambu feeder and the two round-robin distributors. sfeed
    drives every a_west_r and w_north_c edge directly, so the mesh is fed ROWS
    activations per cycle instead of one per ~12.8 (docs/BOTTLENECK_LOG #45).

    The Bambu feeder's own AXI port declarations are reused verbatim for gmem_0
    and gmem_1 so the HACC wrapper contract is bit-for-bit what already built.
    sfeed only reads, so the write channels of those two bundles are tied off.
    gmem_2 still belongs to the drain, which is unchanged.
    """
    def is_edge(n):
        return any(n.startswith(p + "_") for p in _FIFO_EDGE_PREFIXES)

    skip = {"clock", "reset", "start_port", "done_port", "cache_reset"}
    # sfeed's scalars; the rest of the feeder's are dropped with the Bambu module
    sf_scalars = ["dram_in", "H", "W", "P", "Q", "Rk", "Sk", "n_mb", "n_chunk",
                  "dram_w", "Crs"]

    # The legacy path still INSTANTIATES the Bambu drain, so it still needs that
    # module's port list. The structural path does not: its AXI contract is
    # HACC_AXI_PORTS and its drain is generated, so passing None for either file
    # is legal there and the RTL generator no longer depends on the Bambu pipeline (G33).
    if struct_drain:
        if feeder_v is not None and drain_v is not None:
            # Both present: prefer the parse and let the test catch a drift.
            fports = _parse_ports(feeder_v, "feeder")
            dports = _parse_ports(drain_v, "drain")
            axi, taken = [], set()
            for d, rng, n in fports + dports:
                if n.startswith("m_axi_") and n not in taken:
                    taken.add(n)
                    axi.append((d, rng, n))
            dr_scalars = [n for _, _, n in dports
                          if not n.startswith("m_axi_") and n not in skip
                          and not is_edge(n)]
        else:
            dports = []
            axi = list(HACC_AXI_PORTS)
            dr_scalars = list(_DRAIN_SCALARS)
    else:
        fports = _parse_ports(feeder_v, "feeder")
        dports = _parse_ports(drain_v, "drain")
        axi, taken = [], set()
        for d, rng, n in fports + dports:
            if n.startswith("m_axi_") and n not in taken:
                taken.add(n)
                axi.append((d, rng, n))
        dr_scalars = [n for _, _, n in dports
                      if not n.startswith("m_axi_") and n not in skip
                      and not is_edge(n)]

    fixed = [("input", "", "clock"), ("input", "", "reset"),
             ("input", "", "start_port"), ("output", "", "done_port"),
             ("input", "", "cache_reset"),
             ("input", "[31:0]", "n_w"), ("input", "[31:0]", "n"),
             ("input", "[31:0]", "n_pass")]
    # Two wires, not 23: the read pointer inside state_hist advances on the
    # AXI-Lite read handshake, so ONE address serves every counter (#136).
    if counters:
        if not struct_drain:
            raise ValueError("counters instrument the structural drain only (#136)")
        fixed += [("input", "", "dbg_rd"), ("output", "[31:0]", "dbg_val")]
    scalars, seen = [], {n for _, _, n in fixed}
    for n in sf_scalars + dr_scalars:
        if n not in seen:
            seen.add(n)
            scalars.append(("input", "[31:0]", n))
    allp = fixed + scalars + axi

    L = ["// AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.",
         f"// {top_name}: structural feeder -> {rows}x{cols} mesh -> drain.",
         "// No round-robin distributors: sfeed drives every mesh edge directly.",
         "// --clock-period=4.0",
         "`timescale 1ns/1ps",
         # the collector is a separate module and must precede the top, not be
         # nested inside its body
         _collector("coll_cols", cols, width),
         *([gen_state_hist()] if counters else []),
         f"module {top_name}(" + ",\n  ".join(n for _, _, n in allp) + ");"]
    L.append("  // IN")
    for d, rng, n in allp:
        if d == "input":
            L.append(f"  input {rng + ' ' if rng else ''}{n};")
    L.append("  // OUT")
    for d, rng, n in allp:
        if d == "output":
            L.append(f"  output {rng + ' ' if rng else ''}{n};")

    # ---- mesh edges --------------------------------------------------------
    for r in range(rows):
        L.append(f"    wire [{width-1}:0] aw{r}_din; wire aw{r}_write; wire aw{r}_full_n;")
    for c in range(cols):
        L.append(f"    wire [{width-1}:0] wn{c}_din; wire wn{c}_write; wire wn{c}_full_n;")
    for c in range(cols):
        L.append(f"    wire [{width-1}:0] ps{c}_dout; wire ps{c}_empty_n; wire ps{c}_read;")
    L += [f"    wire [{width-1}:0] cs_dout; wire cs_empty_n; wire cs_read;",
          "    wire feeder_done, drain_done;",
          "    reg  fd_done_q, dr_done_q;",
          "    // Clear on start, not only on reset. A Vitis kernel must be",
          "    // re-runnable: latching done until the next reset made XRT see every",
          "    // run after the first complete instantly (0.135 ms) and the host read",
          "    // back stale HBM, which looked exactly like real output data",
          "    // (BOTTLENECK_LOG #53).",
          "    always @(posedge clock) begin",
          "        if (!reset) begin fd_done_q <= 1'b0; dr_done_q <= 1'b0; end",
          "        else if (start_port) begin fd_done_q <= 1'b0; dr_done_q <= 1'b0; end",
          "        else begin",
          "            if (feeder_done) fd_done_q <= 1'b1;",
          "            if (drain_done)  dr_done_q <= 1'b1;",
          "        end",
          "    end",
          "    assign done_port = fd_done_q & dr_done_q;",
          *([
          "    // `running` is start->done, so counter 0 is a TRUE hardware cycle",
          "    // count. Every board number so far has been host wall time x clock",
          "    // with no counter behind it (#129); this settles that.",
          "    wire [3:0] f_dbg_state; wire [2:0] d_dbg_state, d_dbg_wstate;",
          "    reg running;",
          "    always @(posedge clock) begin",
          "        if (!reset)          running <= 1'b0;",
          "        else if (start_port) running <= 1'b1;",
          "        else if (done_port)  running <= 1'b0;",
          "    end",
          "    // AXI beat taps (E6). Every signal here ALREADY EXISTS at this",
          "    // level -- gmem_0/1 carry the feeder's activation and weight reads",
          "    // and gmem_2 the drain's writes -- so the instrument adds a fanout",
          "    // load and nothing else: no port on sfeed, sdrain or the mesh moves,",
          "    // and `counters=False` is still byte-identical to what shipped.",
          "    // Beats are NOT words, and the packing differs per bundle:",
          "    //   gmem_0  16 words/beat (full 512-bit activation beats)",
          "    //   gmem_1  one beat per column, of which `rows` words are used",
          "    //   gmem_2  ONE word per beat (wstrb; the interconnect may not merge)",
          "    // so FactorFlow's word counts convert as In_R/16, W_R/rows, Out_W/1.",
          "    wire ax_rd_hs = m_axi_gmem_0_rvalid & m_axi_gmem_0_rready;",
          "    wire ax_w_hs  = m_axi_gmem_1_rvalid & m_axi_gmem_1_rready;",
          "    wire ax_wr_hs = m_axi_gmem_2_wvalid & m_axi_gmem_2_wready;",
          "    state_hist u_hist (.clock(clock), .reset(reset),",
          "        .start_port(start_port), .busy(running),",
          "        .f_state(f_dbg_state), .d_state(d_dbg_state),",
          "        .d_wstate(d_dbg_wstate),",
          "        .ax_rd_hs(ax_rd_hs), .ax_w_hs(ax_w_hs), .ax_wr_hs(ax_wr_hs),",
          "        .dbg_rd(dbg_rd), .dbg_val(dbg_val));",
          ] if counters else []),
          "",
          "    // ---- AXI sideband discipline ------------------------------------",
          "    // EVERY master output must be driven. An undriven one synthesises to",
          "    // zero, and ARCACHE/AWCACHE = 0000 is Device Non-bufferable, i.e.",
          "    // NON-MODIFIABLE. An interconnect may not width-convert a",
          "    // non-modifiable multi-beat burst, and the Vitis path has to convert",
          "    // this 512-bit master down to the 256-bit HBM port -- so it splits",
          "    // every burst into single beats. Measured: 3,359 cycles per lane-fill",
          "    // round against an ideal of 128, i.e. 1.8% of one port's rate, with",
          "    // all 21 AR sidebands left undriven (BOTTLENECK_LOG #82).",
          "    // 4'b0011 = Normal Non-cacheable Bufferable: modifiable, so the",
          "    // interconnect is allowed to convert and keep the burst whole.",
          "    // ARID/AWID must be a constant: AXI only guarantees read data is",
          "    // returned in order WITHIN an ID, and the feeder's receive pointer",
          "    // advances in issue order, so a non-constant ID misroutes data once",
          "    // more than one request is outstanding.",
          "    assign m_axi_gmem_0_awvalid = 1'b0; assign m_axi_gmem_0_wvalid = 1'b0;",
          "    assign m_axi_gmem_0_bready  = 1'b1;",
          "    assign m_axi_gmem_1_awvalid = 1'b0; assign m_axi_gmem_1_wvalid = 1'b0;",
          "    assign m_axi_gmem_1_bready  = 1'b1;"]

    CACHE = "4'b0011"          # Normal Non-cacheable Bufferable == modifiable
    # Read sidebands. Bundles 0 and 1 carry the feeder's activation and weight
    # reads; the cache bits are what let the interconnect keep a burst whole.
    for b in (0, 1):
        for n, v in (("arid", "6'd0"), ("arcache", CACHE), ("arprot", "3'd0"),
                     ("arqos", "4'd0"), ("arlock", "1'b0"), ("arregion", "4'd0"),
                     ("aruser", "1'b0")):
            L.append(f"    assign m_axi_gmem_{b}_{n} = {v};")
    # Write sidebands on the two bundles whose write channel is unused. awvalid
    # is already 0 so the values are immaterial, but they must not float.
    for b in (0, 1):
        for n, v in (("awid", "6'd0"), ("awaddr", "32'd0"), ("awlen", "8'd0"),
                     ("awsize", "3'd0"), ("awburst", "2'd0"), ("awlock", "1'b0"),
                     ("awcache", CACHE), ("awprot", "3'd0"), ("awqos", "4'd0"),
                     ("awregion", "4'd0"), ("awuser", "1'b0"), ("wdata", "512'd0"),
                     ("wstrb", "64'd0"), ("wlast", "1'b0"), ("wuser", "1'b0")):
            L.append(f"    assign m_axi_gmem_{b}_{n} = {v};")
    # Bundle 2 is the drain's. Its WRITE channel is live, so its cache bits
    # matter for the same reason: 200,704 single-word transactions that the
    # interconnect is forbidden from merging. Its READ channel is unused and was
    # entirely undriven, including arvalid.
    for n, v in (("awid", "6'd0"), ("awcache", CACHE), ("awprot", "3'd0"),
                 ("awqos", "4'd0"), ("awlock", "1'b0"), ("awregion", "4'd0"),
                 ("awuser", "1'b0"), ("wuser", "1'b0"),
                 ("arvalid", "1'b0"), ("araddr", "32'd0"), ("arlen", "8'd0"),
                 ("arsize", "3'd0"), ("arburst", "2'd0"), ("arid", "6'd0"),
                 ("arcache", CACHE), ("arprot", "3'd0"), ("arqos", "4'd0"),
                 ("arlock", "1'b0"), ("arregion", "4'd0"), ("aruser", "1'b0"),
                 ("rready", "1'b1")):
        L.append(f"    assign m_axi_gmem_2_{n} = {v};")

    # ---- structural feeder --------------------------------------------------
    f = [f"    sfeed #(.WIDTH({width})) u_sfeed (",
         "        .clock(clock), .reset(reset), .start_port(start_port), .done_port(feeder_done),",
         "        .dram_in(dram_in), .H(H), .W(W), .P(P), .Q(Q), .Rk(Rk), .Sk(Sk),",
         "        .n_mb(n_mb), .n_chunk(n_chunk), .dram_w(dram_w), .Crs(Crs),",
         "        .araddr(m_axi_gmem_0_araddr), .arvalid(m_axi_gmem_0_arvalid),",
         "        .arready(m_axi_gmem_0_arready), .arlen(m_axi_gmem_0_arlen),",
         "        .arsize(m_axi_gmem_0_arsize), .arburst(m_axi_gmem_0_arburst),",
         "        .rdata(m_axi_gmem_0_rdata), .rvalid(m_axi_gmem_0_rvalid),",
         "        .rready(m_axi_gmem_0_rready), .rlast(m_axi_gmem_0_rlast),",
         "        .waraddr(m_axi_gmem_1_araddr), .warvalid(m_axi_gmem_1_arvalid),",
         "        .warready(m_axi_gmem_1_arready), .warlen(m_axi_gmem_1_arlen),",
         "        .warsize(m_axi_gmem_1_arsize), .warburst(m_axi_gmem_1_arburst),",
         "        .wrdata(m_axi_gmem_1_rdata), .wrvalid(m_axi_gmem_1_rvalid),",
         "        .wrready(m_axi_gmem_1_rready), .wrlast(m_axi_gmem_1_rlast),"]
    for r in range(rows):
        f.append(f"        .a{r}_din(aw{r}_din), .a{r}_write(aw{r}_write), .a{r}_full_n(aw{r}_full_n),")
    for c in range(cols):
        f.append(f"        .w{c}_din(wn{c}_din), .w{c}_write(wn{c}_write), .w{c}_full_n(wn{c}_full_n),")
    if counters:
        f.append("        .dbg_state(f_dbg_state),")
    f[-1] = f[-1].rstrip(',')
    f.append("    );")
    L += f

    # ---- mesh ---------------------------------------------------------------
    m = [f"    systolic_mesh #(.WIDTH({width})) u_mesh (.clock(clock), .reset(reset),",
         "        .start_port(start_port), .n_w(n_w), .n(n), .n_pass(n_pass),"]
    for r in range(rows):
        m.append(f"        .a_west_{r}_din(aw{r}_din), .a_west_{r}_write(aw{r}_write), .a_west_{r}_full_n(aw{r}_full_n),")
    for c in range(cols):
        m.append(f"        .w_north_{c}_din(wn{c}_din), .w_north_{c}_write(wn{c}_write), .w_north_{c}_full_n(wn{c}_full_n),")
        m.append(f"        .psum_south_{c}_dout(ps{c}_dout), .psum_south_{c}_empty_n(ps{c}_empty_n), .psum_south_{c}_read(ps{c}_read),")
    m[-1] = m[-1].rstrip(',')
    m.append("    );")
    L += m

    if not struct_drain:
        co = [f"    coll_cols #(.WIDTH({width})) u_coll (.clock(clock), .reset(reset),",
              "        .dout(cs_dout), .empty_n(cs_empty_n), .read(cs_read),"]
        for c in range(cols):
            co.append(f"        .i{c}_dout(ps{c}_dout), .i{c}_empty_n(ps{c}_empty_n), .i{c}_read(ps{c}_read),")
        co[-1] = co[-1].rstrip(',')
        co.append("    );")
        L += co

    if struct_drain:
        # Structural drain: all COLS columns accumulate in the same cycle. The
        # Bambu drain read them through a scalar loop at ~43 cycles per psum
        # (BOTTLENECK_LOG #59) and is the measured bottleneck, so it takes the
        # per-column psum ports directly instead of the collector's single
        # stream.
        dr = [f"    sdrain #(.WIDTH({width})) u_drain (",
              "        .clock(clock), .reset(reset), .start_port(start_port),",
              "        .done_port(drain_done),",
              "        .dram_out(dram_out), .P(P), .Q(Q),",
              "        .n_mb(n_mb), .n_chunk(n_chunk), .n_pos(n_pos),"]
        for c in range(cols):
            dr.append(f"        .ps{c}_dout(ps{c}_dout), .ps{c}_read(ps{c}_read), .ps{c}_empty_n(ps{c}_empty_n),")
        dr += ["        .awaddr(m_axi_gmem_2_awaddr), .awvalid(m_axi_gmem_2_awvalid),",
               "        .awready(m_axi_gmem_2_awready), .awlen(m_axi_gmem_2_awlen),",
               "        .awsize(m_axi_gmem_2_awsize), .awburst(m_axi_gmem_2_awburst),",
               "        .wdata(m_axi_gmem_2_wdata), .wstrb(m_axi_gmem_2_wstrb),",
               "        .wvalid(m_axi_gmem_2_wvalid), .wlast(m_axi_gmem_2_wlast),",
               "        .wready(m_axi_gmem_2_wready),",
               "        .bvalid(m_axi_gmem_2_bvalid), .bready(m_axi_gmem_2_bready)"
               + (",\n        .dbg_state(d_dbg_state), .dbg_wstate(d_dbg_wstate)"
                  if counters else ""),
               "    );"]
        L += dr
    else:
        # ---- drain (unchanged Bambu module) ---------------------------------
        dr = ["    drain u_drain (.clock(clock), .reset(reset), .start_port(start_port),",
              "        .done_port(drain_done), .cache_reset(cache_reset),",
              "        .ps_south_dout(cs_dout), .ps_south_empty_n(cs_empty_n), .ps_south_read(cs_read),"]
        for d, rng, n in dports:
            if n in skip or is_edge(n):
                continue
            dr.append(f"        .{n}({n}),")
        dr[-1] = dr[-1].rstrip(',')
        dr.append("    );")
        L += dr
    L += ["endmodule", ""]
    return "\n".join(L)


def gen_drain_struct(cols: int, width: int = 32, dw: int = 512,
                     bambu_add: bool = False,
                     npos_max: int = 3136, lat: int = 19,
                     dual_gather: bool = False,
                     dbl_buffer: bool = False,
                     wb_fuse: bool = False,
                     wb_pipe: bool = False,
                     counters: bool = False, *, batch_guard: bool = False) -> str:
    """Structural drain: per-column FLOATING-POINT accumulation.

    WHY AN FP ADDER AND NOT `+` (docs/BOTTLENECK_LOG.md #67)
      The first version wrote `acc[k] <= acc[k] + psum`, which in Verilog is an
      INTEGER add on IEEE-754 bit patterns. Six partial sums around 0x42xxxxxx
      (~1.1e9 as integers) summed to ~6.6e9, wrapped modulo 2^32 to 0x8ca78000,
      and that exact value appeared in the output. Reads, writes and indices
      were all correct; only the arithmetic was nonsense. The Bambu drain got
      real FP for free because it came from C.

      Each column now carries an `fp_mac` instance used as an adder:
      `psum * 1.0 + acc`. For the first chunk the addend is 0.0, so the same
      datapath handles initialisation with no bypass.

    WHY THE LATENCY IS SAFE
      `fp_mac` takes {lat} cycles. The accumulator is indexed by POSITION, and k
      cycles through n_pos before returning to the same entry, so a result has
      landed long before that entry is read again -- provided n_pos > {lat},
      which holds for the real workload (3136) and the tests (64). The generator
      has no way to check n_pos at elaboration, so the module asserts it at run
      time rather than corrupting silently.
    """
    # batch_guard (#143): `take` must ALSO require `ch < n_chunk`, or a column
    # that has finished this mb's chunks keeps consuming and eats the NEXT mb's
    # psums; the slower columns then run dry, `all_done` never asserts and the
    # drain deadlocks. The shipped design survives without it only because the
    # feeder's 240-cycle/pass stall in S_WPUSH means the mesh has not yet
    # produced the next mb's psums -- i.e. the UNDERSIZED weight FIFO was
    # enforcing the batch boundary. Deepen that FIFO and this bug fires: both
    # depth-32 bitstreams hang at the first mb transition (#142). Default False
    # keeps the historical output byte for byte, as the identity test requires.
    _bg = " && (ch{c} < n_chunk)" if batch_guard else ""
    wpb = dw // 32
    ab = (npos_max - 1).bit_length()
    ONE = "32'h3F800000"      # 1.0f
    # Which state register drives the gather. With the writeback split out it is
    # the writer's own machine; without, the single FSM (#120).
    _gs     = "wstate" if dbl_buffer else "state"
    if wb_pipe and not wb_fuse:
        raise ValueError("wb_pipe folds W_GSTART and needs wb_fuse (which folds W_WB)")
    if wb_pipe and not dbl_buffer:
        raise ValueError("wb_pipe only applies to the double-buffered writer (#120)")
    _gstart = "W_GSTART" if dbl_buffer else "S_GSTART"
    _gath   = "W_GATHER" if dbl_buffer else "S_GATHER"
    L = [f"// AUTO-GENERATED by src/codegen/systolic/mesh.py -- do not edit.",
         f"// Structural drain: {cols} columns, pipelined FP accumulation.",
         "`timescale 1ns/1ps",
         f"module sdrain #(parameter WIDTH = {width}) (",
         "    input  wire clock, input wire reset, input wire start_port,",
         "    output reg  done_port,",
         "    input  wire [31:0] dram_out, input wire [31:0] P, input wire [31:0] Q,",
         "    input  wire [31:0] n_mb, input wire [31:0] n_chunk, input wire [31:0] n_pos,"]
    for c in range(cols):
        L.append(f"    input  wire [WIDTH-1:0] ps{c}_dout, output wire ps{c}_read, input wire ps{c}_empty_n,")
    L += ["    output reg  [31:0] awaddr, output reg awvalid, input wire awready,",
          "    output wire [7:0]  awlen,  output wire [2:0] awsize, output wire [1:0] awburst,",
          f"    output reg  [{dw-1}:0] wdata, output reg [{dw//8-1}:0] wstrb,",
          "    output reg  wvalid, output reg wlast, input wire wready,",
          "    input  wire bvalid, output wire bready"
          + (",\n    output wire [2:0] dbg_state, output wire [2:0] dbg_wstate"
             if counters else ""),
          ");",
          f"    localparam LAT = {lat};",
          f"    assign awsize  = 3'd{(dw // 8 - 1).bit_length()};",
          "    assign awburst = 2'b01;",
          "    assign awlen   = 8'd0;",
          "    assign bready  = 1'b1;",
          "    localparam S_ACC=0, S_WB=1, S_WB_W=2, S_NEXT=3, S_DONE=4,",
          "               S_GSTART=5, S_GATHER=6;",
          *([
          "    // The writeback is its own machine (#120) so it can run while the",
          "    // accumulator fills the OTHER bank. `cur` is the bank being",
          "    // accumulated into, `wbank` the one being drained; they are never",
          "    // equal while wr_busy, which is what keeps each bank inside the two",
          "    // ports a BRAM36 has.",
          "    localparam W_IDLE=0, W_GSTART=1, W_GATHER=2, W_WB=3, W_WB_W=4;",
          "    reg [2:0] wstate;",
          "    reg       cur, wr_busy, wr_start;",
          "    // The finished bank is always the one `cur` just flipped away from,",
          "    // so wbank needs no register and cannot drift out of step.",
          "    wire      wbank = ~cur;",
          "    reg [31:0] w_obase;        // mb_obase latched at handoff",
          ] if dbl_buffer else []),
          "    reg [2:0]  state;",
          "    reg [31:0] mb;",
          "    // PACKED WRITEBACK (BOTTLENECK_LOG #89). The previous version",
          "    // walked wr_i with COLUMNS FASTEST, so consecutive writes were",
          "    // strided by P*Q and never shared a 64-byte line: every 4-byte",
          "    // output word cost a full AXI transaction at 4/64 strobe.",
          "    // Measured by the standalone fixture at 1.000 transactions and",
          "    // 3.648 cycles per word, 6% strobe efficiency.",
          "    //",
          "    // Now the loop is interchanged -- column outer, position inner --",
          "    // and a column's words are gathered 16 at a time into one line,",
          "    // written with a full strobe. The accumulators are single-ported,",
          "    // so the gather is one word per cycle and that is the floor.",
          f"    reg [{(cols-1).bit_length()-1 if cols > 1 else 0}:0] wc;        // column being written out",
          "    reg [31:0] cbase;        // first word address of column wc",
          "    reg [31:0] mb_obase;     // (dram_out>>2) + mb*COLS*P*Q, incremental",
          "    reg [31:0] pq_r;         // P*Q, registered: ONE multiply, off the address path",
          "    reg [31:0] lbase;        // word address of the current line, 16-aligned",
          "    reg [4:0]  gi;           // gather index within the line",
          "    reg        started;",
          "    integer j;",
          "",
          "    // The accumulator read is REGISTERED (it must be, for BRAM), so the",
          "    // gather presents the NEXT slot's index: at gi the memory is given",
          "    // gi+1, and S_GSTART primes it with gi=0. Same read-ahead trick as the",
          "    // accumulate side, and equally free because gi only advances by one.",
          *(["    // DUAL-PORT GATHER (#111): the accumulators are BRAM, natively",
             "    // dual-ported, but the gather used ONE port and so emitted one word",
             "    // per cycle -- 16 of the 20 cycles a 64-byte line costs. Port A now",
             "    // takes the even offsets and port B the odd ones. SAME array, second",
             "    // port: no extra BRAM.",
             *([
             "    // WRITEBACK PIPE (#131). The next beat's first gather read is",
             "    // issued on the cycle the current beat is ACCEPTED, so W_GSTART",
             "    // disappears and a beat costs 11 cycles instead of 12.",
             "    //",
             "    // lbase_nx/cbase_nx are a SECOND COPY of the advance the writer",
             "    // FSM performs below, and a second copy of an address that drifts",
             "    // from the first is exactly #80 -- an unsized index that simulated",
             "    // correctly and wrapped in synthesis. They must stay identical to",
             "    // the W_WB_W arm. The fixture checks every word against its own",
             "    // address model, so a divergence shows up as mismatches, not as a",
             "    // silent corruption.",
             "    wire wb_accept   = (wstate == W_WB_W) && wvalid && wready;",
             f"    wire wb_col_done = (lbase + {wpb} >= cbase + n_pos);",
             "    wire [31:0] cbase_nx = wb_col_done ? (cbase + pq_r) : cbase;",
             f"    wire [31:0] lbase_nx = wb_col_done ? ((cbase + pq_r) & ~32'd{wpb-1})",
             f"                                       : (lbase + {wpb});",
             ] if wb_pipe else []),
             f"    wire [31:0] g_addr_a_nx = " + ("wb_accept ? lbase_nx : " if wb_pipe else "") + f"({_gs} == {_gstart}) ? lbase",
             "                            : (lbase + {27'd0, gi} + 32'd2);",
             f"    wire [31:0] g_addr_b_nx = " + ("wb_accept ? (lbase_nx + 32'd1) : " if wb_pipe else "") + f"({_gs} == {_gstart}) ? (lbase + 32'd1)",
             "                            : (lbase + {27'd0, gi} + 32'd3);"]
            if dual_gather else []),
          "    wire [31:0] g_addr_nx = (state == S_GSTART) ? lbase",
          f"                          : (lbase + {{27'd0, gi}} + 32'd1);",
          f"    wire [{ab-1}:0] g_idx_nx = g_addr_nx - cbase;",
          f"    wire g_rd_en = " + ("wb_accept || " if wb_pipe else "") + f"({_gs} == {_gstart}) || ({_gs} == {_gath});",
          # The index base follows the acceptance cycle only when wb_pipe is on.
          # Without it the emission must stay BYTE-IDENTICAL to the drain that
          # was measured, or a single-variable board experiment stops being one.
          *(([f"    wire [31:0] g_ibase = wb_accept ? cbase_nx : cbase;",
              f"    wire [{ab-1}:0] g_idx_a_nx = g_addr_a_nx - g_ibase;",
              f"    wire [{ab-1}:0] g_idx_b_nx = g_addr_b_nx - g_ibase;"] if wb_pipe else
             [f"    wire [{ab-1}:0] g_idx_a_nx = g_addr_a_nx - cbase;",
              f"    wire [{ab-1}:0] g_idx_b_nx = g_addr_b_nx - cbase;"])
            if dual_gather else []),
          "",
          "    // n_pos must exceed the adder latency or an entry is read again",
          "    // before its result lands. The accumulators are BRAM, whose read",
          "    // is REGISTERED, so the round trip is LAT+1 and the bound moves",
          "    // by one (BOTTLENECK_LOG #93).",
          "    always @(posedge clock) if (reset && started && n_pos <= LAT + 1) begin",
          '        $display("SDRAIN ERROR: n_pos=%0d <= adder latency %0d + 1 (BRAM read)", n_pos, LAT);',
          "        $finish;",
          "    end",
          ""]
    if not dbl_buffer:
        for c in range(cols):
            L += [f"    // BRAM, not LUTRAM. As an asynchronous-read array this is",
                  f"    // {npos_max} x {width} bits per column, {cols * npos_max * width // 1024} Kbit over all",
                  f"    // {cols}, which Vivado can only place in LUTRAM -- 35,280 primitives,",
                  f"    // 64% of the design's LUT-as-Memory, and the cause of the 73-75%",
                  f"    // LUTRAM congestion that limits the clock (#93).",
                  f"    //",
                  f"    // BRAM and NOT URAM: the write and read addresses are",
                  f"    // INDEPENDENT (kdl[LAT-1] versus knext), which is simple",
                  f"    // dual-port. A URAM288 has one address port per cycle, so",
                  f"    // Vivado answers ram_style=ultra with [Synth 8-6849]",
                  f"    // Infeasible attribute ... trying to implement using LUTRAM",
                  f"    // and nothing changes. BRAM36 in SDP mode is this shape.",
                  *([f"    (* ram_style = \"block\" *) reg [WIDTH-1:0] acc{c} [0:{npos_max-1}];"]
                    if not dbl_buffer else [
                    # DOUBLE BUFFER (#120). Two banks so a finished block's writeback
                    # runs while the next block accumulates. No replication and no
                    # extra BRAM: a bank is in ACCUMULATE role (port A write@kdl,
                    # port B read@knext) or in GATHER role (port A even offsets,
                    # port B odd) and never both at once, so each bank needs exactly
                    # the two ports a BRAM36 has. The copy the dual-port gather was
                    # already replicating becomes the second bank and does real work.
                    f"    (* ram_style = \"block\" *) reg [WIDTH-1:0] acc{c}_0 [0:{npos_max-1}];",
                    f"    (* ram_style = \"block\" *) reg [WIDTH-1:0] acc{c}_1 [0:{npos_max-1}];",
                    f"    reg [WIDTH-1:0] q{c}_0a, q{c}_0b, q{c}_1a, q{c}_1b;",
                    ]),
                  f"    reg [{ab-1}:0] k{c};",
                  f"    reg [31:0] ch{c};",
                  f"    wire take{c} = (state == S_ACC) && ps{c}_empty_n{_bg.format(c=c)};",
                  f"    assign ps{c}_read = take{c};",
                  f"    // READ-AHEAD. URAM's read is registered, but k{c} advances by",
                  f"    // one (or wraps), so the NEXT address is known and is presented a",
                  f"    // cycle early -- the addend is then ready on the cycle the adder",
                  f"    // samples it and no pipeline stage is added to the accumulate loop.",
                  f"    reg [WIDTH-1:0] rdq{c};",
                  *([f"    reg [WIDTH-1:0] rdq{c}b;",
                     f"    wire [{ab-1}:0] rdb{c} = g_idx_b_nx;",
                     f"    wire rdeb{c} = g_rd_en;"] if dual_gather else []),
                  f"    wire [{ab-1}:0] knext{c} = (k{c} + 1 >= n_pos) ? {ab}'d0 : k{c} + 1'd1;",
                  f"    // ONE read port, address-muxed by phase. S_ACC accumulates and",
                  f"    // S_GATHER writes back, and they never overlap, so the accumulate",
                  f"    // addend and the writeback gather can share it -- which is what",
                  f"    // lets the array be a simple dual-port BRAM (one write port, one",
                  f"    // read port) instead of LUTRAM (#94).",
                  f"    wire [{ab-1}:0] rda{c} = (state == S_ACC) ? knext{c} : "
                  + ("g_idx_a_nx;" if dual_gather else "g_idx_nx;"),
                  f"    wire rde{c} = (state == S_ACC) ? take{c} : g_rd_en;",
                  f"    // addend is 0.0 on the first chunk, so one datapath covers init",
                  f"    wire [WIDTH-1:0] addend{c} = (ch{c} == 0) ? {{WIDTH{{1'b0}}}} : rdq{c};",
                  f"    wire [WIDTH-1:0] sum{c};",
                  f"    fp_mac u_add{c} (",
                  f"        .aclk(clock), .aclken(1'b1),",
                  f"        .s_axis_a_tvalid(take{c}), .s_axis_a_tdata(ps{c}_dout),",
                  f"        .s_axis_b_tvalid(take{c}), .s_axis_b_tdata({ONE}),",
                  f"        .s_axis_c_tvalid(take{c}), .s_axis_c_tdata(addend{c}),",
                  f"        .s_axis_operation_tvalid(take{c}), .s_axis_operation_tdata(8'd0),",
                  f"        .m_axis_result_tvalid(), .m_axis_result_tdata(sum{c})",
                  f"    );",
                  f"    reg [LAT-1:0] vsr{c};",
                  f"    reg [{ab-1}:0] kdl{c} [0:LAT-1];",
                  ""]
    else:
        # DOUBLE-BUFFERED per-column block (#120). Emitted in its own order
        # because the port wires reference kdl/vsr/knext, which the original
        # order declares last -- a forward net reference is not portable.
        for c in range(cols):
            L += [
              f"    // ---- column {c}: two banks, one BRAM36 pair each -------------",
              f"    (* ram_style = \"block\" *) reg [WIDTH-1:0] acc{c}_0 [0:{npos_max-1}];",
              f"    (* ram_style = \"block\" *) reg [WIDTH-1:0] acc{c}_1 [0:{npos_max-1}];",
              f"    reg [WIDTH-1:0] q{c}_0a, q{c}_0b, q{c}_1a, q{c}_1b;",
              f"    reg [{ab-1}:0] k{c};",
              f"    reg [31:0] ch{c};",
              f"    wire take{c} = (state == S_ACC) && ps{c}_empty_n{_bg.format(c=c)};",
              f"    assign ps{c}_read = take{c};",
              f"    wire [{ab-1}:0] knext{c} = (k{c} + 1 >= n_pos) ? {ab}'d0 : k{c} + 1'd1;",
              f"    reg [LAT-1:0] vsr{c};",
              f"    reg [{ab-1}:0] kdl{c} [0:LAT-1];",
              f"    // Port A: accumulate WRITE when this bank is being filled,",
              f"    // otherwise the gather's EVEN offsets. Port B: accumulate READ",
              f"    // (the addend) when filling, otherwise the gather's ODD offsets.",
              f"    // cur != wbank whenever wr_busy, so no bank is ever asked for",
              f"    // three accesses in a cycle.",
              f"    wire [{ab-1}:0] a0a{c} = (cur == 1'b0) ? kdl{c}[LAT-1] : g_idx_a_nx;",
              f"    wire           w0a{c} = (cur == 1'b0) && vsr{c}[LAT-1];",
              f"    wire           r0a{c} = (cur != 1'b0) && g_rd_en;",
              f"    wire [{ab-1}:0] a0b{c} = (cur == 1'b0) ? knext{c} : g_idx_b_nx;",
              f"    wire           r0b{c} = (cur == 1'b0) ? take{c} : g_rd_en;",
              f"    wire [{ab-1}:0] a1a{c} = (cur == 1'b1) ? kdl{c}[LAT-1] : g_idx_a_nx;",
              f"    wire           w1a{c} = (cur == 1'b1) && vsr{c}[LAT-1];",
              f"    wire           r1a{c} = (cur != 1'b1) && g_rd_en;",
              f"    wire [{ab-1}:0] a1b{c} = (cur == 1'b1) ? knext{c} : g_idx_b_nx;",
              f"    wire           r1b{c} = (cur == 1'b1) ? take{c} : g_rd_en;",
              f"    wire [WIDTH-1:0] sum{c};",
              f"    // Both ports of a bank in ONE process: that is the template",
              f"    // Vivado recognises as true dual port. Split across two always",
              f"    // blocks it recognises nothing and DELETES the array (#120).",
              f"    always @(posedge clock) begin",
              f"        if (w0a{c}) acc{c}_0[a0a{c}] <= sum{c};",
              f"        else if (r0a{c}) q{c}_0a <= acc{c}_0[a0a{c}];",
              f"        if (r0b{c}) q{c}_0b <= acc{c}_0[a0b{c}];",
              f"    end",
              f"    always @(posedge clock) begin",
              f"        if (w1a{c}) acc{c}_1[a1a{c}] <= sum{c};",
              f"        else if (r1a{c}) q{c}_1a <= acc{c}_1[a1a{c}];",
              f"        if (r1b{c}) q{c}_1b <= acc{c}_1[a1b{c}];",
              f"    end",
              f"    // the addend comes from the bank being filled; the gather reads",
              f"    // from the bank being drained",
              f"    wire [WIDTH-1:0] rdq{c}  = cur   ? q{c}_1b : q{c}_0b;",
              f"    wire [WIDTH-1:0] gq{c}a  = wbank ? q{c}_1a : q{c}_0a;",
              f"    wire [WIDTH-1:0] gq{c}b  = wbank ? q{c}_1b : q{c}_0b;",
              f"    wire [WIDTH-1:0] addend{c} = (ch{c} == 0) ? {{WIDTH{{1'b0}}}} : rdq{c};",
              (f"    mac_dly #(.LAT({lat})) u_add{c} (" if bambu_add else f"    fp_mac u_add{c} ("),
              *(( f"        .clock(clock), .reset(reset), .start_port(take{c}),",
                  f"        .psum(addend{c}), .a(ps{c}_dout), .w({ONE}),",
                  f"        .done_port(), .return_port(sum{c})")
                if bambu_add else
                ( f"        .aclk(clock), .aclken(1'b1),",
                  f"        .s_axis_a_tvalid(take{c}), .s_axis_a_tdata(ps{c}_dout),",
                  f"        .s_axis_b_tvalid(take{c}), .s_axis_b_tdata({ONE}),",
                  f"        .s_axis_c_tvalid(take{c}), .s_axis_c_tdata(addend{c}),",
                  f"        .s_axis_operation_tvalid(take{c}), .s_axis_operation_tdata(8'd0),",
                  f"        .m_axis_result_tvalid(), .m_axis_result_tdata(sum{c})")),
              f"    );",
              ""]
    L += ["    wire all_done = " + " & ".join(f"(ch{c} >= n_chunk)" for c in range(cols)),
          "                    & " + " & ".join(f"(vsr{c} == 0)" for c in range(cols)) + ";",
          f"    wire [31:0] g_addr = lbase + {{27'd0, gi}};",

          "    // A line may overhang the column at either end, so each word in it",
          "    // is strobed only if it belongs to this column.",
          "    wire g_live = (g_addr >= cbase) && (g_addr < cbase + n_pos);",
          *([f"    wire [31:0] g_addr_b = lbase + {{27'd0, gi}} + 32'd1;",
             "    wire g_live_b = (g_addr_b >= cbase) && (g_addr_b < cbase + n_pos);"]
            if dual_gather else []),
          "    // Sized wire, never arithmetic at the index site itself (#80).",
          f"    wire [{ab-1}:0] g_idx = g_addr - cbase;",
          f"    reg  [{width-1}:0] gword;",
          *([f"    reg  [{width-1}:0] gwordb;"] if dual_gather else []),
          "",
          "    always @(posedge clock) begin",
          "        if (!reset) begin",
          *([
          # single FSM: it owns the whole write path, so it resets all of it
          "            state <= S_ACC; done_port <= 1'b0; awvalid <= 1'b0; wvalid <= 1'b0;",
          "            mb <= 0; wlast <= 1'b0; started <= 1'b0; wstrb <= 0;",
          "            wc <= 0; cbase <= 0; mb_obase <= 0; pq_r <= 0;",
          "            lbase <= 0; gi <= 0; wdata <= 0;",
          ] if not dbl_buffer else [
          # split FSMs: EVERY write-path register is reset by the writer alone.
          # Resetting them here as well gives them two drivers -- which xvlog
          # accepts and the simulation survives, while synthesis resolves the
          # conflict by deleting the accumulators outright (0 BRAM, #120).
          "            state <= S_ACC; done_port <= 1'b0;",
          "            mb <= 0; started <= 1'b0; mb_obase <= 0; pq_r <= 0;",
          "            cur <= 1'b0; wr_start <= 1'b0; w_obase <= 0;",
          ])]
    for c in range(cols):
        if dbl_buffer:
            # q{c}_* are driven by the per-bank RAM processes. Resetting them
            # here as well gives them a second, CONSTANT driver: Vivado keeps
            # the constant, ignores the RAM output and deletes the array -- 0
            # BRAM with a simulation that still passes (#120). BRAM output
            # registers need no reset anyway.
            L.append(f"            k{c} <= 0; ch{c} <= 0; vsr{c} <= 0;")
        else:
            L.append(f"            k{c} <= 0; ch{c} <= 0; vsr{c} <= 0; rdq{c} <= 0;"
                     + (f" rdq{c}b <= 0;" if dual_gather else ""))
    L += ["        end else begin",
          "            if (start_port) started <= 1'b1;",
          *(["            if (wr_start) wr_start <= 1'b0;   // one-cycle handoff pulse"]
            if dbl_buffer else []),
          "            // One multiply, registered. The old address expression put",
          "            // TWO of them combinationally in front of awaddr.",
          "            pq_r <= P * Q;",
          "            if (start_port) mb_obase <= (dram_out >> 2);"]
    # pipeline always advances, independent of the FSM state
    for c in range(cols):
        L += [f"            vsr{c} <= {{vsr{c}[LAT-2:0], take{c}}};",
              f"            kdl{c}[0] <= k{c};",
              f"            for (j = 1; j < LAT; j = j + 1) kdl{c}[j] <= kdl{c}[j-1];"]
        if dbl_buffer:
            # the array write and both reads live in the per-bank port processes
            continue
        L += [f"            if (vsr{c}[LAT-1]) acc{c}[kdl{c}[LAT-1]] <= sum{c};",
              f"            // One write port, one registered read port with an enable:",
              f"            // the template Vivado infers a URAM from.",
              f"            // Present the address DIRECTLY, never a registered copy.",
              f"            // Registering it first made the read lag by one position:",
              f"            // at the take for k it still held acc[k-1], so every",
              f"            // accumulator came out shifted by one (#93).",
              f"            if (rde{c}) rdq{c} <= acc{c}[rda{c}];"]
        if dual_gather:
            L.append(f"            if (rdeb{c}) rdq{c}b <= acc{c}[rdb{c}];")
    L += ["            case (state)",
          "            S_ACC: begin"]
    for c in range(cols):
        L += [f"                if (take{c}) begin",
              f"                    if (k{c} + 1 >= n_pos) begin k{c} <= 0; ch{c} <= ch{c} + 1; end",
              f"                    else k{c} <= k{c} + 1;",
              "                end"]
    if dbl_buffer:
        L += ["                // Hand the filled bank to the writer and start the next",
              "                // block in the other one. Stall only if the writer is",
              "                // still draining the previous bank -- with n_mb=4 and an",
              "                // accumulate phase far longer than a writeback, it is not.",
              "                if (started && all_done && !wr_busy && !wr_start) begin",
              "                    w_obase  <= mb_obase;",
              "                    wr_start <= 1'b1;",
              "                    cur      <= ~cur;",
              "                    state    <= S_NEXT;",
              "                end",
              "            end"]
    else:
        L += ["                if (started && all_done) begin",
              "                    wc    <= 0;",
              "                    cbase <= mb_obase;",
              f"                    lbase <= mb_obase & ~32'd{wpb-1};",
              "                    state <= S_GSTART;",
              "                end",
              "            end"]
    L += [
          "",
    ]
    if not dbl_buffer:
        L += [
              "            // Start a fresh line: nothing is live until gathered.",
              "            S_GSTART: begin",
              "                wdata <= 0; wstrb <= 0; gi <= 0;",
              "                state <= S_GATHER;",
              "            end",
              "",
              "            // One word per cycle out of this column's accumulator.",
              "            S_GATHER: begin",
              *(["                if (g_live_b) begin",
                 "                    wdata[{(gi + 5'd1), 5'b0} +: 32] <= gwordb;",
                 "                    wstrb[{(gi + 5'd1), 2'b0} +: 4] <= 4'hF;",
                 "                end"] if dual_gather else []),
              "                if (g_live) begin",
              "                    wdata[{gi, 5'b0} +: 32] <= gword;",
              f"                    wstrb[{{gi, 2'b0}} +: 4] <= 4'hF;",
              "                end",
              (f"                if (gi == 5'd{wpb-1}) state <= S_WB;" if not dual_gather
               else f"                if (gi + 5'd2 >= 5'd{wpb}) state <= S_WB;"),
              "                else gi <= gi + 5'd1;" if not dual_gather
              else "                else gi <= gi + 5'd2;",
              "            end",
              "",
              "            // One FULL-STROBE beat per 16 words, at a 64-byte aligned",
              "            // address, instead of one transaction per word.",
              "            S_WB: begin",
              "                awaddr  <= lbase << 2;",
              "                awvalid <= 1'b1; wvalid <= 1'b1; wlast <= 1'b1;",
              "                state   <= S_WB_W;",
              "            end",
              "            S_WB_W: begin",
              "                if (awvalid && awready) awvalid <= 1'b0;",
              "                if (wvalid && wready) begin",
              "                    wvalid <= 1'b0; wlast <= 1'b0;",
              f"                    if (lbase + {wpb} >= cbase + n_pos) begin",
              f"                        if (wc + 1 >= {cols}) state <= S_NEXT;",
              "                        else begin",
              "                            // cbase advances by P*Q per column: a plain",
              "                            // add, where the old form multiplied.",
              "                            wc    <= wc + 1'd1;",
              "                            cbase <= cbase + pq_r;",
              f"                            lbase <= (cbase + pq_r) & ~32'd{wpb-1};",
              "                            state <= S_GSTART;",
              "                        end",
              f"                    end else begin",
              f"                        lbase <= lbase + {wpb};",
              "                        state <= S_GSTART;",
              "                    end",
              "                end",
              "            end",
        ]
    L += [
          "            S_NEXT: begin"]
    for c in range(cols):
        L.append(f"                k{c} <= 0; ch{c} <= 0;")
    L += ["                if (mb + 1 >= n_mb) state <= S_DONE;",
          "                else begin",
          "                    mb <= mb + 1;",
          f"                    mb_obase <= mb_obase + {cols} * pq_r;   // literal x reg",
          "                    state <= S_ACC;",
          "                end",
          "            end",
          ("            S_DONE: if (!wr_busy) done_port <= 1'b1;" if dbl_buffer
           else "            S_DONE: done_port <= 1'b1;"),
          "            default: ;",
          "            endcase",
          "        end",
          "    end",
          "",
          *([
          "",
          "    // ---- the WRITER machine (#120) ------------------------------------",
          "    // Owns the whole write path: wstate, wr_busy, wc, cbase, lbase, gi",
          "    // and the AXI handshake. The accumulate FSM owns cur, w_obase and",
          "    // wr_start and never touches these, so no register has two drivers.",
          "    // It drains bank ~cur while the other bank fills.",
          "    always @(posedge clock) begin",
          "        if (!reset) begin",
          "            wstate <= W_IDLE; wr_busy <= 1'b0;",
          "            awvalid <= 1'b0; wvalid <= 1'b0; wlast <= 1'b0;",
          "            wstrb <= 0; wdata <= 0; awaddr <= 0;",
          "            wc <= 0; cbase <= 0; lbase <= 0; gi <= 0;",
          "        end else begin",
          "            case (wstate)",
          "            W_IDLE: if (wr_start) begin",
          "                wc      <= 0;",
          "                cbase   <= w_obase;",
          f"                lbase   <= w_obase & ~32'd{wpb-1};",
          "                wr_busy <= 1'b1;",
          "                wstate  <= W_GSTART;",
          "            end",
          "            W_GSTART: begin",
          "                wdata <= 0; wstrb <= 0; gi <= 0;",
          "                wstate <= W_GATHER;",
          "            end",
          "            W_GATHER: begin",
          "                if (g_live_b) begin",
          "                    wdata[{(gi + 5'd1), 5'b0} +: 32] <= gwordb;",
          "                    wstrb[{(gi + 5'd1), 2'b0} +: 4] <= 4'hF;",
          "                end",
          "                if (g_live) begin",
          "                    wdata[{gi, 5'b0} +: 32] <= gword;",
          "                    wstrb[{gi, 2'b0} +: 4] <= 4'hF;",
          "                end",
          # WRITEBACK FUSE (#130). Per 512-bit beat the FSM spent
          #   W_GSTART 1 + W_GATHER 8 + W_WB 1 + W_WB_W ~3 = 13.03 cycles
          # measured in the drain fixture at the shipped geometry (50,176 words
          # in 40,870 cycles, 3,136 beats). Only the 8 gather cycles are work --
          # the dual-port gather already moves 2 words/cycle (#111). The board's
          # final, unhidden flush is 46,256 cycles = 29% of the whole gap (#130),
          # so a cycle removed here is removed from the critical path.
          #
          # W_WB did nothing but assert the write one cycle after the last two
          # words were gathered. Both are non-blocking, so asserting it ON that
          # cycle presents a complete wdata and a high wvalid at the same clock
          # edge -- the slave samples them together. Saves 1 cycle in 13.
          ] + ([
          f"                if (gi + 5'd2 >= 5'd{wpb}) begin",
          "                    awaddr  <= lbase << 2;",
          "                    awvalid <= 1'b1; wvalid <= 1'b1; wlast <= 1'b1;",
          "                    wstate  <= W_WB_W;",
          "                end",
          "                else gi <= gi + 5'd2;",
          "            end",
          ] if wb_fuse else [
          f"                if (gi + 5'd2 >= 5'd{wpb}) wstate <= W_WB;",
          "                else gi <= gi + 5'd2;",
          "            end",
          "            W_WB: begin",
          "                awaddr  <= lbase << 2;",
          "                awvalid <= 1'b1; wvalid <= 1'b1; wlast <= 1'b1;",
          "                wstate  <= W_WB_W;",
          "            end",
          ]) + [
          "            W_WB_W: begin",
          "                if (awvalid && awready) awvalid <= 1'b0;",
          "                if (wvalid && wready) begin",
          "                    wvalid <= 1'b0; wlast <= 1'b0;",
          ] + ([
          "                    // folds W_GSTART: clear the beat here and gather",
          "                    // the next one on the very next cycle (#131)",
          "                    wdata <= 0; wstrb <= 0; gi <= 0;",
          ] if wb_pipe else []) + [
          f"                    if (lbase + {wpb} >= cbase + n_pos) begin",
          f"                        if (wc + 1 >= {cols}) begin",
          "                            wr_busy <= 1'b0; wstate <= W_IDLE;",
          "                        end else begin",
          "                            wc     <= wc + 1'd1;",
          "                            cbase  <= cbase + pq_r;",
          f"                            lbase  <= (cbase + pq_r) & ~32'd{wpb-1};",
          f"                            wstate <= {'W_GATHER' if wb_pipe else 'W_GSTART'};",
          "                        end",
          "                    end else begin",
          f"                        lbase  <= lbase + {wpb};",
          f"                        wstate <= {'W_GATHER' if wb_pipe else 'W_GSTART'};",
          "                    end",
          "                end",
          "            end",
          "            default: ;",
          "            endcase",
          "        end",
          "    end",
          ] if dbl_buffer else []),
          "    // Which column's accumulator the gather reads. One read port, one"
          if not dual_gather else "    // Which column the gather reads, two words per cycle.",
          "    // word per cycle -- the accumulators are single-ported, so this is"
          if not dual_gather else "    // Port A takes even offsets, port B odd (#111).",
          "    // the floor for the write path." if not dual_gather else
          "    // Two words per cycle: port A even offsets, port B odd (#111).",
          "    always @(*) begin",
          "        gword = 0;",
          "        case (wc)"]
    for c in range(cols):
        L.append(f"            {c}: gword = " + (f"gq{c}a;" if dbl_buffer else f"rdq{c};"))
    if dual_gather:
        L += ["            default: gword = 0;", "        endcase", "    end",
              "    always @(*) begin", "        gwordb = 0;", "        case (wc)"]
        for c in range(cols):
            L.append(f"            {c}: gwordb = " + (f"gq{c}b;" if dbl_buffer else f"rdq{c}b;"))
    L += ["            default: gword = 0;",
          "        endcase",
          "    end",
          *(["    assign dbg_state  = state;",
             "    assign dbg_wstate = " + ("wstate;" if dbl_buffer else "3'd0;")]
            if counters else []),
          "endmodule", ""]
    return "\n".join(L)
