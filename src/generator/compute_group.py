"""The compute group: one row group of 16 lanes x `cols` columns, the design's multipliers and adder trees.

A lane multiplies one input channel of the pass's chunk; a column adds the 16 products of its output channel in a
balanced tree. An iteration of the inner loop takes one 1024-bit word: two positions. Each of them starts its
multiplies and moves every position still in flight up one tree level, on registers carried from the iteration
before. All these operations are independent, so Bambu gives each its own unit (the two positions of an iteration
share it) and no operand needs a multiplexer. The sum of a position leaves the tree four positions later.

The positions of a pass form blocks of W. A block's sums leave on the column's port as one beat of 32 x W bits, or
as several words of `link_bits` bits, lowest position first. The sums of a block are complete during the next one,
so the first beat holds zeros and one more block runs at the end: the drain skips the first beat.

Control (how the loop is written decides how many cycles Bambu's controller spends outside the iterations):
  nested  loops over passes, blocks and pairs: W + 3 cycles a block
  nd      the inner loop leaves once a block, to the one place that writes the beat: W + 1 cycles a block
  flow    W = 2: every iteration writes its pair of sums and reads one weight word, and nothing else ever takes a
          state: 1 cycle a position. The weights of a pass arrive during the pass before (weight_feeder.py's pacer),
          so a dummy pass comes first. The loop's only exit is a zero weight word after the last pair: with a plain
          return the compiler splits the iteration.
Positions on the columns (flow only): `col_positions` = N columns compute each output channel. An activation word holds N
pairs, and column m * N + n takes pair n for channel m. The N columns of a channel read one register of weights.
Chain (nd only): the group also reads the running sums of the groups before it, one beat a block on ci<c>, and adds
them at the root of its tree, two positions later than without; so the beat leaves one pair later. The place that
writes a beat also pops the next one of the chain, except after the last block.

Facts about Bambu 2024.10 this C depends on (each was found by a wrong or slow simulation):
  * two pops of one port in one block can be swapped. The chained group's weight port is therefore volatile, and a
    chain beat is never split into words.
  * the flow ports must be plain and restrict, with the pushes before the pops: anything else costs a third state.
"""
LANES = 16


def c_code(*, cols, n_pos, n_pass, W, link_bits, control, flush_pairs=0, chain=False, col_positions=1) -> str:
    """The C of the group. cols: output channels on the columns, each on col_positions of them; n_pos: positions a column
    computes in a pass; link_bits: bits of one word to the drains (32 x W: one beat a
    block); flush_pairs (flow): pairs run after the last one, which empty the drain's pipeline."""
    flow, nested = control == "flow", control == "nested"
    beat_bits, ports_out = 32 * W, cols * col_positions
    words = beat_bits // link_bits                   # words a block leaves in
    out_t = "lbeat_t" if words > 1 else "cbeat_t"
    C = ["/* grp stage, one position per inner iteration, tree pipelined across iterations. */",
         f"#define N {n_pos}", f"#define NPASS {n_pass}", f"#define NB {n_pos // W}",
         "typedef unsigned _BitInt(512) beat_t;", f"typedef unsigned _BitInt({beat_bits}) cbeat_t;",
         f"typedef unsigned _BitInt({1024 * col_positions}) aword_t;"] \
        + ([f"typedef unsigned _BitInt({link_bits}) lbeat_t;"] if words > 1 else []) \
        + ["", f"#pragma HLS interface port = w mode = fifo depth = {32 if flow else 8}",
           "#pragma HLS interface port = a mode = fifo depth = 32"]
    C += [f"#pragma HLS interface port = o{c} mode = fifo depth = 32" for c in range(ports_out)]
    C += [f"#pragma HLS interface port = ci{c} mode = fifo depth = 32" for c in range(cols) if chain]
    ports = ["beat_t *restrict w", "aword_t *restrict a"] if flow else \
        ["volatile beat_t *w" if chain else "beat_t *w", "volatile aword_t *a"]
    ports += [f"{out_t} *{'restrict ' if flow else ''}o{c}" for c in range(ports_out)]
    ports += [f"{out_t} *ci{c}" for c in range(cols) if chain]
    C += ["void top_level(" + ", ".join(ports) + ")", "{", "    union { float f; unsigned u; } q;"]
    C += _registers(cols, W, control, chain, col_positions)
    if chain:
        C.append(_pop_chain(cols, "    ", ""))       # the previous group's leading beat: zeros
    C.append("    aword_t nw = a[0];   /* prologue: first word (positions 0, 1) */")
    pair = _step(cols, W, control, chain, 0, col_positions) + _step(cols, W, control, chain, 1, col_positions)
    if nested:
        C += _nested(cols, W, words, pair)
    elif flow:
        C += _flow(cols, n_pos // 2, n_pass, flush_pairs, pair, col_positions)
    else:
        C += _nd(cols, W, words, chain, pair)
    return "\n".join(C) + "\n"


def _registers(cols, W, control, chain, N) -> list:
    """The registers carried from iteration to iteration: the products P, the tree levels A, B, C, a delay line D
    (nested) and the block's sums S; then the weights."""
    C = []
    for c in range(cols * N):
        C.append("    " + " ".join(f"float P{c}_{i} = 0;" for i in range(LANES)))
        C.append("    " + " ".join([f"float A{c}_{k} = 0;" for k in range(8)] + [f"float B{c}_{k} = 0;" for k in range(4)]
                                   + [f"float C{c}_{k} = 0;" for k in range(2)]) + " "
                 + (" ".join(f"float D{c}_{t} = 0;" for t in range(W - 4)) + " " if control == "nested" else "")
                 + " ".join(f"unsigned S{c}_{t} = 0;" for t in range(W)))
    for c in range(cols):
        C.append("    " + " ".join(f"float W{c}_{i}{' = 0' * (control == 'flow')};" for i in range(LANES))
                 + (f" beat_t SH{c};   /* the pass's weights, the next pass's */" if control == "flow" else ""))
    return C + [f"    float E1{c} = 0, E2{c} = 0; cbeat_t XB{c};" for c in range(cols) if chain]


def _shift(bits) -> str:
    return "" if bits == 0 else f" >> {bits}"


def _step(cols, W, control, chain, half, N) -> list:
    """One position of every column (half 0: the even one of its pair, 1: the odd): its products, and one level up for every
    sum in flight."""
    x, I = "ab"[half], " " * 16
    words = [f"(beat_t)(aw >> {512 * k})" if k else "(beat_t)aw" for k in range(half, 2 * N, 2)]     # of each pair of the word
    y = [f"y{x}" + f"{n}_" * (N > 1) for n in range(N)]
    C = [f"{I}q.u = (unsigned)({word}{_shift(32 * i)}); float {y[n]}{i} = q.f;" for n, word in enumerate(words) for i in range(LANES)]
    for c in range(cols * N):
        C.append(f"{I}float s3{c}{x} = C{c}_0 + C{c}_1;")
        C += [f"{I}float nC{c}_{k}{x} = B{c}_{2 * k} + B{c}_{2 * k + 1};" for k in range(2)]
        C += [f"{I}float nB{c}_{k}{x} = A{c}_{2 * k} + A{c}_{2 * k + 1};" for k in range(4)]
        C += [f"{I}float nA{c}_{k}{x} = P{c}_{2 * k} + P{c}_{2 * k + 1};" for k in range(8)]
        C += [f"{I}float nP{c}_{i}{x} = {y[c % N]}{i} * W{c // N}_{i};" for i in range(LANES)]
        C += _store_sum(c, W, control, chain, half, x, I)
        C += [f"{I}C{c}_{k} = nC{c}_{k}{x};" for k in range(2)]
        C += [f"{I}B{c}_{k} = nB{c}_{k}{x};" for k in range(4)]
        C += [f"{I}A{c}_{k} = nA{c}_{k}{x};" for k in range(8)]
        C += [f"{I}P{c}_{i} = nP{c}_{i}{x};" for i in range(LANES)]
    return C


def _store_sum(c, W, control, chain, half, x, I) -> list:
    """The sum leaving the tree -> its slot of the block."""
    if control == "flow":
        return [f"{I}q.f = s3{c}{x}; S{c}_{half} = q.u;"]
    if control == "nested":         # shift registers: the sum comes out W positions after its multiply
        n = W - 4
        return [I + " ".join(f"S{c}_{t} = S{c}_{t + 1};" for t in range(W - 1)) + f" q.f = D{c}_{n - 1}; S{c}_{W - 1} = q.u;",
                I + " ".join(f"D{c}_{t} = D{c}_{t - 1};" for t in range(n - 1, 0, -1)) + f" D{c}_0 = s3{c}{x};"]
    delay = 6 if chain else 4       # positions from a multiply to its slot, written in the pair that brings the sum
    slots = range(half, W, 2)
    when = {t: ((t + delay - half) % W) // 2 for t in slots}
    keep = [f"{I}S{c}_{t} = (jj == {when[t]}) ? q.u : S{c}_{t};" for t in slots]
    if not chain:
        return [f"{I}q.f = s3{c}{x};"] + keep
    before = _chain_slot(c, slots[-1])
    for t in reversed(slots[:-1]):
        before = f"(jj == {when[t]}) ? {_chain_slot(c, t)} : ({before})"
    return [f"{I}q.f = E2{c} + ({before});"] + keep + [f"{I}E2{c} = E1{c}; E1{c} = s3{c}{x};"]


def _chain_slot(c, t) -> str:
    """slot t of column c's chain beat, as a float"""
    return f"((union {{ unsigned u; float f; }}){{ .u = (unsigned)(XB{c}{_shift(32 * t)}) }}).f"


def _pop_chain(cols, indent, index) -> str:
    return indent + " ".join(f"XB{c} = ci{c}[{index}0];" for c in range(cols))


def _load_weights(cols, indent, index) -> list:
    """One pass's weights: a beat a column."""
    C = []
    for c in range(cols):
        C.append(f"{indent}{{ beat_t wb = w[{index}{c}];")
        C += [f"{indent}  q.u = (unsigned)(wb{_shift(32 * i)}); W{c}_{i} = q.f;" for i in range(LANES)]
        C.append(f"{indent}}}")
    return C


def _pack(c, slots, t) -> str:
    """the block's sums `slots` of column c in one word of type t, the first in the low bits"""
    return " | ".join([f"({t})S{c}_{slots[0]}"] + [f"(({t})S{c}_{s} << {32 * k})" for k, s in enumerate(slots[1:], 1)])


NEXT_WORD = "                aword_t aw = nw; nw = a[0];   /* 2 positions per word; read the next word */"


def _nested(cols, W, words, pair) -> list:
    C = ["    #pragma GCC nounroll", "    for (int ps = 0; ps < NPASS; ps++) {"] \
        + _load_weights(cols, "        ", f"ps * {cols} + ") \
        + ["        #pragma GCC nounroll", "        for (int blk = 0; blk < NB + (ps == NPASS - 1); blk++) {",
           "            #pragma GCC nounroll", f"            for (int j = 0; j < {W // 2}; j++) {{", NEXT_WORD] \
        + pair + ["            }"]
    if words == 1:
        C += [f"            o{c}[ps * NB + blk] = {_pack(c, range(W), 'cbeat_t')};" for c in range(cols)]
    else:
        n = W // words
        C += [f"            o{c}[(ps * NB + blk) * {words} + {k}] = {_pack(c, range(k * n, k * n + n), 'lbeat_t')};"
              for k in range(words) for c in range(cols)]
    return C + ["        }", "    }", "}"]


def _nd(cols, W, words, chain, pair) -> list:
    n = W // words
    stores = " ".join(f"o{c}[ob] = {_pack(c, range(W), 'cbeat_t')};" for c in range(cols)) if words == 1 else \
        " ".join(f"o{c}[ob * {words} + {k}] = {_pack(c, range(k * n, k * n + n), 'lbeat_t')};"
                 for k in range(words) for c in range(cols))
    C = ["    int jj = 0, k = 0, ps = 0, ob = 0;   /* pair of the block, pair of the pass, pass, beats written */"] \
        + _load_weights(cols, "    ", "") \
        + ["    #pragma GCC nounroll", "    for (;;) {   /* from pair 2 of a block to pair 1 of the next (or a pass end) */",
           "        #pragma GCC nounroll", "        for (;;) {   /* a pair of positions */", NEXT_WORD] + pair \
        + [f"                int wr = jj == {2 if chain else 1}, lq = k == (NB + (ps == NPASS - 1)) * {W // 2} - 1;"] \
        + (["                int wz = wr & (ob == NPASS * NB);"] if chain else []) \
        + [f"                k = lq ? 0 : k + 1; jj = (jj == {W // 2 - 1}) ? 0 : jj + 1; ob += wr; ps += lq;"] \
        + (["                if (wz) goto wlast;"] if chain else []) \
        + ["                if (wr) goto wblk;", "                if (lq) goto pend;", "            }"]
    C += ["          wblk: " + stores + " continue;"] if not chain else \
        ["          wblk: " + stores, _pop_chain(cols, "            ", f"ob * {words} + "), "            continue;",
         "          wlast: " + stores + " continue;"]
    return C + ["          pend: if (ps == NPASS) break;"] + _load_weights(cols, "            ", f"ps * {cols} + ") \
        + ["        }", "}"]


def _flow(cols, pairs, n_pass, flush_pairs, pair, N) -> list:
    C = [f"    int k = 0, gp = 0; unsigned tot = {(n_pass + 1) * pairs + 2 + flush_pairs};   /* pair of the pass, pairs run, the last pair */",
         "    #pragma GCC nounroll", "    for (;;) {",
         "        #pragma GCC nounroll", "        for (;;) {   /* a pair of positions */"]
    C += [f"                o{c}[gp] = (cbeat_t)S{c}_0 | ((cbeat_t)S{c}_1 << 32);" for c in range(cols * N)]
    C += [f"                aword_t aw = nw; nw = a[gp + 1];   /* {2 * N} positions per word; read the next word */",
          "                beat_t wn = w[gp];        /* one weight word a pair: column k's of the next pass */"] + pair
    C += [f"                int lq = k == {pairs - 1}, wz = gp == tot;", "                int lz = lq & ~(unsigned)wn;   /* the word of a pass's last pair is zero: the weights change after it is read */"]
    for c in range(cols):       # each weight in a register of its own: Bambu copies what it takes out of a wide one
        C.append("                " + " ".join(f"q.u = (unsigned)(SH{c}{_shift(32 * i)}); W{c}_{i} = lz ? q.f : W{c}_{i};" for i in range(LANES)))
        C.append(f"                SH{c} = (k == {c}) ? wn : SH{c};")
    return C + ["                k = lq ? 0 : k + 1; gp++;", "                if (wz) break;", "            }",
                "        beat_t z = w[gp]; tot = (unsigned)z; if (tot == 0) break;   /* wpace's last word: zero */",
                "        }", "}"]
