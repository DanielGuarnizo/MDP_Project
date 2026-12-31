"""The drain: one per column. It adds the partial sums of the row groups, accumulates the passes of a group of
output channels, and writes that group's outputs, 16 positions a beat.

The order of the additions is the accumulation order of the design, which the golden output reproduces bit for bit
(layer_data.py): a balanced pairwise tree over the inputs in group order, an odd one at the end of a level carried
up; then the passes in pass order, the first one initialising.

Three bodies:
  shipped  one input beat an iteration, the accumulator in 8-position words
  lean     `per_iteration` positions of the beat an iteration, the tree pipelined across the iterations (as in
           compute_group.py), so that every addition has its own unit and no operand needs a multiplexer
  flow     as lean, fed by the flow compute group: one two-position word from every input in every iteration
With `stream_last` the last pass writes its outputs as it computes them; without it they are written from the
accumulator after the pass. The groups' first `skip_beats` beats carry no data and are discarded.

Facts about Bambu 2024.10 this C depends on (each was found by a wrong simulation):
  * it deletes a pop whose value is unused, so the discarded beats feed a test that is never true.
  * it fuses two neighbouring loops of equal length, which interleaves their pops: with two passes and stream_last
    the last pass stays inside the loop over the passes.
  * it has no unit for a wide funnel shift and miscompiles a narrow cast of a wide shift: words are moved between
    whole registers, and the slices of a beat are taken 32 bits at a time.
  * it reads zeros from a beat that is taken apart and put together again with nothing in between, when the parts are
    wider than 64 bits: the compiler turns the copy into masks that Bambu cuts to 64 bits. With one input the first
    pass is such a copy, so there it is an addition too (`copies` in _shipped).
"""


from generator import fused_sum

FUSED_WORD = 2 * (fused_sum.SIZE + fused_sum.POWER)     # bits of a pair's two sums and their powers


def tree(xs) -> str:
    """The balanced pairwise tree over the expressions xs."""
    while len(xs) > 1:
        xs = [f"({xs[i]} + {xs[i + 1]})" for i in range(0, len(xs) - 1, 2)] + ([xs[-1]] if len(xs) % 2 else [])
    return xs[0]


def tree_levels(n) -> list:
    """The same tree by level: pairs (i, j) of the previous level's nodes, or (i,) carried up. One input still has a
    level: the stage in which its word waits for the accumulator's read."""
    levels = []
    while n > 1:
        levels.append([(i, i + 1) for i in range(0, n - 1, 2)] + ([(n - 1,)] if n % 2 else []))
        n = len(levels[-1])
    return levels or [[(0,)]]


def c_code(*, body, **p) -> str:
    return "\n".join({"shipped": _shipped, "lean": _lean, "flow": _flow}[body](**p)) + "\n"


def _shift(bits, op=">>") -> str:
    return "" if bits == 0 else f" {op} {bits}"


def _ports(inputs) -> list:
    return [f"#pragma HLS interface port = s{i} mode = fifo depth = 32" for i in range(inputs)] \
        + ["#pragma HLS interface port = sout mode = fifo depth = 32"]


def _skip(inputs, beats, never) -> list:
    """Pop and discard the first beats of every input. `never` is the statement of the test that keeps the pops."""
    C = []
    for k in range(beats):
        C += [f"    ib_t dump{i}_{k} = s{i}[{k}];" for i in range(inputs)]
        C.append("    if ((" + " | ".join(f"(unsigned)dump{i}_{k}" for i in range(inputs)) + f") == 1u) {never}")
    return C


def _shipped(*, n_pos, passes, n_mb, inputs, W, acc_word, skip_beats, stream_last, partial) -> list:
    """partial: linear positions, whose last output beat may be incomplete (its other positions are zeros)."""
    beats, out_beats = n_pos // W, -(-n_pos // 16)
    words = W // acc_word                           # accumulator words of an input beat
    bits = 32 * acc_word
    acc_t = f"unsigned _BitInt({bits})"
    size = f"{max(beats * words, out_beats * 16 // acc_word)}" if partial else f"NB * {words}"
    # out_beats writes in one iteration must stay in order
    out = "volatile obeat_t *sout" if partial and stream_last else "obeat_t *sout"
    copies = inputs == 1 and words > 1 and bits > 64
    # with one pass and stream_last nothing reads the accumulator, so only a push keeps the test alive
    never = "sout[NMB * NBO] = 0;" if stream_last and passes == 1 else "acc_w[0] = 0;"
    C = [f"/* drain{inputs}: one column, {inputs} row-group inputs, {W} positions per input beat,",
         f"   {passes} chunks x {n_mb} M-groups, {n_pos} positions. */",
         f"#define NPOS {n_pos}", f"#define NCHUNK {passes}", f"#define NMB {n_mb}", f"#define W {W}",
         f"#define NB {beats}", f"#define NBO {out_beats}",
         f"typedef unsigned _BitInt({32 * W}) ib_t;", "typedef unsigned _BitInt(512) obeat_t;"] + _ports(inputs)
    C += ["void top_level(" + ", ".join([f"ib_t *s{i}" for i in range(inputs)] + [out]) + ")", "{",
          f"    static {acc_t} acc_w[{size}];"] + _skip(inputs, skip_beats, never) \
        + ["    for (int mb = 0; mb < NMB; mb++) {"]

    def add(first, store):
        """one beat: the tree of every position, added to the accumulator (first: initialising it)"""
        # -0.0 + v is v, bit for bit. The test on the discarded beat, always true, keeps the compiler from seeing it
        negative_zero = first and copies
        B = ["int start = (unsigned)dump0_0 != 1u;"] if negative_zero else []
        first = first and not copies
        for h in range(words):
            B += [] if first else [f"{acc_t} old{h} = acc_w[k * {words} + {h}];"]
            B.append(f"{acc_t} nw{h} = 0;")
        for j in range(W):
            B += [f"c.u = (unsigned)(b{i}{_shift(32 * j)}); float x{i}_{j} = c.f;" for i in range(inputs)]
            B.append(f"float v{j} = {tree([f'x{i}_{j}' for i in range(inputs)])};")
            h, at = j // acc_word, 32 * (j % acc_word)
            if not first:
                old = f"(unsigned)(old{h}{_shift(at)})"
                B.append(f"c.u = {f'start ? 0x80000000u : {old}' if negative_zero else old}; float o{j} = c.f;")
            B.append(f"c.f = {'' if first else f'o{j} + '}v{j}; nw{h} |= (({acc_t})c.u){_shift(at, '<<')};")
        return B + [f"acc_w[k * {words} + {h}] = nw{h};" for h in range(words) if store]

    def write():
        """the accumulated words of the last pass -> its output beat, or (partial) all the beats of the pass"""
        if not partial:
            return ["obeat_t ob = (obeat_t)nw0" + "".join(f" | ((obeat_t)nw{h} << {bits * h})" for h in range(1, words)) + ";",
                    "sout[mb * NBO + k] = ob;"]
        per = 16 // acc_word
        B = []
        for t in range(out_beats):
            hs = [h for h in range(t * per, t * per + per) if h < words]
            B.append(f"sout[mb * NBO + {t}] = (obeat_t)nw{hs[0]}"
                     + "".join(f" | ((obeat_t)nw{h} << {bits * (h - hs[0])})" for h in hs[1:]) + ";")
        return B

    def loop(indent, pass_, statements):
        """one pass over the input beats"""
        I = indent + "    "
        return [f"{indent}#pragma GCC unroll 1", f"{indent}for (int k = 0; k < NB; k++) {{",
                f"{I}int ix = (mb * NCHUNK + {pass_}) * NB + k + {skip_beats};"] \
            + [f"{I}ib_t b{i} = s{i}[ix];" for i in range(inputs)] \
            + [f"{I}union {{ float f; unsigned u; }} c;"] + [I + s for s in statements] + [f"{indent}}}"]

    last_inside = stream_last and passes == 2
    C += ["        #pragma GCC nounroll"] if last_inside else []
    C += [f"        for (int ps = 0; ps < NCHUNK{' - 1' if stream_last and not last_inside else ''}; ps++) {{",
          "            if (ps == 0) {"] + loop(" " * 12, "ps", add(True, True)) + ["            } else {"]
    C += loop(" " * 12, "ps", add(False, False) + write() if last_inside else add(False, True))
    C += ["            }", "        }"]
    if stream_last and not last_inside:
        C += loop(" " * 8, "NCHUNK - 1", add(passes == 1, False) + write())
    if not stream_last:
        per = 16 // acc_word
        C += ["        #pragma GCC nounroll", "        for (int k = 0; k < NBO; k++) {",
              "            obeat_t ob = 0;", "            union { float f; unsigned u; } c;"]
        C += [f"            ob |= ((obeat_t)acc_w[k * {per} + {i}]){_shift(bits * i, '<<')};" for i in range(per)]
        C += ["            sout[mb * NBO + k] = ob;", "        }"]
    return C + ["    }", "}"]


def _step(levels, lanes) -> list:
    """Every stage of the pipelined tree moves on: level l adds what level l - 1 left the iteration before (level 1:
    the new positions y); the accumulate adds the finished sum R to the pass's running sum O."""
    C = []
    for l, level in enumerate(levels, 1):
        for t in range(lanes):
            node = (lambda q: f"y{q}_{t}") if l == 1 else (lambda q: f"R{l - 1}_{t}_{q}")   # noqa: B023
            C += [f"float N{l}_{t}_{i} = " + " + ".join(node(q) for q in nodes) + ";" for i, nodes in enumerate(level)]
    return C + [f"c.f = O{t} + R{len(levels)}_{t}_0; unsigned u{t} = c.u;" for t in range(lanes)]


def _tree_registers(levels, lanes, first) -> list:
    """`first` = 'float R = 0' declares them, 'R = N' loads them, one line a level"""
    return [" ".join(first.format(f"{l}_{t}_{i}") for t in range(lanes) for i in range(len(level)))
            for l, level in enumerate(levels, 1)]


def _read_ahead(first_pass, lanes) -> list:
    """The accumulator word read one stage ahead. The first pass adds to -0.0, the identity of the addition, so the
    accumulator is never cleared."""
    return [f"c.u = {first_pass} ? 0x80000000u : (unsigned)(rd{_shift(32 * t)}); O{t} = c.f;" for t in range(lanes)]


def _delay(name, value, n) -> str:
    """the shift register name1..name<n>, fed with value"""
    return "".join(f" {name}{o} = {name}{o - 1};" for o in range(n, 1, -1)) + (f" {name}1 = {value};" if n else "")


def _lean(*, n_pos, passes, n_mb, inputs, W, skip_beats, stream_last, per_iteration, late_store, slice_by) -> list:
    """late_store: store the accumulated word one iteration later, from registers, so that no addition has to finish
    in the iteration that stores it. slice_by: an iteration takes its positions from the low end of the held beats,
    which shift down ('shift'), or selects them ('select')."""
    P = per_iteration
    slices, bits, out_words = W // P, 32 * P, 16 // P
    levels = tree_levels(inputs)
    LV = len(levels)
    pass_words = n_pos // P                         # accumulator words (entries) a pass
    entries = passes * pass_words                   # a group of output channels
    out_beats = -(-n_pos // 16)
    dummy = out_beats * out_words                   # the word that empty pipeline stages address: never written out
    stages = LV + 1 if late_store else LV           # the stage whose key addresses the store
    end = entries + LV - (0 if stream_last or late_store else 1)        # the last iteration of the group
    C = [f"/* drain{inputs} (lean): one column, {inputs} row-group inputs, {W} positions per input beat,",
         f"   {P} positions an iteration, tree of {LV} stages pipelined across iterations,",
         f"   {passes} chunks x {n_mb} M-groups, {n_pos} positions. */",
         f"#define NPOS {n_pos}", f"#define NCHUNK {passes}", f"#define NMB {n_mb}", f"#define W {W}",
         f"#define NB {n_pos // W}", f"#define NBO {out_beats}", f"#define PP {P}",
         f"typedef unsigned _BitInt({32 * W}) ib_t;", "typedef unsigned _BitInt(512) obeat_t;",
         f"typedef unsigned _BitInt({bits}) pw_t;"] + _ports(inputs)
    C += ["void top_level(" + ", ".join([f"ib_t *s{i}" for i in range(inputs)] + ["obeat_t *sout"]) + ")", "{",
          f"    static pw_t acc[{dummy + 1}];", "    union { float f; unsigned u; } c;"]
    C += _skip(inputs, skip_beats, "sout[NMB * NBO] = 0;" if stream_last and passes == 1 else "acc[0] = 0;")
    C += ["    " + x for x in _tree_registers(levels, P, "float R{0} = 0;")]
    C.append("    " + " ".join(f"float O{t} = 0;" for t in range(P)))
    if late_store:
        C.append("    " + " ".join(f"unsigned U{t} = 0;" for t in range(P)))
    # per stage: K the word's address, F first pass, Z last pass
    C.append("    " + " ".join(f"int K{o} = {dummy};" for o in range(1, stages + 1)) + " "
             + " ".join(f"int F{o} = 1;" for o in range(1, LV)) + " "
             + (" ".join(f"int Z{o} = 0;" for o in range(1, LV + 1)) if stream_last else ""))
    if stream_last:                                 # the output beat, a shift register of words
        C.append("    " + " ".join(f"pw_t S{m} = 0;" for m in range(out_words)))
    C.append("    " + " ".join(f"ib_t b{i};" for i in range(inputs)))
    C.append(f"    int n = 0, j = 0, k = 0, ps = 0, mb = 0, ix = {skip_beats}, ob = 0, pe = 0, me = 0, wr = 0, wa = 0;")
    C += ["  top:   /* the one pop site */",
          "    " + " ".join(f"b{i} = s{i}[ix];" for i in range(inputs)) + " ix++;",
          "  loop:  /* one iteration: PP positions enter, every stage advances */", "    {"]
    B = [f"int vin = n < {entries};", f"int kin = vin ? k : {dummy}, fin = ps == 0;"]
    if stream_last:
        B.append("int zin = vin & (ps == NCHUNK - 1);")
    for i in range(inputs):
        if slice_by == "select":
            for t in range(P):
                parts = [f"(unsigned)(b{i}{_shift(bits * q + 32 * t)})" for q in range(slices)]
                pick = parts[-1]
                for q in range(slices - 2, -1, -1):
                    pick = f"(j == {q}) ? {parts[q]} : {pick}"
                B.append(f"c.u = {pick}; float y{i}_{t} = c.f;")
        else:
            B.append(f"pw_t x{i} = (pw_t)b{i};")
            B += [f"c.u = (unsigned)(x{i}{_shift(32 * t)}); float y{i}_{t} = c.f;" for t in range(P)]
    B += _step(levels, P)
    word = lambda v: " | ".join([f"(pw_t){v}0"] + [f"((pw_t){v}{t} << {32 * t})" for t in range(1, P)])   # noqa: E731
    B += [f"pw_t rd = acc[{'kin' if LV == 1 else f'K{LV - 1}'}];   /* read ahead: the entry one stage from its accumulate */",
          f"acc[K{stages}] = {word('U' if late_store else 'u')};"]
    if stream_last:                                 # the beat's index is taken here: at the write it costs a state
        B += [" ".join(f"S{m} = S{m + 1};" for m in range(out_words - 1)) + f" S{out_words - 1} = {word('u')};",
              f"wr = Z{LV} & ((K{LV} & {out_words - 1}) == {out_words - 1});" if out_words > 1 else f"wr = Z{LV};",
              "wa = ob; ob = ob + wr;"]
    B += _read_ahead("fin" if LV == 1 else f"F{LV - 1}", P)
    B += _tree_registers(levels, P, "R{0} = N{0};")
    if late_store:
        B.append(" ".join(f"U{t} = u{t};" for t in range(P)))
    if slices > 1 and slice_by == "shift":
        B.append(" ".join(f"b{i} = b{i} >> {bits};" for i in range(inputs)))
    keys = _delay("K", "kin", stages) + _delay("F", "fin", LV - 1) + (_delay("Z", "zin", LV) if stream_last else "")
    B.append(keys[1:] if stages > 1 else keys)      # the extra blank keeps the C of the earlier designs, byte for byte
    B += [f"pe = vin & (j == {slices - 1}) & (n < {entries - 1}); me = n == {end};",
          f"int kw = k == {pass_words - 1};",
          f"n = n + 1; j = (j == {slices - 1}) ? 0 : j + 1; k = kw ? 0 : k + 1; ps = ps + kw;"]
    C += ["    " + s for s in B] + ["    }"]
    C += (["    if (wr) goto wc;"] if stream_last else []) + ["    if (pe) goto top;", "    if (me) goto mend;", "    goto loop;"]
    if stream_last:
        C += ["  wc:    /* the write site: one output beat of the last pass */",
              "    sout[wa] = " + " | ".join(["(obeat_t)S0"] + [f"((obeat_t)S{m} << {bits * m})" for m in range(1, out_words)]) + ";",
              "    if (pe) goto top;", "    goto loop;"]
    C.append("  mend:  /* the M-group's last entry left the pipeline */")
    if not stream_last:
        C += ["    #pragma GCC nounroll", "    for (int q = 0; q < NBO; q++) {",
              "        sout[ob] = " + " | ".join([f"(obeat_t)acc[q * {out_words}]"] + [
                  f"((obeat_t)acc[q * {out_words} + {h}] << {bits * h})" for h in range(1, out_words)]) + ";",
              "        ob++;", "    }"]
    return C + ["    mb++;", "    if (mb == NMB) return;", "    n = 0; j = 0; k = 0; ps = 0;", "    goto top;", "}"]


FUSED_STAGES = 3               # pairs from the one that brings a position to the one that ends its sum


def _fused_registers(inputs) -> list:
    """By level: P and Q the groups' sums and, last, the one so far; L the largest of some groups' powers, X of all; W the sums at that power,
    E its exponent; T, U, V."""
    return [" ".join(f"unsigned long long P{i} = 0, Q{i} = 0, W{i} = 0;" for i in range(inputs + 1)),
            " ".join(f"unsigned L{i} = 0;" for i in range(len(fused_sum.powers(inputs)))) + " unsigned X = 0, E = 0; unsigned long long T = 0, U = 0, V = 0;"]


def _fused_step(inputs, half) -> list:
    """One position (half 0: the first of its pair, 1: the second) of all sums enters, and all in flight go one level up. Every register
    is read by one level's units only, so one can serve both positions (src/bambu/coalesce_registers.py). u<half>: the pair's results."""
    ns, x, largest = range(inputs + 1), "ab"[half], list(enumerate(fused_sum.powers(inputs)))
    power = [f"(unsigned)(x{i} >> {64 + 8 * half})" for i in ns[:-1]]
    return [f"unsigned u{half} = f_round(V); unsigned long long v{x} = f_shift(U), u{x} = f_size(T), t{x} = f_add({', '.join(f'W{i}' for i in ns)}, E);",
            f"unsigned e{x} = f_scale(X), g{x} = f_top({', '.join(f'L{i}' for i, _ in largest)}, P{inputs});",
            " ".join(f"unsigned l{i}{x} = f_largest({', '.join(power[j] for j in some)});" for i, some in largest),
            " ".join(f"unsigned long long w{i}{x} = f_align(Q{i}, X), q{i}{x} = f_keep(P{i});" for i in ns),
            " ".join(f"unsigned long long p{i}{x} = f_sum((unsigned)(x{i}{_shift(32 * half)}), {power[i]});" for i in ns[:-1])
            + f" unsigned long long p{inputs}{x} = f_before((unsigned)(rd{_shift(32 * half)}) & old);",
            f"V = v{x}; U = u{x}; T = t{x}; E = e{x}; X = g{x}; " + " ".join(f"L{i} = l{i}{x};" for i, _ in largest) + " " + " ".join(f"W{i} = w{i}{x}; Q{i} = q{i}{x}; P{i} = p{i}{x};" for i in ns)]


def _flow(*, n_pos, passes, n_mb, inputs, skip_beats, flush_words, output_bits=512, hold_input=False, fused=False, valid_bit=False,
          held_sums=0) -> list:
    """The stream: skip_beats leading words of the compute group's empty pipeline, the entries, and flush_words more,
    which empty this pipeline: they count as one more group of output channels before the real ones and one after, and
    are never written out. The accumulator is a delay line, not a memory: the entries pass by in the same order in
    every pass, so a sum is needed a fixed number of iterations after it is made, and a memory's read costs a state.
    The last beat of a group leaves once its first word reaches the bottom of the shift register, already in the next
    group, so its positions past n_pos hold sums of that group (the host drops them). output_bits: of its words; below
    512 it writes a part of a beat, which the merge puts beside those of other columns. hold_input: the accumulation's adders
    have two cycles only if their operands are stored in the state they work in. A tree's sums are; the word of a single
    input is a copy, stored a state later, unless something is computed from it: so the leading words are made zero. fused: a word
    holds the pair's two sums and their powers, and one operation adds them to the pass before's and rounds (fused_sum.py). valid_bit:
    it writes a word in every iteration, and the bit above says whether that is an output word: only those enter the FIFO
    (src/bambu/assemble.py). Without it the loop is left to write a word, which costs two cycles. In its last iteration it sends
    one word more, whatever is in it: the merge reads a word ahead (output.py). held_sums: the accumulator is a FIFO of the
    module to itself, which starts with so many words: a sum is written an iteration after it is made and read one before its
    use. Then block RAM can hold it: Bambu's own memory in block RAM costs the loop a state."""
    levels = tree_levels(inputs)
    LV = FUSED_STAGES if fused else len(levels)
    entries = n_pos // 2                            # a pass
    ahead = entries - (LV if fused else 1)          # the pairs between a sum's end and its use in the next pass
    pair_t = "pair_t" if fused or held_sums else "ib_t"
    full = output_bits // 64                        # entries of an output word
    rest = entries % full                           # of a group's last output word (0: it is full)
    short = max(skip_beats, flush_words) > (passes - 1) * entries       # the leading words, or the last ones, count up to a group's last pass
    C = [f"/* drain{inputs} (flow): one column, {inputs} row-group inputs, 2 positions a word and an iteration,",
         f"   {'one sum' if fused else 'tree'} of {LV} stages pipelined across iterations, {passes} chunks x {n_mb} M-groups, {n_pos} positions. */",
         f"#define NPOS {n_pos}", f"#define NCHUNK {passes}", f"#define NMB {n_mb}", f"#define NBO {-(-entries // full)}",
         *([f"typedef unsigned _BitInt({FUSED_WORD}) ib_t;"] if fused else ["typedef unsigned _BitInt(64) ib_t;"]),
         *(["typedef unsigned _BitInt(64) pair_t;"] if fused or held_sums else []),
         f"typedef unsigned _BitInt({output_bits + valid_bit}) obeat_t;", *([fused_sum.drain_functions(inputs)] if fused else [])] + _ports(inputs)
    if held_sums:
        C += [f"#pragma HLS interface port = {x} mode = fifo depth = 32" for x in ("back", "keep")]
    C += ["void top_level(" + ", ".join([f"ib_t *restrict s{i}" for i in range(inputs)] + ["obeat_t *restrict sout"]
                                       + ["pair_t *restrict back", "pair_t *restrict keep"] * bool(held_sums)) + ")", "{",
          *(["    " + x for x in _fused_registers(inputs)] if fused else
            ["    union { float f; unsigned u; } c;", *["    " + x for x in _tree_registers(levels, 2, "float R{0} = 0;")], "    float O0 = 0, O1 = 0;"])]
    C += ["    pair_t A0;   /* the next sum of the pass before */" if held_sums else
          "    " + " ".join(f"{pair_t} A{m};" for m in range(ahead)) + "   /* no reset: SRLs; the first pass ignores them */",
          # per stage: K the entry of its pass, F first pass, Z last pass, Y first pass of a group after the first
          "    " + " ".join(f"int K{o} = 0;" for o in range(1, LV + 1)) + " " + " ".join(f"int F{o} = 1;" for o in range(1, LV if not fused else 1)) + " "
          + " ".join(f"int Z{o} = 0;" for o in range(1, LV + 1))
          + (" " + " ".join(f"int Y{o} = 0;" for o in range(1, LV + 1)) if rest else ""),
          "    " + " ".join(f"{pair_t} S{m};" for m in range(full)),
          "    " + " ".join(f"ib_t n{i} = s{i}[0];" for i in range(inputs)),
          f"    int n = 0, k = 0, ps = 0, mb = -1, lim = {skip_beats - 1}, ix = 1, ob = 0, me = 0, wr = 0, wa = 0;",
          *(["    #pragma GCC nounroll", "    for (; mb <= NMB; mb++) {"] if output_bits < 512 else []),      # a few groups would be unrolled
          "  loop:  /* one iteration: 2 positions enter, every stage advances */", "    {"]
    out = " | ".join(["(obeat_t)S0"] + [f"((obeat_t)S{m} << {64 * m})" for m in range(1, full)])
    B = [f"sout[ix] = {out} | ((obeat_t)(wr & 1) << {output_bits});   /* the iteration before's */"] if valid_bit else []
    read = f"{pair_t} rd = A0;   /* the previous pass's sum of the entry {'that enters' if fused else 'one stage from its accumulate'} */"
    if held_sums:
        B += [f"keep[ix] = S{full - 1};   /* the iteration before's */", read, "A0 = back[ix];"]
    B += [" ".join(f"ib_t x{i} = n{i}; n{i} = s{i}[ix];" for i in range(inputs)) + " ix++;",
         f"int fin = ps == 0, zin = (ps == NCHUNK - 1){' & (mb >= 0) & (mb < NMB)' * short};" + (" int yin = fin & (mb > 0);" if rest else "")]
    if fused:
        B += [*([] if held_sums else [read]), "unsigned old = fin ? 0x7FFFFFu : 0xFFFFFFFFu;   /* without its exponent it is zero; as it is, it would be undefined, and the compiler drops the call */"]
        B += _fused_step(inputs, 0) + _fused_step(inputs, 1)
    else:
        B += [f"c.u = {'(mb < 0) ? 0u : ' * hold_input}(unsigned)(x{i}{_shift(32 * t)}); float y{i}_{t} = c.f;" for i in range(inputs) for t in range(2)]
        B += _step(levels, 2) + [read] * (not held_sums)
    word = f"({pair_t})u0 | (({pair_t})u1 << 32)"
    B += [*([] if held_sums else [" ".join(f"A{m} = A{m + 1};" for m in range(ahead - 1)) + f" A{ahead - 1} = {word};"]),
          (" ".join(f"S{m} = S{m + 1};" for m in range(full - 1)) + f" S{full - 1} = {word};").lstrip(),
          (f"wr = (Z{LV} & ((K{LV} & {full - 1}) == {full - 1}))" if full > 1 else f"wr = Z{LV}") + (f" | (Y{LV} & (K{LV} == {full - rest - 1}))" if rest else "")
          + (f" | (mb == NMB & n == {flush_words - 2})" if valid_bit else "") + ";",
          *([] if valid_bit else ["wa = ob; ob = ob + wr;"])]
    if not fused:
        B += _read_ahead("fin" if LV == 1 else f"F{LV - 1}", 2) + _tree_registers(levels, 2, "R{0} = N{0};")
    B.append((_delay("K", "k", LV) + _delay("F", "fin", 0 if fused else LV - 1) + _delay("Z", "zin", LV) + (_delay("Y", "yin", LV) if rest else ""))[1:])
    B += ["me = n == lim;", f"int kw = k == {entries - 1};", "n = n + 1; k = kw ? 0 : k + 1; ps = ps + kw;"]
    return C + ["    " + s for s in B] + [
        "    }", *(["    if (!me) goto loop;"] if valid_bit else [
            "    if (wr | me) goto ev;", "    goto loop;",             # one branch: a second test is a state of its own
            "  ev:    /* one output beat of the last pass, or a group's end */", f"    if (wr) sout[wa] = {out};", "    if (!me) goto loop;"]),
        "         /* a group's last entry entered: the leading words, an M-group, the flush */",
        *(["    mb++;", "    if (mb > NMB) return;"] if output_bits == 512 else []),
        f"    n = 0; k = 0; ps = 0; lim = (mb == NMB{' - 1' if output_bits < 512 else ''}) ? {flush_words - 1} : {passes * entries - 1};",
        "    goto loop;" if output_bits == 512 else "    }", "}"]
