"""The activation feeder whose stream serves several taps of the filter, tile by tile (rows_feeder.py): its C, run as software with FIFOs that stall at random,
against the pixels that its definition says each group gets. The shapes are those in which one of its counters has a special value."""
import json
import subprocess
import sys

import numpy as np
import pytest

from tests.common import TESTS
from tests.generator import software

from generator import one_state, rows_feeder

# ... and, by name, the rows of the output at the same time, the pixels that are put away at once and the ports that bring them.
# P, Q, R, S of the layer; new rows of a tile, chunks, taps that share the stream, groups of output channels, positions of a pass beyond its rows, the tap
# of the feeder if it serves one of the shared taps only; then the channels of a pixel and the lanes of a group, if there isn't a group of 16 for each tap
SHAPES = {
    "whole": ((8, 8, 3, 3), 8, 2, (3, 3), 2, 0, None), "whole, a row more": ((7, 16, 3, 3), 7, 3, (3, 1), 1, 5, None), "one tap": ((6, 20, 1, 1), 6, 2, (1, 1), 2, 1, None),
    "taps in turn": ((12, 12, 5, 5), 12, 2, (1, 5), 1, 1, None), "tiles": ((8, 8, 3, 3), 2, 2, (3, 3), 2, 0, None), "tiles of one row": ((7, 16, 3, 3), 1, 2, (3, 1), 2, 0, None),
    "tiles, two banks": ((8, 14, 2, 1), 3, 1, (2, 1), 2, 0, None), "tiles, seven banks": ((8, 14, 7, 1), 4, 2, (7, 1), 1, 1, None), "tiles, five banks": ((12, 12, 5, 5), 3, 1, (5, 5), 2, 5, None),
    "tiles, a tap of its own": ((8, 14, 7, 1), 2, 1, (7, 1), 2, 1, (3, 0)), "tiles, the first of the taps": ((7, 16, 3, 3), 3, 2, (3, 3), 1, 4, (0, 0)),
    "tiles, the last of the taps": ((7, 16, 3, 3), 2, 2, (3, 3), 2, 0, (2, 2)), "a tile, part of a row": ((13, 17, 5, 1), 4, 1, (5, 1), 1, 4, (1, 0)),
    "3 channels, 14 lanes": ((8, 8, 3, 3), 8, 1, (3, 3), 2, 0, None, 3, 14), "tiles of 3 channels": ((8, 13, 3, 3), 2, 1, (3, 3), 2, 0, None, 3, 14),
    "1 channel, all taps in a group": ((8, 9, 3, 3), 8, 1, (3, 3), 1, 0, None, 1, 9), "a channel, two of three rows": ((9, 9, 3, 1), 3, 1, (3, 1), 2, 0, None, 1, 2),
    "2 channels, rows in turn": ((9, 10, 3, 3), 3, 1, (1, 3), 2, 0, None, 2, 3), "5 channels, 3 pixels a word": ((7, 11, 1, 3), 7, 1, (1, 3), 2, 2, None, 5, 15),
    "9 channels, a tap in two groups": ((7, 12, 2, 2), 2, 2, (2, 2), 1, 0, None, 9, 12), "13 channels": ((7, 12, 3, 1), 7, 3, (3, 1), 1, 0, None, 13, 13),
    "11 channels, one tap": ((6, 20, 1, 1), 6, 2, (1, 1), 2, 1, None, 11, 11), "a channel, one tap": ((6, 20, 3, 1), 2, 1, (1, 1), 2, 0, None, 1, 1),
    "two rows": ((8, 8, 3, 3), 8, 2, (3, 3), 2, 0, None, dict(out_rows=2)), "two rows, one tap": ((8, 20, 1, 1), 8, 2, (1, 1), 2, 1, None, dict(out_rows=2)),
    "two rows, tap rows in turn": ((8, 16, 3, 3), 8, 2, (1, 3), 1, 1, None, dict(out_rows=2)), "three rows, tiles": ((12, 9, 3, 3), 6, 2, (3, 3), 2, 0, None, dict(out_rows=3)),
    "two rows, tiles, tap rows in turn": ((12, 12, 5, 5), 4, 2, (1, 5), 1, 1, None, dict(out_rows=2)), "four rows, tiles of four": ((16, 21, 2, 1), 4, 1, (2, 1), 2, 2, None, dict(out_rows=4)),
    "a word at once": ((8, 19, 3, 3), 8, 1, (3, 3), 1, 0, None, 1, 9, dict(wide=16)), "a word of 3 channels at once": ((8, 13, 3, 3), 8, 1, (3, 3), 2, 0, None, 3, 14, dict(wide=4)),
    "tiles, a word at once": ((8, 14, 3, 3), 2, 1, (3, 3), 2, 0, None, 3, 14, dict(wide=4)), "two rows, a word at once": ((8, 22, 3, 3), 8, 1, (3, 3), 1, 0, None, 1, 9, dict(out_rows=2, wide=16)),
    "two rows, tiles, a word at once": ((12, 14, 5, 5), 4, 1, (5, 5), 2, 0, None, 1, 13, dict(out_rows=2, wide=8, masters=1)),
    "two ports": ((8, 14, 3, 3), 8, 2, (3, 3), 2, 0, None, dict(wide=2, masters=2)), "four ports, four rows": ((8, 14, 3, 3), 8, 1, (3, 3), 1, 0, None, dict(out_rows=4, wide=4, masters=4)),
    "two ports of 3 channels, two rows, tiles": ((8, 19, 3, 3), 4, 1, (3, 3), 2, 1, None, 3, 14, dict(out_rows=2, wide=8, masters=2)),
    "two ports, 2 chunks of 5 channels, tiles": ((9, 17, 1, 3), 3, 2, (1, 3), 1, 0, None, 5, 15, dict(wide=4, masters=2)),
    "eight rows of one tap, two ports": ((16, 40, 1, 1), 16, 1, (1, 1), 1, 0, None, 1, 1, dict(out_rows=8, wide=32, masters=2)),
    # a tile is a whole chunk, whose rows are no whole number of steps: the blocks of output channels are inside the reductions
    "chunks for tiles, three rows, the first tap": ((6, 12, 2, 1), 6, 1, (2, 1), 2, 0, (0, 0), dict(out_rows=3, whole=3)), "chunks for tiles, three rows, the second tap": ((6, 12, 2, 1), 6, 1, (2, 1), 2, 0, (1, 0), dict(out_rows=3, whole=3)),
    "chunks for tiles, two rows, all taps": ((8, 9, 3, 3), 8, 1, (3, 3), 2, 0, None, 3, 14, dict(out_rows=2, whole=2)), "chunks for tiles, four rows, four ports": ((8, 14, 3, 1), 8, 1, (3, 1), 1, 0, (0, 0), dict(out_rows=4, wide=4, masters=4, whole=2)),
    # several positions side by side: a bank is as many memories as 16 channels need for them
    "two columns": ((8, 14, 3, 3), 8, 2, (3, 3), 2, 0, None, dict(out_columns=2, wide=2, masters=2)), "two columns, one tap": ((8, 20, 1, 1), 8, 2, (1, 1), 2, 0, None, dict(out_columns=2, wide=2, masters=2)),
    "four columns, two rows, tiles": ((12, 24, 3, 3), 4, 1, (3, 3), 2, 0, None, dict(out_rows=2, out_columns=4, wide=4, masters=4)), "two columns, two of them put away": ((8, 20, 3, 5), 8, 1, (3, 5), 1, 0, None, dict(out_columns=2, wide=4, masters=4)),
    "two columns of 3 channels, tap rows in turn": ((8, 14, 3, 3), 8, 1, (1, 3), 2, 0, None, 3, 9, dict(out_columns=2, wide=4)), "eight columns of 3 channels": ((6, 40, 3, 3), 6, 1, (3, 3), 1, 0, None, 3, 14, dict(out_columns=8, wide=8, masters=2)),
    "eight columns of a channel, two rows": ((8, 40, 5, 5), 8, 1, (5, 5), 1, 0, None, 1, 13, dict(out_rows=2, out_columns=8, wide=16)), "four columns of 5 channels, six banks, tiles": ((12, 32, 5, 1), 4, 1, (5, 1), 1, 0, None, 5, 13, dict(out_rows=2, out_columns=4, wide=8, masters=4)),
    "two columns of 11 channels, a taps' group in two": ((7, 22, 2, 2), 7, 1, (2, 2), 1, 0, None, 11, 15, dict(out_columns=2, wide=4, masters=4)),
    # ... and passes that begin at other columns of the filter: the pixels side by side are turned
    "two columns, a tap at a time": ((8, 24, 3, 3), 8, 2, (1, 1), 2, 0, None, dict(out_columns=2, wide=2, masters=2)), "two columns, the filter's columns in turn": ((8, 24, 3, 3), 4, 1, (3, 1), 2, 0, None, dict(out_columns=2, wide=2, masters=2)),
    "four columns, the filter's columns in turn, two rows, tiles": ((12, 48, 3, 5), 4, 1, (3, 1), 2, 0, None, dict(out_rows=2, out_columns=4, wide=4, masters=4)),
    "eight columns of 3 channels, a tap at a time": ((6, 88, 3, 3), 6, 2, (1, 1), 1, 0, None, 3, 3, dict(out_columns=8, wide=8, masters=2)),
    "eight columns of a channel, two of the filter's at a time": ((8, 88, 3, 6), 8, 1, (3, 2), 1, 0, None, 1, 6, dict(out_rows=2, out_columns=8, wide=16)),
    "two columns of 5 channels, three of the filter's at a time, tiles": ((12, 32, 3, 6), 4, 2, (3, 3), 2, 0, None, 5, 13, dict(out_columns=2, wide=2)),
    "four columns, two of the filter's at a time, one of them put away": ((8, 48, 1, 6), 8, 1, (1, 2), 1, 0, None, dict(out_columns=4, wide=4, masters=4)),
    "three ports": ((8, 14, 3, 3), 8, 2, (3, 3), 2, 0, None, dict(wide=3, masters=3)), "five of 3 channels": ((8, 13, 3, 3), 8, 1, (3, 3), 2, 0, None, 3, 14, dict(wide=5)),
    "three ports, two rows, tiles": ((12, 19, 3, 3), 4, 2, (3, 3), 2, 0, None, dict(out_rows=2, wide=3, masters=3)), "three ports of 3 channels, tiles": ((8, 40, 3, 3), 2, 1, (3, 3), 2, 1, None, 3, 14, dict(wide=15, masters=3)),
    "five ports, four rows of one tap": ((8, 23, 1, 1), 8, 2, (1, 1), 2, 0, None, dict(out_rows=4, wide=5, masters=5)), "seven ports, a tap at a time": ((6, 40, 3, 3), 6, 1, (1, 1), 1, 0, None, dict(out_rows=2, wide=7, masters=7)),
    "two columns, three pairs put away": ((8, 20, 3, 3), 8, 1, (3, 3), 2, 0, None, dict(out_columns=2, wide=6, masters=6)), "two columns of 3 channels, ten put away": ((8, 24, 3, 3), 4, 1, (3, 1), 2, 0, None, 3, 9, dict(out_columns=2, wide=10, masters=2)),
    "four columns of 3 channels, twenty put away": ((6, 40, 3, 3), 6, 1, (3, 3), 1, 0, None, 3, 14, dict(out_columns=4, wide=20, masters=4)),
    "two columns, two of the filter's at a time: no turn": ((8, 24, 1, 4), 8, 1, (1, 2), 1, 0, None, dict(out_columns=2, wide=2, masters=2))}


def _cut(taps_r, taps_s, channels, lanes):
    """The products of the taps, one tap after the other, the columns of the filter outermost, cut into groups of so many lanes: [(row, column, first channel, channels), ...] of each."""
    every, out = [(j, i, c) for i in range(taps_s) for j in range(taps_r) for c in range(channels)], []
    for k in range(0, len(every), lanes):
        of = every[k:k + lanes]
        out.append([(j, i, min(c for a, b, c in of if (a, b) == (j, i)), sum((a, b) == (j, i) for a, b, _ in of)) for j, i in dict.fromkeys((a, b) for a, b, _ in of)])
    return out


def _shape(name):
    (P, Q, R, S), rows, chunks, (rg, sg), n_mb, more, own, *share = SHAPES[name]
    at_once = share.pop() if share and isinstance(share[-1], dict) else {}
    out_rows, N, wide = at_once.get("out_rows", 1), at_once.get("out_columns", 1), at_once.get("wide", 1)
    r0, s0 = own or (0, 0)
    passes = [(c, rt * rg + r0, st * sg + s0) for c in range(chunks) for rt in range(R // rg) for st in range(S // sg)]
    rg, sg = (1, 1) if own else (rg, sg)
    n_pos, row, banks = rows // out_rows * Q // N + more, -(-(Q + S - 1) // wide) * wide, rg + out_rows - 1
    kw = dict(Q=Q, n_pos=n_pos, tiles=-(-P // rows), n_mb=n_mb, passes=passes, taps_r=rg, taps_s=sg, next_rows=rows, out_rows=out_rows, out_columns=N)
    first = -(-n_pos * N // Q) * out_rows + R - 1
    if "whole" in at_once:
        kw.update(tiles=at_once["whole"], next_rows=first)
    share = dict(channels=share[0], sources=[[(j + o, i + k, *of) for j, i, *of in own] for own in _cut(rg, sg, *share) for o in range(out_rows) for k in range(N)]) if share else {}
    return kw, dict(row=row, chunks=chunks, first_rows=first, wide=wide, masters=at_once.get("masters", 1), **share), chunks * rows_feeder.ring_rows(banks, kw["tiles"], first, kw["next_rows"]) // banks * row


def run(name, folder):
    """Whether it read all the pixels, and whether every port gave those it should have: (chunk, row, column, channel) as a number."""
    import pathlib
    kw, more, words = _shape(name)
    (pathlib.Path(folder) / "conv.c").write_text(rows_feeder.c_code(**kw, **more))
    channels, N, banks, wide, masters = more.get("channels", 16), kw["out_columns"], kw["taps_r"] + kw["out_rows"] - 1, more["wide"], more["masters"]
    taps_s = kw["taps_s"] + N - 1
    sources = more.get("sources") or rows_feeder.a_group_for_each_tap(banks, taps_s)
    turned = any(s % N for *_, s in kw["passes"])
    ports = rows_feeder.ports([[(j, i if turned else i // N, i % N * channels + first, n) for j, i, first, n in own] for own in sources])        # of a wide pixel: N side by side
    links = {**{f"d{i}": {"from": "m.data", "to": f"a.d{i}"} for i in range(masters)}, **{f"o{k}": {"from": f"a.o{k}", "to": f"g{k}.a", "ahead": 6 + turned} for k in range(len(ports))}}
    held = rows_feeder.in_one_memory(channels, N)
    for k in [f"{b}m{m}" if held < N else b for b in range(banks) for m in range(N // held)]:
        links[f"store{k}"] = links[f"look{k}"] = {"from": f"a.store{k}", "to": f"a.look{k}", "stored": words // N, "width_bits": 32 * channels * held, "wide": wide // N}
    m = software.Module(pathlib.Path(folder), links, {})
    order = rows_feeder.pixels(tiles=kw["tiles"], chunks=more["chunks"], first_rows=more["first_rows"], next_rows=kw["next_rows"])
    held = wide // masters if wide > 1 else 16 // channels      # pixels of a word of the memory; each chunk's rows of a tile begin a new one
    of, word = lambda c, h, x: [c << 28 | h << 18 | x << 6 | i for i in range(channels)], []                    # noqa: E731
    for rows in [more["first_rows"]] * more["chunks"] + [kw["next_rows"]] * (more["chunks"] * (kw["tiles"] - 1)):
        line, order = [v for c, h in order[:rows] for x in range(more["row"]) for v in of(c, h, x)], order[rows:]
        word += [line[k:k + held * channels] for k in range(0, len(line), held * channels)]
    beats = np.full((len(word), m.size["d0"]), 255, np.uint8)
    for at, own in zip(beats.view("<u4"), word):
        at[:len(own)] = own
    out = {f"o{k}": np.zeros((software.ROOM, m.size[f"o{k}"]), np.uint8) for k in range(len(ports))}
    brought = [beats[i::masters].copy() for i in range(masters)]
    n = m.run({**{f"d{i}": own.ctypes.data for i, own in enumerate(brought)}, **{k: a.ctypes.data for k, a in out.items()}}, {f"d{i}": len(own) for i, own in enumerate(brought)})
    where, right = rows_feeder.positions(**kw), []
    for k, (_, column, given) in enumerate(ports):
        want = np.array([[v for (_, first, n_of, _), at in zip(given, a_cycle) for v in of(*at)[first % channels:first % channels + n_of]]
                         for a_cycle in zip(*(where[j * taps_s + (column if turned else column * N + first // channels)] for j, first, *_ in given))])
        right.append(np.array_equal(out[f"o{k}"].view("<u4")[:n[f"o{k}"], :want.shape[1]], want))
    return sum(n[f"d{i}"] for i in range(masters)) == len(beats), len(right) > 0 and all(right)


@pytest.mark.parametrize("name", SHAPES)
def test_every_group_gets_the_pixels_of_its_tap(tmp_path, name):
    """In a process of its own: a feeder that waits for ever doesn't come back."""
    r = subprocess.run([sys.executable, "-c", f"import json\nfrom tests.generator import test_rows_feeder as t\nprint(json.dumps(t.run({name!r}, {str(tmp_path)!r})))"],
                       cwd=TESTS.parent, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-1500:]
    assert json.loads(r.stdout.splitlines()[-1]) == [True, True]


def test_equal_tables_of_the_pass_are_one_function_called_once():
    """The compiler makes one of equal functions, and Bambu gives a unit that is called three times three states."""
    kw, more, _ = _shape("tiles of one row")
    code = rows_feeder.c_code(**dict(kw, passes=[(0, 0, 0), (0, 1, 0), (0, 2, 0)], taps_r=1, taps_s=1), **dict(more, chunks=1))
    assert code.count("noinline)) f_") == 1 and code.count("f_rows(j)") == 1 and "f_first(" not in code and "f_next(" not in code
    functions, calls, at = one_state._tables({"a": [1, 0, 2], "b": [1, 0, 2], "c": [0, 0, 0], "d": [2, 0, 1]}, "j")
    assert functions.count("noinline") == len(calls) == 2 and at == {"a": "at_a", "b": "at_a", "c": "0", "d": "at_d"}


def test_the_choice_among_many_links_is_a_tree():
    """Bambu's clock takes a chain of 48 bits in a state, not one of 64."""
    terms = [f"t{i}" for i in range(80)]
    assert one_state._any(terms[:32]) == " | ".join(terms[:32])
    tree = one_state._any(terms)
    value = eval(tree, {t: 1 << i for i, t in enumerate(terms)})
    assert value == (1 << 80) - 1 and tree.count("(") >= 4
