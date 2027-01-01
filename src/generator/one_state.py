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
  * registers are static variables, one memory of one word each: a variable of the loop gets a multiplexer for its value before the loop. This needs four
    of the compiler's options (`one_state` of the specification's clock.bambu). One of them keeps the read of a register where it is: moved to the only
    branch that uses the value, it makes that branch a state.
  * a memory's write that a condition guards costs a state, and one that writes back what was there costs a LUT a bit. So the weights in use, which
    change once a pass, are kept outside, in registers with an enable (src/bambu/kept_words.v), and so are the sums that wait for the next pass, in
    block RAM (held_fifo.v). The pixels of an activation feeder are, too (pixel_store.v): one is written and another read in every cycle.
  * a counter of 17 to 20 bits gives the loop a second state; one of up to 16, or of 24 and more, doesn't (tried: 8, 12, 15 to 18, 20, 24, 31, 32).
    The Bambu step refuses a loop that got one.
  * a table in the C becomes a memory with states of its own: a value for each pass is an OR of constants, each behind a mask.
  * a port that is read is shifted by the place, in bytes: nothing for the place 0, but the synthesis doesn't know it is one, and if the bytes of a word are not a power
    of two the shifter stays. So a wide port has the bits of a whole memory word, or of all lanes, and its link brings the low ones that there are.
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


def _before(sizes) -> list:
    """How many come before each of so many."""
    return [sum(sizes[:k]) for k in range(len(sizes))]




# ---------------------------------------------------------------- the compute group
def _small(c, cols, lut_lanes, lanes) -> list:
    """[(lane, function)] of the small products that column c makes: those of two columns are the first one's."""
    units = [(i, fused_sum.small_unit(i, c, cols, lut_lanes)) for i in range(lanes)]
    return [(i, u) for i, u in units if u != "two" or c % 2 == 0]


def group_c_code(*, cols, n_pos, n_pass, lut_lanes, sized=False, lanes=LANES, links=()) -> str:
    """A compute group: `cols` columns, passes of n_pos positions. Port a brings the values of a position for its lanes; w the weights of a column, `cols` words a
    pass; o<c> takes column c's sum of a position and its power. The next pass's weights come while a pass runs: `next` gives them away one column
    after the other, `kept_show` says at a pass's first position that these are the ones to use, and kept<c> shows them. sized: its counters have the bits
    they need, and not 32. links: the lanes that each of several links brings, ports a0, a1 ...: a position is there when all of them have a word."""
    kept_t, columns, every_lane, (half, _) = "kept_t", range(cols), range(lanes), fused_sum.halves_of(lanes)
    ports = [f"a{k}" for k in range(len(links))] if len(links) > 1 else ["a"]
    source = {i: (a, j) for a, n, before in zip(ports, links or [lanes], _before(links or [lanes])) for j, i in enumerate(range(before, before + n))}
    assert len(source) == lanes, f"links of {links} lanes for a group of {lanes}"
    inputs = {**{f"{a}_{x}": kind for a in ports for x, kind in (("dout", "beat_t"), ("empty_n", BIT))},
              "w_dout": "beat_t", "w_empty_n": BIT, **{f"o{c}_full_n": BIT for c in columns}, **{f"kept{c}": kept_t for c in columns}}
    outputs = {**{f"{a}_read": BIT for a in ports}, "w_read": BIT, "next_din": kept_t, "next_write": BIT, "kept_show": BIT,
               **{f"o{c}_{x}": kind for c in columns for x, kind in (("din", "sum_t"), ("write", BIT))}}
    strobes = {*(f"{a}_read" for a in ports), "w_read", "next_write", "kept_show", *(f"o{c}_write" for c in columns)}
    # the registers by level: x a position's pixels, y a column's weights; A and B; E and L; M, X and, for the units that use a weight one
    # level later, V; Y and K; P and C; T; S. p1 .. p8: whether a position is at that level
    registers = {**{f"x_{i}": WORD for i in every_lane}, **{f"y_{i}": WORD for i in every_lane}, **{f"A_{i}": LONG for i in every_lane}, **{f"B_{i}": WORD for i in every_lane}}
    n, body = {}, [f"beat_t {', '.join(f'{a} = {a}_dout[z]' for a in ports)}, w = w_dout[z];", f"bit_t {', '.join(f'{a}_here = {a}_empty_n[z]' for a in ports)}, w_here = w_empty_n[z];",
                   f"bit_t take = {' & '.join(f'{a}_here' for a in ports)} & room & ((k != 0) | full), load = w_here & ~full;   /* a position, a column's weights */"]
    for i, (a, j) in source.items():
        n |= {f"x_{i}": f"(unsigned)({a} >> {32 * j})", f"y_{i}": f"(unsigned)(w >> {32 * i})", f"A_{i}": f"f_take(x_{i})", f"B_{i}": f"f_keep(A_{i})"}
    for c in columns:
        body.append(f"kept_t G{c} = kept{c}[z];")
        body += [f"unsigned long long W{c}_{i} = (unsigned long long)(G{c} >> {WEIGHT * i}) & {(1 << WEIGHT) - 1}ull; unsigned w{c}_{i} = (unsigned)W{c}_{i} & 255 | (unsigned)(W{c}_{i} >> 26) << 8;"
                 for i in every_lane]
        high = {i: fused_sum.high_unit(i, c, cols, lut_lanes) for i in every_lane}
        low = {i: f"L{c - (high[i] in ('high2', 'high3'))}_{i}" for i in every_lane}
        registers |= {**{f"{r}{c}_{i}": WORD for r in "YV" for i in every_lane}, **{f"E{c}_{j}": WORD for j in range(half)}, **{f"{r}{c}": WORD for r in ("X", "K", "C")}, f"P{c}_1": WORD,
                      **{f"M{c}_{i}": LONG for i in every_lane}, **{f"L{c}_{i}": LONG for i, _ in _small(c, cols, lut_lanes, lanes)}, f"P{c}_0": LONG, f"T{c}": LONG, f"S{c}": LONG}
        n |= {f"E{c}_{i // 2}": f"f_pair(A_{i}, w{c}_{i}, " + (f"A_{i + 1}, w{c}_{i + 1})" if i + 1 < lanes else "0, 0)") for i in range(0, lanes, 2)}
        n |= {f"L{c}_{i}": f"f_{u}(A_{i}, w{c}_{i}{f', w{c + 1}_{i}' * (u == 'two')})" for i, u in _small(c, cols, lut_lanes, lanes)}
        n |= {f"V{c}_{i}": f"(unsigned)(W{c}_{i} >> 8) & 0x3FFFF" for i in every_lane}
        n |= {f"M{c}_{i}": f"f_{high[i]}(B_{i}, V{c}_{i}, {low[i]}, E{c}_{i // 2})" for i in every_lane}
        n |= {f"Y{c}_{i}": f"f_align(M{c}_{i}, X{c})" for i in every_lane}
        n |= {f"X{c}": f"f_top({_every(f'E{c}', 0, half)})", f"K{c}": f"f_power(X{c})", f"C{c}": f"f_count({_every(f'Y{c}', 0, lanes)})",
              f"P{c}_0": f"f_part0({_every(f'Y{c}', 0, half)}, K{c})", f"P{c}_1": f"f_part1({_every(f'Y{c}', half, lanes - half)})",
              f"T{c}": f"f_total(P{c}_0, P{c}_1, C{c})", f"S{c}": f"f_word(T{c})"}
    levels = 8                                       # x, A, E, M, Y, P, T, S
    registers |= {f"p{j}": BIT for j in range(1, levels + 1)} | {"fresh": BIT, "came": BIT, "room": BIT}
    n |= {"p1": "take", **{f"p{j}": f"p{j - 1}" for j in range(2, levels + 1)}, "fresh": "take & (k == 0)", "came": "load",
          "room": " & ".join(f"o{c}_full_n[z]" for c in columns)}
    body += [f"unsigned long long next_{i} = f_load(y_{i});" for i in every_lane] + [f"{registers[r]} n_{r} = {n[r]};" for r in registers]
    body += [" ".join(f"{a}_read[t] = take;" for a in ports) + " w_read[t] = load; next_write[t] = came; kept_show[t] = fresh;", "next_din[t] = " + " | ".join(f"(kept_t)next_{i} << {WEIGHT * i}" for i in every_lane) + ";"]
    body += [f"o{c}_din[t] = (sum_t)S{c}; o{c}_write[t] = p{levels};" for c in columns]
    body += [f"full = take & (k == 0) ? 0 : full | (load & (l == {cols - 1})); l = load ? (l == {cols - 1} ? 0 : l + 1) : l;",
             f"k = take ? (k == {n_pos - 1} ? 0 : k + 1) : k; left += p{levels};"]
    return _module([f"/* grp, a position a cycle: {cols} columns{f' of {lanes} lanes' * (lanes != LANES)}, {n_pass} passes of {n_pos} positions. */"],
                   {"beat_t": 32 * LANES, "sum_t": SIZE + POWER, "kept_t": WEIGHT * LANES}, fused_sum.group_functions(cols, lut_lanes, lanes), inputs, outputs, strobes, registers,
                   (_counters(left=n_pos * n_pass, k=n_pos, l=cols) if sized else "int left = 0, k = 0, l = 0;") + " bit_t full = 0;   /* sums that have left, place in the pass, columns whose next weights have come, all of them have */", body, f"left == {n_pos * n_pass}")


def group_options(channels, lut_lanes, lanes=LANES) -> str:
    """Bambu's options: a unit for every use of a function."""
    small, high = (collections.Counter(f(i, c, channels, lut_lanes) for c in range(channels) for i in range(lanes)) for f in (fused_sum.small_unit, fused_sum.high_unit))
    small["two"] //= 2
    columns = {**fused_sum.COLUMN_UNITS, "pair": fused_sum.halves_of(lanes)[0], "align": lanes}
    return fused_sum.options({**dict.fromkeys(("take", "keep", "load"), lanes), **{u: k for u, k in {**small, **high}.items() if k}, **{u: k * channels for u, k in columns.items()}})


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


def _tables(values, counter) -> tuple:
    """(the C of the functions, that of the calls, {name: its value}) for several tables by the pass: values[name] is a list or a dict by the pass. Equal tables are
    one function and one call: the compiler makes one of equal functions, and Bambu then gives each call of it a state."""
    functions, calls, at, known = "", [], {}, {}
    for name, v in values.items():
        v = dict(enumerate(v)) if isinstance(v, list) else v
        same = tuple(sorted((j, x) for j, x in v.items() if x))
        if same and same not in known:
            known[same] = f"at_{name}"
            functions += _at_passes(f"f_{name}", v, max(v))
            calls.append(f"unsigned at_{name} = f_{name}({counter});")
        at[name] = known.get(same, "0")
    return functions, calls, at


def unpacked(channels, ends) -> tuple:
    """(types, counters, the C of an iteration) for a feeder whose memory words hold several pixels, of so few channels: `d` is the next one, and `used` says that a word has given its
    last, or the last before those that begin a new word (`ends`). Nothing if a word is a pixel."""
    held = LANES // channels
    if held == 1:
        return {}, "", []
    masks = [f"m{k} = (pixel_t)(signed _BitInt({32 * channels}))(signed _BitInt(2))(0 - (signed _BitInt(2))(at_word >> {k} & 1))" for k in range((held - 1).bit_length())]
    return {"pixel_t": 32 * channels}, " " + _counters(at_word=held), [
        "beat_t beat = d0_dout[z];", f"pixel_t {', '.join(masks)};   /* the counter's bits, each over a whole pixel */",
        " ".join(f"pixel_t e{k} = (pixel_t)(beat >> {32 * channels * k});" for k in range(held)), f"beat_t d = (beat_t){_chosen([f'e{k}' for k in range(held)])};",
        f"bit_t used = load & ((at_word == {held - 1}) | {ends}); at_word = used ? 0 : at_word + load;"]


def feeder_c_code(*, n_pos, n_pass, Q, row, words, bases, channels=LANES, chunk=0) -> str:
    """An activation feeder. Port d0 brings `words` pixels, as many in a memory word as fit it whole, which `store` puts away one behind the other in the memory beside the
    module; `look` names the place of one, which comes STORE_LEVELS cycles later, and o takes it: a position. A pass goes over n_pos of them, Q of each row of
    `row`, from the base of the pass on (`bases`: of the passes of one group of output channels), and it takes a pixel as soon as it is there. So the first
    pass runs while the pixels come, and a pass that needs those of another chunk does, too. Every `chunk` of pixels (0: there is one) begins with a new word."""
    ppg, last = len(bases), max(bases) + (n_pos - 1) // Q * row + (n_pos - 1) % Q
    assert last < words, "a pass goes beyond the pixels"
    place, done = max(words, last + row).bit_length(), f"p{STORE_LEVELS}"
    inputs = {"d0_dout": "beat_t", "d0_empty_n": BIT, "look_dout": "beat_t", "o_full_n": BIT}
    outputs = {"d0_read": BIT, "store_din": "beat_t", "store_to": "place_t", "store_write": BIT, "look_from": "place_t", "o_din": "beat_t", "o_write": BIT}
    registers = {"room": BIT, "next": "place_t", **{f"p{j}": BIT for j in range(1, STORE_LEVELS + 1)}}
    n = {"room": "o_full_n[z]", "next": "f_base(j)", "p1": "take", **{f"p{j}": f"p{j - 1}" for j in range(2, STORE_LEVELS + 1)}}
    cut = chunk and words > chunk and chunk % (LANES // channels)       # a chunk's last word isn't full: the feeder counts its pixels
    types, more, unpack = unpacked(channels, f"(of_chunk == {chunk - 1})" if cut else f"(here == {words - 1})")
    if cut:
        more, unpack = f"{more} {_counters(of_chunk=chunk)}", [*unpack, f"of_chunk = load ? (of_chunk == {chunk - 1} ? 0 : of_chunk + 1) : of_chunk;"]
    body = ["bit_t load = d0_empty_n[z], take = room & more & (at < here);   /* a pixel comes, a position goes */", *unpack,
            *(f"{registers[r]} n_{r} = {n[r]};" for r in registers),
            f"d0_read[t] = {'used' if unpack else 'load'}; store_din[t] = {'d' if unpack else 'd0_dout[z]'}; store_to[t] = here; store_write[t] = load;",
            f"look_from[t] = at; o_din[t] = look_dout[z]; o_write[t] = {done};",
            f"bit_t end = take & (k == {n_pos - 1}); place_t step = q == {Q - 1} ? {row - Q + 1} : 1;",
            f"at = end ? next : take ? (place_t)(at + step) : at; q = end ? 0 : take ? (q == {Q - 1} ? 0 : q + 1) : q; k = end ? 0 : take ? k + 1 : k;",
            f"j = end ? (j == {ppg - 1} ? 0 : j + 1) : j; ps = end ? ps + 1 : ps; more = end & (ps == {n_pass}) ? 0 : more;",
            f"here = here + load; left += {done};"]
    return _module([f"/* afeed, a position a cycle: {words} pixels, {n_pass} passes of {n_pos} positions, the first while the pixels come. */"],
                   {"beat_t": 32 * LANES, **types, "place_t": place}, _at_passes("f_base", dict(enumerate(bases)), ppg), inputs, outputs, {"d0_read", "store_write", "o_write"}, registers,
                   _counters({"j": 1 % ppg}, left=n_pos * n_pass, k=n_pos, q=Q, ps=n_pass, j=ppg) + f" place_t here = 0, at = {bases[0]}; bit_t more = 1;{more}"
                   "   /* positions that have left, place in the pass and in the row, passes, the pass after this one; pixels that are there, the place of the next one to go */",
                   body, f"(left == {n_pos * n_pass}) & (here == {words})")


def _any(terms: list) -> str:
    """One of many bits, as a chain or, where that would give the loop a state more, as a tree: from 64 bits on for Bambu's clock."""
    if len(terms) <= 32:
        return " | ".join(terms)
    half = len(terms) // 2
    return f"({_any(terms[:half])}) | ({_any(terms[half:])})"


def deal_c_code(*, groups, cols, n_pass, pixels=0, brings=(), tiles=1, blocks=()) -> str:
    """What deals the beats of a memory port out, straight from its FIFO into the links: a pass's weights, for every column a beat for every group (o<g>), and
    behind those of the passes `brings` the pixels of a chunk, for an activation feeder (a). With tiles the pixels come in `blocks` instead, (pass, beats) each. Where several rows
    of the output are computed at the same time a link has as many readers, which take the same beat."""
    if blocks:
        return _deal_tiles_c_code(groups=groups, cols=cols, n_pass=n_pass, tiles=tiles, blocks=blocks)
    total, (outs, inputs, outputs, open_, give) = n_pass * groups * cols + len(brings) * pixels, _turns(groups, bool(pixels))
    body = [f"bit_t open = {open_}, take = d_empty_n[z] & open;   /* the link whose turn it is has room */", "beat_t d = d_dout[z];", f"d_read[t] = take; {give}",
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


def _turns(groups, pixels) -> tuple:
    """(the links of a dealer, its inputs, its outputs, the C that says whether the one whose turn it is has room, that which gives it the beat)."""
    turns = {f"o{g}": f"{'~pixel' * pixels}{' & ' * (pixels and groups > 1)}{f'(g == {g})' * (groups > 1)}" or "1" for g in range(groups)} | ({"a": "pixel"} if pixels else {})
    return (list(turns), {"d_dout": "beat_t", "d_empty_n": BIT, **{f"{o}_full_n": BIT for o in turns}},
            {"d_read": BIT, **{f"{o}_{x}": kind for o in turns for x, kind in (("din", "beat_t"), ("write", BIT))}},
            _any([f"{o}_full_n[z] & {turn}" for o, turn in turns.items()]),
            " ".join(f"{o}_din[t] = d; {o}_write[t] = take & {turn};" for o, turn in turns.items()))


def _deal_tiles_c_code(*, groups, cols, n_pass, tiles, blocks) -> str:
    """deal_c_code() for an activation feeder that gets its pixels tile by tile: what comes behind a pass is the same in all tiles but the first and the last, which bring
    the pixels of two tiles and none. It is known three cycles after the pass before has ended, and a pass has as many beats."""
    a_tile = n_pass // tiles                                                        # the passes; a pass of zeros can follow the last tile
    behind = [sum(n for at, n in blocks if at == j) for j in range(a_tile * tiles)]
    first, then = behind[:a_tile], behind[a_tile:2 * a_tile] if tiles > 2 else [0] * a_tile
    assert behind == first + then * (tiles - 2) + [0] * a_tile, "the tiles between the first and the last don't bring the same"
    assert groups * cols >= 3, "a pass is over before what comes behind it is known"
    total, (outs, inputs, outputs, open_, give) = n_pass * groups * cols + sum(behind), _turns(groups, True)
    size = max(behind).bit_length()                                                 # of a table's value: the beats less one, and above them if there are any
    tables = {"first": first, "then": then}
    functions, calls, asked = _tables({k: [n and 1 << size | n - 1 for n in v] + [0] for k, v in tables.items()}, "ps")          # and a pass of zeros
    body = [f"bit_t open = {open_}, take = d_empty_n[z] & open;   /* the link whose turn it is has room */", "beat_t d = d_dout[z];", f"d_read[t] = take; {give}",
            f"bit_t weight = take & ~pixel, dealt = weight & (g == {groups - 1}), end = dealt & (c == {cols - 1}), all = take & pixel & (k == much), over = end & (ps == {a_tile - 1});",
            "g = dealt ? 0 : weight ? g + 1 : g; c = end ? 0 : dealt ? c + 1 : c; left += take; k = all ? 0 : take & pixel ? k + 1 : k;",
            f"pixel = end ? (bit_t)(next >> {size}) : all ? 0 : pixel; much = end ? (size_t_)next : much;",
            "next = is_first ? of_first : is_then ? of_then : 0;   /* what is behind this pass */",
            f"{' '.join(calls)} of_first = {asked['first']}; of_then = {asked['then']}; is_first = tile == 0; is_then = (tile > 0) & (tile < {tiles - 1});",
            "ps = over ? 0 : ps + end; tile += over;"]
    start = 1 << size | first[0] - 1 if first[0] else 0
    return _module([f"/* feed, a beat a cycle: a memory port -> {groups} row groups, {cols} beats each a pass; {sum(behind)} beats of pixels -> an activation feeder, behind the weights of "
                    f"{sum(map(bool, behind))} passes of {tiles} tiles */"],
                   {"beat_t": 32 * LANES, "size_t_": size, "what_t": size + 1}, functions, inputs, outputs, {"d_read", *(f"{o}_write" for o in outs)}, {},
                   _counters(left=total, g=groups, c=cols, ps=a_tile, k=max(behind), tile=tiles + 1)
                   + f" bit_t pixel = 0, is_first = 1, is_then = 0; size_t_ much = 0; what_t next = {start}, of_first = {start}, of_then = 0;"
                   + "   /* beats that have gone, group, column, pass of the tile, pixel of the block, tile; it is a pixel's turn */", body, f"left == {total}")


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
