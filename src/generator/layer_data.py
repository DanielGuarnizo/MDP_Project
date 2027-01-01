"""The layer's input data as the accelerator's memory holds it, and the output it must write, bit for bit.

The input and the weights are random (fixed seed). Buffer dram_<k> is the memory of AXI bundle k:

  dram_{m*g + i}   activation feeder g, master i of m: the pixels of the chunks the feeder's pairs name, in order of
                   first appearance. Beat b = slot * H * W + h * W + w holds the 16 channels of a chunk at (h, w) and
                   lies on master b % m at index b // m. Chunks of fewer channels leave the rest of a beat zero, or have as many pixels in it as
                   fit whole, and each chunk begins a new beat. Where a feeder puts whole beats away, `held` pixels are in each, and every
                   row of the input begins a new beat, at master 0.
  dram_{m*G + f}   weight feeder f: for every pass, for every group it feeds, for every column, the weights of the group's lanes, 16 or fewer, the rest zero;
                   in the flow for every column, for every group: so a group has time for its word
                   (m_groups = K sets of groups: group u is group u // K of the reduction, in set u % K, which computes its
                   own cols output channels, k * cols .. of each cols * K)
                   Compute groups that take their weights on demand take those of one more pass at the end, all zero.
                   Groups that compute the same output channels in other rows or columns of the output take the same words, which are here once.
  With shared ports the first ones hold the beats of activation feeder port k and behind them those of weight feeder k, and the
  others follow, whichever there are more of. Or the pixels of each chunk come behind the weights of a pass (`behind`), the first that needs them.
  the last ones    the output, one buffer for each writer (as many columns each, in column order), 16 positions a beat, in
                   the order [group of output channels][beat][column]. With n rows of the output at the same time (rows_at_once) a set of `cols` columns has n times as many:
                   those for the rows 0, n, 2n ... of its output channels, then those for the rows 1, n + 1 ..., and so on. With N positions side by side at the same time
                   (columns_at_once) it has N times as many again: for each of these those for the columns 0, N, 2N ..., then those for the columns 1, N + 1 ...

golden_dram_<k> is what the buffer must hold after the run: the inputs unchanged, and the output. The output is
computed in the order in which the hardware adds: the lanes of a group in a balanced tree; the groups in a
balanced tree in group order (or along the chain of groups); then the passes in pass order. Floating-point addition
is not associative, so only this order gives the same bits. Fused sums are rounded once a pass: fused_sum.py has their
arithmetic, which is no other than the hardware's.

The hardware may compute more than the layer: a padded grid, or a sequence of positions rounded up (linear); whole
groups of output channels, and whole chunks of input channels. The input and the weights are padded with zeros, and layer_output() keeps the layer's values.

A layer can be computed in strips of rows, one after the other, each as a layer of its own: a buffer then holds what it would for the first
strip, what it would for the second, and so on, with zeros between them. The last strip can have rows below the layer's: zeros. The tiles of one start of
the kernel are such strips, too, but an activation feeder still holds the rows that a tile has in common with the one before: only the others come.

An activation feeder can serve several taps of the filter, for as many groups or for fewer, whose lanes then have products of several taps: products().

With output positions on the columns, N = col_positions columns share an output channel: column m * N + n holds, of channel m,
the pairs of positions 2(i*N + n), 2(i*N + n) + 1 for i = 0, 1, ...; [column] above is that index.
"""
import numpy as np

from generator import fused_sum

LANES = 16          # input channels of a chunk, products of a group: at most
BEAT = 16           # output positions of a beat
SEED = 1


def slots(pairs) -> list:
    """The chunks a feeder holds, in order of first appearance."""
    return list(dict.fromkeys(c for c, _, _ in pairs))


def products(pairs, sources=None, channels=LANES, lanes=LANES):
    """[group][pass][lane] -> (input channel, r, s) of its product; the channel -1 is one of zeros, for a lane to spare. pairs: for each activation feeder the (chunk, r, s) of every pass of
    a group of output channels. sources: for each group that a feeder serves the (rows, columns, first channel, channels) that its lanes take, the first two counted from
    those of the pass. By default a feeder has one group, which takes a whole chunk."""
    out = []
    for own, group in ((own, group) for own in pairs for group in sources or [[(0, 0, 0, channels)]]):
        one = [[(c * channels + first + k, r + down, s + right) for down, right, first, n in group for k in range(n)] for c, r, s in own]
        out.append([x + [(-1, 0, 0)] * (lanes - len(x)) for x in one])
    return np.array(out)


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


def convolve(x, w, groups, reduce, passes=None, fused=False):
    """x [C][H][W], w [M][C][R][S], groups: products() -> [M][P][Q], added in the hardware's order. passes: only the first so many."""
    M, _, R, S = w.shape
    P, Q = x.shape[1] - R + 1, x.shape[2] - S + 1
    x, w = np.concatenate([x, np.zeros_like(x[:1])]), np.concatenate([w, np.zeros_like(w[:, :1])], axis=1)         # the channel -1
    add_groups = {"drain": tree, "chain": chain}[reduce]
    out = np.zeros((M, P, Q), np.float32)
    for m in range(M):
        total = None
        for j in range(len(groups[0]) if passes is None else passes):
            parts = []
            for group in groups:
                pixels, weights = np.stack([x[c, r:r + P, s:s + Q] for c, r, s in group[j]]), w[(m, *group[j].T)]
                parts.append(fused_sum.column(pixels, weights[:, None, None]) if fused else
                             tree([np.float32(a * b) for a, b in zip(pixels, weights)]))
            if fused:
                total = fused_sum.accumulate(total, parts)
                continue
            v = add_groups(parts)
            total = v if total is None else np.float32(total + v)
        out[m] = total
    return out


def make(layer, *, strips=1, strip_bytes=(), tiles=1, shared=0, behind=(), **shape):
    """-> ({buffer: bytes}, [the output bytes of each writer], max |output - the exact convolution|).

    layer: M, C, P, Q, R, S. strips: of how many strips of rows it is made, or tiles, in one start of the kernel. strip_bytes: for each buffer the bytes from one strip to the next, and
    those of them that hold data. shared: the ports that bring the beats of an activation feeder's port and of a weight feeder's one after the other. behind: for each
    chunk of a feeder the pass behind whose weights its pixels come; with tiles, (the pass, how many beats) for each chunk of each tile. shape: _strip()'s."""
    M, C, P, Q, R, S = (layer[k] for k in ("M", "C", "P", "Q", "R", "S"))
    rng = np.random.default_rng(SEED)
    x0 = rng.uniform(-1, 1, (C, P + R - 1, Q + S - 1)).astype(np.float32)
    w0 = rng.uniform(-1, 1, (M, C, R, S)).astype(np.float32)
    strips *= tiles
    at_once = shape.get("rows_at_once", 1)
    rows, held = -(-P // (strips * at_once)) * at_once, shape["rows"] + R - 1 if tiles > 1 else 0        # held: the input rows that a feeder has for a tile
    image, one = np.pad(x0, ((0, 0), (0, strips * rows - P + max(0, held - rows - R + 1)), (0, 0))), dict(layer, P=rows)
    parts = [_strip(one, image[:, k * rows:max((k + 1) * rows + R - 1, k * rows + held)], w0, there=held - rows if tiles > 1 and k else 0, **shape) for k in range(strips)]
    outputs = [*zip(*(golden for _, _, golden in parts))]                   # of each buffer, what every strip puts there
    if tiles > 1:                                                           # one start for all: what a port brings of each tile lies behind the tile's before
        parts = [([b"".join(x) for x in zip(*(p for p, _, _ in parts))], [b"".join(x) for x in zip(*(w for _, w, _ in parts))], None)]
    n_pass = shape["n_mb"] * tiles * len(shape["group_pairs"][0]) + shape.get("zeros", False)
    inputs = [*zip(*(_of_ports(p, w, shared, behind, n_pass) for p, w, _ in parts))]
    sizes = strip_bytes or [None] * (len(inputs) + len(outputs))
    reads, golden = [_joined(b, n) for b, n in zip(inputs, sizes)], [_joined(b, n) for b, n in zip(outputs, sizes[len(inputs):])]
    bufs = {f"dram_{k}": b for k, b in enumerate(reads + [bytes(len(g)) for g in golden])}

    exact = np.zeros((M, P, Q))
    for r in range(R):
        for s in range(S):
            exact += np.einsum("chw,mc->mhw", x0[:, r:r + P, s:s + Q].astype(np.float64), w0[:, :, r, s].astype(np.float64))
    got = np.concatenate([layer_output(g, one, cols=shape["cols"] * shape.get("m_groups", 1), n_mb=shape["n_mb"], row_len=shape["row_len"],
                                       col_positions=shape.get("col_positions", 1), share=shape.get("share", 1), rows_at_once=at_once, columns_at_once=shape.get("columns_at_once", 1), a_set=shape["cols"], inside=shape.get("inside") and shape["linear_positions"])
                          for g in zip(*outputs)], axis=1)
    return bufs, golden, float(np.max(np.abs(got[:, :P] - exact)))


def _joined(parts, sizes) -> bytes:
    """What a buffer holds: the bytes of every strip."""
    if sizes is None:
        return b"".join(parts)
    if {len(p) for p in parts} != {sizes[1]}:
        raise AssertionError(f"the strips have {[len(p) for p in parts]} bytes of a buffer, the specification says {sizes[1]}")
    return b"".join(p.ljust(sizes[0], b"\0") for p in parts)


def _of_ports(pixels, weights, shared, behind, n_pass) -> list:
    """What the input buffers of a start hold: those of the ports that bring both, then those of the others. pixels, weights: the bytes of each feeder's port."""
    if not behind:
        both = [a + b for a, b in zip(pixels, weights[:shared])]
    else:
        blocks = [(x[0], x[1] * LANES * 4) for x in behind] if isinstance(behind[0], (list, tuple)) else [(at, len(pixels[0]) // len(behind)) for at in behind]
        ends, a_pass = np.cumsum([n for _, n in blocks]), len(weights[0]) // n_pass
        both = [b"".join(those[j * a_pass:(j + 1) * a_pass] + b"".join(image[end - n:end] for (at, n), end in zip(blocks, ends) if at == j)
                         for j in range(n_pass)) for image, those in zip(pixels[:shared], weights)]
    return both + pixels[shared:] + weights[shared:]


def _strip(layer, x0, w0, *, cols, n_mb, group_pairs, masters, feeders, rows, row_len, linear_positions=0, reduce="drain",
           flow=False, writers=1, m_groups=1, col_positions=1, row_width=0, share=1, fused=False, zeros=False, channels=LANES, lanes=LANES, sources=None, there=0, held=0,
           rows_at_once=1, columns_at_once=1, inside=False):
    """-> ([the pixels, in bytes, of each port of an activation feeder], [the weights of each weight feeder], [the output bytes of each writer]) of a layer whose
    input is x0 [C][H][W] and whose weights are w0.

    rows x row_len: the output grid the hardware computes. linear_positions: positions of the
    row-major sequence it computes instead of whole rows (0: the grid). flow: the flow drain leaves the first values
    of the next group of output channels in the positions of a group's last beat that lie past the sequence.
    row_width: pixels of a row of the input as the feeders hold it, if it is padded. share: the columns whose words fill
    an output beat together. fused: the arithmetic of fused_sum.py. zeros: a pass of weights more, all zero.
    group_pairs, channels, lanes, sources: products()'s. there: the first rows of the input that the feeders have already. held: the pixels of a beat, if a feeder puts
    whole beats away (0: as many as fit). rows_at_once, columns_at_once: those of _apart(), linear_positions being those of one of them. inside: every pass over the input runs for all the n_mb groups of
    output channels before the next one, and the drains write the outputs of all of them as if they were one group with so many more positions."""
    M, C, P, Q, R, S = (layer[k] for k in ("M", "C", "P", "Q", "R", "S"))
    H, W = rows + R - 1, row_width or row_len + S - 1
    groups = products(group_pairs, sources, channels, lanes)
    C_hw = channels * (1 + max(c for pairs in group_pairs for c, _, _ in pairs))
    x = np.zeros((C_hw, H, W), np.float32)
    x[:C, :x0.shape[1], :Q + S - 1] = x0
    K, outs = m_groups, cols * m_groups             # outs: the output channels computed at once
    M_hw = outs * n_mb
    w = np.zeros((M_hw, C_hw, R, S), np.float32)
    w[:M, :C] = w0

    pixels = []
    for pairs in group_pairs:
        raw = np.concatenate([_beats(x[c * channels:(c + 1) * channels, there:].transpose(1, 2, 0).reshape(-1, channels), held) for c in slots(pairs)])
        if len(raw) % masters:
            raw = np.concatenate([raw, np.zeros((-len(raw) % masters, LANES), np.float32)])
        for i in range(masters):
            pixels.append(_bytes(raw[i::masters]))
    G, n_pairs, all_w = len(groups), len(group_pairs[0]), np.concatenate([w, np.zeros((M_hw, 1, R, S), np.float32)], axis=1)
    beats = np.zeros((n_mb * n_pairs + zeros, G * K, cols, LANES), np.float32)
    for mb in range(n_mb):
        for j in range(n_pairs):
            for u in range(G * K):
                first = mb * outs + u % K * cols
                beats[j * n_mb + mb if inside else mb * n_pairs + j, u, :, :lanes] = all_w[(slice(first, first + cols), *groups[u // K, j].T)]
    fed = G * K // feeders
    weights = [_bytes(own.swapaxes(1, 2) if flow else own) for own in (beats[:, f * fed:(f + 1) * fed] for f in range(feeders))]

    x, N = x[:, :, :row_len + S - 1], col_positions
    apart = rows_at_once, columns_at_once
    alike = rows_at_once * columns_at_once
    out = _apart(convolve(x, w, groups, reduce, fused=fused), cols, *apart)
    M_hw, outs = M_hw * alike, outs * alike          # from here on those of the other rows and columns are output channels, too
    n = (linear_positions or rows * row_len) // N    # of a column
    word = BEAT // share                             # positions of an output word of a column
    n_words = -(-n // word)
    own = _columns(out, n, N)
    if inside:
        n, n_mb, own = n * n_mb, 1, own.reshape(n_mb, outs * N, n).transpose(1, 0, 2).reshape(outs * N, -1)
        n_words, M_hw = -(-n // word), outs
    seq = np.zeros((M_hw * N, n_words * word), np.float32)
    seq[:, :n] = own
    if flow and n_words * word > n and n_mb > 1:
        first = _columns(_apart(convolve(x, w[outs // alike:], groups, reduce, passes=1, fused=fused), cols, *apart), n, N)
        seq[:(M_hw - outs) * N, n:] = first[:, :n_words * word - n]
    golden = [np.pad(a, ((0, 0), (0, 0), (0, -a.shape[2] % share), (0, 0)))     # zeros where the columns don't fill a beat
              for a in np.split(seq.reshape(n_mb, outs * N, n_words, word).transpose(0, 2, 1, 3), writers, axis=2)]
    return pixels, weights, [_bytes(a) for a in golden]


def _apart(out, cols, n, N):
    """[M][P][Q] -> [M * n * N][P / n][Q / N]: for each `cols` output channels their rows 0, n, 2n ..., then their rows 1, n + 1 ..., and so on; and of these rows the columns 0, N, 2N ...,
    then the columns 1, N + 1 ..., and so on."""
    M, P, Q = out.shape
    return out.reshape(M // cols, cols, P // n, n, Q // N, N).transpose(0, 3, 5, 1, 2, 4).reshape(M * n * N, P // n, Q // N)


def _beats(pixels, held=0):
    """[pixel][channel] -> [beat][16 values]: so many whole pixels in a beat, or as many as fit."""
    n, channels = pixels.shape
    held = held or LANES // channels
    whole = np.concatenate([pixels, np.zeros((-n % held, channels), np.float32)]).reshape(-1, held * channels)
    return np.pad(whole, ((0, 0), (0, LANES - held * channels)))


def _columns(out, n, N):
    """[M][P][Q] -> [column][the n positions it computes]: the pairs of the sequence dealt to the N columns of a channel."""
    M = len(out)
    return out.reshape(M, -1)[:, :n * N].reshape(M, n // 2, N, 2).transpose(0, 2, 1, 3).reshape(M * N, n) if N > 1 else \
        out.reshape(M, -1)[:, :n]


def layer_output(golden, layer, *, cols, n_mb, row_len, col_positions=1, share=1, rows_at_once=1, columns_at_once=1, a_set=0, inside=0):
    """The accelerator's output buffers, one for each writer -> the layer's output [M][P][Q]. cols: the output channels
    computed at once, on col_positions columns each, `share` of which fill a beat together. rows_at_once, columns_at_once: those of _apart(), for sets of a_set output channels.
    inside: the positions of a pass, if the drains write the n_mb groups of output channels as one (_strip())."""
    M, P, Q, N, n, beside = layer["M"], layer["P"], layer["Q"], col_positions, rows_at_once, columns_at_once
    if n * beside > 1:
        below, across = -(-P // n), row_len // beside
        every = layer_output(golden, dict(layer, M=n_mb * cols * n * beside, P=below, Q=across), cols=cols * n * beside, n_mb=n_mb, row_len=across, share=share, inside=inside)
        return np.ascontiguousarray(every.reshape(-1, n, beside, a_set, below, across).transpose(0, 3, 4, 1, 5, 2).reshape(n_mb * cols, below * n, row_len)[:M, :P, :Q])
    joined = cols * N // len(golden)                 # the columns a writer writes
    groups = 1 if inside else n_mb
    parts = [np.frombuffer(g, "<f4").reshape(groups, -1, -(-joined // share) * share, BEAT // share)[:, :, :joined] for g in golden]
    seq = np.concatenate(parts, axis=2).transpose(0, 2, 1, 3).reshape(groups * cols, N, -1, 2).transpose(0, 2, 1, 3).reshape(groups * cols, -1)
    if inside:
        seq = seq[:, :n_mb * inside].reshape(cols, n_mb, inside).transpose(1, 0, 2).reshape(n_mb * cols, inside)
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
