#!/usr/bin/env python3
"""Host buffers + bit-exact golden for the row-split design, from THE CONTRACT's group pairs.

A row group g computes, in pass j of every output-channel group mb, the pair
group_pairs[g][j] = (chunk, r, s): 16 input channels 16*chunk .. 16*chunk + 15 at filter tap
(r, s). Every group has the same number of pairs; together they cover every (chunk, r, s)
once. n_pass = n_mb x pairs_per_group, pass order (mb, j).

  dram_{M*g + i}   afeed g, master i of M (masters_per_afeed): the raw pixel beats of the
                   chunks group g names, in slot order (first appearance in its list):
                   beat b = slot*H*W + h*W + w holds channels 16c..16c+15 (channel 16c+i in
                   bytes 4i..4i+3); zero-padded to a multiple of M beats; beat b on master
                   b % M at index b // M
  dram_{M*G + f}   weight feeder f of p_w (f < p_w; p_w divides G): the weights of the
                   G/p_w groups it feeds, g = f*Gf + k (Gf = G/p_w, k < Gf), pass-major:
                   pass ps = (mb, j), group g, column c: 16 floats
                   w[mb*cols + c][16*chunk + i][r][s], i = 0..15, (chunk, r, s) =
                   group_pairs[g][j]  ->  beat (ps*Gf + k)*cols + c of feeder f's buffer.
                   With p_w = 1 (every build before 2026-11-21) that is the one buffer
                   dram_{M*G}, beat (ps*G + g)*cols + c, byte for byte as before.
  dram_{M*G + p_w} output (zero-filled); golden in the writer's order:
                   beat (mb*NBO + k)*cols + c = out[mb*cols + c][positions 16k .. 16k + 15]

THE CONTRACT's accumulation order (the hardware's, so the golden is bit-exact):
  group partial  balanced 16-way tree of the lane products (the compute group's adder tree)
  pass value     balanced pairwise tree over the G group partials IN GROUP ORDER, an odd
                 element at the end of a level carried up unchanged (the drain)
  output         the pass values accumulated in pass order, the first pass initialising
With --reduce chain (FactorFlow's knob reduce = chain, gen_grp.py --chain, 2026-12-18) the pass value is
instead the CHAIN's left fold in group order, ((t_0 + t_1) + t_2) + ... + t_{G-1}: group g adds its own
partial to the running sum of groups 0..g-1 it receives from group g-1, and the drain (one input) only
accumulates the passes. For G <= 2 the two orders are the same expression.

The legacy form (--stages S, today's mapping.json) is the special case group st computes
(ch*S + st, r, s) for ch, r, s in that order; its bytes are identical to before (rsp80 / rsl
input_data with seed 1; /scratch/dguarnizo/ffsim64/r17s/s2/input_data).

PADDING (hw_layer): the hardware computes the grid P_hw x Q_hw >= P x Q -- Q padded to even
(two positions per afeed word), then whole rows until 16 divides P_hw*Q_hw (one output beat).
The input is zero-padded to (P_hw + R - 1) x (Q_hw + S - 1) and every buffer, the golden
included, is the padded layer's; crop() keeps the P x Q valid positions. A valid position
reads no padded pixel, so its value is bit-exact the unpadded layer's (test_stage2_rowsplit).
PADDED COLUMNS (hw_channels, 2026-12-21): cols need not divide M. The hardware computes M_hw = cols x
ceil(M / cols) output channels; the added ones have zero weights, every buffer and the golden are the
M_hw-channel layer's, and crop() / crop_lin() keep the first M.

FLOW (--flow, grp_ctrl = flow): in the linear layout the drain's last output beat of an M-group leaves its shift
register as it is, so its slots past the N positions hold the first positions' first-pass values of the NEXT
M-group (zeros after the last); the golden has them, crop_lin() drops them.
Usage: host_data.py <out_dir> --M --C --P --Q --R --S [--cols 8]
                    [--group-pairs JSON | --stages 4] [--masters 2] [--p_w 1] [--seed 1]
                    [--linear NC] [--reduce drain|chain]
"""
import argparse
import json
import pathlib

import numpy as np

ROWS = 16
PACK = 2            # positions per 1024-bit afeed word: Q_hw is even
OUT_BEAT = 16       # positions per 512-bit output beat: 16 divides P_hw * Q_hw


def hw_layer(P, Q):
    """(P_hw, Q_hw): Q padded to even, then whole rows until P_hw * Q_hw is a multiple of 16.
    (FactorFlow's target applies the same rule: targets/rowsplit.py hw_layer.)"""
    Qh = Q + Q % PACK
    Ph = P
    while (Ph * Qh) % OUT_BEAT:
        Ph += 1
    return Ph, Qh


def lin_npos(P, Q, W):
    """LINEAR positions (polar_512/padw, FactorFlow's 'pad2'): the hardware computes the P*Q
    positions in row-major order n = p*Q + q, two a 1024-bit afeed word ACROSS output-row
    boundaries, so a pass is P*Q rounded up to even, then to whole blocks of W."""
    n = P * Q + (P * Q) % PACK
    return -(-n // W) * W


def lin_rows(Q, nc):
    """Output rows the linear stream of nc positions touches (the input is zero-padded to
    lin_rows + R - 1 rows: a position n >= P*Q reads padded pixels only below row P - 1)."""
    return -(-nc // Q)


def lin_nbo(nc):
    """Output beats a column writes per M-group: the last carries nc % 16 positions and zeros."""
    return -(-nc // OUT_BEAT)


def pad_input_lin(x, P, Q, R, S, nc):
    """x [C][P+R-1][Q+S-1] -> zero rows appended to lin_rows(Q, nc) + R - 1 rows."""
    C, H, Wd = x.shape
    assert (H, Wd) == (P + R - 1, Q + S - 1), (x.shape, P, Q, R, S)
    xp = np.zeros((C, lin_rows(Q, nc) + R - 1, Wd), np.float32)
    xp[:, :H, :] = x
    return xp


def hw_channels(M, cols):
    """The output channels the hardware computes: M rounded up to whole M-groups of cols."""
    return -(-M // cols) * cols


def pad_channels(w, cols):
    """w [M][C][R][S] -> zero weights appended to hw_channels(M, cols) output channels."""
    pad = hw_channels(len(w), cols) - len(w)
    return np.concatenate([w, np.zeros((pad, *w.shape[1:]), w.dtype)]) if pad else w


def crop_lin(out_bytes, M, P, Q, cols, nc):
    """The writer's output (linear positions, NBO beats a column) -> out[M][P][Q]."""
    Mh, nbo = hw_channels(M, cols), lin_nbo(nc)
    o = np.frombuffer(out_bytes, "<f4").reshape(Mh // cols, nbo, cols, OUT_BEAT)
    o = o.transpose(0, 2, 1, 3).reshape(Mh, nbo * OUT_BEAT)
    return np.ascontiguousarray(o[:M, :P * Q].reshape(M, P, Q))


def pad_input(x, P, Q, R, S):
    """x [C][P+R-1][Q+S-1] -> the zero-padded input of the hardware grid (hw_layer)."""
    Ph, Qh = hw_layer(P, Q)
    C, H, Wd = x.shape
    assert (H, Wd) == (P + R - 1, Q + S - 1), (x.shape, P, Q, R, S)
    xp = np.zeros((C, Ph + R - 1, Qh + S - 1), np.float32)
    xp[:, :H, :Wd] = x
    return xp


def crop(out_bytes, M, P, Q, cols):
    """The writer's output (padded grid, the writer's beat order) -> out[M][P][Q]."""
    Ph, Qh = hw_layer(P, Q)
    Mh = hw_channels(M, cols)
    o = np.frombuffer(out_bytes, "<f4").reshape(Mh // cols, Ph * Qh // OUT_BEAT, cols, OUT_BEAT)
    o = o.transpose(0, 2, 1, 3).reshape(Mh, Ph, Qh)
    return np.ascontiguousarray(o[:M, :P, :Q])


def tree(vals):
    """THE CONTRACT's balanced pairwise tree: neighbours paired level by level, an odd last
    element carried up. Power-of-two counts give the plain balanced tree."""
    v = list(vals)
    while len(v) > 1:
        v = [np.float32(v[i] + v[i + 1]) for i in range(0, len(v) - 1, 2)] + ([v[-1]] if len(v) % 2 else [])
    return v[0]


def legacy_pairs(C, R, S, stages):
    """Today's mapping (stages x 16 channels side by side, chunks and taps in time) as group pairs."""
    assert C % (stages * ROWS) == 0, (C, stages)
    chunks = C // (stages * ROWS)
    return [[(ch * stages + st, rk, s) for ch in range(chunks) for rk in range(R) for s in range(S)]
            for st in range(stages)]


def slots(pairs):
    """The chunks a group's afeed holds, in buffer-slot order (first appearance in its list)."""
    return list(dict.fromkeys(int(c) for c, _, _ in pairs))


def check_pairs(group_pairs, C, R, S):
    """THE CONTRACT's coverage rule; raises ValueError naming the first violation."""
    if not group_pairs or not group_pairs[0]:
        raise ValueError("group_pairs is empty")
    n = len(group_pairs[0])
    if any(len(gp) != n for gp in group_pairs):
        raise ValueError(f"groups have different pair counts: {[len(gp) for gp in group_pairs]}")
    seen = [tuple(int(v) for v in p) for gp in group_pairs for p in gp]
    want = {(c, r, s) for c in range(C // ROWS) for r in range(R) for s in range(S)}
    if len(seen) != len(set(seen)):
        dup = next(p for p in seen if seen.count(p) > 1)
        raise ValueError(f"pair {dup} is computed twice")
    if set(seen) != want:
        miss, extra = sorted(want - set(seen)), sorted(set(seen) - want)
        raise ValueError(f"pairs do not cover (chunk, r, s) exactly once: missing {miss[:4]}, "
                         f"outside the layer {extra[:4]}")


def _pairs(C, R, S, stages, group_pairs):
    gp = legacy_pairs(C, R, S, stages) if group_pairs is None else \
        [[tuple(int(v) for v in p) for p in g] for g in group_pairs]
    check_pairs(gp, C, R, S)
    return gp


REDUCES = ("drain", "chain")


def chain(vals):
    """THE CHAIN's left fold in group order (reduce = chain): ((v0 + v1) + v2) + ..."""
    v = vals[0]
    for x in vals[1:]:
        v = np.float32(v + x)
    return v


def reference(x, w, cols=8, stages=4, group_pairs=None, reduce="drain", passes=None):
    """x: [C][H][W] float32, w: [M][C][R][S] float32 -> out [M][P][Q], hardware order (the
    group partials summed by the drain's balanced tree, or by the chain's left fold).
    passes: only the first so many passes of an M-group (None: all)."""
    assert reduce in REDUCES, reduce
    C, H, Wd = x.shape
    M, _, R, S = w.shape
    P, Q = H - R + 1, Wd - S + 1
    assert C % ROWS == 0 and M % cols == 0
    gp = _pairs(C, R, S, stages, group_pairs)
    out = np.zeros((M, P, Q), np.float32)
    for m in range(M):
        acc = None
        for j in range(len(gp[0]) if passes is None else passes):
            parts = []
            for g in range(len(gp)):
                ch, rk, s = gp[g][j]
                prods = [np.float32(x[ch * ROWS + r, rk:rk + P, s:s + Q] * w[m, ch * ROWS + r, rk, s])
                         for r in range(ROWS)]
                parts.append(tree(prods))
            v = tree(parts) if reduce == "drain" else chain(parts)
            acc = v if acc is None else np.float32(acc + v)
        out[m] = acc
    return out


def buffers(x, w, cols=8, stages=4, group_pairs=None, masters=2, p_w=1, linear=0, wdummy=0, reduce="drain",
            flow=False):
    """-> ({dram_i: bytes}, golden output bytes, out[M][P][Q]). p_w weight feeders, feeder f
    holding the weights of groups f*G/p_w .. (f+1)*G/p_w - 1 (the docstring's layout).
    linear = nc (polar_512/padw): x is already padded by pad_input_lin; the golden holds the nc
    linear positions of every (M-group, column) in lin_nbo(nc) beats, zeros past nc. The input
    buffers are unchanged in form (the padded rows are loaded like any other).
    wdummy: zero beats appended to every weight feeder's buffer (none today: the wfeed
    generates the dummy weight beats of --wmode peel/widepf itself)."""
    C, H, Wd = x.shape
    w = pad_channels(w, cols)                      # cols need not divide M: whole M-groups, zero weights
    M, _, R, S = w.shape
    P, Q = H - R + 1, Wd - S + 1
    gp = _pairs(C, R, S, stages, group_pairs)
    G, npg, n_mb = len(gp), len(gp[0]), M // cols
    if p_w < 1 or G % p_w:
        raise ValueError(f"p_w = {p_w} weight feeders must divide the {G} groups")
    gf = G // p_w
    bufs = {}
    for g in range(G):
        raw = np.concatenate([x[c * ROWS:(c + 1) * ROWS].transpose(1, 2, 0).reshape(H * Wd, ROWS)
                              for c in slots(gp[g])])
        pad = -len(raw) % masters
        if pad:
            raw = np.concatenate([raw, np.zeros((pad, ROWS), np.float32)])
        for j in range(masters):
            bufs[f"dram_{masters * g + j}"] = np.ascontiguousarray(raw[j::masters]).astype("<f4").tobytes()
    wq = np.zeros((n_mb * npg, G, cols, ROWS), np.float32)
    for mb in range(n_mb):
        for j in range(npg):
            for g in range(G):
                ch, rk, s = gp[g][j]
                wq[mb * npg + j, g] = w[mb * cols:(mb + 1) * cols, ch * ROWS:(ch + 1) * ROWS, rk, s]
    for f in range(p_w):                 # feeder f: its groups' beats, pass-major
        bufs[f"dram_{masters * G + f}"] = np.ascontiguousarray(
            wq[:, f * gf:(f + 1) * gf]).astype("<f4").tobytes()
    if wdummy:
        for f in range(p_w):
            bufs[f"dram_{masters * G + f}"] += bytes(wdummy * 64)
    if linear:
        nbo = lin_nbo(linear)
        nout = M * nbo
        bufs[f"dram_{masters * G + p_w}"] = bytes(nout * 64)
        o = reference(x, w, cols, stages, gp, reduce)                              # [M][rows][Q], padded rows
        lin = np.zeros((M, nbo * OUT_BEAT), np.float32)
        lin[:, :linear] = o.reshape(M, -1)[:, :linear]
        if flow and nbo * OUT_BEAT > linear and n_mb > 1:      # the docstring's FLOW: the next M-group's first pass
            n = nbo * OUT_BEAT - linear
            first = reference(x, w[cols:], cols, stages, gp, reduce, passes=1).reshape(M - cols, -1)
            lin[:M - cols, linear:] = first[:, :n]
        g16 = lin.reshape(n_mb, cols, nbo, 16).transpose(0, 2, 1, 3)       # [mb][k][c][16]
        gold = np.ascontiguousarray(g16).astype("<f4").tobytes()
        assert len(gold) == nout * 64
        return bufs, gold, o
    nout = M * P * Q // 16
    bufs[f"dram_{masters * G + p_w}"] = bytes(nout * 64)
    o = reference(x, w, cols, stages, gp, reduce)
    g16 = o.reshape(n_mb, cols, P * Q // 16, 16).transpose(0, 2, 1, 3)    # [mb][k][c][16]
    gold = np.ascontiguousarray(g16).astype("<f4").tobytes()
    assert len(gold) == nout * 64
    return bufs, gold, o


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    for d in ("M", "C", "P", "Q", "R", "S"):
        ap.add_argument(f"--{d}", type=int, required=True)
    ap.add_argument("--cols", type=int, default=8)
    ap.add_argument("--stages", type=int, default=4, help="legacy form: S groups, one chunk each per pass")
    ap.add_argument("--group-pairs", default="", help="THE CONTRACT's group_pairs, JSON")
    ap.add_argument("--masters", type=int, default=2, help="AXI masters per afeed")
    ap.add_argument("--p_w", type=int, default=1, help="weight feeders (each its own AXI master)")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--linear", type=int, default=0, help="nc linear positions a pass (polar_512/padw)")
    ap.add_argument("--reduce", choices=REDUCES, default="drain",
                    help="how the group partials are summed: the drain's tree, or the chain's left fold")
    ap.add_argument("--flow", action="store_true", help="grp_ctrl flow: the golden's slots past N (docstring)")
    a = ap.parse_args()
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(a.seed)
    H, Wd = a.P + a.R - 1, a.Q + a.S - 1
    x = rng.uniform(-1, 1, (a.C, H, Wd)).astype(np.float32)
    w = rng.uniform(-1, 1, (a.M, a.C, a.R, a.S)).astype(np.float32)
    gp = json.loads(a.group_pairs) if a.group_pairs else None
    if a.linear:
        nc = a.linear
        bufs, gold, o = buffers(pad_input_lin(x, a.P, a.Q, a.R, a.S, nc), w, a.cols, a.stages, gp,
                                a.masters, a.p_w, linear=nc, reduce=a.reduce, flow=a.flow)
        o = o[:a.M, :a.P, :a.Q]
        assert np.array_equal(crop_lin(gold, a.M, a.P, a.Q, a.cols, nc), o)
        outname = f"dram_{len(bufs) - 1}"
        for k, v in bufs.items():
            (out / f"{k}.bin").write_bytes(v)
            (out / f"golden_{k}.bin").write_bytes(v if k != outname else gold)
        meta = {k: len(v) for k, v in bufs.items()}
        meta["linear"] = {"positions": nc, "rows": lin_rows(a.Q, nc), "out_beats": lin_nbo(nc),
                          "valid": {"P": a.P, "Q": a.Q}}
        (out / "streams.json").write_text(json.dumps(meta, indent=1))
        print(json.dumps(meta))
        return
    padded = hw_layer(a.P, a.Q) != (a.P, a.Q)
    bufs, gold, o = buffers(pad_input(x, a.P, a.Q, a.R, a.S) if padded else x, w, a.cols,
                            a.stages, gp, a.masters, a.p_w, reduce=a.reduce)
    o = o[:a.M]
    if padded:          # the golden is the padded grid's; the layer is its P x Q corner
        assert np.array_equal(crop(gold, a.M, a.P, a.Q, a.cols), o[:, :a.P, :a.Q])
        o = o[:, :a.P, :a.Q]
    outname = f"dram_{len(bufs) - 1}"
    for k, v in bufs.items():
        (out / f"{k}.bin").write_bytes(v)
        (out / f"golden_{k}.bin").write_bytes(v if k != outname else gold)
    d = np.zeros((a.M, a.P, a.Q))
    for rk in range(a.R):
        for sx in range(a.S):
            d += np.einsum("chw,mc->mhw", x[:, rk:rk + a.P, sx:sx + a.Q].astype(np.float64),
                           w[:, :, rk, sx].astype(np.float64))
    meta = {k: len(v) for k, v in bufs.items()}
    if padded:
        meta["hw_layer"] = {"P": hw_layer(a.P, a.Q)[0], "Q": hw_layer(a.P, a.Q)[1],
                            "valid": {"P": a.P, "Q": a.Q}}
    meta["max_abs_err_vs_fp64"] = float(np.max(np.abs(o - d)))
    (out / "streams.json").write_text(json.dumps(meta, indent=1))
    print(json.dumps(meta))


if __name__ == "__main__":
    main()
