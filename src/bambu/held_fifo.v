// A FIFO in block RAM that starts with HELD words in it, whatever they are: a link of a module to itself, which writes a word
// for each one it reads. So it is never empty nor full, and a word comes back HELD reads later. Block RAM gives a word a
// cycle after its address: `dout` is the word at `head`, and a read moves on to the next address, which waits in a register.
module held_fifo #(parameter LOG = 9, BITS = 64, HELD = 100) (
  input clock, input reset,
  input [BITS-1:0] din, input write, output full_n,
  output reg [BITS-1:0] dout, input read, output empty_n);
  (* ram_style = "block" *) reg [BITS-1:0] held [0:(1<<LOG)-1];
  reg [LOG-1:0] head, next, tail;
  wire [LOG-1:0] at = read ? next : head;
  integer i;
  initial for (i = 0; i < (1<<LOG); i = i + 1) held[i] = 0;
  assign full_n = 1'b1;
  assign empty_n = 1'b1;
  always @(posedge clock) begin
    if (write) held[tail] <= din;
    dout <= held[at];
  end
  always @(posedge clock)
    if (!reset) begin head <= 0; next <= 1; tail <= HELD; end
    else begin
      head <= at;
      if (read) next <= next + 1'b1;
      if (write) tail <= tail + 1'b1;
    end
endmodule
