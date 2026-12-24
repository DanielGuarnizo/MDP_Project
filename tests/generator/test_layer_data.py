"""The layer's data: the order of the additions, and where every number lies in the memory."""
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


@pytest.mark.parametrize("name", SMALL)
def test_the_layers_output_is_the_convolution_whatever_the_padding(name):
    d = read_spec.read(spec(name))["data"]
    bufs, golden, error = layer_data.make(**d)
    assert error < 1e-3
    assert layer_data.layer_output(golden, d["layer"], cols=d["cols"], n_mb=d["n_mb"], row_len=d["row_len"]).shape \
        == tuple(d["layer"][k] for k in "MPQ")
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


@pytest.mark.parametrize("name", SMALL)
def test_the_feeders_find_their_pixels_and_weights(name):
    """Read the buffers the way the hardware does: buf[slot * H * WD + (p + r) * WD + q + s] of an activation feeder,
    and the weight feeder's beats in the order of the passes, its groups and the columns."""
    d = read_spec.read(spec(name))["data"]
    bufs, _, _ = layer_data.make(**d)
    L, m, H, W = d["layer"], d["masters"], d["rows"] + d["layer"]["R"] - 1, d["row_len"] + d["layer"]["S"] - 1
    rng = np.random.default_rng(layer_data.SEED)
    x = rng.uniform(-1, 1, (L["C"], L["P"] + L["R"] - 1, L["Q"] + L["S"] - 1)).astype(F)
    w = rng.uniform(-1, 1, (L["M"], L["C"], L["R"], L["S"])).astype(F)
    beats = lambda k: np.frombuffer(bufs[f"dram_{k}"], "<f4").reshape(-1, 16)          # noqa: E731
    G, fed = len(d["group_pairs"]), len(d["group_pairs"]) // d["feeders"]
    for g, pairs in enumerate(d["group_pairs"]):
        per = [beats(m * g + i) for i in range(m)]
        buf = np.stack(per, axis=1).reshape(-1, 16)
        for j, ((slot, r, s), (c, _, _)) in enumerate(zip(activation_feeder.local_pairs([tuple(p) for p in pairs]), pairs)):
            for p in range(L["P"]):
                a = slot * H * W + (p + r) * W + s
                assert np.array_equal(buf[a:a + L["Q"]], x[16 * c:16 * c + 16, p + r, s:s + L["Q"]].T)
            for mb in range(d["n_mb"]):
                for col in range(d["cols"]):
                    out = mb * d["cols"] + col
                    beat = beats(m * G + g // fed)[((mb * len(pairs) + j) * fed + g % fed) * d["cols"] + col]
                    assert np.array_equal(beat, w[out, 16 * c:16 * c + 16, r, s] if out < L["M"] else np.zeros(16, F))
