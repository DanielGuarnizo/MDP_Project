// The pixels of an activation feeder, in block RAM beside it: a link of a module to itself. In each cycle one may be written, at the
// place `to`, and another is read: `dout` is the pixel at the place that `from` named three cycles before. A pixel can be asked for in the
// cycle after it was written.
module pixel_store #(parameter BITS = 512, WORDS = 1024, PLACE = 10) (
  input clock,
  input [BITS-1:0] din, input [PLACE-1:0] to, input write,
  input [PLACE-1:0] from, output reg [BITS-1:0] dout);
  (* ram_style = "block" *) reg [BITS-1:0] pixels [0:WORDS-1];
  reg [BITS-1:0] coming, read;
  reg [PLACE-1:0] at, asked;
  reg comes;
  always @(posedge clock) begin
    coming <= din;
    at <= to;
    comes <= write;
    asked <= from;
    if (comes) pixels[at] <= coming;
    read <= pixels[asked];
    dout <= read;
  end
endmodule
