"""The activation feeder that gives the pixels of SEVERAL taps of the filter in every cycle, from one stream of the memory, as a loop of one state (one_state.py).

The taps of a chunk need the same pixels: at output position (p, q) tap (r, s) takes pixel (p + r, q + s). So one feeder is enough for them:
  * along the rows, `taps_r` taps read as many rows of the input at once. The rows lie in as many banks, row h in bank h mod taps_r, and what the banks give is turned to
    the taps: tap j takes bank (b + j) mod taps_r, b being the bank of the first tap's row;
  * along the columns, a pixel goes to all `taps_s` taps in the same cycle, and each takes those of its own window: tap i starts i pixels later and ends i
    pixels later. The FIFOs of the groups hold the difference. So a row takes taps_s - 1 cycles more.

Several rows of the output can be computed at the same time, with the same weights: row p + n of them needs the pixels that tap r + n of row p takes. So the feeder gives the pixels of
as many more rows, as if the filter had them, and goes on by so many rows after each.

And several positions side by side, N of them, position N k + n in set n. Then the feeder reads N pixels of a row as one wide pixel: tap i of set n takes pixel (i + n) mod N of a wide one, and
(i + n) div N wide ones after the one of position N k. So the wide pixels are read as the single ones are, and a tap's window depends on i + n. A pass whose first tap is in column s of the
filter begins at wide pixel s div N, and if s isn't a multiple of N the pixels of every wide one are turned by s mod N, as the banks are for the rows: the places that come round take theirs
a cycle later.
From a port of more than 512 bits Bambu takes pieces of up to 64 bits only, not a pixel: a bank is then as many memories, each with some of the pixels of every wide one, which are read together.

And the input may be larger than the memory: the output is computed in tiles of rows, one after the other, without a new start. The rows of a chunk lie in a ring:
while the passes over a tile run, the rows that the next one needs besides come and take the places of those that only the tile before needed.

One cycle is short for the end of a row, of a pass and of a tile together. So whether a step is the last one of its row, a row the last one of its pass and so on is a
register, and what follows then (the next row's places, the next pass's start) waits in registers that are right a few cycles after the row, or the pass, has begun.
"""
import re

from generator import fused_sum
from generator.one_state import BIT, LANES, STORE_LEVELS, _module, _tables, unpacked

SETTLED = 10                   # cycles after the start of a pass in which the start of the next one is known
AT_ONCE = 64                   # bits: Bambu reads a register as wide as this in the state that needs it, and a wider one a state later. So a word waits in parts


def ring_rows(banks, tiles, first_rows, next_rows) -> int:
    """The rows of a chunk that the memory holds: those of a tile and the new ones of the next, whole rows of banks; with one tile, all."""
    return -(-(first_rows + (next_rows if tiles > 1 else 0)) // banks) * banks


def _bits(n) -> int:
    """The bits of a counter that counts to n: Bambu gives a loop with one of 17 to 20 bits a second state."""
    return 24 if 16 < n.bit_length() < 24 else max(1, n.bit_length())


def in_one_memory(channels, out_columns) -> int:
    """How many of the pixels side by side lie in one memory: as many as a word of 512 bits holds, whole."""
    return min(out_columns, 1 << (LANES // channels).bit_length() - 1)


def ports(sources) -> list:
    """[(group, column of the filter, [(row of the filter, first channel, channels, the lane of the link where they begin), ...]), ...]: what each port o<k> gives. sources: for each group
    that the feeder serves the (row, column, first channel, channels) of its lanes, in their order. A group has a port for each column of the filter: its pixels come in other cycles."""
    out = []
    for g, own in enumerate(sources):
        for column in dict.fromkeys(s for _, s, _, _ in own):
            of = [(r, first, n) for r, s, first, n in own if s == column]
            out.append((g, column, [(*x, sum(n for *_, n in of[:k])) for k, x in enumerate(of)]))
    return out


def a_group_for_each_tap(taps_r, taps_s, channels=LANES) -> list:
    return [[(j, i, 0, channels)] for j in range(taps_r) for i in range(taps_s)]


def c_code(*, Q, row, n_pos, tiles, n_mb, chunks, passes, taps_r, taps_s, first_rows, next_rows, channels=LANES, sources=None, out_rows=1, out_columns=1, wide=1, masters=1) -> str:
    """Port d0 brings the pixels, of so many channels, as many in a memory word as fit it whole: for every tile, for every one of its `chunks`, the new rows of `row` pixels, which begin a
    new word: first_rows in the first tile, next_rows in the others. A pass goes over n_pos positions, Q in a row, and `passes` are the (chunk, first row, first column) of those of a group
    of output channels; there are n_mb groups in a tile. The output ports are those of ports(sources): of a position's pixels for the taps (first row + j, first column + i) the channels
    that a group takes. By default every tap has a group for itself, of all channels, and port o<j * taps_s + i>.
    out_rows: the rows of the output that are computed at the same time, n_pos positions of each in a pass; row j of the pixels is then for tap j of the first, j - 1 of the second ...
    out_columns: the positions side by side that are computed at the same time, Q and n_pos counting those of all and of each. The columns of `sources` are then those of the pixels, counted
    from the one that tap `first column` of the first of them takes: by default a port for each of the taps_s + out_columns - 1.
    wide: the pixels that are put away at once, all those that `masters` ports d<i> bring in a cycle; a row then begins at port d0, and `row` counts what fills its last words, too. They
    are one word of a bank, which has as many places as the next power of two: the reader, which counts places, passes over those that are left."""
    B, many, N = taps_r + out_rows - 1, tiles > 1, out_columns
    each, shifts = channels, [s % N for *_, s in passes]                             # by how much a pass turns the pixels side by side. If it does, the column says when a port's pixels come
    shifted = any(shifts)
    sources = [[(j, i if shifted else i // N, i % N * channels + first, n) for j, i, first, n in own] for own in sources or a_group_for_each_tap(B, taps_s + N - 1, channels)]
    whole, held, of_word = wide > 1, wide // masters, 32 * channels * (wide // masters)         # a memory word goes as it is; its pixels, if they go together; its bits
    assert row % wide == wide % masters == 0 and held * channels <= LANES
    assert N == 1 or Q % N == wide % N == 0, "a row is a whole number of wide pixels"
    # from here on a pixel is a wide one, in so many memories; of each these many channels
    memories, part = N // in_one_memory(channels, N), channels * in_one_memory(channels, N)
    assert memories == 1 or held % in_one_memory(channels, N) == 0 or in_one_memory(channels, N) % held == 0, "a memory would need parts of a word"
    Q, row, channels, taps_s, wide, passes = Q // N, row // N, channels * N, (taps_s + N - 2 + max(shifts)) // N + 1, wide // N, [(c, r, s // N) for c, r, s in passes]
    ring, store = ring_rows(B, tiles, first_rows, next_rows), STORE_LEVELS + (wide > 1)
    low, row_words = (wide - 1).bit_length(), row // wide                           # the places of a word, as a power of two; the words of a row
    left_over, a_row = (1 << low) - wide, row_words << low                           # the places of a word without a pixel; those of a row
    def place(x): return (x // wide << low) + x % wide
    ppg, bank_rows, stride = len(passes), ring // B, ring // B * a_row
    given_by = ports(sources)
    rows, outs = -(-n_pos // Q), range(len(given_by))
    last, steps = n_pos - (rows - 1) * Q, n_pos + rows * (taps_s - 1)                # positions of the last row of a pass; the cycles of a pass
    n_pass, total_rows = tiles * n_mb * ppg, chunks * (first_rows + (tiles - 1) * next_rows)
    (c0, r0, s0), g0 = passes[0], passes[0][1] // B                                  # where the first pass starts, and the row of its bank
    turns = any(r % B for _, r, _ in passes)         # a pass can begin in another bank than the first
    assert c0 == 0
    assert max(r for _, r, _ in passes) + (rows - 1) * out_rows + B <= first_rows, "a pass goes beyond the rows"
    assert steps > SETTLED + turns and min(Q + taps_s - 1, row_words + 2 * (wide > 1) - (many and chunks > 1)) > 3, "a row or a pass is over before what follows it is known"
    # the loader may be a tile ahead of the passes. These may be ahead of it, too: they don't wait for the last rows of a tile, or the end of one, if no pass takes them.
    # `ahead` counts from a number that leaves room for that, and the loader waits when its highest bit is set
    taken = [max((r + (rows - 1) * out_rows + B - 1, s + last + taps_s - 2) for k, r, s in passes if k == c) for c in {c for c, _, _ in passes}]      # the last row and pixel of each chunk
    spare = max(first_rows - 1 - h + (x < row - 1) for h, x in taken)
    high = (-(-spare // next_rows) + 1).bit_length() if many else 1
    # without a turn every row of the filter is always in the same bank: there are as many as the rows of the output, and a tile, or a chunk that is one, has whole steps of them
    turned = B > 1 and (out_rows < B or turns or many and next_rows % B > 0)
    levels = store + turned + shifted
    types = {"beat_t": 32 * LANES, "place_t": _bits(chunks * stride + 2 * a_row), "ring_t": _bits(2 * bank_rows), "bank_t": _bits(2 * B), "col_t": _bits(a_row + taps_s + 1), "row_t": _bits(max(rows, first_rows) + 1),
             "count_t": _bits(total_rows + 2 * first_rows + chunks * next_rows), "pass_t": _bits(n_pass), "one_t": _bits(ppg), "chunk_t": _bits(chunks), "block_t": _bits(n_mb), "left_t": _bits(n_pass * steps), "ahead_t": high + 1, **({"half_t": 32, "shift_t": _bits(N - 1)} if shifted else {}), **({"part_t": AT_ONCE} if turned else {})}
    if whole:
        types |= {"word_t": of_word, "wide_t": max(32 * part * wide, 32 * LANES)}
    kept_t = "wide_t" if whole else "beat_t"
    of_bank = [(k, u, f"{k}m{u}" if memories > 1 else str(k)) for k in range(B) for u in range(memories)]       # (the bank, which part of its words, the name of the memory)
    inputs = {**{f"d{i}_{x}": kind for i in range(masters) for x, kind in (("dout", "beat_t"), ("empty_n", BIT))}, **{f"look{m}_dout": "beat_t" for *_, m in of_bank}, **{f"o{k}_full_n": BIT for k in outs}}
    outputs = {**{f"d{i}_read": BIT for i in range(masters)}, **{f"store{m}_{x}": kind for *_, m in of_bank for x, kind in (("din", kept_t), ("to", "place_t"), ("write", BIT))},
               **{f"look{m}_from": "place_t" for *_, m in of_bank}, **{f"o{k}_{x}": kind for k in outs for x, kind in (("din", "beat_t"), ("write", BIT))}}

    # ---- registers that take a new value in every cycle: what is on its way (v<i>_<l>: tap i takes the pixel at level l; t<e>_<l>: bit e of the bank of the first tap's row) ...
    on_way = {"room": (BIT, " & ".join(f"o{k}_full_n[z]" for k in outs)), "p1": (BIT, "take"), **{f"p{lv}": (BIT, f"p{lv - 1}") for lv in range(2, levels + 1)}}
    def window(i):              # the steps of a row in which a tap of window i takes its pixels
        ends = [f"(q < {n + i}){' & ' + on if on else ''}" for n, on in (((Q, "~pl"), (last, "pl")) if last != Q else ((Q, ""),))] if i < taps_s - 1 else ["1"]
        return [f"(q >= {i})"] * (i > 0) + [f"({' | '.join(ends)})"] * (ends != ["1"])
    for i in range(taps_s if taps_s > 1 else 0):
        on_way |= {f"v{i}_1": (BIT, " & ".join(["take", *window(i)])), **{f"v{i}_{lv}": (BIT, f"v{i}_{lv - 1}") for lv in range(2, levels + 1)}}
    for o in sorted({o for _, o, _ in given_by if o % N} if shifted else ()):        # column o's are those of window o div N, or of the next one if the turn brings them round
        now, then = (" & ".join(window(i)) or "1" for i in (o // N, o // N + 1))
        on_way |= {f"y{o}_1": (BIT, f"take & (late{o % N} ? {then} : {now})"), **{f"y{o}_{lv}": (BIT, f"y{o}_{lv - 1}") for lv in range(2, levels + 1)}}
    for e in range((N - 1).bit_length() * shifted):
        on_way |= {f"h{e}_1": (BIT, f"h >> {e} & 1"), **{f"h{e}_{lv}": (BIT, f"h{e}_{lv - 1}") for lv in range(2, levels)}}
    for e in range((B - 1).bit_length() if turned else 0):
        on_way |= {f"t{e}_1": (BIT, f"b >> {e} & 1"), **{f"t{e}_{lv}": (BIT, f"t{e}_{lv - 1}") for lv in range(2, store + 1)}}
    # the turn by b, two bits of it at a time: one of four words is a LUT for each bit of a word, one of two or three half a LUT
    # (each bank is read once, before: Bambu can't take what the compiler makes of `t ? *a : *b`. From four banks on the words are cut in parts before: of whole words the compiler
    # narrows some of the choices itself and leaves others, and so has a part of the bits twice)
    parts, words = range(-(-32 * part // AT_ONCE)), [f"beat_t r{m} = look{m}_dout[z];" for *_, m in of_bank * turned]
    for u in range(memories * turned):
        tag = f"m{u}" if memories > 1 else ""
        given = [f"r{k}{tag}" for k in range(B)]
        for e in range(0, (B - 1).bit_length(), 2):
            names, one_of = [f"u{e}_{j}{tag}" for j in range(B)], lambda j: [given[(j + (d << e)) % B] for d in range(4)]               # noqa: E731, B023
            bit, next_bit = f"t{e}_{store}", f"t{e + 1}_{store}"
            choice = "{1} ? {0[1]} : {0[0]}" if B - 1 < 2 << e else "{2} ? ({1} ? {0[3]} : {0[2]}) : ({1} ? {0[1]} : {0[0]})"
            if B > 3:
                if e == 0:
                    words += [" ".join(f"part_t {given[k]}_{i} = (part_t)({given[k]} >> {AT_ONCE * i});" for i in parts) for k in range(B)]
                words += [" ".join(f"part_t {names[j]}_{i} = {choice.format([f'{x}_{i}' for x in one_of(j)], bit, next_bit)};" for i in parts) for j in range(B)]
            else:
                words += [f"beat_t {names[j]} = {choice.format(one_of(j), bit, next_bit)};" for j in range(B)]
            given = names
        for j in range(B):
            on_way |= {f"w{j}_{u * len(parts) + i}": ("part_t", f"{given[j]}_{i}" if B > 3 else f"(part_t)({given[j]} >> {AT_ONCE * i})") for i in parts}
    def half(j, c):             # channel c of the wide pixel for row j, as the turn by b leaves it
        u, c = divmod(c, part)
        return f"(unsigned)(w{j}_{u * len(parts) + c // 2} >> {32 * (c % 2)})" if turned else f"(unsigned)(r{j}{f'm{u}' * (memories > 1)} >> {32 * c})"
    # the turn of the pixels side by side, in the same way, a channel at a time
    if shifted:
        words += [f"beat_t r{m} = look{m}_dout[z];" for *_, m in of_bank * (not turned)]
        for j in range(B):
            given = [f"i{j}_{c}" for c in range(channels)]
            words += [" ".join(f"half_t {x} = {half(j, c)};" for c, x in enumerate(given))]
            for e in range(0, (N - 1).bit_length(), 2):
                names, one_of = [f"i{j}_{c}_{e}" for c in range(channels)], lambda c: [given[(c + (d << e) * each) % channels] for d in range(4)]         # noqa: E731, B023
                bit, next_bit = f"h{e}_{levels - 1}", f"h{e + 1}_{levels - 1}"
                choice = "{1} ? {0[1]} : {0[0]}" if N - 1 < 2 << e else "{2} ? ({1} ? {0[3]} : {0[2]}) : ({1} ? {0[1]} : {0[0]})"
                words += [" ".join(f"half_t {x} = {choice.format(one_of(c), bit, next_bit)};" for c, x in enumerate(names))]
                given = names
            on_way |= {f"a{j}_{c}": ("half_t", x) for c, x in enumerate(given)}
    # ... the next row of the reader and of the loader ...
    follow = {"lo_1": ("place_t", "turn ? hi : lo" if turned else "hi"),
              "hi_1": ("place_t", f"turn ? ({f'g == {(bank_rows - 2) % bank_rows}' if many else '0'} ? cb : (place_t)(hi + {a_row})) : hi"),
              "g_1": ("ring_t", f"turn ? (g == {bank_rows - 1} ? (ring_t)0 : (ring_t)(g + 1)) : g"),
              "bw_1": ("bank_t", "turnw ? (bank_t)0 : (bank_t)(bw + 1)"), "gw_1": ("ring_t", f"turnw ? (gw == {bank_rows - 1} ? (ring_t)0 : (ring_t)(gw + 1)) : gw"),
              "low_1": ("place_t", f"turnw ? ({f'gw == {bank_rows - 1}' if many else '0'} ? cbw : (place_t)(low + {row_words})) : low")}
    in_words = stride >> low                         # the loader counts whole words
    if many and chunks > 1:
        follow |= {"low_t": ("place_t", f"low_1 - {(chunks - 1) * in_words}"), "low_n": ("place_t", f"low_1 - {(chunks - 2) * in_words}")}
    # ... and the start of the next pass: row n_g of bank n_b, whose first place is n_lo, that of the row below it n_hi, and that of its chunk n_c
    per_pass = {"rows": [r // B for _, r, _ in passes], "chunk": [c * stride for c, _, _ in passes], "column": [place(s) for _, _, s in passes],
                "first": [c * first_rows + r + B - 1 for c, r, _ in passes], **({"next": [c * next_rows + r + B - 1 for c, r, _ in passes]} if many else {}),
                **({"bank": [r % B for _, r, _ in passes]} if turns else {}), **({"shift": shifts} if shifted else {})}
    functions, calls, at = _tables(per_pass, "j")
    if turns:
        follow |= {"n_ba": ("bank_t", f"{'hb + ' * many}{at['bank']}"), "n_b": ("bank_t", f"n_ba >= {B} ? n_ba - {B} : n_ba" if many else "n_ba")}
    if shifted:
        follow |= {"n_h": ("shift_t", at["shift"])}
    follow |= {"ended": (BIT, "end"), "n_a": ("ring_t", f"{'hg + ' * many}{at['rows']}{f' + (n_ba >= {B})' * (turns and many)}"), "n_g": ("ring_t", f"n_a >= {bank_rows} ? n_a - {bank_rows} : n_a" if many else "n_a"),
               "n_c": ("place_t", at["chunk"]), "n_s": ("col_t", at["column"]), "n_lo": ("place_t", f"n_c + n_g * {a_row}u"),
               "n_hi": ("place_t", f"{f'n_g == {bank_rows - 1}' if many else '0'} ? n_c : (place_t)(n_lo + {a_row})"), "n_f": ("count_t", at["first"]),
               **({"n_t": ("count_t", at["next"]), "n_n": ("count_t", "first ? n_f : (count_t)(base + n_t)"),
                   "hb_a": ("bank_t", f"hb + {next_rows % B}"), "hg_a": ("ring_t", f"hg + {next_rows // B}"), "hb_1": ("bank_t", f"hb_a >= {B} ? hb_a - {B} : hb_a"),
                   "hg_b": ("ring_t", f"hg_a + (hb_a >= {B})"), "hg_1": ("ring_t", f"hg_b >= {bank_rows} ? hg_b - {bank_rows} : hg_b")} if many else {})}
    next_need = "n_n" if many else "n_f"
    every = {**on_way, **follow}

    # ---- the counters: (type, first value, the next)
    jl, ml = f"(j == {ppg - 1})", f"(mb == {n_mb - 1})"
    after = (1 % ppg, (ppg == 1) % n_mb)             # the pass after the first: which one of its group, and the group in its tile
    jumps = ppg == n_mb == 1                         # it is the next tile's
    full_l, last_l = Q + taps_s - 2, last + taps_s - 2                              # the last step of a row, and of the last row of a pass
    stops = f"q == {full_l - 1}" if last == Q else f"q == (pl ? {last_l - 1} : {full_l - 1})"
    rows_of = lambda then: f"(begins ? {first_rows - then} : {next_rows - then})" if many else str(first_rows - then)                       # noqa: E731
    over = f"(take ? (x & {(1 << low) - 1}) == {wide - 1} ? {1 + left_over} : 1 : 0)" if left_over else "take"           # to the next pixel's place
    reader = {"q": ("col_t", 0, "eor ? 0 : q + take"), "ql": (BIT, 0, f"take ? (ql ? {f'~end & (p == {rows - 2})' if last_l == 0 and rows > 1 else '0'} : {stops}) : ql"),
              "p": ("row_t", 0, "end ? 0 : p + eor"), "pl": (BIT, int(rows == 1), f"eor ? {f'~end & (p == {rows - 2})' if rows > 1 else '1'} : pl"),
              "x": ("col_t", place(s0), f"end ? n_s : eor ? s0 : (col_t)(x + {over})"), "s0": ("col_t", place(s0), "end ? n_s : s0"),
              "lo": ("place_t", g0 * a_row, "end ? n_lo : eor ? lo_1 : lo"), "hi": ("place_t", 0 if many and g0 == bank_rows - 1 else (g0 + 1) * a_row, "end ? n_hi : eor ? hi_1 : hi"), "g": ("ring_t", g0, "end ? n_g : eor ? g_1 : g"),
              "cb": ("place_t", 0, "end ? n_c : cb"), "need": ("count_t", r0 + B - 1, f"end ? {next_need} : (count_t)(need + {'eor' if out_rows == 1 else f'(eor ? {out_rows} : 0)'})"),
              "ok": (BIT, 0, f"end ? here > {next_need} : eor ? here > need + {out_rows} : here > need"),
              "ok_x": (BIT, 0, f"~eor & (here == need) & ({'xw' if wide == 1 else f'(col_t)(xw << {low})'} > x + {1 + left_over})"),
              "ps": ("pass_t", 0, "ps + end"), "more": (BIT, 1, f"more & ~(end & (ps == {n_pass - 1}))"), "left": ("left_t", 0, f"left + p{levels}"),
              "j": ("one_t", after[0], f"ended ? ({jl} ? (one_t)0 : (one_t)(j + 1)) : j")}
    if turned:
        reader["b"] = ("bank_t", r0 % B, f"end ? {'n_b' if turns else 'hb' if many else '0'} : eor ? (turn ? {'(bank_t)0' if out_rows == 1 else f'(bank_t)(b - {taps_r - 1})'} : (bank_t)(b + {out_rows})) : b")
    if shifted:
        reader |= {"h": ("shift_t", shifts[0], "end ? n_h : h"), **{f"late{k}": (BIT, int(shifts[0] + k >= N), f"end ? n_h >= {N - k} : late{k}") for k in range(1, N)}}
    if many:
        reader |= {"mb": ("block_t", after[1], f"ended & {jl} ? ({ml} ? (block_t)0 : (block_t)(mb + 1)) : mb"), "closes": (BIT, int(jumps), f"end ? {jl} & {ml} : closes"),
                   "first": (BIT, int(not jumps), "first & ~tile"), "base": ("count_t", chunks * first_rows - (first_rows - next_rows), f"tile & ~first ? (count_t)(base + {chunks * next_rows}) : base"),
                   "hb": ("bank_t", next_rows % B if jumps else 0, "tile ? hb_1 : hb"), "hg": ("ring_t", next_rows // B % bank_rows if jumps else 0, "tile ? hg_1 : hg"),
                   "ahead": ("ahead_t", (1 << high) - 2, "ahead + eot - (end & closes)")}
    tile_low, tile_nlow = ("low_t", "low_n") if chunks > 1 else ("low_1", "low_1")
    short = lambda n: "1" if n == 1 else "0"                                         # noqa: E731    a chunk of one row
    loader = {"xw": ("col_t", 0, "eow ? 0 : xw + load"), "xl": (BIT, 0, f"load ? (xl ? 0 : xw == {row_words - 2}) : xl"),
              "nw": ("row_t", 0, "eoc ? 0 : nw + eow"), "nl": (BIT, int(first_rows == 1), f"eow ? (nl ? {f'(begins & ~eot ? {short(first_rows)} : {short(next_rows)})' if many else short(first_rows)} : nw == {rows_of(2)}) : nl"),
              "cw": ("chunk_t", 0, "eot ? 0 : cw + eoc"), "here": ("count_t", 0, "here + eow"), "coming": (BIT, 1, f"coming & ~(eow & (here == {total_rows - 1}))"),
              "low": ("place_t", 0, (f"eot ? {tile_low} : " if many else "") + "eoc ? nlow : eow ? low_1 : low"), "nlow": ("place_t", in_words, (f"eot ? {tile_nlow} : " if many else "") + f"eoc ? (place_t)(nlow + {in_words}) : nlow"),
              "cbw": ("place_t", 0, f"eot ? (place_t)0 : eoc ? (place_t)(cbw + {in_words}) : cbw"), "bw": ("bank_t", 0, "eoc & ~eot ? sb : eow ? bw_1 : bw"), "gw": ("ring_t", 0, "eoc & ~eot ? sg : eow ? gw_1 : gw"),
              "sb": ("bank_t", 0, "eot ? bw_1 : sb"), "sg": ("ring_t", 0, "eot ? gw_1 : sg"), **({"begins": (BIT, 1, "begins & ~eot")} if many else {})}
    counters = {**reader, **loader}
    more_types, more_counters, unpack = unpacked(channels, "eoc") if not whole else ({}, "", [])
    types |= more_types
    bank = "b" if turned else "0"

    def gives(of):              # the C of the word of a port: whole pixels, or some channels of several
        (j, first, n, _), (u, c) = of[0], divmod(of[0][1], part)
        if shifted:
            return " | ".join(f"(beat_t)a{j}_{first + k} << {32 * (at + k)}" for j, first, n, at in of for k in range(n))
        if [x[1:3] for x in of] == [(0, channels)] and N == 1:
            return " | ".join(f"(beat_t)w{j}_{i} << {AT_ONCE * i}" for i in parts) if turned else f"look{j}_dout[z]"
        if N > 1 and len(of) == 1 and (c, n) == (0, part):                                # one of those side by side, which has a memory to itself
            return " | ".join(f"(beat_t)w{j}_{u * len(parts) + i} << {AT_ONCE * i}" for i in parts) if turned else f"look{j}m{u}_dout[z]"
        return " | ".join(f"(beat_t){half(j, first + k)} << {32 * (at + k)}" for j, first, n, at in of for k in range(n))
    if not turned and not shifted and any("(r" in gives(of) for *_, of in given_by):
        words = [f"beat_t r{m} = look{m}_dout[z];" for *_, m in of_bank]
    # what a memory gets of the words that come in a cycle: of the pixels put away at once each `memories`-th, or `memories`-th few
    of_ports = [[i for i in range(masters) if i // (masters // wide // memories or 1) % memories == u] for u in range(memories)]
    d = [" | ".join(f"(wide_t)(word_t)d{i}_dout[z]" + f" << {of_word * at}" * (at > 0) for at, i in enumerate(own)) for own in of_ports] if whole else ["d0_dout[z]"]
    d_of = [f"d{u}" if memories > 1 else "d" for u in range(memories)]
    body = [f"bit_t load = {' & '.join(f'd{i}_empty_n[z]' for i in range(masters))} & coming{f' & ~(bit_t)(ahead >> {high})' * many}, eow = load & xl, eoc = eow & nl, eot = eoc & (cw == {chunks - 1});   /* a pixel comes; it is the last of its row, chunk, tile */",
            "bit_t take = room & more & (ok | ok_x), eor = take & ql, end = eor & pl;   /* the pixels of a position go; they are the last of a row, of a pass */",
            f"bit_t turn = {f'{bank} == {B - 1}' if out_rows == 1 else f'{bank} >= {taps_r - 1}'}, turnw = bw == {B - 1}{f', tile = ended & {jl} & {ml}' * many};",
            *words, *calls, *(f"{kind} n_{r} = {then};" for r, (kind, then) in every.items()), *(f"{kind} m_{c} = {then};" for c, (kind, _, then) in counters.items()),
            *(unpack or [f"{kept_t} {name} = {own};" for name, own in zip(d_of, d)]), " ".join(f"d{i}_read[t] = {'used' if unpack else 'load'};" for i in range(masters)), *(f"store{m}_din[t] = {d_of[u]}; store{m}_to[t] = (place_t)(low + xw); store{m}_write[t] = load & (bw == {k});" for k, u, m in of_bank),
            *(f"look{m}_from[t] = (place_t)(({bank} > {k} ? hi : lo) + x);" for k, _, m in of_bank),
            *(f"o{k}_din[t] = {gives(of)}; o{k}_write[t] = {(f'y{i}' if i % N else f'v{i // N}') if shifted else f'v{i}' if taps_s > 1 else 'p'}{'_' * (taps_s > 1)}{levels};" for k, (_, i, of) in enumerate(given_by)),
            " ".join(f"{c} = m_{c};" for c in counters)]
    strobes = {*(f"d{i}_read" for i in range(masters)), *(f"store{m}_write" for *_, m in of_bank), *(f"o{k}_write" for k in outs)}
    return _module([f"/* afeed, a position a cycle for {taps_r} x {taps_s} taps{f' and {out_rows} rows of the output' * (out_rows > 1)}: {tiles} tiles, {n_mb} groups of output channels in each, {ppg} passes of {n_pos} positions; the rows of {chunks} chunks in {B} banks, "
                    f"{ring} rows of {row} pixels each{f' ({N} side by side count as one: those of the positions computed at the same time)' * (N > 1)}{f', which come {wide} at once' * (wide > 1)}. */"], types, functions, inputs, outputs, strobes, {r: kind for r, (kind, _) in every.items()},
                   " ".join(f"{kind} {c} = {first};" for c, (kind, first, _) in counters.items()) + more_counters + "   /* the reader's, then the loader's */", body, f"(left == {n_pass * steps}) & ~coming")


def options(code) -> list:
    """Bambu's options for this C: a unit for each of its functions of the pass."""
    names = re.findall(r"noinline\)\) f_(\w+)\(", code)
    return [fused_sum.options(dict.fromkeys(names, 1))] * bool(names)


def pixels(*, tiles, chunks, first_rows, next_rows) -> list:
    """[(chunk, row of the input)] in the order in which port d0 brings the rows."""
    return [(c, (first_rows + (t - 1) * next_rows if t else 0) + h) for t in range(tiles) for c in range(chunks) for h in range(next_rows if t else first_rows)]


def positions(*, Q, n_pos, tiles, n_mb, passes, taps_r, taps_s, next_rows, out_rows=1, out_columns=1) -> dict:
    """{j * taps_s + i: [(chunk, row, column) of the input]}: the pixels of tap (first row + j, first column + i), in the order in which c_code()'s ports give them."""
    return {j * taps_s + i: [(c, t * next_rows + r + j + k // Q * out_rows, s + i + k % Q) for t in range(tiles) for _ in range(n_mb) for c, r, s in passes for k in range(n_pos)]
            for j in range(taps_r + out_rows - 1) for i in range(taps_s)} if out_columns == 1 else {
            j * (taps_s + out_columns - 1) + i: [(c, t * next_rows + r + j + k // (Q // out_columns) * out_rows, s + i + k % (Q // out_columns) * out_columns) for t in range(tiles) for _ in range(n_mb)
                                                 for c, r, s in passes for k in range(n_pos)] for j in range(taps_r + out_rows - 1) for i in range(taps_s + out_columns - 1)}
