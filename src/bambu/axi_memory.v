`timescale 1ns/1ps
// The simulation's memory behind one AXI master: 512-bit beats over an array of 32-bit words.
//
// A read's first beat comes LAT cycles after its request (+LAT=<cycles> on the simulator's command line); the waits
// of up to 16 outstanding requests overlap, as in HBM. As on the card, a burst whose ARCACHE does not allow it to be
// modified is split into single beats, and each of them waits. A write is confirmed WLAT cycles after its last beat
// (+WLAT=<cycles>; by default as late as a read answers), and the waits overlap: what limits a writer is how many writes it
// leaves unconfirmed. It is test equipment: it models neither HBM's bandwidth nor its refresh, so its cycles are never
// the card's.
module axi_memory #(parameter WORDS = 65536, parameter INIT = "") (
    input  wire         clock,   input  wire         reset,
    input  wire [5:0]   arid,    input  wire [31:0]  araddr,  input  wire [7:0] arlen,
    input  wire         arvalid, input  wire [3:0]   arcache, output wire       arready,
    output reg  [5:0]   rid,     output reg  [511:0] rdata,   output reg  [1:0] rresp,
    output reg          rlast,   output reg          rvalid,  input  wire       rready,
    input  wire [5:0]   awid,    input  wire [31:0]  awaddr,  input  wire       awvalid, output wire awready,
    input  wire [511:0] wdata,   input  wire [63:0]  wstrb,   input  wire       wlast,
    input  wire         wvalid,  output wire         wready,
    output reg  [5:0]   bid,     output reg  [1:0]   bresp,   output reg        bvalid,  input  wire bready
);
    reg [31:0] mem [0:WORDS-1];
    integer i, LAT, WLAT;
    initial begin
        for (i = 0; i < WORDS; i = i + 1) mem[i] = 32'h0;
        if (INIT != "") $readmemh(INIT, mem);
        if (!$value$plusargs("LAT=%d", LAT)) LAT = 21;
        if (!$value$plusargs("WLAT=%d", WLAT)) WLAT = LAT;
    end

    // ---- reads: a queue of requests, each with the cycle it is due
    reg [31:0] q_addr [0:127], q_due [0:127];
    reg [8:0]  q_len  [0:127];
    reg [5:0]  q_id   [0:127];
    reg        q_mod  [0:127];
    reg [6:0]  q_wr, q_rd;
    wire [6:0] waiting = q_wr - q_rd;
    reg        busy, split;
    reg [31:0] now, raddr;
    reg [8:0]  rbeats;
    reg [5:0]  id;
    reg [15:0] wait_beat;
    integer    b;
    assign arready = ({1'b0, waiting} + {7'd0, busy}) < 8'd16;

    always @(posedge clock) begin
        if (!reset) begin
            busy <= 0; rvalid <= 0; rlast <= 0; rresp <= 0; split <= 0; now <= 0; q_wr <= 0; q_rd <= 0;
        end else begin
            now <= now + 1;
            if (arvalid && arready) begin
                if (araddr[5:0] != 0 || {20'd0, araddr[11:0]} + (({24'd0, arlen} + 1) << 6) > 4096) begin
                    $display("ILLEGAL BURST %m: address 0x%08x, %0d beats: unaligned, or across a 4 KB boundary", araddr, arlen + 1);
                    $finish;
                end
                q_addr[q_wr] <= araddr; q_len[q_wr] <= {1'b0, arlen} + 1; q_id[q_wr] <= arid; q_mod[q_wr] <= arcache[1];
                q_due[q_wr] <= now + LAT;
                q_wr <= q_wr + 1;
            end
            if (!busy && waiting != 0 && now >= q_due[q_rd]) begin
                busy <= 1; raddr <= q_addr[q_rd]; rbeats <= q_len[q_rd]; id <= q_id[q_rd];
                split <= !q_mod[q_rd] && q_len[q_rd] > 9'd1;
                q_rd <= q_rd + 1; rvalid <= 0; wait_beat <= 0;
            end else if (busy && wait_beat != 0) begin
                wait_beat <= wait_beat - 1; rvalid <= 0; rlast <= 0;
            end else if (busy && (!rvalid || rready)) begin
                if (rbeats != 0) begin
                    for (b = 0; b < 16; b = b + 1) rdata[b*32 +: 32] <= mem[(raddr >> 2) + b];
                    rid <= id; rresp <= 2'b00; rlast <= rbeats == 1; rvalid <= 1;
                    raddr <= raddr + 32'd64; rbeats <= rbeats - 1;
                    if (split && rbeats != 1) wait_beat <= LAT[15:0];
                end else begin
                    rvalid <= 0; rlast <= 0; busy <= 0;
                end
            end
        end
    end

    // ---- writes: the beats of one burst after the other, and a queue of confirmations, each with the cycle it is due
    reg        wbusy;
    reg [31:0] waddr;
    reg [5:0]  wid;
    reg [31:0] b_due [0:255];
    reg [5:0]  b_id  [0:255];
    reg [7:0]  b_wr, b_rd;
    wire [7:0] unconfirmed = b_wr - b_rd;
    wire       last_beat = wbusy && wvalid && wready && wlast;
    integer    c;
    assign wready  = wbusy && unconfirmed != 8'd255;
    assign awready = !wbusy || last_beat;
    always @(posedge clock) begin
        if (!reset) begin
            wbusy <= 0; bvalid <= 0; bresp <= 0; b_wr <= 0; b_rd <= 0;
        end else begin
            if (wbusy && wvalid && wready) begin
                for (c = 0; c < 16; c = c + 1) if (wstrb[c*4]) mem[(waddr >> 2) + c] <= wdata[c*32 +: 32];
                waddr <= waddr + 32'd64;
                if (wlast) begin
                    wbusy <= 0; b_id[b_wr] <= wid; b_due[b_wr] <= now + WLAT; b_wr <= b_wr + 1;
                end
            end
            if (awvalid && awready) begin
                wbusy <= 1; waddr <= awaddr; wid <= awid;
            end
            if (bvalid && bready) bvalid <= 0;
            if ((!bvalid || bready) && unconfirmed != 0 && now >= b_due[b_rd]) begin
                bid <= b_id[b_rd]; bresp <= 2'b00; bvalid <= 1; b_rd <= b_rd + 1;
            end
        end
    end
endmodule
