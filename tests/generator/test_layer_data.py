"""The layer's data: the order of the additions, and where every number lies in the memory."""
import itertools

import numpy as np
import pytest

from tests.common import SPECS, spec

from generator import activation_feeder, layer_data, read_spec

SMALL = [n for n in SPECS if np.prod([spec(n)["workload"][k] for k in "MCPQRS"]) < 3e6]
F = np.float32


def _one_output(x, w, m, p, q, pairs, chain):
    """One output from scalars, in the order the hardware adds."""
    def tree(v):
        while len(v) > 1:
            v = [F(v[i] + v[i + 1]) for i in range(0, len(v) - 1, 2)] + ([v[-1]] if len(v) % 2 else [])
        return v[0]
    total = None
    for j in range(len(pairs[0])):
        parts = [tree([F(x[16 * c + i, p + r, q + s] * w[m, 16 * c + i, r, s]) for i in range(16)])
                 for c, r, s in (g[j] for g in pairs)]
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
            [pairs[g::groups] if scattered else pairs[g * n:(g + 1) * n] for g in range(groups)])


@pytest.mark.parametrize("groups, scattered, reduce", [(6, False, "drain"), (3, False, "drain"), (9, True, "drain"), (6, True, "chain")])
def test_the_output_is_added_in_the_hardwares_order(groups, scattered, reduce):
    x, w, pairs = _case(groups, scattered)
    got = layer_data.convolve(x, w, pairs, reduce)
    want = [[[_one_output(x, w, m, p, q, pairs, reduce == "chain") for q in range(2)] for p in range(3)] for m in range(4)]
    assert got.tobytes() == np.array(want, F).tobytes()


def test_another_order_gives_other_bits():
    """So an exact simulation proves the order, not only the arithmetic."""
    x, w, pairs = _case(6)
    assert layer_data.convolve(x, w, pairs, "drain").tobytes() != layer_data.convolve(x, w, pairs[::-1], "drain").tobytes()


def test_a_layer_in_strips_has_the_whole_layers_output():
    """Bit for bit, in as many parts of the buffers, whose gaps are zeros; and every strip finds its own rows of the input."""
    s = spec("one_state_ports_in_strips")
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
    out = np.concatenate([layer_data.layer_output(p, dict(L, P=rows), cols=d["cols"] * d["m_groups"], n_mb=d["n_mb"], row_len=d["row_len"], share=d["share"])
                          for p in parts], axis=1)
    assert out[:, :L["P"]].tobytes() == layer_data.convolve(x, w, d["group_pairs"], "drain", fused=True).tobytes() and error < 1e-3
    for g, (step, data) in zip(golden, sizes):
        assert step % 4096 == 0 and step >= data and not any(any(g[k * step + data:(k + 1) * step]) for k in range(n))


@pytest.mark.parametrize("name", SMALL)
def test_the_layers_output_is_the_convolution_whatever_the_padding(name):
    d = read_spec.read(spec(name))["data"]
    bufs, golden, error = layer_data.make(**d)
    assert error < 1e-3
    assert layer_data.layer_output(golden, d["layer"], cols=d["cols"] * d["m_groups"], n_mb=d["n_mb"], row_len=d["row_len"],
                                   col_positions=d.get("col_positions", 1), share=d.get("share", 1)).shape == tuple(d["layer"][k] for k in "MPQ")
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
    and the weight feeder's beats in the order of the passes, its groups and the columns; in the flow the groups take turns.
    A port that the two share has the pixels first, or those of each chunk behind the weights of the first pass that needs them."""
    d = read_spec.read(spec(name))["data"]
    bufs, _, _ = layer_data.make(**d)
    L = d["layer"]
    rng = np.random.default_rng(layer_data.SEED)
    x = rng.uniform(-1, 1, (L["C"], L["P"] + L["R"] - 1, L["Q"] + L["S"] - 1)).astype(F)
    w = rng.uniform(-1, 1, (L["M"], L["C"], L["R"], L["S"])).astype(F)
    n = d.get("strips", 1)
    rows = -(-L["P"] // n)                           # of the output, in each strip
    x = np.pad(x, ((0, 0), (0, n * rows - L["P"]), (0, 0)))
    for k in range(n):
        own = {b: v[len(v) // n * k:len(v) // n * (k + 1)] for b, v in bufs.items()}
        _find_pixels_and_weights(d, dict(L, P=rows), own, x[:, k * rows:(k + 1) * rows + L["R"] - 1], w)


def _find_pixels_and_weights(d, L, bufs, x, w):
    m, H, W = d["masters"], d["rows"] + L["R"] - 1, d.get("row_width") or d["row_len"] + L["S"] - 1
    beats = lambda k: np.frombuffer(bufs[f"dram_{k}"], "<f4").reshape(-1, 16)          # noqa: E731
    G, K, outs, shared = len(d["group_pairs"]), d["m_groups"], d["cols"] * d["m_groups"], d.get("shared", 0)
    chunks = len({c for c, _, _ in d["group_pairs"][0]})
    pixels = -(-chunks * H * W // m)                 # beats of an activation feeder's port
    fed = G * K // d["feeders"]
    kinds = np.zeros(pixels, bool)                   # of a shared port's beats: is it one of weights?
    if "behind" in d:
        first = {}
        for j, (c, _, _) in enumerate(d["group_pairs"][0]):
            first.setdefault(c, j)
        a_pass = np.ones(fed * d["cols"], bool)
        kinds = np.concatenate([part for j in range(d["n_mb"] * len(d["group_pairs"][0]))
                                for part in (a_pass, *[np.zeros(pixels // chunks, bool)] * (j in first.values()))])
        assert list(d["behind"]) == sorted(first.values())
    def split(f):                                    # a shared port's beats -> its pixels, its weights
        own = beats(f)
        weight = np.concatenate([kinds, np.ones(len(own) - len(kinds), bool)])
        return own[~weight], own[weight]
    weights = lambda f: split(f)[1] if f < shared else beats(m * G + f - shared)          # noqa: E731
    for g, pairs in enumerate(d["group_pairs"]):
        per = [split(m * g + i)[0] if m * g + i < shared else beats(m * g + i)[:pixels] for i in range(m)]
        buf = np.stack(per, axis=1).reshape(-1, 16)
        for j, ((slot, r, s), (c, _, _)) in enumerate(zip(activation_feeder.local_pairs([tuple(p) for p in pairs]), pairs)):
            for p in range(L["P"]):
                a = slot * H * W + (p + r) * W + s
                assert np.array_equal(buf[a:a + L["Q"]], x[16 * c:16 * c + 16, p + r, s:s + L["Q"]].T)
            for mb in range(d["n_mb"]):
                for k, col in itertools.product(range(K), range(d["cols"])):
                    out, u = mb * outs + k * d["cols"] + col, g * K + k         # group module u computes output channel out
                    own = col * fed + u % fed if d["flow"] else u % fed * d["cols"] + col
                    beat = weights(u // fed)[(mb * len(pairs) + j) * fed * d["cols"] + own]
                    assert np.array_equal(beat, w[out, 16 * c:16 * c + 16, r, s] if out < L["M"] else np.zeros(16, F))
