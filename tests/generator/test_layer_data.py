"""The layer's data: the order of the additions, and where every number lies in the memory."""
import itertools

import numpy as np
import pytest

from tests.common import SPECS, spec

from generator import activation_feeder, layer_data, read_spec

SMALL = [n for n in SPECS if np.prod([spec(n)["workload"][k] for k in "MCPQRS"]) < 3e6]
F = np.float32


def _one_output(x, w, m, p, q, groups, chain):
    """One output from scalars, in the order the hardware adds."""
    def tree(v):
        while len(v) > 1:
            v = [F(v[i] + v[i + 1]) for i in range(0, len(v) - 1, 2)] + ([v[-1]] if len(v) % 2 else [])
        return v[0]
    total = None
    for j in range(len(groups[0])):
        parts = [tree([F(x[c, p + r, q + s] * w[m, c, r, s]) if c >= 0 else F(0) for c, r, s in g[j]]) for g in groups]
        if chain:
            v = parts[0]
            for t in parts[1:]:
                v = F(v + t)
        else:
            v = tree(parts)
        total = v if total is None else F(total + v)
    return total


def _case(groups, scattered=False):
    pairs = [(c, r, s) for c in range(2) for r in range(3) for s in range(3)]
    n = len(pairs) // groups
    rng = np.random.default_rng(7)
    return (rng.uniform(-1, 1, (32, 5, 4)).astype(F), rng.uniform(-1, 1, (4, 32, 3, 3)).astype(F),
            layer_data.products([pairs[g::groups] if scattered else pairs[g * n:(g + 1) * n] for g in range(groups)]))


@pytest.mark.parametrize("groups, scattered, reduce", [(6, False, "drain"), (3, False, "drain"), (9, True, "drain"), (6, True, "chain")])
def test_the_output_is_added_in_the_hardwares_order(groups, scattered, reduce):
    x, w, groups = _case(groups, scattered)
    got = layer_data.convolve(x, w, groups, reduce)
    want = [[[_one_output(x, w, m, p, q, groups, reduce == "chain") for q in range(2)] for p in range(3)] for m in range(4)]
    assert got.tobytes() == np.array(want, F).tobytes()


def test_another_order_gives_other_bits():
    """So an exact simulation proves the order, not only the arithmetic."""
    x, w, groups = _case(6)
    assert layer_data.convolve(x, w, groups, "drain").tobytes() != layer_data.convolve(x, w, groups[::-1], "drain").tobytes()


@pytest.mark.parametrize("lanes, sources", [(5, [[(0, 0, 0, 3), (1, 0, 0, 2)], [(1, 0, 2, 1), (2, 0, 0, 3)]]), (9, [[(0, 0, 0, 3), (1, 0, 0, 3), (2, 0, 0, 3)]]), (3, None)])
def test_the_lanes_of_a_group_can_have_products_of_several_taps(lanes, sources):
    """Three input channels: the products of the taps that a feeder serves, one after the other, cut into groups; the lanes to spare have zeros."""
    rng = np.random.default_rng(3)
    x, w = rng.uniform(-1, 1, (3, 6, 5)).astype(F), rng.uniform(-1, 1, (2, 3, 3, 2)).astype(F)
    pairs = [[(0, 0, 0), (0, 0, 1)]] if sources else [[(0, r, s) for r in range(3) for s in range(2)]]
    groups = layer_data.products(pairs, sources, 3, lanes)
    done = [tuple(int(v) for v in one) for g in groups for a_pass in g for one in a_pass if one[0] >= 0]
    assert sorted(done) == list(itertools.product(range(3), range(3), range(2))) and groups.shape == (len(sources or [0]), len(pairs[0]), lanes, 3)
    got = layer_data.convolve(x, w, groups, "drain")
    assert got.tobytes() == np.array([[[_one_output(x, w, m, p, q, groups, False) for q in range(4)] for p in range(4)] for m in range(2)], F).tobytes()


def test_a_beat_holds_as_many_whole_pixels_as_fit():
    for channels, held in ((1, 16), (3, 5), (5, 3), (8, 2), (9, 1), (16, 1)):
        pixels = np.arange(1, 7 * channels + 1, dtype=F).reshape(7, channels)
        beats = layer_data._beats(pixels)
        assert beats.shape == (-(-7 // held), 16)
        assert np.array_equal(beats[:, :held * channels].reshape(-1, channels)[:7], pixels) and beats.sum() == pixels.sum()


@pytest.mark.parametrize("name", ["one_state_ports_in_strips", "two_rows_at_once_in_strips", "three_rows_at_once_and_wide_stores"])
def test_a_layer_in_strips_has_the_whole_layers_output(name):
    """Bit for bit, in as many parts of the buffers, whose gaps are zeros; and every strip finds its own rows of the input. Several rows at once are sets of columns."""
    s = spec(name)
    d, L = read_spec.read(s)["data"], s["workload"]
    n, rows = s["strips"]["count"], s["strips"]["rows"]
    assert n * rows > L["P"], "the last strip has rows below the layer's"
    bufs, golden, error = layer_data.make(**d)
    x = np.random.default_rng(layer_data.SEED).uniform(-1, 1, (L["C"], L["P"] + L["R"] - 1, L["Q"] + L["S"] - 1)).astype(F)
    rng = np.random.default_rng(layer_data.SEED)
    rng.uniform(-1, 1, x.shape)
    w = rng.uniform(-1, 1, (L["M"], L["C"], L["R"], L["S"])).astype(F)
    sizes = [(b["strip_bytes"], b["strip_data_bytes"]) for b in s["host_buffers"]][-len(golden):]
    parts = [[g[k * step:k * step + data] for g, (step, data) in zip(golden, sizes)] for k in range(n)]
    out = np.concatenate([layer_data.layer_output(p, dict(L, P=rows), cols=d["cols"] * d["m_groups"], n_mb=d["n_mb"], row_len=d["row_len"], share=d["share"],
                                                  rows_at_once=d.get("rows_at_once", 1), a_set=d["cols"])
                          for p in parts], axis=1)
    products = layer_data.products(d["group_pairs"], d.get("sources"), d.get("channels", 16), d.get("lanes", 16))
    zeros = products.max(axis=(0, 1, 2))[0] + 2 - L["C"]              # channels that the hardware adds, and the one of lanes to spare
    x, w = np.pad(x, ((0, zeros), (0, 0), (0, 0))), np.pad(w, ((0, 0), (0, zeros), (0, 0), (0, 0)))
    assert out[:, :L["P"]].tobytes() == layer_data.convolve(x, w, products, "drain", fused=True).tobytes() and error < 1e-3
    for g, (step, data) in zip(golden, sizes):
        assert step % 4096 == 0 and step >= data and not any(any(g[k * step + data:(k + 1) * step]) for k in range(n))


@pytest.mark.parametrize("name", SMALL)
def test_the_layers_output_is_the_convolution_whatever_the_padding(name):
    d = read_spec.read(spec(name))["data"]
    bufs, golden, error = layer_data.make(**d)
    assert error < 1e-3
    if d.get("strips", 1) == 1:
        assert layer_data.layer_output(golden, d["layer"], cols=d["cols"] * d["m_groups"], n_mb=d["n_mb"], row_len=d["row_len"], col_positions=d.get("col_positions", 1),
                                       share=d.get("share", 1), rows_at_once=d.get("rows_at_once", 1), columns_at_once=d.get("columns_at_once", 1), a_set=d["cols"],
                                       inside=d.get("inside") and d["linear_positions"]).shape == tuple(d["layer"][k] for k in "MPQ")
    assert {n: len(b) for n, b in bufs.items()} == {b["name"]: b["bytes"] for b in spec(name)["host_buffers"]}


def test_every_writer_gets_its_share_of_the_columns():
    d = {**read_spec.read(spec(SMALL[0]))["data"], "writers": 1}
    _, (whole,), _ = layer_data.make(**d)
    one = np.frombuffer(whole, "<f4").reshape(d["n_mb"], -1, d["cols"], 16)
    bufs, parts, error = layer_data.make(**{**d, "writers": 2})
    half = d["cols"] // 2
    for k, part in enumerate(parts):
        assert np.array_equal(np.frombuffer(part, "<f4").reshape(d["n_mb"], -1, half, 16), one[:, :, k * half:(k + 1) * half])
    assert error < 1e-3 and [len(b) for b in list(bufs.values())[-2:]] == [len(p) for p in parts]


@pytest.mark.parametrize("share", [2, 4, 8])
def test_columns_that_share_a_beat_give_parts_of_it(share):
    """The same outputs, bit for bit, in another order: of a beat, 16/share positions of each of `share` columns."""
    d = {**read_spec.read(spec("flow_shared_words"))["data"]}
    layer = {k: d[k] for k in ("layer", "cols", "n_mb", "row_len", "col_positions")}
    whole, parts = (layer_data.make(**{**d, "share": n})[1] for n in (1, share))
    assert np.array_equal(layer_data.layer_output(whole, **layer), layer_data.layer_output(parts, share=share, **layer))
    columns = d["cols"] * d["col_positions"]
    beats = np.frombuffer(parts[0], "<f4").reshape(d["n_mb"], -1, -(-columns // share) * share, 16 // share)
    assert columns % 8 and not beats[:, :, columns:].any(), "zeros where the columns don't fill the last beat"


@pytest.mark.parametrize("N, P, Q", [(2, 7, 7), (4, 5, 6), (4, 7, 7), (2, 4, 8)])
def test_the_columns_of_a_channel_share_its_positions(N, P, Q):
    """Column m * N + n of the memory holds the pairs n, n + N, ... of channel m's sequence, in the bits of the design that
    has the channel on one column."""
    pairs = [[(0, 0, 0), (0, 1, 1)], [(1, 0, 1), (1, 1, 0)]]
    d = dict(layer=dict(M=3, C=32, P=P, Q=Q, R=2, S=2), cols=2, n_mb=2, group_pairs=pairs, masters=1, feeders=1, row_len=Q, flow=True)
    def run(N):
        n = -(-P * Q // (2 * N)) * 2 * N
        _, golden, _ = layer_data.make(**d, rows=-(-n // Q), linear_positions=n, col_positions=N, row_width=Q + 1 + (N > 1) * 3)
        return n // N, golden, layer_data.layer_output(golden, d["layer"], cols=2, n_mb=2, row_len=Q, col_positions=N)
    (_, _, one), (n, golden, out) = run(1), run(N)
    assert out.tobytes() == one.tobytes()
    beats = np.frombuffer(golden[0], "<f4").reshape(2, -1, 2 * N, 16)
    for t in range(P * Q):
        i, k = t // 2 // N * 2 + t % 2, t // 2 % N
        assert (beats[:, i // 16, k::N, i % 16].reshape(-1)[:3] == one.reshape(3, -1)[:, t]).all()


@pytest.mark.parametrize("name", SMALL)
def test_the_feeders_find_their_pixels_and_weights(name):
    """Read the buffers the way the hardware does: buf[slot * H * WD + (p + r) * WD + q + s] of an activation feeder,
    and the weight feeder's beats in the order of the passes, its groups and the columns; in the flow the groups take turns. A beat has the channels of a pixel, or
    several pixels, and the weights of a group's lanes, which can be those of several taps.
    A port that the two share has the pixels first, or those of each chunk behind the weights of the first pass that needs them."""
    d = read_spec.read(spec(name))["data"]
    bufs, _, _ = layer_data.make(**d)
    L = d["layer"]
    rng = np.random.default_rng(layer_data.SEED)
    x = rng.uniform(-1, 1, (L["C"], L["P"] + L["R"] - 1, L["Q"] + L["S"] - 1)).astype(F)
    w = rng.uniform(-1, 1, (L["M"], L["C"], L["R"], L["S"])).astype(F)
    n, at_once = d.get("strips", 1), d.get("rows_at_once", 1)
    rows = -(-L["P"] // (n * at_once)) * at_once     # of the output, in each strip
    C = d.get("channels", 16) * (1 + max(c for pairs in d["group_pairs"] for c, _, _ in pairs))        # with those of zeros in the last chunks
    x, w = np.pad(x, ((0, C - L["C"]), (0, n * rows - L["P"]), (0, 0))), np.pad(w, ((0, 0), (0, C - L["C"] + 1), (0, 0), (0, 0)))
    for k in range(n):
        own = {b: v[len(v) // n * k:len(v) // n * (k + 1)] for b, v in bufs.items()}
        _find_pixels_and_weights(d, dict(L, P=rows), own, x[:, k * rows:(k + 1) * rows + L["R"] - 1], w)


def _find_pixels_and_weights(d, L, bufs, x, w):
    m, W, tiles = d["masters"], d.get("row_width") or d["row_len"] + L["S"] - 1, d.get("tiles", 1)
    at_once = d.get("rows_at_once", 1)
    first, more = d["rows"] + L["R"] - 1, -(-L["P"] // (tiles * at_once)) * at_once          # the rows of the input that the first tile needs, and those that each later one needs besides
    beats = lambda k: np.frombuffer(bufs[f"dram_{k}"], "<f4").reshape(-1, 16)          # noqa: E731
    channels, lanes, sources = d.get("channels", 16), d.get("lanes", 16), d.get("sources") or [[(0, 0, 0, d.get("channels", 16))]]
    G, K, outs, shared, held = len(d["group_pairs"]) * len(sources), d["m_groups"], d["cols"] * d["m_groups"], d.get("shared", 0), d.get("held") or 16 // channels
    chunks, ppg = len({c for c, _, _ in d["group_pairs"][0]}), len(d["group_pairs"][0])
    blocks = [(tile, c, first + (tile - 1) * more if tile else 0, more if tile else first) for tile in range(tiles) for c in range(chunks)]        # a chunk's new rows: from, how many
    wide = m if d.get("held") else 1                 # ports whose beats are put away together: each block of pixels begins on the first
    size = [-(-n * W // (held * wide)) * wide for *_, n in blocks]               # their beats
    pixels = -(-sum(size) // m)                      # beats of an activation feeder's port
    fed = G * K // d["feeders"]
    kinds = np.zeros(pixels, bool)                   # of a shared port's beats: is it one of weights?
    if "behind" in d:
        uses, in_turn = {}, d["n_mb"] if d.get("inside") else 1          # with the blocks of output channels inside, every pass over the input runs for each of them before the next one
        for j, (c, _, _) in enumerate(d["group_pairs"][0]):
            uses.setdefault(c, j)
        each = [n // wide for n in size]             # of a port
        paired = isinstance(d["behind"][0], (list, tuple))
        behind = d["behind"] if paired else list(zip(d["behind"], each))
        assert [n for _, n in behind] == each and all(at <= tile * d["n_mb"] * ppg + sorted(uses.values())[c] * in_turn for (at, _), (tile, c, *_) in zip(behind, blocks))
        assert paired or list(d["behind"]) == sorted(uses.values())
        a_pass = np.ones(fed * d["cols"], bool)
        kinds = np.concatenate([part for j in range(tiles * d["n_mb"] * ppg) for part in (a_pass, *[np.zeros(n, bool) for at, n in behind if at == j])])
    def split(f):                                    # a shared port's beats -> its pixels, its weights
        own = beats(f)
        weight = np.concatenate([kinds, np.ones(len(own) - len(kinds), bool)])
        return own[~weight], own[weight]
    weights = lambda f: split(f)[1] if f < shared else beats(m * len(d["group_pairs"]) + f - shared)          # noqa: E731
    for g, pairs in enumerate(d["group_pairs"]):
        per = [split(m * g + i)[0] if m * g + i < shared else beats(m * g + i)[:pixels] for i in range(m)]
        words = np.split(np.stack(per, axis=1).reshape(-1, 16)[:sum(size), :held * channels], np.cumsum(size)[:-1])
        image = np.zeros((chunks, first + (tiles - 1) * more, W, channels), F)
        for (_, c, h, n), own in zip(blocks, words):
            image[c, h:h + n] = own.reshape(-1, channels)[:n * W].reshape(n, W, channels)
        for j, ((slot, r, s), (c, _, _)) in enumerate(zip(activation_feeder.local_pairs([tuple(p) for p in pairs]), pairs)):
            for (down, right), p in itertools.product(dict.fromkeys(a[:2] for of in sources for a in of), range(L["P"])):          # every tap that the feeder serves
                assert np.array_equal(image[slot, p + r + down, s + right:s + right + L["Q"]], x[channels * c:channels * (c + 1), p + r + down, s + right:s + right + L["Q"]].T)
            for tb in range(tiles * d["n_mb"]):      # every tile takes all the weights again
                for (i, of), k, col in itertools.product(enumerate(sources), range(K), range(d["cols"])):
                    out, u = tb % d["n_mb"] * outs + k * d["cols"] + col, (g * len(sources) + i) * K + k         # group module u computes output channel out
                    own = col * fed + u % fed if d["flow"] else u % fed * d["cols"] + col
                    a_pass = tb // d["n_mb"] * d["n_mb"] * ppg + j * d["n_mb"] + tb % d["n_mb"] if d.get("inside") else tb * ppg + j
                    beat = weights(u // fed)[a_pass * fed * d["cols"] + own]
                    want = np.concatenate([w[out, channels * c + a:channels * c + a + n, r + down, s + right] for down, right, a, n in of]) if out < L["M"] else np.zeros(1, F)
                    assert np.array_equal(beat, np.pad(want, (0, 16 - len(want)))) and len(want) <= lanes
