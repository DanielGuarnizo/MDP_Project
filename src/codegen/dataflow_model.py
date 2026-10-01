"""Bit-level Python model of what the generated hardware does.

WHY THIS EARNS ITS PLACE
  When the mapping-driven design gave 510/512 mismatches, two causes were
  indistinguishable from the output: a wrong lane decode, or a weight layout
  that did not match it. Emulating the hardware's exact dataflow here and
  comparing to the golden returned 0 mismatches, which eliminated both and left
  only the RTL -- where the bug was an off-by-one-lane latch (BOTTLENECK_LOG
  #58).

  It runs in a second. A simulation of the same case takes ~17 minutes and
  localises nothing.

  This models the DATAFLOW, not the timing: it answers "is this mapping plus
  this data layout correct", never "is the RTL correct". Those are different
  questions and conflating them is what made the first diagnosis ambiguous.
"""
from __future__ import annotations
from .data_layout import reduction_tap


def run(mapping, inp, weights_mapped, *, M, Cc, Rk, Sk, P, Q, H, W,
        rows, cols, n_chunk, n_mb):
    """Reproduce the accelerator's accumulation order exactly.

    `weights_mapped` must already be in the mapping's order (see
    data_layout.permute_weights) -- the same bytes the hardware will read.
    """
    crs = Cc * Rk * Sk
    out = [0.0] * (M * P * Q)
    for mb in range(n_mb):
        for ch in range(n_chunk):
            for k in range(P * Q):
                pp, qq = divmod(k, Q)
                for c in range(cols):
                    m = mb * cols + c
                    acc = 0.0
                    for r in range(rows):
                        c_in, rk, s = reduction_tap(mapping, ch, r)
                        acc += (inp[(c_in * H + pp + rk) * W + qq + s]
                                * weights_mapped[m * crs + ch * rows + r])
                    out[(m * P + pp) * Q + qq] += acc
    return out


def compare(got, golden, rel=1e-2) -> dict:
    bad = [i for i in range(min(len(got), len(golden)))
           if abs(got[i] - golden[i]) > rel * max(1.0, abs(golden[i]))]
    return {"n": len(golden), "bad": len(bad), "first": bad[:5],
            "ok": not bad}
