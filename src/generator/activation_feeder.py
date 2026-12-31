"""The activation feeder: one per row group. It loads the group's input channels into on-chip memory once
and streams, for every pass, the input window of the pass's (chunk, r, s) pair, two positions a word.

A flow feeder can have several output streams, the same words in all of them: one for each set of output channels, whose
groups compute the same pairs.

A chunk is 16 input channels: one 512-bit word a pixel. The feeder holds every chunk its pairs name, in slots
in order of first appearance: buf[slot * H * WD + h * WD + w]. The raw beat b comes from AXI master b % masters
at index b / masters, so loading is a plain copy.

The C depends only on the pairs as (slot, r, s): groups that differ only in which chunks fill the slots share
one module. Three forms of the stream:
  grid     output rows of Q positions (Q even), K positions an iteration
  linear   the P x Q positions in one row-major sequence, two a word across the ends of rows
  flow     linear, for the compute group that takes one word per iteration: the words before the first pass, the stream
           and the tail in one loop, two pairs of positions an iteration
In the first two, `every tap of every chunk in order` becomes a loop nest over (chunk, r, s); any other list of
pairs becomes a table of window offsets.

With output positions on the columns (flow only) a word holds `col_positions` pairs of positions, and an iteration still
pushes and reads two words.
"""


def local_pairs(pairs) -> list:
    """The pairs as (buffer slot, r, s)."""
    slot = {c: i for i, c in enumerate(dict.fromkeys(c for c, _, _ in pairs))}
    return [(slot[c], r, s) for c, r, s in pairs]


def c_code(*, P, Q, R, S, n_mb, K, tail_positions, masters, line, pairs, linear_positions=0, lead_words=0, line_count=4,
           memory="unaligned", outputs=1, loaders=False, col_positions=1, row_width=0, row_gap=0, load_beats=0, valid_bit=False) -> str:
    """The C of the feeder. n_mb: times the stream is replayed (groups of output channels); K: positions an
    iteration; lead_words: the flow, and its words before the first pass; tail_positions: dummy positions after the stream; line: beats of the loader's cache line (1: none), of which
    every port has line_count; memory: how the flow's feeder keeps the pixels it reads two at a time (see _flow_stream);
    outputs: the flow's streams; loaders: the memory ports are loader modules' (loader_c_code), and this one takes their
    beats from FIFOs; col_positions: pairs of positions in a word; row_width: pixels of a row as it is
    read, if it is padded; row_gap: places left empty after each row in the memories; load_beats: the beats that an iteration of the
    loop that loads them takes from its FIFOs: it stores each when it comes, and needs a cycle for each and one more; valid_bit: the bit above a word of
    the flow says whether it is one of the stream's, and the others don't enter the link: then two words before the first pass are enough."""
    NC, M = linear_positions, masters
    rows = -(-NC // Q) if NC else P                 # output rows the stream touches
    H, read, N = rows + R - 1, row_width or Q + S - 1, col_positions
    WD = read + row_gap                             # places of a row in the memories
    NRAW = H * WD                                   # and of a chunk
    local = local_pairs(pairs)
    slots, n_pairs = max(sl for sl, _, _ in local) + 1, len(local)
    words = -(-(slots * H * read) // M) * M         # raw beats loaded: whole rounds of the masters
    n_pass = n_mb * n_pairs
    base = [sl * NRAW + r * WD + s for sl, r, s in local]
    ports = [x for m in range(M) for x in
             ([f"#pragma HLS interface port = d{m} mode = m_axi offset = direct bundle = gmem{m}"]
              + ([f"#pragma HLS cache bundle = gmem{m} line_count={line_count} line_size={line} bus_size = 512 ways = 1"]
                 if line > 1 else []))]
    streams = ["o"] if outputs == 1 else [f"o{i}" for i in range(outputs)]
    if loaders:
        ports = [f"#pragma HLS interface port = d{m} mode = fifo depth = 32" for m in range(M)]
    ports += [f"#pragma HLS interface port = {o} mode = fifo depth = 32" for o in streams]
    # a type of 8-byte alignment gets memories made for unaligned words: twice the block RAM, and shifters on every read
    aligned = " __attribute__((aligned(64)))" if memory != "unaligned" else ""
    types = [f"typedef unsigned _BitInt(512) beat_t{aligned};", f"typedef unsigned _BitInt({1024 * N + valid_bit}) obeat_t;"]
    masters_c = ", ".join(f"beat_t *{'restrict ' if loaders else ''}d{m}" for m in range(M))

    def load(copies):
        if load_beats:
            def take(k, beats):
                return [f"        {{ beat_t r = d{m % M}[{k} * {load_beats // M} + {m // M}]; "
                        + " ".join(f"{b}[{k} * {load_beats} + {m}] = r;" for b in copies) + " }" for m in range(beats)]
            return ["    #pragma GCC nounroll", f"    for (int k = 0; k < NRAW / {load_beats}; k++) {{"] + take("k", load_beats) + ["    }"] \
                + take(words // load_beats, words % load_beats)
        return ["    #pragma GCC nounroll", f"    for (int k = 0; k < NRAW / {M}; k++) {{"] \
            + [f"        beat_t r{m} = d{m}[k];" for m in range(M)] \
            + ["        " + " ".join(f"{b}[k * {M} + {m}] = r{m};" for b in copies) for m in range(M)] + ["    }"]

    if lead_words:
        head = [f"/* afeed_flow: {slots} channel chunk slot{'s' if slots > 1 else ''}, {slots} x {H}x{WD} pixels in one 512-bit BRAM array.",
                f"   {words} raw beats over {M} masters, then {lead_words} words, {n_pass} passes ({n_mb} M-groups x {n_pairs} (chunk, tap) pairs)",
                f"   of {NC} linear positions and {tail_positions // 2} words more, two {'pairs' if N == 1 else f'words of {N} pairs'} an iteration. */",
                f"#define NRAW {words}", f"#define NPG {n_pairs}"] + types + ports + [
                "/* pass j of an M-group: the window of pair j = (slot, r, s) starts at buf[BASE[j]] */",
                "static const int BASE[NPG] = {" + ", ".join(map(str, base)) + "};",
                f"void top_level({masters_c}, " + ", ".join(f"{'volatile ' * bool(valid_bit)}obeat_t *restrict {o}" for o in streams) + ")", "{",
                "    static beat_t buf[NRAW], buf2[NRAW];   /* two copies: the even and the odd position of a pair */"
                if memory != "parity" else
                "    static beat_t even[(NRAW + 1) / 2], odd[(NRAW + 1) / 2];   /* the pixels of even and of odd address */"]
        if N > 1:
            head[-1], fill = _wide_memories(N, M, words, memory, load, load_beats) if not row_gap else _memories_with_gaps(N, M, slots * H, read, WD, load_beats > 0)
            return "\n".join(head + fill + _wide_stream(N, Q, WD, NC, n_pass, lead_words, tail_positions, base, memory) + ["}"]) + "\n"
        fill = load(("buf", "buf2")) if memory != "parity" else _fill_by_parity(M, words, load_beats)
        return "\n".join(head + fill + _flow_stream(Q, WD, NC, n_pass, lead_words, tail_positions, base, memory, streams, valid_bit) + ["}"]) + "\n"

    regular = local == [(sl, r, s) for sl in range(slots) for r in range(R) for s in range(S)]
    n_beat = n_pass * (NC or P * Q)
    if regular:
        pixels = f"one channel group, {H}x{WD} pixels" if slots == 1 else f"{slots} channel groups, {slots} x {H}x{WD} pixels"
        head = [f"/* afeed_wide: {pixels} in one 512-bit BRAM array.",
                f"   Prologue {words} raw beats over {M} masters; stream {n_pass} passes x {P}x{Q}",
                f"   = {n_beat} beats, {K} per iteration, to ONE volatile fifo. */",
                f"#define NRAW {words}"] + types + ports
    else:
        head = [f"/* afeed_wide: {slots} channel chunk slot{'s' if slots > 1 else ''}, {slots} x {H}x{WD} pixels in one 512-bit BRAM array.",
                f"   Prologue {words} raw beats over {M} masters; stream {n_pass} passes ({n_mb} M-groups x {n_pairs} (chunk, tap)",
                f"   pairs) x {P}x{Q} = {n_beat} beats, {K} per iteration, to ONE volatile fifo. */",
                f"#define NRAW {words}", f"#define NPG {n_pairs}"] + types + ports + [
                "/* pass j of an M-group computes pair j = (slot, r, s): its window starts at buf[BASE[j]],",
                f"   BASE[j] = slot * {NRAW} + r * {WD} + s. Pairs (slot, r, s): "
                + " ".join(f"({sl},{r},{s})" for sl, r, s in local) + " */",
                "static const int BASE[NPG] = {" + ", ".join(map(str, base)) + "};"]
    # `volatile`: Bambu otherwise reorders the writes of one iteration to the FIFO
    C = head + [f"void top_level({masters_c}, volatile obeat_t *o)", "{", "    static beat_t buf[NRAW];"] + load(("buf",)) \
        + ["    #pragma GCC nounroll", f"    for (int mb = 0; mb < {n_mb}; mb++) {{"]
    if regular:
        C += (["    #pragma GCC nounroll", f"    for (int ch = 0; ch < {slots}; ch++) {{"] if slots > 1 else []) \
            + ["     #pragma GCC nounroll", f"     for (int rk = 0; rk < {R}; rk++) {{",
               "      #pragma GCC nounroll", f"      for (int s = 0; s < {S}; s++) {{"]
        close = ["      }", "     }"] + (["    }"] if slots > 1 else []) + ["    }"]
    else:
        C += ["     #pragma GCC nounroll", "     for (int j = 0; j < NPG; j++) {", "      int base = BASE[j];"]
        close = ["     }", "    }"]
    C += _linear_stream(Q, R, S, K, WD, NC, NRAW, slots, regular) if NC else \
        _grid_stream(P, Q, R, S, K, WD, NRAW, slots, regular)
    C += close
    # words the compute group reads while its pipeline empties
    C += [f"    o[{n_beat // 2} + {t}] = 0;   /* dummy: consumed by the grp's extra (pipeline-drain) block */"
          for t in range(tail_positions // 2)]
    return "\n".join(C + ["}"]) + "\n"


def _grid_stream(P, Q, R, S, K, WD, NRAW, slots, regular) -> list:
    """One pass over the P x Q grid, K positions of a row an iteration."""
    if not regular:
        ad, ix = f"base + p * {WD} + q", f"((mb * NPG + j) * {P} + p) * {Q} + q"
    elif slots == 1:
        ad, ix = f"(p + rk) * {WD} + s + q", f"(((mb * {R} + rk) * {S} + s) * {P} + p) * {Q} + q"
    else:
        ad = f"ch * {NRAW} + (p + rk) * {WD} + s + q"
        ix = f"((((mb * {slots} + ch) * {R} + rk) * {S} + s) * {P} + p) * {Q} + q"
    return ["       #pragma GCC nounroll", f"       for (int p = 0; p < {P}; p++) {{",
            "        #pragma GCC unroll 1", f"        for (int q = 0; q < {Q}; q += {K}) {{"] \
        + _push(range(K), ad, ix) + ["        }", "       }"]


def _linear_stream(Q, R, S, K, WD, NC, NRAW, slots, regular) -> list:
    """One pass over the NC linear positions. A segment is the run of positions whose word offsets are fixed: one
    output row (Q even) or two (Q odd); the positions after the last whole segment are one iteration more."""
    seg = Q if Q % 2 == 0 else 2 * Q
    seg_rows = seg // Q
    n_seg, rest = NC // seg, NC % seg
    offsets = [(j // Q) * WD + j % Q for j in range(seg)]
    if not regular:
        first, n = "base", "(mb * NPG + j)"
    elif slots == 1:
        first, n = f"(rk) * {WD} + s", f"((mb * {R} + rk) * {S} + s)"
    else:
        first, n = f"ch * {NRAW} + rk * {WD} + s", f"(((mb * {slots} + ch) * {R} + rk) * {S} + s)"
    C = [f"       /* {NC} linear positions: {n_seg} segments of {seg} (rows of {seg_rows} x {Q}, word offsets fixed)"
         + (f" + {rest} more" if rest else "") + " */"]
    if n_seg:
        C += ["       #pragma GCC nounroll", f"       for (int sg = 0; sg < {n_seg}; sg++) {{"]
        if K == seg:
            C += ["        {"] + _push(offsets, f"{first} + sg * {seg_rows * WD}", f"{n} * {NC} + sg * {seg}")
        else:
            C += ["        #pragma GCC unroll 1", f"        for (int q = 0; q < {seg}; q += {K}) {{"] \
                + _push(offsets[:K], f"{first} + sg * {seg_rows * WD} + q", f"{n} * {NC} + sg * {seg} + q")
        C += ["        }", "       }"]
    if rest:
        C += ["       {   /* the remainder: the last positions, one iteration */"] \
            + _push(offsets[:rest], f"{first} + {n_seg * seg_rows * WD}", f"{n} * {NC} + {n_seg * seg}") + ["       }"]
    return C


def _push(offsets, address, index) -> list:
    """Read the positions at address + offsets and push them two a word."""
    n = len(offsets)
    return [f"          int ad = {address};", f"          int ix = {index};"] \
        + [f"          beat_t b{j} = buf[ad + {o}];" for j, o in enumerate(offsets)] \
        + [f"          o[ix / 2 + {j // 2}] = (obeat_t)b{j} | ((obeat_t)b{j + 1} << 512);" for j in range(0, n, 2)]


def _fill_by_parity(M, words, load_beats=0) -> list:
    """Load the raw beats, an even number an iteration: the pixels of even address into one memory, the others into the
    other."""
    n = max(M, 2)
    if load_beats:
        return _fill_banks(("even", "odd"), M, words, load_beats)
    return ["    #pragma GCC nounroll", f"    for (int k = 0; k < NRAW / {n}; k++) {{"] \
        + [f"        beat_t r{m} = d{m % M}[k * {n // M} + {m // M}];" for m in range(n)] \
        + [f"        {('even', 'odd')[m % 2]}[k * {n // 2} + {m // 2}] = r{m};" for m in range(n)] + ["    }"] \
        + (["#if NRAW % 2", "    even[NRAW / 2] = d0[NRAW - 1];", "#endif"] if M == 1 else [])


def _fill_banks(banks, M, words, n) -> list:
    """Load the raw beats, n an iteration, a multiple of the memories and of the ports: beat b into memory b mod their number."""
    K = len(banks)

    def take(k, beats):
        return [f"        {{ beat_t r = d{m % M}[{k} * {n // M} + {m // M}]; {banks[m % K]}[{k} * {n // K} + {m // K}] = r; }}" for m in range(beats)]
    return ["    #pragma GCC nounroll", f"    for (int k = 0; k < NRAW / {n}; k++) {{"] + take("k", n) + ["    }"] + take(words // n, words % n)


def loader_c_code(*, beats, step, line, line_count) -> str:
    """The C of a loader: one memory port, whose beats it passes on in order through a FIFO."""
    return "\n".join([
        f"/* aload: {beats} beats of a memory port -> a FIFO, {step} an iteration */",
        "typedef unsigned _BitInt(512) beat_t __attribute__((aligned(64)));",
        "#pragma HLS interface port = d mode = m_axi offset = direct bundle = gmem"]
        + ([f"#pragma HLS cache bundle = gmem line_count={line_count} line_size={line} bus_size = 512 ways = 1"] if line > 1 else [])
        + ["#pragma HLS interface port = o mode = fifo depth = 32", "void top_level(beat_t *d, beat_t *o)", "{",
           "    #pragma GCC nounroll", f"    for (int k = 0; k < {beats // step}; k++) {{"]
        + [f"        o[k * {step} + {i}] = d[k * {step} + {i}];" for i in range(step)] + ["    }", "}"]) + "\n"


def _flow_stream(Q, WD, NC, n_pass, lead_words, tail_positions, base, memory, streams, valid_bit=False) -> list:
    """The words before the first pass (the last ones of a pass, for the counters), the stream and the tail in one loop. An iteration pushes the two pairs the iteration before
    read and reads the next two. Four (address, column) counters walk the row-major positions four at a time and
    step over a pass's end into the next pair's window.

    A memory gives one pixel a cycle and a pair needs two. "copies" (and "unaligned", the same with a type that doesn't
    state its alignment): two memories, each with every pixel. "parity": one address of a pair is even and the other odd, as
    they differ by 1 in a row and by S across its end, so each memory holds half of them, and the two are swapped. It can't
    serve a pair across the end of a row when S is even (Q odd)."""
    words, start = lead_words + n_pass * (NC // 2) + tail_positions // 2, (NC - 2 * lead_words + 4) % NC       # the counters': its third word
    last, ahead = words // 2 - 1, int(start == 0)    # ahead: the counters start in the first pass, and the window after it is the next one's
    counts = lambda k: f" | ((obeat_t)({f't != 0 & t != {last}' if k and tail_positions else 't != 0'}) << 1024)" * valid_bit           # noqa: E731

    def walk(k):
        """position k of an iteration's four moves on by four positions: along the row, into the next one, or
        past the end of the pass into the next window"""
        return (f"        w = n >= {NC - 4 - k}; c = q{k} >= {Q - 4}; "
                f"x{k} = w ? nx + (n - {NC - 4 - k}) : x{k} + (c ? {4 + WD - Q} : 4); "
                f"q{k} = w ? n - {NC - 4 - k} : c ? q{k} - {Q - 4} : q{k} + 4;")

    at = [divmod(start + k, Q) for k in range(4)]
    return ["    beat_t r0, r1, r2, r3;",
            "    " + " ".join(f"int x{k} = {base[0] + p * WD + q}, q{k} = {q};" for k, (p, q) in enumerate(at)),
            f"    int n = {start}, j = {ahead % len(base)}, nx = {base[ahead % len(base)]}, w, c;   /* n: position of the iteration's first in its pass */",
            "    #pragma GCC nounroll",
            f"    for (int t = 0; t < {words // 2}; t++) {{   /* push the 2 pairs read before, read the next 2 */"] \
        + [f"        {' = '.join(f'{o}[t * 2 + {k}]' for o in streams)} = (obeat_t)r{2 * k} | ((obeat_t)r{2 * k + 1} << 512){counts(k)};"
           for k in range(2)] \
        + (["        r0 = buf[x0]; r1 = buf2[x1]; r2 = buf[x2]; r3 = buf2[x3];"] if memory != "parity" else [
            f"        {{ int s = x{a} & 1; beat_t e = even[(s ? x{b} : x{a}) >> 1], d = odd[(s ? x{a} : x{b}) >> 1]; "
            f"r{a} = s ? d : e; r{b} = s ? e : d; }}" for a, b in ((0, 1), (2, 3))]) + [walk(k) for k in range(4)] \
        + [f"        w = n >= {NC - 4}; n = w ? n - {NC - 4} : n + 4;",
           "        nx = BASE[j]; j = !w ? j : j == NPG - 1 ? 0 : j + 1;", "    }"]


# ---------------------------------------------------------------- output positions on the columns: N pairs a word
def _wide_memories(N, M, words, memory, load, load_beats=0) -> tuple:
    """(the declaration, the loading) of the 2N memories that give the pixels of a word: each holds every pixel ("copies"),
    or the pixels whose address modulo 2N is its number ("parity")."""
    K = 2 * N
    if memory != "parity":
        return ("    static beat_t " + ", ".join(f"buf{i}[NRAW]" for i in range(K)) + f";   /* {K} copies: one for each position of a word */",
                load([f"buf{i}" for i in range(K)]))
    n = max(M, K)                                   # beats an iteration
    declared = "    static beat_t " + ", ".join(f"bank{i}[(NRAW + {K - 1}) / {K}]" for i in range(K)) + f";   /* the pixels by their address modulo {K} */"
    if load_beats:
        return declared, _fill_banks([f"bank{i}" for i in range(K)], M, words, load_beats)
    return (declared,
            ["    #pragma GCC nounroll", f"    for (int k = 0; k < NRAW / {n}; k++) {{"]
            + [f"        beat_t r{m} = d{m % M}[k * {n // M} + {m // M}];" for m in range(n)]
            + [f"        bank{m}[k] = r{m};" for m in range(n)] + ["    }"]
            + [f"    bank{m}[NRAW / {K}] = d{m % M}[{(words // n * n + m) // M}];" for m in range(words % n)])


def _memories_with_gaps(N, M, rows, read, WD, at_once=False) -> tuple:
    """The same for memories by the address modulo K = 2N in which a row takes WD places, a multiple of K, for the `read` pixels
    it has: they are loaded row by row, and every row begins in the first memory and at the first port. at_once: each beat is stored
    when it comes, and no register holds it for the others of its iteration."""
    K = 2 * N
    n = max(M, K)                                   # beats an iteration

    def take(k, beats):
        if at_once:
            return [f"            {{ beat_t r = d{m % M}[from + {k} * {n // M} + {m // M}]; bank{m % K}[to + {k} * {n // K} + {m // K}] = r; }}"
                    for m in range(beats)]
        return [f"            beat_t r{m} = d{m % M}[from + {k} * {n // M} + {m // M}];" for m in range(beats)] \
            + [f"            bank{m % K}[to + {k} * {n // K} + {m // K}] = r{m};" for m in range(beats)]
    C = ["    int from = 0, to = 0;   /* where a row begins at a port, and in the memories */",
         "    #pragma GCC nounroll", f"    for (int h = 0; h < {rows}; h++) {{",
         "        #pragma GCC nounroll", f"        for (int k = 0; k < {read // n}; k++) {{"] + take("k", n) + ["        }"]
    if read % n:
        C += ["        {"] + take(read // n, read % n) + ["        }"]
    return ("    static beat_t " + ", ".join(f"bank{i}[{rows * WD // K}]" for i in range(K)) + f";   /* the places by their number modulo {K} */",
            C + [f"        from += {read // M}; to += {WD // K};", "    }"])


def _wide_stream(N, Q, WD, NC, n_pass, lead_words, tail_positions, base, memory) -> list:
    """_flow_stream for words of K = 2N positions. One set of K (address, column) counters serves both words of an iteration:
    it moves on by a word after each. A counter moves along the row, into a later one, or past the end of the pass to
    its place in the next pair's window.

    "parity": the memory of a pixel is its address modulo K. Along a row neighbours are in different memories, and across its
    end too, because a buffered row is Q pixels and a multiple of K long (or K divides Q, and a word never crosses the end).
    So a word reads every memory once, position 0 from memory s = its address modulo K, position i from memory s + i; the
    addresses are rotated by s on their way in and the pixels on their way out, one level of 2:1 for each bit of s. A row
    that is Q pixels and a multiple of K long gives all words of a pass the same s, so only the bits the windows have."""
    K, words = 2 * N, lead_words + n_pass * (NC // (2 * N)) + tail_positions // 2
    start = NC - K * lead_words + 2 * K             # the position its counters start at: that of the third word
    more, along = divmod(K, Q)                      # a word's step: so many rows, and so far along one
    turns = 0                                       # the bits of s that are ever set
    for b in base:
        turns |= b % K if (WD - Q) % K == 0 else K - 1
    bits = [b for b in range(K.bit_length() - 1) if turns >> b & 1]
    # the counters are as wide as they need: their adders come one after the other in the two halves of an iteration
    sizes = {"at_t": max(base) + (NC // Q + 1) * WD, "place_t": max(NC, 2 * K), "column_t": 2 * Q}

    def rotate(names, to, up) -> list:
        """to(level, i) = names[i + s] (up) or names[i - s]"""
        C = []
        for b in bits:
            step = (1 << b) * (1 if up else -1)
            C.append("          " + " ".join(f"{to(b, i)} = s & {1 << b} ? {names[(i + step) % K]} : {names[i]};" for i in range(K)))
            names = [to(b, i).split()[-1] for i in range(K)]
        return C, names

    def read(word) -> list:
        def keep(names):
            return "          " + f"O{word} = " + " | ".join(f"((obeat_t){p} << {512 * i})" if i else f"(obeat_t){p}" for i, p in enumerate(names)) + "; }"
        if memory != "parity":
            return ["        { " + " ".join(f"beat_t p{i} = buf{i}[x{i}];" for i in range(K)), keep([f"p{i}" for i in range(K)])]
        at, places = rotate([f"x{i}" for i in range(K)], lambda b, i: f"at_t a{b}_{i}", False)
        out, pixels = rotate([f"e{i}" for i in range(K)], lambda b, i: f"beat_t p{i}" if b == bits[-1] else f"beat_t t{b}_{i}", True)
        return ["        { " + (f"int s = x0 & {turns};" if bits else "/* every word starts in the first memory */")] + at \
            + ["          " + " ".join(f"beat_t e{i} = bank{i}[{places[i]} >> {K.bit_length() - 1}];" for i in range(K))] + out + [keep(pixels)]

    def walk(word) -> list:         # both sides of every choice are computed first: the compiler makes no branch then
        C = [f"        w = n == {NC - K}; n = w ? (place_t)0 : (place_t)(n + {K});"]
        for i in range(K):
            row, q = divmod(i, Q)
            C.append(f"        {{ int c = q{i} >= {Q - along}; at_t on = x{i} + (at_t)(c ? {(more + 1) * WD + along - Q} : {more * WD + along}), next = nx + (at_t){row * WD + q}; "
                     f"column_t qn = q{i} + (column_t)(c ? {along - Q} : {along}); x{i} = w ? next : on; q{i} = w ? (column_t){q} : qn; }}")
        return C + [f"        w{word} = w;"]

    at = [divmod(start + i, Q) for i in range(K)]
    C = ["    " + " ".join(f"typedef unsigned _BitInt({most.bit_length()}) {name};" for name, most in sizes.items()),
         "    obeat_t O0, O1;   /* the two words of an iteration */",
         "    " + " ".join(f"at_t x{i} = {base[0] + p * WD + q}; column_t q{i} = {q};" for i, (p, q) in enumerate(at)),
         f"    place_t n = {start}; at_t nx = {base[0]}; int j = 0, w, w0, w1;   /* n: position of the word's first in its pass */",
         "    #pragma GCC nounroll",
         f"    for (int t = 0; t < {words // 2}; t++) {{   /* push the 2 words read before, read the next 2 */"]
    C += [f"        o[t * 2 + {k}] = O{k};" for k in range(2)]
    C += read(0) + walk(0) + read(1) + walk(1)
    return C + ["        nx = BASE[j]; w = w0 | w1; j = !w ? j : j == NPG - 1 ? 0 : j + 1;", "    }"]
