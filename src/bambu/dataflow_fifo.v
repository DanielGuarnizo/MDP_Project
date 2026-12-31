// A FIFO between two modules of the kernel. It behaves in every cycle as Bambu 2024.10's own, which Bambu writes only into the output of a
// kernel with `#pragma HLS dataflow` (here the modules are compiled one by one): a word can be read in the cycle after it came, and
// the last place stays free. But its flags come from registers, because the paths that limit a kernel's clock start at them, and an
// empty FIFO doesn't drive zeros: every reader takes `dout` only when empty_n = 1.
module dataflow_fifo(clock,
  reset,
  write,
  read,
  din,
  empty_n,
  full_n,
  dout,
  soon);
  parameter QUEUESIZE_LOG=2,
    BITSIZE_din=1,
    BITSIZE_dout=1;
  localparam PLACES = 1 << QUEUESIZE_LOG;
  input clock;
  input reset;
  input write;
  input read;
  input [BITSIZE_din-1:0] din;
  output reg empty_n;
  output reg full_n;
  output [BITSIZE_dout-1:0] dout;
  output soon;                    // empty_n in the next cycle
  reg [QUEUESIZE_LOG-1:0] read_idx, write_idx;
  reg [BITSIZE_din-1:0] circ_fifo [0:PLACES-1];
  reg two;                        // it holds two words or more
  reg near;                       // one more word fills it, or it is full
  wire [QUEUESIZE_LOG-1:0] words = write_idx - read_idx;
  wire push = write & full_n;
  wire pop = read & empty_n;
  assign dout = circ_fifo[read_idx];
  assign soon = push | two | (empty_n & ~pop);
  always @(posedge clock )
  begin
    if (push) circ_fifo[write_idx] <= din;
    if (reset == 1'b0)
    begin
      read_idx <= 'd0;
      write_idx <= 'd0;
      empty_n <= 1'b0;
      two <= 1'b0;
      near <= 1'b0;
      full_n <= 1'b1;
    end
    else
    begin
      if (push) write_idx <= write_idx + 1'b1;
      if (pop) read_idx <= read_idx + 1'b1;
      empty_n <= soon;
      two <= (words > 2) | (two & (push | ~pop)) | (empty_n & push & ~pop);
      near <= (words == PLACES - 1) | (near & (push | ~pop)) | ((words == PLACES - 3) & push & ~pop);
      full_n <= ~(near & ~pop & (push | ~full_n));
    end
  end
endmodule
