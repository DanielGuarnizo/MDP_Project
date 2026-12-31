"""The output side: the merge joins the columns' drains into one stream, which goes to memory through one AXI master: Bambu's, in the
writer, or the port's own streams (memory_requests.py).

For every output beat index the merge passes on one beat of each column in turn, so the memory holds
[group of output channels][output beat][column], the order of the golden output (layer_data.py)."""

BEAT_AND_MARK = 513                # the bits of a beat on its way to a memory port's own stream: the data, and whether it ends a request


def merge_c_code(*, cols, n_mb, positions, share=1, burst=0) -> str:
    """The merge's C. positions: output positions of a column in one group of output channels, a multiple of 16.
    share: the columns whose words fill a beat together, 16/share positions each. burst: the beats of a request, if the
    merge writes into the memory port itself."""
    if burst:
        return _streamed_beats(cols, n_mb * positions * share // 16, share, burst)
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


def port_word(cols, share=1) -> int:
    """The beats that the merge gives the memory port together: a loop writes a FIFO once in two cycles, so two if a step has an
    even number of them."""
    return 1 if -(-cols // share) % 2 else 2


def _streamed_beats(cols, words, share, burst) -> str:
    """The same words, port_word() beats at a time, and the last beat of each request carries a mark above its 512 bits. Reading
    and writing share an iteration's two cycles only if the words read in one leave in the next: so the first iteration has
    nothing to send, which the topmost bit says (src/bambu/assemble.py), and the last one reads a word that isn't sent (drain.py).
    `volatile`: Bambu otherwise may reorder the writes of one iteration to the FIFO."""
    bits, beats, together = 512 // share, -(-cols // share), port_word(cols, share)
    total = words * beats
    ends = [f"((j + {b}) & {burst - 1}) == {burst - 1}" for b in range(beats)]
    if total % burst:
        ends[-1] = f"({ends[-1]}) | (k == {words})"
    beat = ["".join(f"((ob_t)n{c} << {bits * (c % share) + BEAT_AND_MARK * (b % together)}) | " for c in range(b * share, min(cols, (b + 1) * share)))
            + f"((ob_t)({ends[b]}) << {512 + BEAT_AND_MARK * (b % together)})" for b in range(beats)]
    C = [f"/* merge: {cols} drain fifos -> a memory port. {share} columns give {bits} bits each of a beat, {beats} beats a step, {together} a word;",
         f"   {total} beats, {burst} a request. */", f"typedef unsigned _BitInt({bits}) ib_t;",
         f"typedef unsigned _BitInt({BEAT_AND_MARK * together + 1}) ob_t;", ""]
    C += [f"#pragma HLS interface port = i{c} mode = fifo depth = 32" for c in range(cols)]
    C += ["#pragma HLS interface port = o mode = fifo depth = 32",
          "void top_level(" + ", ".join(f"ib_t *restrict i{c}" for c in range(cols)) + f", {'volatile ' * (beats > together)}ob_t *restrict o)", "{",
          "    " + " ".join(f"ib_t n{c};" for c in range(cols)) + "       /* no first value: the first word isn't sent */", "    unsigned j = 0, x = 0;",
          "    #pragma GCC nounroll", f"    for (unsigned k = 0; k <= {words}; k++) {{"]
    C += [f"        o[x++] = {' | '.join(beat[b:b + together])} | ((ob_t)(k != 0) << {BEAT_AND_MARK * together});" for b in range(0, beats, together)]
    return "\n".join([*C, "        " + " ".join(f"n{c} = i{c}[k];" for c in range(cols)) + f" j += k ? {beats} : 0;", "    }", "}"]) + "\n"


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
