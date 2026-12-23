// Bambu 2024.10's own FIFO between two dataflow modules. Bambu writes it only into the output of a kernel with
// `#pragma HLS dataflow`; here the modules are compiled one by one, so the assembly adds this copy.
module dataflow_fifo(clock,
  reset,
  write,
  read,
  din,
  empty_n,
  full_n,
  dout);
  parameter QUEUESIZE_LOG=2,
    BITSIZE_din=1,
    BITSIZE_dout=1;
  // IN
  input clock;
  input reset;
  input write;
  input read;
  input [BITSIZE_din-1:0] din;
  // OUT
  output empty_n;
  output full_n;
  output [BITSIZE_dout-1:0] dout;
  reg [QUEUESIZE_LOG-1:0] read_idx, write_idx;
  reg [BITSIZE_din-1:0] circ_fifo [0:((1<<QUEUESIZE_LOG)-1)];
  // reg [BITSIZE_din-1:0] reg_out_value;
  
  assign full_n = ((write_idx + 1'b1) == read_idx) ? 1'b0 : 1'b1;
  assign empty_n = (write_idx == read_idx) ? 1'b0 : 1'b1;
  assign dout = (write_idx == read_idx) ? 'd0 : circ_fifo[read_idx];
  
  always @(posedge clock )
  begin
    if (reset == 1'b0)
    begin
      read_idx <= 'd0;
      write_idx <= 'd0;
    end
    else
    begin
      if (write == 1'b1 && full_n)
      begin
        circ_fifo[write_idx] <= din;
      end
      if (write == 1'b1 && full_n)
      begin
        write_idx <= write_idx + 1'b1;
      end
      if (read == 1'b1 && empty_n)
      begin
        read_idx <= read_idx + 1'b1;
      end
    end
  end
endmodule
