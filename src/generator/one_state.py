"""The compute group and the drain of a fused sum as loops of ONE state: a position every cycle, where the loops of compute_group.py and drain.py
take two cycles for a pair of positions. The arithmetic and its levels are the same (fused_sum.py). And, in the same form, the modules between them and the
memory ports: the activation feeder, what deals the beats of a port out, and the merge.

There a unit and a register serve the two states of an iteration, and something in front of them chooses, unless Bambu's output is rewritten. Here
each serves one: nothing chooses, and Bambu's output stays as it is.

The iteration of a loop: every register is read, everything is computed, every register is written. What is on its way moves on in every cycle, with a
bit that says whether it is a position. So nothing in flight ever stops, and the module takes a position only if one is there and the FIFOs behind it
have room for all that is on its way: they say they are full so many words early ("ahead" of a link).

Facts about Bambu 2024.10 this C depends on (each was found by a wrong or a slow simulation):
  * a read or a write of a FIFO port takes a state of its own to wait in. So the signals of the FIFOs are ports without a protocol: <port>_dout,
    <port>_empty_n, <port>_din and <port>_full_n are the wires themselves. What has an effect, <port>_read and <port>_write, has a strobe beside it
    (mode ovalid), because a wire has a value before the loop starts, too.
  * a port that is read at a place known to the compiler is read once and for all: it is read at the place that the port `zero` gives, which is 0.
  * what the compiler knows of the loop's values can make it use a unit twice, and the loop then has two states: a drain whose every pass is the last one of its
    outputs reads that from `zero`.
  * registers are static variables, one memory of one word each: a variable of the loop gets a multiplexer for its value before the loop. This needs three
    of the compiler's options (`one_state` of the specification's clock.bambu).
  * a memory's write that a condition guards costs a state, and one that writes back what was there costs a LUT a bit. So the weights in use, which
    change once a pass, are kept outside, in registers with an enable (src/bambu/kept_words.v), and so are the sums that wait for the next pass, in
    block RAM (held_fifo.v). The pixels of an activation feeder are, too (pixel_store.v): one is written and another read in every cycle.
  * a counter of 17 to 20 bits gives the loop a second state; one of up to 16, or of 24 and more, doesn't (tried: 8, 12, 15 to 18, 20, 24, 31, 32).
    The Bambu step refuses a loop that got one.
  * a table in the C becomes a memory with states of its own: a value for each pass is an OR of constants, each behind a mask.
"""
import collections

from generator import fused_sum
from generator.fused_sum import LANES, POWER, SIZE

HALF = LANES // 2
WEIGHT = 35                    # bits of a weight as f_load gives it: its integer and its power
BIT, WORD, LONG = "bit_t", "unsigned", "unsigned long long"


def _module(comments, types, functions, inputs, outputs, strobes, registers, counters, body, last) -> str:
    """The C of a module. inputs, outputs: {signal: its type}; strobes: the outputs that have an effect; registers: {name: its type}; counters: the C that
    declares the others; body: the C of an iteration, with its loads and stores of registers left out: `n_x` is the next value of x; last: the C of the
    condition that ends the loop."""
    kinds = {**inputs, **outputs, "zero": BIT}
    C = [*comments, *(f"typedef unsigned _BitInt({bits}) {name};" for name, bits in {"bit_t": 1, **types}.items()), "", functions]
    C += [f"#pragma HLS interface port = {name} mode = {'ovalid' if name in strobes else 'none'}" for name in kinds]
    C += ["void top_level(" + ", ".join(f"{kind} *restrict {name}" for name, kind in kinds.items()) + ")", "{"]
    C += [f"    static {kind} r_{name};" for name, kind in registers.items()] + ["    int t = 0;   /* cycles */", f"    {counters}", "    #pragma GCC nounroll", "    for (;;) {"]
    C += [f"        {kind} {name} = r_{name};" for name, kind in registers.items()] + ["        int z = zero[t];"] + ["        " + x for x in body]
    return "\n".join(C + [f"        r_{name} = n_{name};" for name in registers] + ["        t++;", f"        if ({last}) break;", "    }", "}"]) + "\n"


def _counters(first=(), **most) -> str:
    """The C that declares counters, each with the bits of the most it counts to, and 24 for 17 to 23; they start at 0, but for those in first."""
    bits = {name: 24 if 16 < n.bit_length() < 24 else max(1, n.bit_length()) for name, n in most.items()}
    return " ".join(f"unsigned _BitInt({b}) {name} = {dict(first).get(name, 0)};" for name, b in bits.items())


def _every(name, first=0, n=LANES) -> str:
    return ", ".join(f"{name}_{i}" for i in range(first, first + n))


# ---------------------------------------------------------------- the compute group
def _small(c, cols, lut_lanes) -> list:
    """[(lane, function)] of the small products that column c makes: those of two columns are the first one's."""
    units = [(i, fused_sum.small_unit(i, c, cols, lut_lanes)) for i in range(LANES)]
    return [(i, u) for i, u in units if u != "two" or c % 2 == 0]


def group_c_code(*, cols, n_pos, n_pass, lut_lanes, sized=False) -> str:
    """A compute group: `cols` columns, passes of n_pos positions. Port a brings the 16 pixels of a position; w the 16 weights of a column, `cols` words a
    pass; o<c> takes column c's sum of a position and its power. The next pass's weights come while a pass runs: `next` gives them away one column
    after the other, `kept_show` says at a pass's first position that these are the ones to use, and kept<c> shows them. sized: its counters have the bits
    they need, and not 32."""
    kept_t, columns = "kept_t", range(cols)
    inputs = {"a_dout": "beat_t", "a_empty_n": BIT, "w_dout": "beat_t", "w_empty_n": BIT, **{f"o{c}_full_n": BIT for c in columns}, **{f"kept{c}": kept_t for c in columns}}
    outputs = {"a_read": BIT, "w_read": BIT, "next_din": kept_t, "next_write": BIT, "kept_show": BIT,
               **{f"o{c}_{x}": kind for c in columns for x, kind in (("din", "sum_t"), ("write", BIT))}}
    strobes = {"a_read", "w_read", "next_write", "kept_show", *(f"o{c}_write" for c in columns)}
    # the registers by level: x a position's pixels, y a column's weights; A and B; E and L; M, X and, for the units that use a weight one
    # level later, V; Y and K; P and C; T; S. p1 .. p8: whether a position is at that level
    registers = {**{f"x_{i}": WORD for i in range(LANES)}, **{f"y_{i}": WORD for i in range(LANES)}, **{f"A_{i}": LONG for i in range(LANES)}, **{f"B_{i}": WORD for i in range(LANES)}}
    n, body = {}, ["beat_t a = a_dout[z], w = w_dout[z];", "bit_t a_here = a_empty_n[z], w_here = w_empty_n[z];",
                   "bit_t take = a_here & room & ((k != 0) | full), load = w_here & ~full;   /* a position, a column's weights */"]
    for i in range(LANES):
        n |= {f"x_{i}": f"(unsigned)(a >> {32 * i})", f"y_{i}": f"(unsigned)(w >> {32 * i})", f"A_{i}": f"f_take(x_{i})", f"B_{i}": f"f_keep(A_{i})"}
    for c in columns:
        body.append(f"kept_t G{c} = kept{c}[z];")
        body += [f"unsigned long long W{c}_{i} = (unsigned long long)(G{c} >> {WEIGHT * i}) & {(1 << WEIGHT) - 1}ull; unsigned w{c}_{i} = (unsigned)W{c}_{i} & 255 | (unsigned)(W{c}_{i} >> 26) << 8;"
                 for i in range(LANES)]
        high = {i: fused_sum.high_unit(i, c, cols, lut_lanes) for i in range(LANES)}
        low = {i: f"L{c - (high[i] in ('high2', 'high3'))}_{i}" for i in range(LANES)}
        registers |= {**{f"{r}{c}_{i}": WORD for r in "YV" for i in range(LANES)}, **{f"E{c}_{j}": WORD for j in range(HALF)}, **{f"{r}{c}": WORD for r in ("X", "K", "C")}, f"P{c}_1": WORD,
                      **{f"M{c}_{i}": LONG for i in range(LANES)}, **{f"L{c}_{i}": LONG for i, _ in _small(c, cols, lut_lanes)}, f"P{c}_0": LONG, f"T{c}": LONG, f"S{c}": LONG}
        n |= {f"E{c}_{i // 2}": f"f_pair(A_{i}, w{c}_{i}, A_{i + 1}, w{c}_{i + 1})" for i in range(0, LANES, 2)}
        n |= {f"L{c}_{i}": f"f_{u}(A_{i}, w{c}_{i}{f', w{c + 1}_{i}' * (u == 'two')})" for i, u in _small(c, cols, lut_lanes)}
        n |= {f"V{c}_{i}": f"(unsigned)(W{c}_{i} >> 8) & 0x3FFFF" for i in range(LANES)}
        n |= {f"M{c}_{i}": f"f_{high[i]}(B_{i}, V{c}_{i}, {low[i]}, E{c}_{i // 2})" for i in range(LANES)}
        n |= {f"Y{c}_{i}": f"f_align(M{c}_{i}, X{c})" for i in range(LANES)}
        n |= {f"X{c}": f"f_top({_every(f'E{c}', 0, HALF)})", f"K{c}": f"f_power(X{c})", f"C{c}": f"f_count({_every(f'Y{c}')})",
              f"P{c}_0": f"f_part0({_every(f'Y{c}', 0, HALF)}, K{c})", f"P{c}_1": f"f_part1({_every(f'Y{c}', HALF, HALF)})",
              f"T{c}": f"f_total(P{c}_0, P{c}_1, C{c})", f"S{c}": f"f_word(T{c})"}
    levels = 8                                       # x, A, E, M, Y, P, T, S
    registers |= {f"p{j}": BIT for j in range(1, levels + 1)} | {"fresh": BIT, "came": BIT, "room": BIT}
    n |= {"p1": "take", **{f"p{j}": f"p{j - 1}" for j in range(2, levels + 1)}, "fresh": "take & (k == 0)", "came": "load",
          "room": " & ".join(f"o{c}_full_n[z]" for c in columns)}
    body += [f"unsigned long long next_{i} = f_load(y_{i});" for i in range(LANES)] + [f"{registers[r]} n_{r} = {n[r]};" for r in registers]
    body += ["a_read[t] = take; w_read[t] = load; next_write[t] = came; kept_show[t] = fresh;", "next_din[t] = " + " | ".join(f"(kept_t)next_{i} << {WEIGHT * i}" for i in range(LANES)) + ";"]
    body += [f"o{c}_din[t] = (sum_t)S{c}; o{c}_write[t] = p{levels};" for c in columns]
    body += [f"full = take & (k == 0) ? 0 : full | (load & (l == {cols - 1})); l = load ? (l == {cols - 1} ? 0 : l + 1) : l;",
             f"k = take ? (k == {n_pos - 1} ? 0 : k + 1) : k; left += p{levels};"]
    return _module([f"/* grp, a position a cycle: {cols} columns, {n_pass} passes of {n_pos} positions. */"], {"beat_t": 512, "sum_t": SIZE + POWER, "kept_t": WEIGHT * LANES},
                   fused_sum.group_functions(cols, lut_lanes), inputs, outputs, strobes, registers,
                   (_counters(left=n_pos * n_pass, k=n_pos, l=cols) if sized else "int left = 0, k = 0, l = 0;") + " bit_t full = 0;   /* sums that have left, place in the pass, columns whose next weights have come, all of them have */", body, f"left == {n_pos * n_pass}")


def group_options(channels, lut_lanes) -> str:
    """Bambu's options: a unit for every use of a function."""
    small, high = (collections.Counter(f(i, c, channels, lut_lanes) for c in range(channels) for i in range(LANES)) for f in (fused_sum.small_unit, fused_sum.high_unit))
    small["two"] //= 2
    return fused_sum.options({**dict.fromkeys(("take", "keep", "load"), LANES), **{u: k for u, k in {**small, **high}.items() if k}, **{u: k * channels for u, k in fused_sum.COLUMN_UNITS.items()}})


# ---------------------------------------------------------------- the drain
def drain_c_code(*, n_pos, passes, n_mb, inputs, word, sized=False) -> str:
    """The drain of one column: n_mb groups of output channels of so many passes. Port s<i> brings the sums of group i; keep takes an output's sum so far, which back
    gives again a pass later; sout takes the outputs of the last pass, one by one. After the last one come `word` more, an output word that a merge of output.py
    reads and doesn't send on; that of a loop of one state needs none. sized: as the group's."""
    ns, largest = range(inputs + 1), list(enumerate(fused_sum.powers(inputs)))
    total = n_pos * passes * n_mb
    ins = {**{f"s{i}_{x}": kind for i in range(inputs) for x, kind in (("dout", "sum_t"), ("empty_n", BIT))}, "back_dout": WORD, "sout_full_n": BIT}
    outs = {**{f"s{i}_read": BIT for i in range(inputs)}, "back_read": BIT, "keep_din": WORD, "keep_write": BIT, "sout_din": WORD, "sout_write": BIT}
    # the registers by level: x the groups' sums and b the one so far; P and L; Q and X; W and E; T; U; V; the result R. p and l: whether a position is there, and one
    # of a last pass
    levels = 8
    registers = {**{f"x{i}": LONG for i in range(inputs)}, "b": WORD, **{f"{r}{i}": LONG for r in "PQW" for i in ns}, **{f"L{i}": WORD for i, _ in largest},
                 "X": WORD, "E": WORD, "T": LONG, "U": LONG, "V": LONG, "R": WORD, **{f"{r}{j}": BIT for r in "pl" for j in range(1, levels + 1)}, "room": BIT}
    n = {**{f"x{i}": f"s{i}_dout[z]" for i in range(inputs)}, "b": "back_dout[z] & (first ? 0x7FFFFFu : 0xFFFFFFFFu)",       # without its exponent it is zero
         **{f"P{i}": f"x{i}" for i in range(inputs)}, f"P{inputs}": "f_before(b)", **{f"L{i}": f"f_largest({', '.join(f'(unsigned)(x{j} >> {SIZE})' for j in some)})" for i, some in largest},
         **{f"Q{i}": f"P{i}" for i in ns}, "X": f"f_top({', '.join(f'L{i}' for i, _ in largest)}, P{inputs})", **{f"W{i}": f"f_align(Q{i}, X)" for i in ns}, "E": "f_scale(X)",
         "T": f"f_add({', '.join(f'W{i}' for i in ns)}, E)", "U": "f_size(T)", "V": "f_shift(U)", "R": "f_round(V)",
         "p1": "take", "l1": "last", **{f"{r}{j}": f"{r}{j - 1}" for r in "pl" for j in range(2, levels + 1)}, "room": "sout_full_n[z]"}
    done = f"p{levels}"
    body = [f"bit_t take = {' & '.join(f's{i}_empty_n[z]' for i in range(inputs))} & room;", *(f"{registers[r]} n_{r} = {n[r]};" for r in registers),
            " ".join(f"s{i}_read[t] = take;" for i in range(inputs)) + " back_read[t] = take & ~first;",
            f"keep_din[t] = R; keep_write[t] = {done} & ~l{levels}; sout_din[t] = R; sout_write[t] = {done} & l{levels}{' | over' * (word > 0)};",
            f"left += {done} | over; over |= left == {total};" if word else f"left += {done};",
            f"bit_t end = take & (k == {n_pos - 1}); k = end ? 0 : take ? k + 1 : k; ps = end ? (last ? 0 : ps + 1) : ps; first = end ? last : first; last = end ? ps == {passes - 1} : last;"]
    return _module([f"/* drain{inputs}, a position a cycle: one column, {inputs} row-group inputs, {passes} chunks x {n_mb} M-groups, {n_pos} positions. */"], {"sum_t": SIZE + POWER},
                   fused_sum.drain_functions(inputs), ins, outs, {name for name in outs if name.endswith(("_read", "_write"))}, registers,
                   (_counters(left=total + word, k=n_pos, ps=passes) if sized else "int left = 0, k = 0, ps = 0;") + f" bit_t first = 1, last = {'~zero[0]' if passes == 1 else 0}{', over = 0' * (word > 0)};   /* results that have left, place in the pass, pass{'; all results have left' * (word > 0)} */",
                   body, f"left == {total + word}")


def drain_options(inputs) -> str:
    return fused_sum.options({"largest": len(fused_sum.powers(inputs)), "before": 1, "top": 1, "align": inputs + 1, "scale": 1, "add": 1, "size": 1, "shift": 1, "round": 1})


# ---------------------------------------------------------------- between the array and the memory ports
STORE_LEVELS = 3                # cycles from the place of a pixel to the pixel (src/bambu/pixel_store.v)


def _at_passes(name, value, last) -> str:
    """The C of a function of the pass, asked for passes up to `last`: value[j] in pass j, 0 in those that are not in it. Each bit of the value is one of a
    constant, that of the pass: a few LUTs, where an array would be a memory, whose word comes a cycle later. A constant is for 64 passes."""
    def bit(i):
        ones = sum(1 << j for j, v in value.items() if v >> i & 1)
        parts = [(k, ones >> 64 * k & (1 << 64) - 1) for k in range(max(value) // 64 + 1)]
        return " | ".join(f"(unsigned)({part:#x}ull >> (j & 63u))" + f" & (j >> 6 == {k}u)" * (last >= 64) for k, part in parts if part) or "0u"
    return f"static unsigned __attribute__((noinline)) {name}(unsigned j) {{ return " \
        + " | ".join(f"(({bit(i)}) & 1u) << {i}" for i in range(max(value.values()).bit_length() or 1)) + "; }\n"


def feeder_c_code(*, n_pos, n_pass, Q, row, words, bases) -> str:
    """An activation feeder. Port d0 brings `words` pixels, 16 channels each, which `store` puts away one behind the other in the memory beside the
    module; `look` names the place of one, which comes STORE_LEVELS cycles later, and o takes it: a position. A pass goes over n_pos of them, Q of each row of
    `row`, from the base of the pass on (`bases`: of the passes of one group of output channels), and it takes a pixel as soon as it is there. So the first
    pass runs while the pixels come, and a pass that needs those of another chunk does, too."""
    ppg, last = len(bases), max(bases) + (n_pos - 1) // Q * row + (n_pos - 1) % Q
    assert last < words, "a pass goes beyond the pixels"
    place, done = max(words, last + row).bit_length(), f"p{STORE_LEVELS}"
    inputs = {"d0_dout": "beat_t", "d0_empty_n": BIT, "look_dout": "beat_t", "o_full_n": BIT}
    outputs = {"d0_read": BIT, "store_din": "beat_t", "store_to": "place_t", "store_write": BIT, "look_from": "place_t", "o_din": "beat_t", "o_write": BIT}
    registers = {"room": BIT, "next": "place_t", **{f"p{j}": BIT for j in range(1, STORE_LEVELS + 1)}}
    n = {"room": "o_full_n[z]", "next": "f_base(j)", "p1": "take", **{f"p{j}": f"p{j - 1}" for j in range(2, STORE_LEVELS + 1)}}
    body = ["bit_t load = d0_empty_n[z], take = room & more & (at < here);   /* a pixel comes, a position goes */",
            *(f"{registers[r]} n_{r} = {n[r]};" for r in registers),
            "d0_read[t] = load; store_din[t] = d0_dout[z]; store_to[t] = here; store_write[t] = load;",
            f"look_from[t] = at; o_din[t] = look_dout[z]; o_write[t] = {done};",
            f"bit_t end = take & (k == {n_pos - 1}); place_t step = q == {Q - 1} ? {row - Q + 1} : 1;",
            f"at = end ? next : take ? (place_t)(at + step) : at; q = end ? 0 : take ? (q == {Q - 1} ? 0 : q + 1) : q; k = end ? 0 : take ? k + 1 : k;",
            f"j = end ? (j == {ppg - 1} ? 0 : j + 1) : j; ps = end ? ps + 1 : ps; more = end & (ps == {n_pass}) ? 0 : more;",
            f"here = here + load; left += {done};"]
    return _module([f"/* afeed, a position a cycle: {words} pixels, {n_pass} passes of {n_pos} positions, the first while the pixels come. */"],
                   {"beat_t": 32 * LANES, "place_t": place}, _at_passes("f_base", dict(enumerate(bases)), ppg), inputs, outputs, {"d0_read", "store_write", "o_write"}, registers,
                   _counters({"j": 1 % ppg}, left=n_pos * n_pass, k=n_pos, q=Q, ps=n_pass, j=ppg) + f" place_t here = 0, at = {bases[0]}; bit_t more = 1;"
                   "   /* positions that have left, place in the pass and in the row, passes, the pass after this one; pixels that are there, the place of the next one to go */",
                   body, f"(left == {n_pos * n_pass}) & (here == {words})")


def deal_c_code(*, groups, cols, n_pass, pixels=0, brings=()) -> str:
    """What deals the beats of a memory port out, straight from its FIFO into the links: a pass's weights, for every column a beat for every group (o<g>), and
    behind those of the passes `brings` the pixels of a chunk, for an activation feeder (a)."""
    outs, total = [f"o{g}" for g in range(groups)] + ["a"] * bool(pixels), n_pass * groups * cols + len(brings) * pixels
    inputs = {"d_dout": "beat_t", "d_empty_n": BIT, **{f"{o}_full_n": BIT for o in outs}}
    outputs = {"d_read": BIT, **{f"{o}_{x}": kind for o in outs for x, kind in (("din", "beat_t"), ("write", BIT))}}
    turn = {f"o{g}": " & ".join(["~pixel"] * bool(pixels) + [f"(g == {g})"] * (groups > 1)) or "1" for g in range(groups)} | {"a": "pixel"}
    body = ["bit_t open = " + " | ".join(f"{o}_full_n[z] & {turn[o]}" for o in outs) + ", take = d_empty_n[z] & open;   /* the link whose turn it is has room */",
            "beat_t d = d_dout[z];", "d_read[t] = take; " + " ".join(f"{o}_din[t] = d; {o}_write[t] = take & {turn[o]};" for o in outs),
            f"bit_t weight = take{' & ~pixel' * bool(pixels)}, dealt = weight & (g == {groups - 1}), end = dealt & (c == {cols - 1});",
            "g = dealt ? 0 : weight ? g + 1 : g; c = end ? 0 : dealt ? c + 1 : c; left += take;"]
    if pixels:                      # what is behind this pass is known a cycle later; a pass of one beat doesn't last so long
        of_pass = ["brings = (bit_t)f_brings(ps);", "ps = end ? ps + 1 : ps;"]
        body += [f"bit_t all = take & pixel & (k == {pixels - 1}); k = all ? 0 : take & pixel ? k + 1 : k; pixel = end ? brings : all ? 0 : pixel;",
                 " ".join(of_pass if groups * cols > 1 else of_pass[::-1])]
    return _module([f"/* {'feed' if pixels else 'wfeed'}, a beat a cycle: a memory port -> {groups} row groups, {cols} beats each a pass"
                    + (f"; {pixels} beats of pixels -> an activation feeder, behind the weights of {len(brings)} passes" if pixels else "") + " */"],
                   {"beat_t": 32 * LANES}, _at_passes("f_brings", dict.fromkeys(brings, 1), n_pass) if pixels else "", inputs, outputs,
                   {"d_read", *(f"{o}_write" for o in outs)}, {},
                   _counters(left=total, g=groups, c=cols, **(dict(ps=n_pass, k=pixels) if pixels else {})) + f" bit_t pixel = 0, brings = {int(0 in brings)};" * bool(pixels)
                   + "   /* beats that have gone, group, column"
                   + (", pass, pixel of the chunk; it is a pixel's turn, pixels come behind this pass" if pixels else "") + " */", body, f"left == {total}")


def _chosen(words: list) -> str:
    """The word that a counter says, by its bits m0, m1 ..., each spread over a word. With `b == 0 ? w0 : ...` Bambu makes the masks with subtractors as wide
    as the word, or a state for each branch."""
    bit = (len(words) - 1).bit_length() - 1
    return f"({_chosen(words[:1 << bit])} & ~m{bit} | {_chosen(words[1 << bit:])} & m{bit})" if bit >= 0 else words[0]


def merge_c_code(*, cols, words, share, burst) -> str:
    """The merge: a beat a cycle, straight from the drains' FIFOs into the link to the memory port. `share` columns give a part each of a beat, so many beats a
    step that every column gives its word; zeros where the columns don't fill the last one. The bit above a beat marks the last of a request of `burst`."""
    bits, beats = 32 * LANES // share, -(-cols // share)
    of = [range(b * share, min(cols, (b + 1) * share)) for b in range(beats)]
    inputs = {**{f"i{c}_{x}": kind for c in range(cols) for x, kind in (("dout", "part_t"), ("empty_n", BIT))}, "o_full_n": BIT}
    outputs = {**{f"i{c}_read": BIT for c in range(cols)}, "o_din": "marked_t", "o_write": BIT}
    turn = [f"(b == {b})" for b in range(beats)] if beats > 1 else ["1"]
    joined = lambda b: " | ".join(f"(marked_t)i{c}_dout[z] << {bits * (c % share)}" for c in of[b])                    # noqa: E731
    masks = [f"m{k} = (marked_t)(signed _BitInt({32 * LANES + 1}))(signed _BitInt(2))(0 - (signed _BitInt(2))(b >> {k} & 1))" for k in range((beats - 1).bit_length())]
    total = words * beats
    body = ["bit_t there = " + " | ".join(f"{turn[b]} & {' & '.join(f'i{c}_empty_n[z]' for c in of[b])}" for b in range(beats)) + ", take = there & o_full_n[z];",
            f"bit_t last = {f'(left & {burst - 1}) == {burst - 1}' + f' | (left == {total - 1})' * (total % burst > 0)};",
            " ".join(f"marked_t w{b} = {joined(b)};" for b in range(beats)), *([f"marked_t {', '.join(masks)};   /* the counter's bits, each over a whole word */"] if masks else []),
            f"o_din[t] = {_chosen([f'w{b}' for b in range(beats)])} | (marked_t)last << {32 * LANES}; o_write[t] = take;",
            " ".join(f"i{c}_read[t] = take & {turn[b]};" for b in range(beats) for c in of[b]),
            *([f"b = take ? (b == {beats - 1} ? 0 : b + 1) : b;"] if beats > 1 else []), "left += take;"]
    return _module([f"/* merge, a beat a cycle: {cols} drains -> a memory port. {share} columns give {bits} bits each of a beat, {beats} beats a step; {total} beats, {burst} a request. */"],
                   {"part_t": bits, "marked_t": 32 * LANES + 1}, "", inputs, outputs, {f"i{c}_read" for c in range(cols)} | {"o_write"}, {},
                   _counters(left=total, **(dict(b=beats) if beats > 1 else {})) + "   /* beats that have gone" + ", beat of the step" * (beats > 1) + " */", body, f"left == {total}")
