#!/usr/bin/env python3
"""wfeed, merge and writer of the row-split design, generated from the mapping.

These three were hand-written for rsp80 (REF_rsp80/2_c_sources/{wfeed,merge,writer}.c);
with --npass 72 --stages 4 --cols 8 --nmb 8 --npos 3136 the output reproduces those files
byte for byte (test: tests/stage2/rowsplit). Every other layer changes only the constants:

  wfeed   1 x 512-bit master -> one weight fifo per row group (--stages G, any G >= 1). A beat
          is 16 floats = one column's lane weights for the pair the group computes in that
          pass, so a pass needs G x cols beats and group g takes beats cols*g .. cols*g + cols - 1
          (host_data.py lays them out pass-major). --wline N adds Bambu's bursting cache.
          With p_w weight feeders (--feeders p_w, --stages G/p_w) every feeder is this module
          with G/p_w output fifos and its own master and host buffer: feeder f feeds groups
          f*G/p_w .. (f+1)*G/p_w - 1 (host_data.py). --feeders only adds a line to the
          comment; with p_w = 1 (the default) the C is byte for byte what it was.
  merge   cols drain fifos -> 1 fifo, drains 0..cols-1 back to back per output beat index
          (any cols; for cols = 8 the text is rsp80's, comment included).
  wpace   --wpace N (grp_ctrl flow, gen_grp.py --ctrl flow; one per row group): the group's weight fifo ->
          the grp's w port, one word per position PAIR: per pass the cols weight words, then N/2 - cols
          zero words, N the positions a pass; after the last pass one pass and --wpace-tail words more of
          zeros (the flow grp pops its w port in every iteration, and its last pop, a zero, ends it).
          One word a cycle or two (43.6 cycles a pass of 25 words at 14 columns, module test
          2026-12-21): it never paces the grp's 50.
  writer  ONE merged fifo -> one m_axi master, write-through 4-beat cache (as rsp80); 8 beats
          an iteration when 8 divides the output (always so far), else the largest of 4, 2, 1.
"""
import argparse
import pathlib

ap = argparse.ArgumentParser()
ap.add_argument("--npass", type=int, required=True)
ap.add_argument("--stages", type=int, default=4)
ap.add_argument("--cols", type=int, default=8)
ap.add_argument("--nmb", type=int, required=True)
ap.add_argument("--npos", type=int, required=True)
ap.add_argument("--nout", type=int, required=True)
ap.add_argument("--wline", type=int, default=1)
ap.add_argument("--wline-count", type=int, default=4,
                help="lines of the wfeed's cache (Bambu line_count). 4 = every build so far, byte for byte. "
                     "1 keeps the one line in registers: 0 RAMB36 instead of 8 a word slot, cycle-identical "
                     "(the stream reuses no line; 2026-12-15 wpath: wfx/sweep.txt, ooc/summary.txt)")
ap.add_argument("--feeders", type=int, default=1, help="p_w: weight feeders of the kernel (comment only)")
ap.add_argument("--wpace", type=int, default=0, help="positions a pass: emit the flow grp's weight pacer")
ap.add_argument("--wpace-tail", type=int, default=0, help="zero words after the dummy pass")
ap.add_argument("--out", required=True)
a = ap.parse_args()
out = pathlib.Path(a.out)

# ------------------------------------------------------------------ wfeed
NB = a.stages * a.cols
W = [f"/* wfeed: 1 x 512-bit master -> {a.stages} weight fifos, DEMUX.",
     "   A beat is 16 floats = exactly ONE column's row-weights, so a pass needs",
     f"   {NB} beats and stage g takes beats {a.cols}*g..{a.cols}*g+{a.cols}-1 (F86: {NB} beat pops",
     f"   per pass instead of {NB * 16} scalar pops -- the weight-fetch serialisation).",
     f"   Total {a.npass * NB} beats, so one master is ample. */"
     if a.wline == 1 and a.feeders == 1 else
     f"   Total {a.npass * NB} beats from this feeder's master. */"
     if a.wline == 1 else
     f"   Total {a.npass * NB} beats, through a {a.wline}-beat bursting cache. */",
     *([f"/* One of {a.feeders} weight feeders (p_w), each its own master and host buffer,",
        f"   feeding {a.stages} of the {a.stages * a.feeders} row groups. */"] if a.feeders > 1 else []),
     f"#define NPASS {a.npass}",
     "typedef unsigned _BitInt(512) beat_t;",
     "#pragma HLS interface port = dw mode = m_axi offset = direct bundle = gmemw"]
if a.wline > 1:
    W.append(f"#pragma HLS cache bundle = gmemw line_count={a.wline_count} line_size={a.wline} bus_size = 512 ways = 1")
W += [f"#pragma HLS interface port = o{g} mode = fifo depth = 32" for g in range(a.stages)]
W += ["void top_level(beat_t *dw, " + ", ".join(f"beat_t *o{g}" for g in range(a.stages)) + ")", "{",
      "    #pragma GCC nounroll",
      "    for (int ps = 0; ps < NPASS; ps++) {"]
for g in range(a.stages):
    W += [f"        o{g}[ps * {a.cols} + {c}] = dw[ps * {NB} + {g * a.cols + c}];" for c in range(a.cols)]
W += ["    }", "}"]
(out / "v_wfeed").mkdir(parents=True, exist_ok=True)
(out / "v_wfeed" / "conv.c").write_text("\n".join(W) + "\n")

# ------------------------------------------------------------------ merge
assert a.npos % 16 == 0
M = (["/* merge: 8 drain fifos -> 1 fifo. Breaks the 32-to-1 convergence on the",
      "   writer into 4 local groups. Order is preserved: for each k this emits",
      f"   i0[k]..i{a.cols - 1}[k] back to back, so the writer sees the same sequence. */",
      "#define COLS 32"] if a.cols == 8 else
     [f"/* merge: {a.cols} drain fifos -> 1 fifo, so the writer has ONE input. Order is preserved:",
      f"   for each k this emits i0[k]..i{a.cols - 1}[k] back to back, the order of the golden. */",
      f"#define COLS {a.cols}"]) + [f"#define NPOS {a.npos}", f"#define NMB {a.nmb}", "#define OW 16",
     "#define NBO (NPOS / OW)", f"#define FAN {a.cols}", "typedef unsigned _BitInt(512) ib_t;", ""]
M += [f"#pragma HLS interface port = i{c} mode = fifo depth = 32" for c in range(a.cols)]
M += ["#pragma HLS interface port = o mode = fifo depth = 32",
      "void top_level(" + ", ".join(f"ib_t *i{c}" for c in range(a.cols)) + ", ib_t *o)", "{",
      "    #pragma GCC nounroll",
      "    for (int k = 0; k < NMB * NBO; k++) {"]
M += [f"        o[k * FAN + {c}] = i{c}[k];" for c in range(a.cols)]
M += ["    }", "}"]
(out / "v_merge").mkdir(parents=True, exist_ok=True)
(out / "v_merge" / "conv.c").write_text("\n".join(M) + "\n")

# ------------------------------------------------------------------ writer
UNR = next(u for u in (8, 4, 2, 1) if a.nout % u == 0)     # beats per iteration
R = ["/* writer for the row-split design: ONE merged fifo -> one m_axi master.",
     f"   The merge emits drains 0..{a.cols - 1} for each output beat index k, so dout is written in",
     f"   arrival order; {UNR} beats per iteration ({a.nout:,} = {UNR} x {a.nout // UNR:,}), affine indices. */",
     f"#define NOUT {a.nout}", "typedef unsigned _BitInt(512) ib_t;",
     "#pragma HLS interface port = i0 mode = fifo depth = 32",
     "#pragma HLS interface port = dout mode = m_axi offset = direct bundle = gmemo",
     "#pragma HLS cache bundle = gmemo line_count=4 line_size=4 bus_size = 512 ways = 1 "
     "write_policy = wt num_write_outstanding = 16",
     "void top_level(ib_t *i0, ib_t *dout)", "{",
     "    #pragma GCC nounroll",
     f"    for (int k = 0; k < NOUT / {UNR}; k++) {{"]
R += [f"        dout[k * {UNR} + {j}] = i0[k * {UNR} + {j}];" for j in range(UNR)]
R += ["    }", "}"]
(out / "v_writer").mkdir(parents=True, exist_ok=True)
(out / "v_writer" / "conv.c").write_text("\n".join(R) + "\n")
# ------------------------------------------------------------------ wpace
if a.wpace:
    NP = a.wpace // 2
    assert a.wpace % 2 == 0 and a.cols < NP, f"--wpace {a.wpace}: {a.cols} weight words need more pairs a pass"
    Z = [f"/* wpace: one row group's weights -> the flow grp's w port, one word a position pair:",
         f"   {a.cols} weight words, then {NP - a.cols} zeros a pass; {NP + a.wpace_tail} zeros at the end. */",
         f"#define NPASS {a.npass}", "typedef unsigned _BitInt(512) beat_t;",
         "#pragma HLS interface port = w mode = fifo depth = 32",
         "#pragma HLS interface port = o mode = fifo depth = 32",
         "void top_level(volatile beat_t *w, volatile beat_t *o)", "{",
         "    #pragma GCC nounroll", "    for (int ps = 0; ps < NPASS; ps++) {"]
    Z += ["        o[0] = w[0];"] * a.cols + ["        o[0] = 0;"] * (NP - a.cols)
    Z += ["    }", "    #pragma GCC nounroll",
          f"    for (int t = 0; t < {NP + a.wpace_tail}; t++) o[0] = 0;", "}"]
    (out / "v_wpace").mkdir(parents=True, exist_ok=True)
    (out / "v_wpace" / "conv.c").write_text("\n".join(Z) + "\n")
print(f"{out}: wfeed {a.npass} passes x {NB} beats (line {a.wline})"
      + (f", one of {a.feeders} feeders" if a.feeders > 1 else "") + f", merge {a.cols}:1 "
      f"x {a.nmb * a.npos // 16} beats, writer {a.nout} beats")
