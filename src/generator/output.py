"""The output side: the merge joins the columns' drains into one stream, the writer stores it through one AXI master.

For every output beat index the merge passes on one beat of each column in turn, so the memory holds
[group of output channels][output beat][column], the order of the golden output (layer_data.py)."""


def merge_c_code(*, cols, n_mb, positions, share=1) -> str:
    """The merge's C. positions: output positions of a column in one group of output channels, a multiple of 16.
    share: the columns whose words fill a beat together, 16/share positions each."""
    if share > 1:
        return _shared_beats(cols, n_mb * positions * share // 16, share)
    C = (["/* merge: 8 drain fifos -> 1 fifo. Breaks the 32-to-1 convergence on the",
          "   writer into 4 local groups. Order is preserved: for each k this emits",
          "   i0[k]..i7[k] back to back, so the writer sees the same sequence. */",
          "#define COLS 32"] if cols == 8 else
         [f"/* merge: {cols} drain fifos -> 1 fifo, so the writer has ONE input. Order is preserved:",
          f"   for each k this emits i0[k]..i{cols - 1}[k] back to back, the order of the golden. */",
          f"#define COLS {cols}"])
    C += [f"#define NPOS {positions}", f"#define NMB {n_mb}", "#define OW 16", "#define NBO (NPOS / OW)",
          f"#define FAN {cols}", "typedef unsigned _BitInt(512) ib_t;", ""]
    C += [f"#pragma HLS interface port = i{c} mode = fifo depth = 32" for c in range(cols)]
    C += ["#pragma HLS interface port = o mode = fifo depth = 32",
          "void top_level(" + ", ".join(f"ib_t *i{c}" for c in range(cols)) + ", ib_t *o)", "{",
          "    #pragma GCC nounroll", "    for (int k = 0; k < NMB * NBO; k++) {"]
    C += [f"        o[k * FAN + {c}] = i{c}[k];" for c in range(cols)]
    return "\n".join(C + ["    }", "}"]) + "\n"


def _shared_beats(cols, words, share) -> str:
    """Every beat holds a word of `share` columns side by side: no word is packed or kept here. If the columns don't
    fill the last beat of a step, zeros do."""
    bits, beats = 512 // share, -(-cols // share)
    C = [f"/* merge: {cols} drain fifos -> 1 fifo. {share} columns give {bits} bits each of an output beat,",
         f"   {beats} beats a step. */", f"#define NWORDS {words}",
         f"typedef unsigned _BitInt({bits}) ib_t;", "typedef unsigned _BitInt(512) ob_t;", ""]
    C += [f"#pragma HLS interface port = i{c} mode = fifo depth = 32" for c in range(cols)]
    C += ["#pragma HLS interface port = o mode = fifo depth = 32",
          "void top_level(" + ", ".join(f"ib_t *i{c}" for c in range(cols)) + ", ob_t *o)", "{",
          "    #pragma GCC nounroll", "    for (int k = 0; k < NWORDS; k++) {"]
    for b in range(beats):
        part = [f"((ob_t)i{c}[k] << {bits * (c % share)})" for c in range(b * share, min(cols, (b + 1) * share))]
        C.append(f"        o[k * {beats} + {b}] = " + " | ".join(part) + ";")
    return "\n".join(C + ["    }", "}"]) + "\n"


def writer_c_code(*, cols, beats, step, outstanding) -> str:
    """The writer's C: `beats` beats in arrival order, `step` an iteration, at most `outstanding` of them unconfirmed."""
    C = ["/* writer for the row-split design: ONE merged fifo -> one m_axi master.",
         f"   The merge emits drains 0..{cols - 1} for each output beat index k, so dout is written in",
         f"   arrival order; {step} beats per iteration ({beats:,} = {step} x {beats // step:,}), affine indices. */",
         f"#define NOUT {beats}", "typedef unsigned _BitInt(512) ib_t;",
         "#pragma HLS interface port = i0 mode = fifo depth = 32",
         "#pragma HLS interface port = dout mode = m_axi offset = direct bundle = gmemo",
         "#pragma HLS cache bundle = gmemo line_count=4 line_size=4 bus_size = 512 ways = 1 "
         f"write_policy = wt num_write_outstanding = {outstanding}",
         "void top_level(ib_t *i0, ib_t *dout)", "{",
         "    #pragma GCC nounroll", f"    for (int k = 0; k < NOUT / {step}; k++) {{"]
    C += [f"        dout[k * {step} + {j}] = i0[k * {step} + {j}];" for j in range(step)]
    return "\n".join(C + ["    }", "}"]) + "\n"
