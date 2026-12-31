// A link between modules in different regions of the chip: a register in every region it passes, in both directions, and a
// FIFO that says it is full early enough for the words that are still on their way. And a link of fewer wires: its writer's end
// sends every word in pieces, one a cycle, and the FIFO has a memory for each.
module link_pieces(clock,
  reset,
  up_write,
  up_din,
  up_full_n,
  write,
  din,
  full_n);
  parameter BITS=2,               // of a word
    PIECES=2;
  localparam PART = BITS / PIECES;
  input clock;
  input reset;
  input up_write;
  input [BITS-1:0] up_din;
  output up_full_n;
  output write;
  output [PART-1:0] din;
  input full_n;                   // there is room for a whole word
  reg [BITS-PART-1:0] rest;       // the pieces after the first, which goes in the cycle its word comes
  reg [PIECES-2:0] left;          // a one for each piece that is still to go
  (* keep = "true", shreg_extract = "no" *) reg [2:0] reset_q;
  assign up_full_n = full_n & ~left[0];
  assign write = left[0] | (up_write & full_n);
  assign din = left[0] ? rest[PART-1:0] : up_din[PART-1:0];
  always @(posedge clock )
  begin
    reset_q <= {reset_q[1:0], reset};
    rest <= left[0] ? rest >> PART : up_din[BITS-1:PART];
    if (!reset_q[2]) left <= 'd0;
    else left <= left[0] ? left >> 1 : {(PIECES-1){up_write & full_n}};
  end
endmodule

module link_halves(clock,         // for a writer that gives two words in two cycles, and then none in two
  reset,
  up_write,
  up_din,
  up_full_n,
  write,
  din,
  full_n);
  parameter BITS=2;               // of a word, which goes in two halves
  localparam PART = BITS / 2;
  input clock;
  input reset;
  input up_write;
  input [BITS-1:0] up_din;
  output up_full_n;
  output write;
  output [PART-1:0] din;
  input full_n;                   // there is room for two words
  reg [PART-1:0] first, second;   // the halves that wait
  reg one, two;                   // so many do, or more
  (* keep = "true", shreg_extract = "no" *) reg [2:0] reset_q;
  wire take = up_write & up_full_n;
  assign up_full_n = full_n & ~two;
  assign write = one | take;
  assign din = one ? first : up_din[PART-1:0];          // the first half goes in the cycle its word comes, if none waits
  always @(posedge clock )
  begin
    reset_q <= {reset_q[1:0], reset};
    first <= two ? second : one ? up_din[PART-1:0] : up_din[BITS-1:PART];
    second <= up_din[BITS-1:PART];
    if (!reset_q[2])
    begin
      one <= 1'b0;
      two <= 1'b0;
    end
    else
    begin
      one <= two | take;
      two <= one & take;
    end
  end
endmodule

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

module link_ahead(clock,         // the two directions of link_register apart, where several readers get the same words over the same wires:
  reset,                         // the words, one register in each region for all of them
  up_write,
  up_din,
  write,
  din);
  parameter BITS=1;
  input clock;
  input reset;
  input up_write;
  input [BITS-1:0] up_din;
  output reg write;
  output reg [BITS-1:0] din;
  (* keep = "true", shreg_extract = "no" *) reg [2:0] reset_q;
  always @(posedge clock )
  begin
    reset_q <= {reset_q[1:0], reset};
    din <= up_din;
    write <= reset_q[2] & up_write;
  end
endmodule

module link_back(clock,          // and what each reader's FIFO says on its own way back
  reset,
  up_full_n,
  full_n);
  input clock;
  input reset;
  output reg up_full_n;
  input full_n;
  (* keep = "true", shreg_extract = "no" *) reg [2:0] reset_q;
  always @(posedge clock )
  begin
    reset_q <= {reset_q[1:0], reset};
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
  dout,
  soon);
  parameter QUEUESIZE_LOG=5,
    BITS=1,                       // of a word
    PIECES=1,                     // that it comes in
    REGISTERS=1,                  // of the link, one way: as many words are on their way, and as many more until the writer knows
    AHEAD=0;                      // that the writer gives after it knows
  localparam PART = BITS / PIECES;
  input clock;
  input reset;
  input write;
  input read;
  input [PART-1:0] din;
  output reg empty_n;
  output reg full_n;
  output [BITS-1:0] dout;
  output soon;                    // empty_n in the next cycle
  reg [QUEUESIZE_LOG-1:0] read_idx, write_idx;
  reg two;                        // it holds two words or more
  wire pop = read & empty_n;
  wire [QUEUESIZE_LOG-1:0] words = write_idx - read_idx;
  wire [PIECES-1:0] turn;         // a one for the piece that comes next
  wire whole = write & turn[PIECES-1];         // a word has come, or its last piece
  assign soon = whole | two | (empty_n & ~pop);
  genvar i;
  (* keep = "true", shreg_extract = "no" *) reg [2:0] reset_q;
  generate
    if (PIECES == 1)
    begin : at_once
      assign turn = 1'b1;
    end
    else
    begin : in_pieces
      reg [PIECES-1:0] turn_q;
      assign turn = turn_q;
      always @(posedge clock )
        if (!reset_q[2]) turn_q <= 'd1;
        else if (write) turn_q <= {turn_q[PIECES-2:0], turn_q[PIECES-1]};
    end
    for (i = 0; i < PIECES; i = i + 1)
    begin : piece
      reg [PART-1:0] circ_fifo [0:((1<<QUEUESIZE_LOG)-1)];
      assign dout[PART * i +: PART] = circ_fifo[read_idx];       // the readers keep it only when empty_n = 1
      always @(posedge clock )
        if (write & turn[i]) circ_fifo[write_idx] <= din;
    end
  endgenerate
  always @(posedge clock )
  begin
    reset_q <= {reset_q[1:0], reset};
    full_n <= reset_q[2] & (words < (1<<QUEUESIZE_LOG) - 2 * REGISTERS - 3 - AHEAD);
    if (!reset_q[2])
    begin
      read_idx <= 'd0;
      write_idx <= 'd0;
      empty_n <= 1'b0;
      two <= 1'b0;
    end
    else
    begin
      if (whole) write_idx <= write_idx + 1'b1;
      if (pop) read_idx <= read_idx + 1'b1;
      empty_n <= soon;
      two <= (words > 2) | (two & (whole | ~pop)) | (empty_n & whole & ~pop);
    end
  end
endmodule
