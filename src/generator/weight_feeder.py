"""The weight feeder and the weight pacer.

The feeder reads one AXI master and deals its beats to the row groups it feeds. A beat is 16 floats: one column's
weights for the pair a group computes in a pass. A pass takes `groups` x `cols` beats; group g takes beats
cols * g .. cols * g + cols - 1. A kernel has one feeder or several, each with its own master and its own groups.

The pacer (flow control only, one per row group, unless the groups take their weights on demand: compute_group.py) turns the group's weights into one word per pair of positions:
per pass the `cols` weight words, then zeros up to N / 2 words; after the last pass one pass and `tail_words` words
of zeros more, the last of which ends the compute group.
"""


PIXEL_BEATS = 16           # that an iteration of the loop that passes them on takes: a cycle each, and two more


def c_code(*, groups, cols, n_pass, line, line_count, feeders, stream=False, flow=False, pixels=0) -> str:
    """The feeder's C. line: beats of the cache line (1: no cache); line_count: lines of the cache (1 keeps the one
    line in registers); feeders: how many feeders the kernel has; stream: the beats come through a FIFO
    (memory_requests.py), and a kernel has such a feeder only where a port's beats go to several groups; flow: the groups' beats
    take turns, so that a link has as many cycles for each as there are groups; pixels: the beats that come before the weights, for an
    activation feeder. Two loops then read one FIFO, and the compiler would merge them if they had as many rounds (pacer_c_code());
    volatile keeps them apart too, but halves their pace."""
    NB = groups * cols
    deal = [f"        o{g}[ps * {cols} + {c}] = {'d' if stream else 'dw'}[ps * {NB} + {c * groups + g if flow else g * cols + c}];"
            for g, c in ([(g, c) for c in range(cols) for g in range(groups)] if flow else [(g, c) for g in range(groups) for c in range(cols)])]
    if stream:
        outs = ["a"] * (pixels > 0) + [f"o{g}" for g in range(groups)]
        n = next(n for n in range(PIXEL_BEATS, 0, -1) if pixels // n != n_pass)
        ahead = ["    #pragma GCC nounroll", f"    for (int k = 0; k < {pixels // n}; k++) {{"] \
            + [f"        a[k * {n} + {i}] = d[k * {n} + {i}];" for i in range(n)] + ["    }"] \
            + [f"    a[{i}] = d[{i}];" for i in range(pixels // n * n, pixels)] if pixels else []
        return "\n".join([
            f"/* wfeed: the beats of a memory port -> {groups} row groups, {cols} each a pass"
            + (f"; before them {pixels} beats of pixels -> an activation feeder" if pixels else "") + " */", f"#define NPASS {n_pass}",
            "typedef unsigned _BitInt(512) beat_t;", "#pragma HLS interface port = d mode = fifo depth = 32"]
            + [f"#pragma HLS interface port = {o} mode = fifo depth = 32" for o in outs]
            + ["void top_level(beat_t *restrict d, " + ", ".join(f"beat_t *restrict {o}" for o in outs) + ")", "{"] + ahead
            + ["    #pragma GCC nounroll", "    for (int ps = 0; ps < NPASS; ps++) {"]
            + deal + ["    }", "}"]) + "\n"
    C = [f"/* wfeed: 1 x 512-bit master -> {groups} weight fifos, DEMUX.",
         "   A beat is 16 floats = exactly ONE column's row-weights, so a pass needs",
         (f"   {NB} beats and stage g takes beats g, g+{groups}, ... (F86: {NB} beat pops" if flow else
          f"   {NB} beats and stage g takes beats {cols}*g..{cols}*g+{cols}-1 (F86: {NB} beat pops"),
         f"   per pass instead of {NB * 16} scalar pops -- the weight-fetch serialisation).",
         f"   Total {n_pass * NB} beats, through a {line}-beat bursting cache. */" if line > 1 else
         f"   Total {n_pass * NB} beats, so one master is ample. */" if feeders == 1 else
         f"   Total {n_pass * NB} beats from this feeder's master. */"]
    if feeders > 1:
        C += [f"/* One of {feeders} weight feeders (p_w), each its own master and host buffer,",
              f"   feeding {groups} of the {groups * feeders} row groups. */"]
    C += [f"#define NPASS {n_pass}", "typedef unsigned _BitInt(512) beat_t;",
          "#pragma HLS interface port = dw mode = m_axi offset = direct bundle = gmemw"]
    if line > 1:
        C.append(f"#pragma HLS cache bundle = gmemw line_count={line_count} line_size={line} bus_size = 512 ways = 1")
    C += [f"#pragma HLS interface port = o{g} mode = fifo depth = 32" for g in range(groups)]
    C += ["void top_level(beat_t *dw, " + ", ".join(f"beat_t *o{g}" for g in range(groups)) + ")", "{",
          "    #pragma GCC nounroll", "    for (int ps = 0; ps < NPASS; ps++) {"]
    return "\n".join(C + deal + ["    }", "}"]) + "\n"


def pacer_c_code(*, cols, n_pass, words_per_pass, first_words, tail_words) -> str:
    """The pacer's C. Its loops write a word every one or two cycles and take two cycles to come round, so a pass is never
    slower than the compute group, which takes a word every two cycles. Their size doesn't depend on the pass.

    Bambu's compiler unrolls the loop of the zeros at the end by up to five, and if as many rounds are left as there are
    passes, it merges the two loops. That is right for an array but not for a FIFO: each pass then sends some of these zeros.
    volatile keeps the order. (Up to 58 zeros the loop is unrolled whole, and nothing is left to merge.)"""
    end = first_words + tail_words                  # the weights come so many words before their pass
    ordered = "volatile " if end % n_pass == 0 and end > 54 else ""
    count = "int last = k == {}; k++; n++; if (last) break;".format
    return "\n".join([
        "/* wpace: one row group's weights -> the flow grp's w port, one word a position pair:",
        f"   {cols} weight words, then {words_per_pass - cols} zeros a pass; {end} zeros at the end. */",
        f"#define NPASS {n_pass}", "typedef unsigned _BitInt(512) beat_t;",
        "#pragma HLS interface port = w mode = fifo depth = 32", "#pragma HLS interface port = o mode = fifo depth = 32",
        f"void top_level(beat_t *w, {ordered}beat_t *o)", "{",
        "    int n = 0, k = 0, ps = 0;   /* words written, words of the pass, passes */",
        "    #pragma GCC nounroll", "    for (;;) {",
        "        #pragma GCC nounroll", f"        for (;;) {{ o[n] = w[n]; {count(cols - 1)} }}",
        "        #pragma GCC nounroll", f"        for (;;) {{ o[n] = 0; {count(words_per_pass - 1)} }}",
        "        k = 0; ps++;", "        if (ps == NPASS) break;", "    }",
        "    #pragma GCC nounroll", f"    for (;;) {{ o[n] = 0; {count(end - 1)} }}", "}"]) + "\n"
