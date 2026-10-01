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


def reduction_tap(mapping, chunk: int, row: int) -> tuple:
    """Which (c_in, rk, s) the mapping assigns to this (chunk, mesh row).

    Rows carry the SARows factors; the remaining reduction factors are walked
    temporally as chunks. Keep this the single definition -- the Verilog decode
    in gen_feeder_struct must agree with it exactly, or hardware and data
    disagree in a way no golden comparison can localise.
    """
    row_c = mapping.levels.get("SARows", {}).get("C", 1)
    row_r = mapping.levels.get("SARows", {}).get("R", 1)
    s_tmp = mapping.levels.get("BRAM", {}).get("S", 1)
    c_in = (chunk // s_tmp) * row_c + (row // row_r)
    rk = row % row_r
    s = chunk % s_tmp
    return c_in, rk, s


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
