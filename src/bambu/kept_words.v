// The weights that a compute group uses, in registers with an enable: a link of a module to itself. Its words come one after the other;
// `show` takes over the last WORDS of them, the first to come as the lowest of `dout`, where they stay until the next `show`.
module kept_words #(parameter BITS = 1, WORDS = 1) (
  input clock,
  input [BITS-1:0] din, input write, input show,
  output reg [BITS*WORDS-1:0] dout);
  reg [BITS*WORDS-1:0] coming;
  always @(posedge clock) begin
    if (write) coming <= {din, coming} >> BITS;
    if (show) dout <= coming;
  end
endmodule
