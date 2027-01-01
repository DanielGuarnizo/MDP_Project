// The pixels of an activation feeder, in block RAM beside it: a link of a module to itself. In each cycle WIDE of them may be written, a word of the
// memory, at the place `to`, and another is read: `dout` is the pixel at the place that `from` named three cycles before, or four where it is one of
// several in a word: a word has as many places as the next power of two. A pixel can be asked for in the cycle after it was written.
module pixel_store #(parameter BITS = 512, WORDS = 1024, PLACE = 10, WIDE = 1) (
  input clock,
  input [BITS*WIDE-1:0] din, input [PLACE-1:0] to, input write,
  input [PLACE-1:0] from, output reg [BITS-1:0] dout);
  localparam LOW = $clog2(WIDE);
  (* ram_style = "block" *) reg [BITS*WIDE-1:0] pixels [0:WORDS/WIDE-1];
  reg [BITS*WIDE-1:0] coming, read;
  reg [PLACE-1:0] at, asked;
  reg comes;
  always @(posedge clock) begin
    coming <= din;
    at <= to;
    comes <= write;
    asked <= from;
    if (comes) pixels[at] <= coming;
    read <= pixels[asked >> LOW];
  end
  generate if (WIDE == 1) begin : one
    always @(posedge clock) dout <= read;
  end else begin : several
    reg [BITS*WIDE-1:0] word;
    reg [LOW-1:0] which, which_of_word;
    always @(posedge clock) begin
      word <= read;
      which <= asked[LOW-1:0];
      which_of_word <= which;
      dout <= word[BITS * which_of_word +: BITS];
    end
  end endgenerate
endmodule
