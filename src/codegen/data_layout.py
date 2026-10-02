"""Re-order tensors into the order a FactorFlow mapping enumerates them.

WHY
  A mapping constrains memory layout as much as it constrains the datapath. The
  feeder fetches a column's ROWS weights as one contiguous burst, which is only
  correct if memory holds them in the order the mapping walks. Driving the lane
  decode from the mapping while leaving the weights in their natural
  [M][C][R][S] order gave 510/512 mismatches: the activations followed the
  mapping and the weights did not (BOTTLENECK_LOG #57).

  Permuting on the host costs one pass at startup. The alternative is a gather
  in hardware -- ROWS scattered reads per column instead of a single beat.
"""
from __future__ import annotations


REDUCTION = ("C", "R", "S")


def split_reduction(mapping) -> dict:
    """How each reduction dimension is split between mesh rows and time.

    Returns {dim: (row_factor, temporal_factor)}. Rows carry whatever SARows
    assigns; everything else in that dimension is walked temporally as chunks.
    Which dim sits where is the MAPPING's choice and changes between mappings --
    with the fictional BRAM level removed, FactorFlow moved S into the rows and
    R into time, exactly inverting the previous assignment (BOTTLENECK_LOG #69).
    A decode hardcoded to one arrangement silently computes a different mapping.
    """
    rows = mapping.levels.get("SARows", {})
    out = {}
    for d in REDUCTION:
        total = mapping.workload.get(d, 1)
        r = rows.get(d, 1)
        if total % r:
            raise ValueError(f"SARows {d}:{r} does not divide {d}={total}")
        out[d] = (r, total // r)
    return out


def reduction_tap(mapping, chunk: int, row: int) -> tuple:
    """Which (c_in, rk, s) the mapping assigns to this (chunk, mesh row).

    Both indices are mixed-radix. The row index decodes over the SARows factors
    in the order FactorFlow printed them; the chunk index decodes over the
    remaining factor of each reduction dimension. Keep this the single
    definition -- the Verilog decode must agree exactly, or hardware and data
    disagree in a way no golden comparison can localise.
    """
    split = split_reduction(mapping)
    rows = mapping.levels.get("SARows", {})

    # row index -> per-dim index, least significant last, matching Mapping.decode
    r_idx, rem = {}, row
    for d in reversed(list(rows)):
        r_idx[d] = rem % rows[d]
        rem //= rows[d]
    # chunk index -> the temporal part of each reduction dim, same convention
    t_idx, rem = {}, chunk
    for d in reversed(REDUCTION):
        t = split[d][1]
        t_idx[d] = rem % t
        rem //= t

    val = {d: t_idx[d] * split[d][0] + r_idx.get(d, 0) for d in REDUCTION}
    return val["C"], val["R"], val["S"]


def permute_weights(flat, mapping, M: int, Cc: int, Rk: int, Sk: int,
                    rows: int, n_chunk: int) -> list:
    """[M][C][R][S] -> the mapping's (m, chunk, row) order.

    Raises if the mapping does not cover every reduction tap exactly once: a
    mapping that double-counts one produces a plausible but wrong convolution,
    which is far harder to spot than a crash.
    """
    crs = Cc * Rk * Sk
    if len(flat) != M * crs:
        raise ValueError(f"weights have {len(flat)} entries, expected {M*crs}")
    out = [0] * (M * crs)
    seen = set()
    for m in range(M):
        for ch in range(n_chunk):
            for r in range(rows):
                c_in, rk, s = reduction_tap(mapping, ch, r)
                if c_in >= Cc or rk >= Rk or s >= Sk:
                    raise ValueError(
                        f"mapping produced out-of-range tap (c={c_in}, r={rk}, s={s}) "
                        f"for chunk {ch} row {r}")
                out[m * crs + ch * rows + r] = flat[m * crs + c_in * Rk * Sk + rk * Sk + s]
                if m == 0:
                    seen.add((c_in, rk, s))
    if len(seen) != crs:
        raise ValueError(f"mapping covers {len(seen)} of {crs} reduction taps; "
                         f"it must cover each exactly once")
    return out


def fetch_groups(mapping, rows: int, n_chunk: int):
    """Which mesh rows can share ONE activation fetch, and at what word offset.

    Row r's activation base is `(c_in*H + rk)*W + s`, so two rows whose taps
    agree on (c_in, rk) in EVERY chunk and whose `s` differs by a constant read
    the same memory window displaced by that constant. One burst then feeds all
    of them: with S in the rows, 12 fetches become 4.

    Returns `(group_of, delta_of, leaders, ng)` where `group_of[r]` is r's group,
    `delta_of[r]` is its word offset inside the group's window, and `leaders[g]`
    is the row whose base IS the window base. Returns None when the rows cannot
    be grouped, and the caller must then fetch per row -- grouping a mapping
    that does not permit it would silently feed the mesh the wrong activations,
    so this refuses rather than approximates.

    The test is empirical over every chunk rather than a claim about which digit
    of the row index carries S: which dimension sits in the rows is the
    mapping's choice and has already inverted once (BOTTLENECK_LOG #69).
    """
    taps = {r: [reduction_tap(mapping, ch, r) for ch in range(n_chunk)]
            for r in range(rows)}
    key = {r: tuple((c, rk) for (c, rk, _) in taps[r]) for r in range(rows)}

    buckets, order = {}, []
    for r in range(rows):
        if key[r] not in buckets:
            buckets[key[r]] = []
            order.append(key[r])
        buckets[key[r]].append(r)

    group_of, delta_of, leaders = {}, {}, []
    for gid, k in enumerate(order):
        members = buckets[k]
        first = [taps[r][0][2] for r in members]
        lead = members[first.index(min(first))]
        for r in members:
            deltas = {taps[r][ch][2] - taps[lead][ch][2] for ch in range(n_chunk)}
            if len(deltas) != 1:
                return None          # offset is not constant across chunks
            d = deltas.pop()
            if d < 0:
                return None          # leader is not the lowest address
            group_of[r], delta_of[r] = gid, d
        leaders.append(lead)
    return group_of, delta_of, leaders, len(order)
