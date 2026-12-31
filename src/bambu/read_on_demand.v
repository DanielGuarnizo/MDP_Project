// The reader's end of a link whose reader says for each of its reads whether it takes a word. It writes that bit while it does the read before, or
// earlier: so what the reader waits for comes from a register, and two bits wait here at most. A read that takes no word is done at once,
// and its lowest 32 bits are zero; the others are what the link's FIFO shows.
module read_on_demand(clock,
  reset,
  ask,
  takes,
  soon,
  read_word,
  word,
  read,
  empty_n,
  dout);
  parameter BITS=33;
  input clock;
  input reset;
  input ask;                      // a bit comes:
  input takes;                    // the next read without one takes a word
  input soon;                     // the link's FIFO has a word in the next cycle
  output read_word;
  input [BITS-1:0] word;
  input read;
  output reg empty_n;
  output [BITS-1:0] dout;
  reg [1:0] bits, there;          // of the next two reads, and whether they have come
  wire [1:0] left = read ? {1'b0, there[1]} : there;
  wire next = left[0] ? (read ? bits[1] : bits[0]) : takes;
  assign read_word = read & bits[0];
  assign dout = {word[BITS-1:32], word[31:0] & {32{bits[0]}}};
  always @(posedge clock )
  begin
    bits <= {left[1] ? bits[1] : takes, next};
    if (!reset)
    begin
      there <= 2'b0;
      empty_n <= 1'b0;
    end
    else
    begin
      there <= {left[1] | (left[0] & ask), left[0] | ask};
      empty_n <= (left[0] | ask) & (soon | ~next);
    end
  end
endmodule
