"""Sums of fp32 products that are rounded once a pass: the PE's alternative to fp32 additions, one after another.

A number is a signed integer of 26 bits times a power of 4. A column of a compute group shifts its 16 products to the power of the largest,
in steps of two bits, rounds them to 27 bits, and adds them as integers. It sends the sum as it is, with its power; the drain shifts the
sums of all groups and the output's sum so far to the largest of their powers, adds them, normalises the result and rounds it, to nearest,
to fp32. So one product's rounding never hides another's, and the order doesn't matter. 27 bits are the fewest with which the error is
on average no larger than that of fp32 additions, whatever the products (tests/generator/test_fused_sum.py); the drain needs one bit more,
and keeps two. A result too small for a normal number is +0, one too large is infinite, as with Xilinx's units; an input that is infinite
or not a number gives not-a-number.

The C of each level is a function, with a register after it (compute_group.py, drain.py): one unit that both positions of a pair share.
column() and accumulate() are the same arithmetic in software, for the golden output.

    the group, level 1   take()   an activation as an integer and a power, for all columns       load()  the same for a weight, once a pass
               level 2   keep()   the integer for the next level, for all columns                pair()  two products' powers, and the larger
                         two()    its 10 highest bits x the 8 low bits of the weights of two columns: one DSP for both     one(), small()  of one column
               level 3   high0() to high3()   the integer x the 18 high bits of the weight, and the small product added: one DSP     top()  the largest power
               level 4   align()  a product at the largest power                                 power()  which waits for the sum
               level 5   part0(), part1()   the sums of half of them each                        count()  the bits that round them
               level 6   total()  their sum                                    7  word()  the sum and its power
    the drain, level 1   sum()    a group's sum waits     largest()  the largest of four powers      before()  the output's sum so far as one of them
               level 2   keep()   they wait                                                      top()  the largest power of all
               level 3   align()  a sum at the largest power                                     scale()  the exponent of the result, but for its zeros
               level 4   add()    their sum                                    5  size()   its absolute value and its leading zeros
               level 6   shift()  the leading one to the top                   7  round()  the fp32 word
"""
import collections

import numpy as np

LANES, HALF = 16, 8
KEPT = 27                      # bits of a product that are added, besides its sign
LOW = 8                        # bits of a weight in the small product
SHORT = 16                     # bits of the activation that the small product leaves out
FIELD = 18                     # bits of a small product: the DSP that makes two needs this distance between them
OFFSET = (1 << FIELD - 1) + 1  # makes a small product a positive number; the 1 is for Bambu, which else takes the addition out of the DSP
CUT = 50 - LOW - KEPT - 1      # what the sum of the two products leaves out below the bit that rounds
SIZE, POWER = 32, 8            # bits of a group's sum of 16 products, and of its power
NOT_FINITE = 255               # the power of a sum that is not a number: the largest there is
UNIT = 50 - KEPT - 300         # a sum s with the power t is the number s x 4^t x 2^UNIT: a number is x * 4^q * 2^-150
GUARD = 2                      # bits that the drain keeps below the sums'
BEFORE_SHIFT, BEFORE_POWER = 5, 61     # an fp32 number, the integer x and the power q, is the sum x << BEFORE_SHIFT with the power q + BEFORE_POWER
COLUMN_UNITS = {"pair": HALF, "align": LANES, **dict.fromkeys(("top", "power", "part0", "part1", "count", "total", "word"), 1)}
LEAST_LANES = 2                # of a sum: one product isn't one
NAN = 0x7FC00000
WORD, LONG = ("static unsigned{} __attribute__((noinline)) ".format(t) for t in ("", " long long"))


def small_unit(i, m, channels, lut_lanes) -> str:
    """The function that makes the small product of lane i for channel m: the first lut_lanes lanes have it in LUTs, the others in a DSP
    that two channels share; the last of an odd number of channels has one of its own."""
    return "small" if i < lut_lanes else "one" if m == channels - 1 and channels % 2 else "two"


def high_unit(i, m, channels, lut_lanes) -> str:
    """The function that finishes the product of lane i for channel m: which of a pair of lanes it is, and whose small product it takes."""
    return f"high{i % 2 + 2 * (m % 2 and small_unit(i, m, channels, lut_lanes) == 'two')}"


def halves_of(lanes) -> tuple:
    """How many of the products part0() adds, and part1()."""
    return (lanes + 1) // 2, lanes // 2


def dsps(channels, positions, lut_lanes, lanes=LANES) -> int:
    """A group's DSPs."""
    return positions * (lanes * channels + (lanes - lut_lanes) * ((channels + 1) // 2))


def options(units) -> str:
    """Bambu's options: every function is a unit of its own, as many as run in one state."""
    return f"--pipelining={','.join(f'f_{u}' for u in units)} -C={','.join(f'f_{u}={n}' for u, n in units.items())}"


def group_options(channels, positions, lut_lanes) -> str:
    """For a group with so many output channels, which computes so many positions at a time."""
    small, high = (collections.Counter(f(i, m, channels, lut_lanes) for m in range(channels) for i in range(LANES)) for f in (small_unit, high_unit))
    small["two"] //= 2
    return options({"take": LANES * positions, "keep": LANES * positions, "load": LANES, "fresh": 1,
                     **{u: n * positions for u, n in {**small, **high}.items() if n}, **{u: n * channels * positions for u, n in COLUMN_UNITS.items()}})


def powers(inputs) -> list:
    """The groups' powers that each largest() unit compares: at most four, two comparisons in turn. The last may see one twice."""
    n = min(inputs, 4)
    return [[min(i + j, inputs - 1) for j in range(n)] for i in range(0, inputs, n)]


def drain_options(inputs) -> str:
    return options({"sum": inputs, "largest": len(powers(inputs)), "before": 1, "keep": inputs + 1, "top": 1, "align": inputs + 1, "scale": 1, "add": 1, "size": 1, "shift": 1, "round": 1})


def _tree(names, inputs, kind, name, node):
    """A tree over names, `inputs` a node, node(inputs) being its C expression -> (its lines, the root's name)."""
    lines, k = [], 0
    while len(names) > 1:
        groups, names = [names[i:i + inputs] for i in range(0, len(names), inputs)], []
        for g in groups:
            lines.append(f"    {kind} {name}{k} = {node(g)};")
            names.append(f"{name}{k}")
            k += 1
    return lines, names[0]


def _largest(names) -> tuple:
    return _tree(names, 2, "unsigned", "x", lambda v: f"{v[0]} > {v[1]} ? {v[0]} : {v[1]}" if len(v) > 1 else v[0])


def _signed(name, bits) -> str:
    """The C of an int with the value of the low `bits` bits of name, as a signed number."""
    return f"((int)({name} << {32 - bits}) >> {32 - bits})"


def _each(form, n=LANES, at=0) -> str:
    return ", ".join(form.format(i) for i in range(at, at + n))


def _number() -> str:
    """The C that takes the fp32 word f apart: e its exponent, x its integer."""
    return "    unsigned e = f >> 23 & 255, m = e == 0 ? 0 : ((f & 0x7FFFFF) | 0x800000) << (e & 1), x = ((f >> 31 ? ~m : m) + (f >> 31)) & 0x3FFFFFF;"


def group_functions(channels, lut_lanes=0, lanes=LANES) -> str:
    """The functions of a group whose columns add `lanes` products each. An odd one is a pair with a product that is zero."""
    assert lanes >= LEAST_LANES
    small, high = ({f(i, m, channels, lut_lanes) for m in range(channels) for i in range(lanes)} for f in (small_unit, high_unit))
    pairs, (first, second) = (lanes + 1) // 2, halves_of(lanes)
    largest, top = _largest([f"(p{i} >> 16 & 255)" for i in range(pairs)])
    (halves, total), (others, rest) = (_tree([f"({_signed(f'y{i}', KEPT + 2)} >> 1)" for i in range(n)], 3, "int", "s", " + ".join) for n in (first, second))
    mask, h = f"0x{(1 << KEPT + 2) - 1:X}", "    unsigned h = (unsigned)(a >> 35);"
    power = "    unsigned q = e >> 1 | (unsigned)(e == 0) << 7 | (unsigned)(e == 255) << 8;"
    lines = [
        f"/* the sum of {lanes} products: see fused_sum.py. q: a power of 4 (7 bits), zero, no finite number; t: the largest power, no finite number */",
        LONG + "f_take(unsigned f)   /* the integer 26, q 9, its highest bits, rounded, 11 */", "{", _number(), power,
        f"    unsigned h = ({_signed('x', 26)} + {1 << SHORT - 1}) >> {SHORT};",
        "    return x | (unsigned long long)q << 26 | (unsigned long long)(h & 0x7FF) << 35;", "}",
        LONG + "f_load(unsigned f)   /* the integer 26, q 9 bits */", "{", _number(), power, "    return x | (unsigned long long)q << 26;", "}",
        WORD + "f_fresh(unsigned k)   /* one unit: its second use is in the pair's other state */",
        "{ return k == 0; }",
        WORD + "f_keep(unsigned long long a)", "{ return (unsigned)a & 0x3FFFFFF; }",
        "/* a, b: what f_take gives; w, v: a weight's low bits 8, q 9 bits */",
        WORD + "f_pair(unsigned long long a, unsigned w, unsigned long long b, unsigned v)   /* two powers 8 each, the larger 8, no finite number 1 bits */", "{",
        "    unsigned p = (unsigned)(a >> 26), q = w >> 8, r = (unsigned)(b >> 26), s = v >> 8;",
        "    unsigned e0 = (p | q) >> 7 & 1 ? 0 : (p & 127) + (q & 127), e1 = (r | s) >> 7 & 1 ? 0 : (r & 127) + (s & 127);",
        "    return e0 | e1 << 8 | (e0 > e1 ? e0 : e1) << 16 | ((p | q | r | s) >> 8 & 1) << 24;", "}"]
    if "two" in small:
        # the sign is v's last bit, set only if its sum is not a number: with a sign Bambu makes the product a signed one, which fits a DSP
        lines += [LONG + f"f_two(unsigned long long a, unsigned w, unsigned v)   /* a's highest bits x w, x v, {FIELD} bits each, both with {OFFSET} added */", "{", h,
                  f"    unsigned x = (w & 255) | (v & 255) << {FIELD} | (v >> 16 & 1) << {FIELD + 8};",
                  f"    long long p = (long long){_signed('h', 11)} * (long long){_signed('x', FIELD + 9)} + {OFFSET + (OFFSET << FIELD)}LL;",
                  f"    return (unsigned long long)p & 0x{(1 << 2 * FIELD + 2) - 1:X}ULL;", "}"]
    if "one" in small:
        lines += [WORD + "f_one(unsigned long long a, unsigned w)", "{", h, f"    return (unsigned)({_signed('h', 11)} * (int)(w & 255) + {OFFSET}) & 0x{(1 << FIELD) - 1:X};", "}"]
    if "small" in small:                             # each addition takes two rows of the product, as one LUT a bit can
        lines += [WORD + "f_small(unsigned long long a, unsigned w)   /* the same in LUTs */", "{", h, f"    int b = {_signed('h', 11)};",
                  *[f"    int r{k} = (w & {1 << 2 * k} ? b : 0) + (w & {2 << 2 * k} ? b << 1 : 0);" for k in range(4)],
                  "    int s = r0 + (r1 << 2) + (r2 << 4);", f"    return (unsigned)(s + (r3 << 6) + {OFFSET}) & 0x{(1 << FIELD) - 1:X};", "}"]
    lines += [line for k in range(4) if f"high{k}" in high for line in (
        LONG + f"f_high{k}(unsigned a, unsigned w, unsigned long long s, unsigned p)   /* lane {k % 2} of a pair: the product {KEPT + 2}, its power 8 bits */", "{",
        f"    unsigned l = (unsigned){f'(s >> {FIELD})' if k // 2 else 's'} & 0x{(1 << FIELD) - 1:X};",
        f"    long long m = (long long){_signed('a', 26)} * (long long){_signed('w', 18)} + ((long long){_signed(f'(l ^ {1 << FIELD - 1})', FIELD)} << {SHORT - LOW} | 1);",
        f"    return ((unsigned long long)(m >> {CUT}) & {mask}) | (unsigned long long)(p >> {8 * (k % 2)} & 255) << {KEPT + 2};", "}")]
    return "\n".join(lines + [
        WORD + f"f_top({_each('unsigned p{}', pairs)})", "{", *largest,
        f"    return {top} | (({' | '.join(f'p{i}' for i in range(pairs))}) >> 24 & 1) << 8;", "}",
        WORD + "f_power(unsigned t)", "{ return t & 511; }",
        WORD + "f_align(unsigned long long m, unsigned t)", "{",
        f"    unsigned d = ((t & 255) - ((unsigned)(m >> {KEPT + 2}) & 255)) & 255, s = d >> 4 ? 15 : d & 15;",
        f"    return (unsigned)({_signed('(unsigned)m', KEPT + 2)} >> 2 * s) & {mask};", "}",
        LONG + f"f_part0({_each('unsigned y{}', first)}, unsigned t)   /* a sum {SIZE}, t 9 bits */", "{", *halves,
        f"    return (unsigned){total} | (unsigned long long)t << {SIZE};", "}",
        WORD + f"f_part1({_each('unsigned y{}', second)})", "{", *others, f"    return (unsigned){rest};", "}",
        WORD + f"f_count({_each('unsigned y{}', lanes)})", f"{{ return {' + '.join(f'(y{i} & 1)' for i in range(lanes))}; }}",
        LONG + f"f_total(unsigned long long a, unsigned b, unsigned n)   /* the sum {SIZE}, t 9 bits */",
        f"{{ return (unsigned)((unsigned)a + b + (n & 31)) | (a >> {SIZE}) << {SIZE}; }}",
        LONG + f"f_word(unsigned long long v)   /* the sum {SIZE}, its power {POWER} bits, {NOT_FINITE} if it is not a number */", "{",
        f"    unsigned t = (unsigned)(v >> {SIZE}) & 511;",
        f"    return (unsigned)v | (unsigned long long)(t >> 8 ? {NOT_FINITE} : t) << {SIZE};", "}", ""])


def _drain_bits(inputs) -> int:
    """Of the sum of the groups' sums and the one so far: whole hexadecimal digits, for its leading zeros."""
    return -(-(SIZE + GUARD + inputs.bit_length()) // 4) * 4


def _first(inputs) -> int:
    """256 + the exponent of the drain's result, if the first bit of its sum is one and the largest power is 0."""
    return 256 + 127 + _drain_bits(inputs) - 1 + UNIT - GUARD


def drain_functions(inputs) -> str:
    bits, wide, ns = _drain_bits(inputs), SIZE + GUARD, inputs + 1
    digits, rest, mask = bits // 4, bits - 25, f"0x{(1 << bits) - 1:X}ULL"  # rest: the bits below the one that decides the rounding
    largest, some = _largest([f"(t{i} & 255)" for i in range(len(powers(inputs)[0]))])
    highest, top = _largest([*(f"(t{i} & 255)" for i in range(len(powers(inputs)))), f"((unsigned)(v >> {SIZE}) & 255)"])
    sums, total = _tree([f"((long long)(y{i} << {64 - wide}) >> {64 - wide})" for i in range(ns)], 3, "long long", "s", " + ".join)
    first = lambda what: "".join(f"h{j} ? {what(j)} : " for j in range(digits - 1)) + str(what(digits - 1))            # noqa: E731
    return "\n".join([
        f"/* the sum of {inputs} groups' sums and the one so far, rounded once: see fused_sum.py. A sum: {SIZE} bits, its power {POWER} ({NOT_FINITE}: not a number) */",
        LONG + "f_sum(unsigned s, unsigned t)", f"{{ return s | (unsigned long long)(t & 255) << {SIZE}; }}",
        LONG + "f_before(unsigned f)   /* an fp32 number as such a sum */", "{", _number(),
        f"    unsigned t = e == 0 ? 0 : e == 255 ? {NOT_FINITE} : (e >> 1) + {BEFORE_POWER};",
        f"    return (unsigned)({_signed('x', 26)} << {BEFORE_SHIFT}) | (unsigned long long)t << {SIZE};", "}",
        LONG + "f_keep(unsigned long long v)", f"{{ return v & 0x{(1 << SIZE + POWER) - 1:X}ULL; }}",
        WORD + f"f_largest({_each('unsigned t{}', len(powers(inputs)[0]))})", "{", *largest, f"    return {some};", "}",
        WORD + f"f_top({_each('unsigned t{}', len(powers(inputs)))}, unsigned long long v)", "{", *highest, f"    return {top};", "}",
        WORD + "f_scale(unsigned t)   /* the exponent of the result + 256 if its first bit is one 10, no finite number 1 bits */",
        f"{{ return ((t & 255) * 2 + {_first(inputs)}) | (unsigned)((t & 255) == {NOT_FINITE}) << 10; }}",
        LONG + f"f_align(unsigned long long v, unsigned t)   /* {wide} bits */", "{",
        f"    unsigned d = ((t & 255) - ((unsigned)(v >> {SIZE}) & 255)) & 255, s = d >> 4 ? 15 : d & 15;",
        f"    return (unsigned long long)(((long long)(int)(unsigned)v << {GUARD}) >> 2 * s) & 0x{(1 << wide) - 1:X}ULL;", "}",
        LONG + f"f_add({_each('unsigned long long y{}', ns)}, unsigned k)   /* the sum {bits}, k 11 bits */", "{", *sums,
        f"    return (unsigned long long){total} & {mask} | (unsigned long long)k << {bits};", "}",
        LONG + f"f_size(unsigned long long v)   /* the absolute value {bits}, its leading zeros 6, its sign 1, k 11 bits */", "{",
        f"    unsigned long long s = v & {mask}, a = (v >> {bits - 1} & 1 ? 0 - s : s) & {mask};",
        *[f"    unsigned h{j} = (unsigned)(a >> {bits - 4 - 4 * j}) & 15;" for j in range(digits)],
        f"    unsigned j = {first(lambda j: j)}, h = {first(lambda j: f'h{j}')}, lz = 4 * j + (h & 8 ? 0 : h & 4 ? 1 : h & 2 ? 2 : 3);",
        f"    return a | (unsigned long long)(lz | (unsigned)(v >> {bits - 1} & 1) << 6 | ((unsigned)(v >> {bits}) & 2047) << 7) << {bits};", "}",
        LONG + "f_shift(unsigned long long v)   /* the 24 bits of the result, round up 1, its sign 1, no finite number 1, the exponent + 256 10 bits */", "{",
        f"    unsigned r = (unsigned)(v >> {bits}), lz = r & 63;", f"    unsigned long long a = (v & {mask}) << lz & {mask};",
        f"    unsigned m = (unsigned)(a >> {bits - 24}), up = (unsigned)(a >> {rest}) & 1 & ((a & {(1 << rest) - 1}) != 0 | (m & 1));",
        "    unsigned e = ((r >> 7) & 1023) - lz;",
        "    return m | up << 24 | ((r >> 6) & 1) << 25 | ((r >> 17) & 1) << 26 | (unsigned long long)(e & 1023) << 27;", "}",
        WORD + "f_round(unsigned long long v)", "{",
        "    unsigned m = (unsigned)v & 0xFFFFFF, e = (unsigned)(v >> 27) & 1023;",
        "    unsigned r = ((e - 256) << 23) + (m & 0x7FFFFF) + ((unsigned)(v >> 24) & 1);",
        "    r = (e > 510 | (r >> 23) == 255 ? 0x7F800000 : r) | ((unsigned)(v >> 25) & 1) << 31;",
        f"    return (unsigned)(v >> 26) & 1 ? 0x{NAN:X} : (m >> 23) == 0 | e <= 256 ? 0 : r;", "}", ""])


def _parts(v):
    """fp32 numbers -> (integers, powers of 4, which are zero or too small for a normal number, which are not finite)"""
    v = np.asarray(v, np.float32).view(np.uint32).astype(np.int64)
    e = v >> 23 & 255
    m = (v & 0x7FFFFF | 0x800000) << (e & 1)
    return np.where(e == 0, 0, np.where(v >> 31 & 1, -m, m)), e >> 1, e == 0, e == 255


def column(x, w) -> tuple:
    """A column in software: x and w, fp32 arrays whose first axis is the lanes and which broadcast -> (the sums, their powers)."""
    (x, qx, x0, strange_x), (w, qw, w0, strange_w) = _parts(x), _parts(w)
    power = np.where(x0 | w0, 0, qx + qw)
    top = power.max(0)
    small = (x + (1 << SHORT - 1) >> SHORT) * (w & (1 << LOW) - 1)
    product = x * (w >> LOW) + (small + 1 << SHORT - LOW) + 1 >> CUT
    product >>= 2 * np.minimum(top - power, 15)
    return ((product >> 1) + (product & 1)).sum(0), np.where((strange_x | strange_w).any(0), NOT_FINITE, top)


def accumulate(before, sums):
    """The drain in software: the fp32 sums so far (None: the first pass) and [column() of each group] -> the fp32 sums."""
    if before is not None:
        x, q, zero, strange = _parts(before)
        sums = [*sums, (x << BEFORE_SHIFT, np.where(zero, 0, np.where(strange, NOT_FINITE, q + BEFORE_POWER)))]
    top = np.maximum.reduce([t for _, t in sums])
    total = sum(s << GUARD >> 2 * np.minimum(top - t, 15) for s, t in sums)
    size = np.abs(total)
    length = np.frexp(size.astype(np.float64))[1].astype(np.int64)                       # its bits: exact, it has fewer than 53
    m = size << (52 - length)                        # the leading one at bit 51
    kept, rest = m >> 28, m & (1 << 28) - 1
    up = (rest > 1 << 27) | (rest == 1 << 27) & (kept & 1)
    exponent = 2 * top + UNIT - GUARD + length - 1 + 127         # of the leading one, as fp32 has it
    bits = (exponent << 23) + (kept & 0x7FFFFF) + up
    bits = np.where((exponent > 254) | (bits >> 23 == 255), 0x7F800000, bits) | (total < 0) * (1 << 31)
    return np.where(top == NOT_FINITE, NAN, np.where((size == 0) | (exponent <= 0), 0, bits)).astype(np.uint32).view(np.float32)
