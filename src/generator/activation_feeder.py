"""The activation feeder: one per row group. It loads the group's input channels into on-chip memory once
and streams, for every pass, the input window of the pass's (chunk, r, s) pair, two positions a word.

A chunk is 16 input channels: one 512-bit word a pixel. The feeder holds every chunk its pairs name, in slots
in order of first appearance: buf[slot * H * WD + h * WD + w]. The raw beat b comes from AXI master b % masters
at index b / masters, so loading is a plain copy.

The C depends only on the pairs as (slot, r, s): groups that differ only in which chunks fill the slots share
one module. Three forms of the stream:
  grid     output rows of Q positions (Q even), K positions an iteration
  linear   the P x Q positions in one row-major sequence, two a word across the ends of rows
  flow     linear, for the compute group that takes one word per iteration: a dummy pass, the stream and the
           tail in one loop, two pairs of positions an iteration
In the first two, `every tap of every chunk in order` becomes a loop nest over (chunk, r, s); any other list of
pairs becomes a table of window offsets.
"""


def local_pairs(pairs) -> list:
    """The pairs as (buffer slot, r, s)."""
    slot = {c: i for i, c in enumerate(dict.fromkeys(c for c, _, _ in pairs))}
    return [(slot[c], r, s) for c, r, s in pairs]


def c_code(*, P, Q, R, S, n_mb, K, tail_positions, masters, line, pairs, linear_positions=0, flow=False, line_count=4,
           memory="unaligned") -> str:
    """The C of the feeder. n_mb: times the stream is replayed (groups of output channels); K: positions an
    iteration; tail_positions: dummy positions after the stream; line: beats of the loader's cache line (1: none), of which
    every port has line_count; memory: how the flow's feeder keeps the pixels it reads two at a time (see _flow_stream)."""
    NC, M = linear_positions, masters
    rows = -(-NC // Q) if NC else P                 # output rows the stream touches
    H, WD = rows + R - 1, Q + S - 1
    NRAW = H * WD                                   # pixels of a chunk
    local = local_pairs(pairs)
    slots, n_pairs = max(sl for sl, _, _ in local) + 1, len(local)
    words = -(-(slots * NRAW) // M) * M             # raw beats loaded: whole rounds of the masters
    n_pass = n_mb * n_pairs
    base = [sl * NRAW + r * WD + s for sl, r, s in local]
    ports = [x for m in range(M) for x in
             ([f"#pragma HLS interface port = d{m} mode = m_axi offset = direct bundle = gmem{m}"]
              + ([f"#pragma HLS cache bundle = gmem{m} line_count={line_count} line_size={line} bus_size = 512 ways = 1"]
                 if line > 1 else []))] + ["#pragma HLS interface port = o mode = fifo depth = 32"]
    # a type of 8-byte alignment gets memories made for unaligned words: twice the block RAM, and shifters on every read
    aligned = " __attribute__((aligned(64)))" if memory != "unaligned" else ""
    types = [f"typedef unsigned _BitInt(512) beat_t{aligned};", "typedef unsigned _BitInt(1024) obeat_t;"]
    masters_c = ", ".join(f"beat_t *d{m}" for m in range(M))

    def load(copies):
        return ["    #pragma GCC nounroll", f"    for (int k = 0; k < NRAW / {M}; k++) {{"] \
            + [f"        beat_t r{m} = d{m}[k];" for m in range(M)] \
            + ["        " + " ".join(f"{b}[k * {M} + {m}] = r{m};" for b in copies) for m in range(M)] + ["    }"]

    if flow:
        head = [f"/* afeed_flow: {slots} channel chunk slot{'s' if slots > 1 else ''}, {slots} x {H}x{WD} pixels in one 512-bit BRAM array.",
                f"   {words} raw beats over {M} masters, then 1 dummy pass, {n_pass} passes ({n_mb} M-groups x {n_pairs} (chunk, tap) pairs)",
                f"   of {NC} linear positions and {tail_positions // 2} words more, two pairs an iteration. */",
                f"#define NRAW {words}", f"#define NPG {n_pairs}"] + types + ports + [
                "/* pass j of an M-group: the window of pair j = (slot, r, s) starts at buf[BASE[j]] */",
                "static const int BASE[NPG] = {" + ", ".join(map(str, base)) + "};",
                f"void top_level({masters_c}, obeat_t *restrict o)", "{",
                "    static beat_t buf[NRAW], buf2[NRAW];   /* two copies: the even and the odd position of a pair */"
                if memory != "parity" else
                "    static beat_t even[(NRAW + 1) / 2], odd[(NRAW + 1) / 2];   /* the pixels of even and of odd address */"]
        fill = load(("buf", "buf2")) if memory != "parity" else _fill_by_parity(M)
        return "\n".join(head + fill + _flow_stream(Q, WD, NC, n_pass, tail_positions, base, memory) + ["}"]) + "\n"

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


def _fill_by_parity(M) -> list:
    """Load the raw beats, an even number an iteration: the pixels of even address into one memory, the others into the
    other."""
    n = max(M, 2)
    return ["    #pragma GCC nounroll", f"    for (int k = 0; k < NRAW / {n}; k++) {{"] \
        + [f"        beat_t r{m} = d{m % M}[k * {n // M} + {m // M}];" for m in range(n)] \
        + [f"        {('even', 'odd')[m % 2]}[k * {n // 2} + {m // 2}] = r{m};" for m in range(n)] + ["    }"] \
        + (["#if NRAW % 2", "    even[NRAW / 2] = d0[NRAW - 1];", "#endif"] if M == 1 else [])


def _flow_stream(Q, WD, NC, n_pass, tail_positions, base, memory) -> list:
    """The dummy pass, the stream and the tail in one loop. An iteration pushes the two pairs the iteration before
    read and reads the next two. Four (address, column) counters walk the row-major positions four at a time and
    step over a pass's end into the next pair's window.

    A memory gives one pixel a cycle and a pair needs two. "copies" (and "unaligned", the same with a type that doesn't
    state its alignment): two memories, each with every pixel. "parity": one address of a pair is even and the other odd, as
    they differ by 1 in a row and by S across its end, so each memory holds half of them, and the two are swapped. It can't
    serve a pair across the end of a row when S is even (Q odd)."""
    words = (n_pass + 1) * (NC // 2) + tail_positions // 2

    def walk(k):
        """position k of an iteration's four moves on by four positions: along the row, into the next one, or
        past the end of the pass into the next window"""
        return (f"        w = n >= {NC - 4 - k}; c = q{k} >= {Q - 4}; "
                f"x{k} = w ? nx + (n - {NC - 4 - k}) : x{k} + (c ? {4 + WD - Q} : 4); "
                f"q{k} = w ? n - {NC - 4 - k} : c ? q{k} - {Q - 4} : q{k} + 4;")

    at = [divmod(4 + k, Q) for k in range(4)]       # the dummy pass starts at its third word
    return ["    beat_t r0, r1, r2, r3;",
            "    " + " ".join(f"int x{k} = {base[0] + p * WD + q}, q{k} = {q};" for k, (p, q) in enumerate(at)),
            f"    int n = 4, j = 0, nx = {base[0]}, w, c;   /* n: position of the iteration's first in its pass */",
            "    #pragma GCC nounroll",
            f"    for (int t = 0; t < {words // 2}; t++) {{   /* push the 2 pairs read before, read the next 2 */"] \
        + [f"        o[t * 2 + {k}] = (obeat_t)r{2 * k} | ((obeat_t)r{2 * k + 1} << 512);" for k in range(2)] \
        + (["        r0 = buf[x0]; r1 = buf2[x1]; r2 = buf[x2]; r3 = buf2[x3];"] if memory != "parity" else [
            f"        {{ int s = x{a} & 1; beat_t e = even[(s ? x{b} : x{a}) >> 1], d = odd[(s ? x{a} : x{b}) >> 1]; "
            f"r{a} = s ? d : e; r{b} = s ? e : d; }}" for a, b in ((0, 1), (2, 3))]) + [walk(k) for k in range(4)] \
        + [f"        w = n >= {NC - 4}; n = w ? n - {NC - 4} : n + 4;",
           "        nx = BASE[j]; j = !w ? j : j == NPG - 1 ? 0 : j + 1;", "    }"]
