// A link between modules in different regions of the chip: a register in every region it passes, in both directions, and a
// FIFO that says it is full early enough for the words that are still on their way.
module link_register(clock,
  reset,
  up_write,
  up_din,
  up_full_n,
  write,
  din,
  full_n);
  parameter BITS=1,
    FIRST=0;                      // the writer may push while it is told not to: only the first register can drop that word
  input clock;
  input reset;
  input up_write;
  input [BITS-1:0] up_din;
  output reg up_full_n;
  output reg write;
  output reg [BITS-1:0] din;
  input full_n;
  (* keep = "true", shreg_extract = "no" *) reg [2:0] reset_q;
  always @(posedge clock )
  begin
    reset_q <= {reset_q[1:0], reset};
    din <= up_din;
    write <= reset_q[2] & up_write & (up_full_n | (FIRST == 0));
    up_full_n <= reset_q[2] & full_n;
  end
endmodule

module far_fifo(clock,
  reset,
  write,
  read,
  din,
  empty_n,
  full_n,
  dout);
  parameter QUEUESIZE_LOG=5,
    BITS=1,
    REGISTERS=1;                  // of the link, one way: as many words are on their way, and as many more until the writer knows
  input clock;
  input reset;
  input write;
  input read;
  input [BITS-1:0] din;
  output empty_n;
  output reg full_n;
  output [BITS-1:0] dout;
  reg [QUEUESIZE_LOG-1:0] read_idx, write_idx;
  reg [BITS-1:0] circ_fifo [0:((1<<QUEUESIZE_LOG)-1)];
  wire [QUEUESIZE_LOG-1:0] words = write_idx - read_idx;
  (* keep = "true", shreg_extract = "no" *) reg [2:0] reset_q;
  assign empty_n = write_idx != read_idx;
  assign dout = circ_fifo[read_idx];       // the readers keep it only when empty_n = 1
  always @(posedge clock )
  begin
    reset_q <= {reset_q[1:0], reset};
    full_n <= reset_q[2] & (words < (1<<QUEUESIZE_LOG) - 2 * REGISTERS - 3);
    if (write) circ_fifo[write_idx] <= din;
    if (!reset_q[2])
    begin
      read_idx <= 'd0;
      write_idx <= 'd0;
    end
    else
    begin
      if (write) write_idx <= write_idx + 1'b1;
      if (read & empty_n) read_idx <= read_idx + 1'b1;
    end
  end
endmodule
