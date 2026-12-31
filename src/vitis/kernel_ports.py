"""The kernel's AXI masters, read from its Verilog, and the two modules around it: the wrapper Vitis links (`panda`)
and the AXI-Lite slave through which the host starts it and gives it the addresses of its buffers."""
import re

from steps import need

BASE = 0x10                                         # register dram_<i> is at BASE + 4 i; the control register at 0
BANK_BYTES = 512 << 20                              # one HBM bank


def read(verilog, bundles) -> list:
    """-> [(direction, width, name)] of top_level's AXI signals. Its masters must be m_axi_gmem0.., their base
    addresses dram_0.."""
    m = re.search(r"^module top_level\s*\(.*?\);(.*?)^endmodule", verilog, re.S | re.M)
    need(m, "the kernel has no module top_level")
    body = m.group(1)
    signals = re.findall(r"^  (input|output) (?:(\[\d+:0\]) )?(m_axi_\w+);", body, re.M)
    masters = list(dict.fromkeys(name.rsplit("_", 1)[0] for _, _, name in signals))
    addresses = re.findall(r"^  input \[31:0\] (\w+);", body, re.M)
    need(masters == [f"m_axi_gmem{i}" for i in range(bundles)] and addresses == [f"dram_{i}" for i in range(bundles)],
         f"the kernel's AXI masters {masters[:3]}... and addresses {addresses[:3]}... are not the design's {bundles}")
    return signals


CONTROL = [("input", "", "AWVALID"), ("input", "[7:0] ", "AWADDR"), ("input", "", "WVALID"), ("input", "[31:0] ", "WDATA"),
           ("input", "[3:0] ", "WSTRB"), ("input", "", "BREADY"), ("input", "", "ARVALID"), ("input", "[7:0] ", "ARADDR"),
           ("input", "", "RREADY"), ("output", "", "AWREADY"), ("output", "", "WREADY"), ("output", "[1:0] ", "BRESP"),
           ("output", "", "BVALID"), ("output", "", "ARREADY"), ("output", "[31:0] ", "RDATA"), ("output", "[1:0] ", "RRESP"),
           ("output", "", "RVALID")]


def wrapper(signals, bundles, banks=()) -> str:
    """The Verilog of `panda`: the control slave and the kernel. banks: the HBM bank of every master, whose buffers are all in
    it. The kernel counts in addresses of 32 bits, 4 GB; for a bank above them the rest of the address is the bank's own."""
    drams = [f"dram_{i}" for i in range(bundles)]
    above = {f"m_axi_gmem{i}_{way}addr": bank * BANK_BYTES >> 32 for i, bank in enumerate(banks) for way in "aw ar".split() if bank * BANK_BYTES >> 32}
    width = lambda w, n: "[63:0] " if n in above else w + " " if w else ""                       # noqa: E731
    ports = ["  input  ap_clk", "  input  ap_rst_n", "  output ap_done", "  output ap_ready", "  input  cache_reset"] \
        + [f"  {d:<6} {w}s_axi_control_{n}" for d, w, n in CONTROL] \
        + [f"  {d} {width(w, n)}{n}" for d, w, n in signals]
    pin = lambda names: ",\n".join(f"    .{n}({n}{'[31:0]' if n in above else ''})" for n in names)          # noqa: E731
    high = "".join(f"  assign {n}[63:32] = 32'd{v};\n" for _, _, n in signals if (v := above.get(n)))
    return f"""`timescale 1ns / 1ps
// The kernel as Vitis links it: its AXI masters, and the AXI-Lite slave of the host. Written by src/vitis/kernel_ports.py.
module panda (
{",{0}".format(chr(10)).join(ports)}
);

  wire sig_done;
  wire ap_start_lvl;

{chr(10).join(f"  wire [31:0] {d};" for d in drams)}

  // Bambu's start is a one-cycle pulse
  reg  ap_start_q;
  always @(posedge ap_clk) ap_start_q <= ap_start_lvl;
  wire start_port_pulse = ap_start_lvl & ~ap_start_q;

  // Ready for the next start only at the end: XRT starts a queued run as soon as it reads ap_ready, and a start in the
  // middle of a run clears the flags that tell its end
  assign ap_ready = sig_done;
  assign ap_done  = sig_done;
{high}
  top_level_translator translator (
    .ap_clk(ap_clk),
    .ap_rst_n(ap_rst_n),
    .ap_done(sig_done),
    .ap_ready(sig_done),
    .ap_start(ap_start_lvl),
{pin([f"s_axi_control_{n}" for _, _, n in CONTROL] + drams)}
  );

  top_level core (
    .clock(ap_clk),
    .reset(ap_rst_n),
    .start_port(start_port_pulse),
    .cache_reset(cache_reset),
{pin(drams)},
    .done_port(sig_done),
{pin([n for _, _, n in signals])}
  );

endmodule
"""


def control_slave(bundles) -> str:
    """The Verilog of the AXI-Lite slave: the control register (start, done, idle, ready, auto-restart) and one
    32-bit register for each buffer's address."""
    drams = [f"dram_{i}" for i in range(bundles)]
    each = lambda line: "\n".join(line.format(d=d, D=d.upper()) for d in drams)      # noqa: E731
    names = ",\n".join(["    ADDR_AP_CTRL = 8'h00"] + [f"    ADDR_{d.upper()} = 8'h{BASE + 4 * i:02X}" for i, d in enumerate(drams)] + [
        "    WRIDLE  = 2'd0", "    WRDATA  = 2'd1", "    WRRESP  = 2'd2", "    WRRESET = 2'd3",
        "    RDIDLE  = 2'd0", "    RDDATA  = 2'd1", "    RDRESET = 2'd2", "    ADDR_BITS = C_S_AXI_CONTROL_ADDR_WIDTH"])
    registers = "\n\n".join(f"""    always @(posedge ap_clk) begin
        if (!ap_rst_n)
            reg_{d} <= 0;
        else if (w_hs && waddr == ADDR_{d.upper()})
            reg_{d} <= (s_axi_control_WDATA & wmask) | (reg_{d} & ~wmask);
    end""" for d in drams)
    return TEMPLATE.replace("@NAMES@", names).replace("@PORTS@", each("    output wire [31:0] {d},")) \
        .replace("@REGS@", each("    reg [C_S_AXI_CONTROL_DATA_WIDTH-1:0] reg_{d};")) \
        .replace("@ASSIGNS@", each("    assign {d} = reg_{d};")) \
        .replace("@READS@", each("                ADDR_{D}: rdata <= reg_{d}[31:0];")).replace("@WRITES@", registers)


TEMPLATE = """`timescale 1ns / 1ps
// The kernel's AXI-Lite slave. Written by src/vitis/kernel_ports.py.
module top_level_translator #(
    parameter C_S_AXI_CONTROL_DATA_WIDTH = 32,
    parameter C_S_AXI_CONTROL_ADDR_WIDTH = 8,
    parameter C_WSTRB_WIDTH = 4
)(
    input  wire ap_clk,
    input  wire ap_rst_n,
    input       ap_ready,
    input       ap_done,
    // write address channel
    input  wire s_axi_control_AWVALID,
    input  wire [C_S_AXI_CONTROL_ADDR_WIDTH-1:0] s_axi_control_AWADDR,
    // write data channel
    input  wire s_axi_control_WVALID,
    input  wire [C_S_AXI_CONTROL_DATA_WIDTH-1:0] s_axi_control_WDATA,
    input  wire [C_S_AXI_CONTROL_DATA_WIDTH/8-1:0] s_axi_control_WSTRB,
    // write response channel
    input  wire s_axi_control_BREADY,
    // read address channel
    input  wire s_axi_control_ARVALID,
    input  wire [C_S_AXI_CONTROL_ADDR_WIDTH-1:0] s_axi_control_ARADDR,
    input  wire s_axi_control_RREADY,
    // outputs
    output wire s_axi_control_AWREADY,
    output wire s_axi_control_WREADY,
    output wire [1:0] s_axi_control_BRESP,
    output wire s_axi_control_BVALID,
    output wire s_axi_control_ARREADY,
    output wire [C_S_AXI_CONTROL_DATA_WIDTH-1:0] s_axi_control_RDATA,
    output wire [1:0] s_axi_control_RRESP,
    output wire s_axi_control_RVALID,
    // kernel argument registers
@PORTS@
    output wire ap_start
);

    localparam
@NAMES@;

    // local signals
    reg  [1:0]                                wstate = WRRESET;
    reg  [1:0]                                wnext;
    reg  [ADDR_BITS-1:0]                      waddr;
    wire [C_S_AXI_CONTROL_DATA_WIDTH-1:0]     wmask;
    wire                                       aw_hs;
    wire                                       w_hs;
    reg  [1:0]                                rstate = RDRESET;
    reg  [1:0]                                rnext;
    reg  [C_S_AXI_CONTROL_DATA_WIDTH-1:0]     rdata;
    wire                                       ar_hs;
    wire [ADDR_BITS-1:0]                       raddr;

@REGS@

    reg  busy_flag;
    reg  int_ap_start     = 1'b0;
    reg  int_auto_restart = 1'b0;
    reg  int_ap_ready     = 1'b0;
    reg  int_task_ap_done = 1'b0;
    reg  auto_restart_status = 1'b0;

    assign ap_start = int_ap_start;
@ASSIGNS@

    // AXI write FSM -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- --
    assign s_axi_control_AWREADY = (wstate == WRIDLE);
    assign s_axi_control_WREADY  = (wstate == WRDATA);
    assign s_axi_control_BRESP   = 2'b00;
    assign s_axi_control_BVALID  = (wstate == WRRESP);
    assign wmask = { {8{s_axi_control_WSTRB[3]}}, {8{s_axi_control_WSTRB[2]}}, {8{s_axi_control_WSTRB[1]}}, {8{s_axi_control_WSTRB[0]}} };
    assign aw_hs = s_axi_control_AWVALID & s_axi_control_AWREADY;
    assign w_hs  = s_axi_control_WVALID  & s_axi_control_WREADY;

    always @(posedge ap_clk) begin
        if (!ap_rst_n) wstate <= WRRESET;
        else           wstate <= wnext;
    end
    always @(*) begin
        case (wstate)
            WRIDLE:  wnext = s_axi_control_AWVALID ? WRDATA : WRIDLE;
            WRDATA:  wnext = s_axi_control_WVALID  ? WRRESP : WRDATA;
            WRRESP:  wnext = s_axi_control_BREADY  ? WRIDLE : WRRESP;
            default: wnext = WRIDLE;
        endcase
    end
    always @(posedge ap_clk) begin
        if (aw_hs) waddr <= {s_axi_control_AWADDR[ADDR_BITS-1:2], {2{1'b0}}};
    end

    // AXI read FSM -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- --
    assign s_axi_control_ARREADY = (rstate == RDIDLE);
    assign s_axi_control_RDATA   = rdata;
    assign s_axi_control_RRESP   = 2'b00;
    assign s_axi_control_RVALID  = (rstate == RDDATA);
    assign ar_hs = s_axi_control_ARVALID & s_axi_control_ARREADY;
    assign raddr = s_axi_control_ARADDR[ADDR_BITS-1:0];

    always @(posedge ap_clk) begin
        if (!ap_rst_n) rstate <= RDRESET;
        else           rstate <= rnext;
    end
    always @(*) begin
        case (rstate)
            RDIDLE:  rnext = s_axi_control_ARVALID ? RDDATA : RDIDLE;
            RDDATA:  rnext = (s_axi_control_RREADY & s_axi_control_RVALID) ? RDIDLE : RDDATA;
            default: rnext = RDIDLE;
        endcase
    end
    always @(posedge ap_clk) begin
        if (ar_hs) begin
            rdata <= 'b0;
            case (raddr)
                ADDR_AP_CTRL: begin
                    rdata[0] <= int_ap_start;
                    rdata[1] <= int_task_ap_done;
                    rdata[2] <= ~busy_flag;
                    rdata[3] <= int_ap_ready;
                    rdata[7] <= int_auto_restart;
                end
@READS@
            endcase
        end
    end

    // Register write logic -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- --
@WRITES@

    // AP_CTRL logic -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- -- --
    always @(posedge ap_clk) begin
        if (!ap_rst_n) int_auto_restart <= 1'b0;
        else if (w_hs && waddr == ADDR_AP_CTRL && s_axi_control_WSTRB[0])
            int_auto_restart <= s_axi_control_WDATA[7];
    end
    always @(posedge ap_clk) begin
        if (!ap_rst_n) int_ap_start <= 1'b0;
        else if (w_hs && waddr == ADDR_AP_CTRL && s_axi_control_WSTRB[0] && s_axi_control_WDATA[0])
            int_ap_start <= 1'b1;
        else if (ap_ready)
            int_ap_start <= int_auto_restart;
    end
    always @(posedge ap_clk) begin
        if (!ap_rst_n) int_ap_ready <= 1'b0;
        else if (ap_ready && !int_auto_restart) int_ap_ready <= 1'b1;
        else if (ar_hs && raddr == ADDR_AP_CTRL) int_ap_ready <= 1'b0;
    end
    always @(posedge ap_clk) begin
        if (!ap_rst_n) busy_flag <= 1'b0;
        else if (w_hs && waddr == ADDR_AP_CTRL && s_axi_control_WSTRB[0] && s_axi_control_WDATA[0])
            busy_flag <= 1'b1;
        else if (ap_done && !int_auto_restart)
            busy_flag <= 1'b0;
    end
    always @(posedge ap_clk) begin
        if (!ap_rst_n) auto_restart_status <= 1'b0;
        else if (int_auto_restart) auto_restart_status <= 1'b1;
        else if (!busy_flag)        auto_restart_status <= 1'b0;
    end
    always @(posedge ap_clk) begin
        if (!ap_rst_n) int_task_ap_done <= 1'b0;
        else if (ap_done) int_task_ap_done <= 1'b1;
        else if (ar_hs && raddr == ADDR_AP_CTRL ||
                 (w_hs && waddr == ADDR_AP_CTRL && s_axi_control_WSTRB[0] && s_axi_control_WDATA[0]))
            int_task_ap_done <= 1'b0;
    end

endmodule
"""
