"""The layer's input data as the accelerator's memory holds it, and the output it must write, bit for bit.

The input and the weights are random (fixed seed). Buffer dram_<k> is the memory of AXI bundle k:

  dram_{m*g + i}   activation feeder g, master i of m: the pixels of the chunks the group's pairs name, in order of
                   first appearance. Beat b = slot * H * W + h * W + w holds the 16 channels of a chunk at (h, w) and
                   lies on master b % m at index b // m.
  dram_{m*G + f}   weight feeder f: for every pass, for every group it feeds, for every column, the 16 weights of the
                   pass's (chunk, r, s) pair; in the flow for every column, for every group: so a group has time for its word
                   (m_groups = K sets of groups: group u is group u // K of the reduction, in set u % K, which computes its
                   own cols output channels, k * cols .. of each cols * K)
                   Compute groups that take their weights on demand take those of one more pass at the end, all zero.
  With shared ports the first ones hold the beats of activation feeder port k and behind them those of weight feeder k, and the
  others follow, whichever there are more of. Or the pixels of each chunk come behind the weights of a pass (`behind`), the first that needs them.
  the last ones    the output, one buffer for each writer (as many columns each, in column order), 16 positions a beat, in
                   the order [group of output channels][beat][column]

golden_dram_<k> is what the buffer must hold after the run: the inputs unchanged, and the output. The output is
computed in the order in which the hardware adds: the 16 lanes of a group in a balanced tree; the groups in a
balanced tree in group order (or along the chain of groups); then the passes in pass order. Floating-point addition
is not associative, so only this order gives the same bits. Fused sums are rounded once a pass: fused_sum.py has their
arithmetic, which is no other than the hardware's.

The hardware may compute more than the layer: a padded grid, or a sequence of positions rounded up (linear); and
whole groups of output channels. The input is padded with zeros, and layer_output() keeps the layer's values.

A layer can be computed in strips of rows, one after the other, each as a layer of its own: a buffer then holds what it would for the first
strip, what it would for the second, and so on, with zeros between them. The last strip can have rows below the layer's: zeros.

With output positions on the columns, N = col_positions columns share an output channel: column m * N + n holds, of channel m,
the pairs of positions 2(i*N + n), 2(i*N + n) + 1 for i = 0, 1, ...; [column] above is that index.
"""
import numpy as np

from generator import fused_sum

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


def convolve(x, w, group_pairs, reduce, passes=None, fused=False):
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
                lanes = slice(c * LANES, (c + 1) * LANES)
                pixels, weights = x[lanes, r:r + P, s:s + Q], w[m, lanes, r, s]
                parts.append(fused_sum.column(pixels, weights[:, None, None]) if fused else
                             tree([np.float32(a * b) for a, b in zip(pixels, weights)]))
            if fused:
                total = fused_sum.accumulate(total, parts)
                continue
            v = add_groups(parts)
            total = v if total is None else np.float32(total + v)
        out[m] = total
    return out


def make(layer, *, strips=1, strip_bytes=(), **shape):
    """-> ({buffer: bytes}, [the output bytes of each writer], max |output - the exact convolution|).

    layer: M, C, P, Q, R, S. strips: of how many strips of rows it is made. strip_bytes: for each buffer the bytes from one strip to the next, and
    those of them that hold data. shape: _strip()'s."""
    M, C, P, Q, R, S = (layer[k] for k in ("M", "C", "P", "Q", "R", "S"))
    rng = np.random.default_rng(SEED)
    x0 = rng.uniform(-1, 1, (C, P + R - 1, Q + S - 1)).astype(np.float32)
    w0 = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
    rows = -(-P // strips)
    image, one = np.pad(x0, ((0, 0), (0, strips * rows - P), (0, 0))), dict(layer, P=rows)
    parts = [_strip(one, image[:, k * rows:(k + 1) * rows + R - 1], w0, **shape) for k in range(strips)]
    inputs, outputs = ([*zip(*side)] for side in zip(*parts))              # of each buffer, what every strip puts there
    sizes = strip_bytes or [None] * (len(inputs) + len(outputs))
    reads, golden = [_joined(b, n) for b, n in zip(inputs, sizes)], [_joined(b, n) for b, n in zip(outputs, sizes[len(inputs):])]
    bufs = {f"dram_{k}": b for k, b in enumerate(reads + [bytes(len(g)) for g in golden])}

    exact = np.zeros((M, P, Q))
    for r in range(R):
        for s in range(S):
            exact += np.einsum("chw,mc->mhw", x0[:, r:r + P, s:s + Q].astype(np.float64), w0[:, :, r, s].astype(np.float64))
    got = np.concatenate([layer_output(g, one, cols=shape["cols"] * shape.get("m_groups", 1), n_mb=shape["n_mb"], row_len=shape["row_len"],
                                       col_positions=shape.get("col_positions", 1), share=shape.get("share", 1)) for _, g in parts], axis=1)
    return bufs, golden, float(np.max(np.abs(got[:, :P] - exact)))


def _joined(parts, sizes) -> bytes:
    """What a buffer holds: the bytes of every strip."""
    if sizes is None:
        return b"".join(parts)
    if {len(p) for p in parts} != {sizes[1]}:
        raise AssertionError(f"the strips have {[len(p) for p in parts]} bytes of a buffer, the specification says {sizes[1]}")
    return b"".join(p.ljust(sizes[0], b"\0") for p in parts)


def _strip(layer, x0, w0, *, cols, n_mb, group_pairs, masters, feeders, rows, row_len, linear_positions=0, reduce="drain",
           flow=False, writers=1, m_groups=1, col_positions=1, row_width=0, share=1, fused=False, shared=0, zeros=False, behind=()):
    """-> ([the bytes each input buffer holds], [the output bytes of each writer]) of a layer whose input is x0 [C][H][W] and whose weights are w0.

    rows x row_len: the output grid the hardware computes. linear_positions: positions of the
    row-major sequence it computes instead of whole rows (0: the grid). flow: the flow drain leaves the first values
    of the next group of output channels in the positions of a group's last beat that lie past the sequence.
    row_width: pixels of a row of the input as the feeders hold it, if it is padded. share: the columns whose words fill
    an output beat together. fused: the arithmetic of fused_sum.py. shared: the ports that bring the beats of an activation
    feeder's port and of a weight feeder's one after the other. zeros: a pass of weights more, all zero. behind: for each chunk of a feeder the pass
    behind whose weights its pixels come."""
    M, C, P, Q, R, S = (layer[k] for k in ("M", "C", "P", "Q", "R", "S"))
    H, W = rows + R - 1, row_width or row_len + S - 1
    x = np.zeros((C, H, W), np.float32)
    x[:, :P + R - 1, :Q + S - 1] = x0
    K, outs = m_groups, cols * m_groups             # outs: the output channels computed at once
    M_hw = outs * n_mb
    w = np.concatenate([w0, np.zeros((M_hw - M, C, R, S), np.float32)]) if M_hw > M else w0

    pixels = []
    for pairs in group_pairs:
        raw = np.concatenate([x[c * LANES:(c + 1) * LANES].transpose(1, 2, 0).reshape(H * W, LANES) for c in slots(pairs)])
        if len(raw) % masters:
            raw = np.concatenate([raw, np.zeros((-len(raw) % masters, LANES), np.float32)])
        for i in range(masters):
            pixels.append(_bytes(raw[i::masters]))
    G, n_pairs = len(group_pairs), len(group_pairs[0])
    beats = np.zeros((n_mb * n_pairs + zeros, G * K, cols, LANES), np.float32)
    for mb in range(n_mb):
        for j in range(n_pairs):
            for u in range(G * K):
                c, r, s = group_pairs[u // K][j]
                first = mb * outs + u % K * cols
                beats[mb * n_pairs + j, u] = w[first:first + cols, c * LANES:(c + 1) * LANES, r, s]
    fed = G * K // feeders
    weights = [_bytes(own.swapaxes(1, 2) if flow else own) for own in (beats[:, f * fed:(f + 1) * fed] for f in range(feeders))]
    if behind:
        chunk, a_pass = len(pixels[0]) // len(behind), len(weights[0]) // len(beats)
        both = [b"".join(those[j * a_pass:(j + 1) * a_pass] + b"".join(image[k * chunk:(k + 1) * chunk] for k, at in enumerate(behind) if at == j)
                         for j in range(len(beats))) for image, those in zip(pixels[:shared], weights)]
    else:
        both = [a + b for a, b in zip(pixels, weights[:shared])]
    reads = both + pixels[shared:] + weights[shared:]

    x, N = x[:, :, :row_len + S - 1], col_positions
    out = convolve(x, w, group_pairs, reduce, fused=fused)
    n = (linear_positions or rows * row_len) // N    # of a column
    word = BEAT // share                             # positions of an output word of a column
    n_words = -(-n // word)
    seq = np.zeros((M_hw * N, n_words * word), np.float32)
    seq[:, :n] = _columns(out, n, N)
    if flow and n_words * word > n and n_mb > 1:
        first = _columns(convolve(x, w[outs:], group_pairs, reduce, passes=1, fused=fused), n, N)
        seq[:(M_hw - outs) * N, n:] = first[:, :n_words * word - n]
    golden = [np.pad(a, ((0, 0), (0, 0), (0, -a.shape[2] % share), (0, 0)))     # zeros where the columns don't fill a beat
              for a in np.split(seq.reshape(n_mb, outs * N, n_words, word).transpose(0, 2, 1, 3), writers, axis=2)]
    return reads, [_bytes(a) for a in golden]


def _columns(out, n, N):
    """[M][P][Q] -> [column][the n positions it computes]: the pairs of the sequence dealt to the N columns of a channel."""
    M = len(out)
    return out.reshape(M, -1)[:, :n * N].reshape(M, n // 2, N, 2).transpose(0, 2, 1, 3).reshape(M * N, n) if N > 1 else \
        out.reshape(M, -1)[:, :n]


def layer_output(golden, layer, *, cols, n_mb, row_len, col_positions=1, share=1):
    """The accelerator's output buffers, one for each writer -> the layer's output [M][P][Q]. cols: the output channels
    computed at once, on col_positions columns each, `share` of which fill a beat together."""
    M, P, Q, N = layer["M"], layer["P"], layer["Q"], col_positions
    joined = cols * N // len(golden)                 # the columns a writer writes
    parts = [np.frombuffer(g, "<f4").reshape(n_mb, -1, -(-joined // share) * share, BEAT // share)[:, :, :joined] for g in golden]
    seq = np.concatenate(parts, axis=2).transpose(0, 2, 1, 3).reshape(n_mb * cols, N, -1, 2).transpose(0, 2, 1, 3).reshape(n_mb * cols, -1)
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
