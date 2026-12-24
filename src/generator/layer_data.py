"""The layer's input data as the accelerator's memory holds it, and the output it must write, bit for bit.

The input and the weights are random (fixed seed). Buffer dram_<k> is the memory of AXI bundle k:

  dram_{m*g + i}   activation feeder g, master i of m: the pixels of the chunks the group's pairs name, in order of
                   first appearance. Beat b = slot * H * W + h * W + w holds the 16 channels of a chunk at (h, w) and
                   lies on master b % m at index b // m.
  dram_{m*G + f}   weight feeder f: for every pass, for every group it feeds, for every column, the 16 weights of the
                   pass's (chunk, r, s) pair
  the last ones    the output, one buffer for each writer (as many columns each, in column order), 16 positions a beat, in
                   the order [group of output channels][beat][column]

golden_dram_<k> is what the buffer must hold after the run: the inputs unchanged, and the output. The output is
computed in the order in which the hardware adds: the 16 lanes of a group in a balanced tree; the groups in a
balanced tree in group order (or along the chain of groups); then the passes in pass order. Floating-point addition
is not associative, so only this order gives the same bits.

The hardware may compute more than the layer: a padded grid, or a sequence of positions rounded up (linear); and
whole groups of output channels. The input is padded with zeros, and layer_output() keeps the layer's values.
"""
import numpy as np

LANES = 16          # input channels of a chunk
BEAT = 16           # output positions of a beat
SEED = 1


def slots(pairs) -> list:
    """The chunks a group holds, in order of first appearance."""
    return list(dict.fromkeys(c for c, _, _ in pairs))


def tree(vals):
    """The balanced pairwise tree: an odd last element of a level is carried up."""
    v = list(vals)
    while len(v) > 1:
        v = [np.float32(v[i] + v[i + 1]) for i in range(0, len(v) - 1, 2)] + ([v[-1]] if len(v) % 2 else [])
    return v[0]


def chain(vals):
    """The running sum along the groups."""
    total = vals[0]
    for v in vals[1:]:
        total = np.float32(total + v)
    return total


def convolve(x, w, group_pairs, reduce, passes=None):
    """x [C][H][W], w [M][C][R][S] -> [M][P][Q], added in the hardware's order. passes: only the first so many."""
    M, _, R, S = w.shape
    P, Q = x.shape[1] - R + 1, x.shape[2] - S + 1
    add_groups = {"drain": tree, "chain": chain}[reduce]
    out = np.zeros((M, P, Q), np.float32)
    for m in range(M):
        total = None
        for j in range(len(group_pairs[0]) if passes is None else passes):
            parts = []
            for pairs in group_pairs:
                c, r, s = pairs[j]
                parts.append(tree([np.float32(x[c * LANES + i, r:r + P, s:s + Q] * w[m, c * LANES + i, r, s])
                                   for i in range(LANES)]))
            v = add_groups(parts)
            total = v if total is None else np.float32(total + v)
        out[m] = total
    return out


def make(layer, *, cols, n_mb, group_pairs, masters, feeders, rows, row_len, linear_positions=0, reduce="drain",
         flow=False, writers=1):
    """-> ({buffer: bytes}, [the output bytes of each writer], max |output - the exact convolution|).

    layer: M, C, P, Q, R, S. rows x row_len: the output grid the hardware computes. linear_positions: positions of the
    row-major sequence it computes instead of whole rows (0: the grid). flow: the flow drain leaves the first values
    of the next group of output channels in the positions of a group's last beat that lie past the sequence."""
    M, C, P, Q, R, S = (layer[k] for k in ("M", "C", "P", "Q", "R", "S"))
    rng = np.random.default_rng(SEED)
    x0 = rng.uniform(-1, 1, (C, P + R - 1, Q + S - 1)).astype(np.float32)
    w0 = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
    H, W = rows + R - 1, row_len + S - 1
    x = np.zeros((C, H, W), np.float32)
    x[:, :P + R - 1, :Q + S - 1] = x0
    M_hw = cols * n_mb
    w = np.concatenate([w0, np.zeros((M_hw - M, C, R, S), np.float32)]) if M_hw > M else w0

    bufs = {}
    for g, pairs in enumerate(group_pairs):
        raw = np.concatenate([x[c * LANES:(c + 1) * LANES].transpose(1, 2, 0).reshape(H * W, LANES) for c in slots(pairs)])
        if len(raw) % masters:
            raw = np.concatenate([raw, np.zeros((-len(raw) % masters, LANES), np.float32)])
        for i in range(masters):
            bufs[f"dram_{masters * g + i}"] = _bytes(raw[i::masters])
    G, n_pairs = len(group_pairs), len(group_pairs[0])
    beats = np.zeros((n_mb * n_pairs, G, cols, LANES), np.float32)
    for mb in range(n_mb):
        for j in range(n_pairs):
            for g in range(G):
                c, r, s = group_pairs[g][j]
                beats[mb * n_pairs + j, g] = w[mb * cols:(mb + 1) * cols, c * LANES:(c + 1) * LANES, r, s]
    fed = G // feeders
    for f in range(feeders):
        bufs[f"dram_{masters * G + f}"] = _bytes(beats[:, f * fed:(f + 1) * fed])

    out = convolve(x, w, group_pairs, reduce)
    n = linear_positions or rows * row_len
    n_beats = -(-n // BEAT)
    seq = np.zeros((M_hw, n_beats * BEAT), np.float32)
    seq[:, :n] = out.reshape(M_hw, -1)[:, :n]
    if flow and n_beats * BEAT > n and n_mb > 1:
        first = convolve(x, w[cols:], group_pairs, reduce, passes=1).reshape(M_hw - cols, -1)
        seq[:M_hw - cols, n:] = first[:, :n_beats * BEAT - n]
    golden = [_bytes(a) for a in np.split(seq.reshape(n_mb, cols, n_beats, BEAT).transpose(0, 2, 1, 3), writers, axis=2)]
    bufs.update((f"dram_{masters * G + feeders + k}", bytes(len(g))) for k, g in enumerate(golden))

    exact = np.zeros((M, P, Q))
    for r in range(R):
        for s in range(S):
            exact += np.einsum("chw,mc->mhw", x0[:, r:r + P, s:s + Q].astype(np.float64), w0[:, :, r, s].astype(np.float64))
    got = layer_output(golden, layer, cols=cols, n_mb=n_mb, row_len=row_len)
    return bufs, golden, float(np.max(np.abs(got - exact)))


def layer_output(golden, layer, *, cols, n_mb, row_len):
    """The accelerator's output buffers, one for each writer -> the layer's output [M][P][Q]."""
    M, P, Q = layer["M"], layer["P"], layer["Q"]
    parts = [np.frombuffer(g, "<f4").reshape(n_mb, -1, cols // len(golden), BEAT) for g in golden]
    seq = np.concatenate(parts, axis=2).transpose(0, 2, 1, 3).reshape(n_mb * cols, -1)
    at = np.arange(P)[:, None] * row_len + np.arange(Q)
    return np.ascontiguousarray(seq[:M][:, at])


def _bytes(a) -> bytes:
    return np.ascontiguousarray(a).astype("<f4").tobytes()


def write(folder, **kw) -> dict:
    """make() into folder/dram_<k>.bin and golden_dram_<k>.bin -> {buffer: size}, the last ones the output."""
    bufs, golden, error = make(**kw)
    if error > 1e-2:
        raise AssertionError(f"the golden output is {error} away from the exact convolution")
    folder.mkdir(parents=True)
    after = [*list(bufs.values())[:-len(golden)], *golden]
    for (name, data), must in zip(bufs.items(), after):
        (folder / f"{name}.bin").write_bytes(data)
        (folder / f"golden_{name}.bin").write_bytes(must)
    return {name: len(data) for name, data in bufs.items()}
