"""Stage 2: turn a stage-1 mapping bundle into a buildable deploy.

WHY THIS EXISTS
  `mk_deploy.sh` hardcoded the workload:

      WL = {"M": 64, "C": 64, "P": 56, "Q": 56, "R": 3, "S": 3}
      MAP = f"DRAM ---> R: 3, C: 16, M: {64 // COLS}, Q: 56, P: 56 ..."

  with `n_chunk = 48` and `n_mb = 64 // cols` written in as constants, and it
  inherited `input_data/` and every other scalar from the 12x8 baseline deploy.
  So it could only ever build ex12 -- which is exactly why no other workload has
  ever reached a bitstream, and why the specification's "any conv" goal was
  unreachable no matter what FactorFlow produced.

  Everything workload-specific lives here, derived from `mapping.json`.

THE GOLDEN FOLLOWS THE HARDWARE'S ORDER
  The board harness compares its output to `golden_out.bin` BYTE FOR BYTE
  (`cmp -l` = 0 differing bytes of 802,816 on the shipped design), so the
  golden is summed the way the hardware sums. `dataflow_model.run` is the
  authority on that order:

      for ch:  for position:  for column:
          acc = 0; for r in rows: acc += w * in      <- psum chain, IN ORDER
          out[...] += acc                            <- drain accumulates in BRAM

  so `golden` keeps `ch` and `r` sequential and vectorises only over (m, p, q),
  where each element's arithmetic is independent. The tap decode comes from
  `data_layout.reduction_tap` -- the project's own mapping logic, not a second
  implementation of it.

  VERIFIED: `tests/test_stage2.py` reads the SHIPPED, board-validated ex12
  `dram_in.bin` and `dram_w.bin` and reproduces `golden_out.bin` byte for byte.
  That is the check that makes this trustworthy for a workload nobody has run.

WHY THE ORDER TURNS OUT NOT TO MATTER, AND WHY THAT IS WORTH SAYING
  MEASURED 2026-10-17: the shipped test vectors hold only EIGHT distinct values
  each -- `dram_in` multiples of 0.25 in [0.25, 2], `dram_w` multiples of 0.125
  in [0.125, 1]. Every product is therefore a multiple of 2^-5, every partial
  sum of 576 of them is a multiple of 2^-5 below 2^9, and float32 carries 24
  mantissa bits -- so NO ROUNDING EVER OCCURS and the result is exact. Summing
  the taps pairwise, in reverse, or in float64 and casting all give BYTE-
  IDENTICAL output.

  Two consequences, both load-bearing:
    1. The board's "byte-identical to golden" result does NOT test floating-
       point associativity. It tests addressing, the lane decode and the weight
       layout -- which is the dominant failure class and is what caught the
       510/512 mismatch in #58 -- but a change that only perturbs rounding
       would pass it. The claim is narrower than it sounds.
    2. It is a FEATURE for a workload nobody has run: with exact arithmetic a
       byte mismatch on the board means a real decode or addressing fault, never
       fp noise. So `write_input_data` keeps the same quantised scheme, and
       `check_exact` refuses a workload large enough to lose exactness rather
       than letting a bit-exact comparison silently become meaningless.
"""
from __future__ import annotations

import json
import pathlib
import struct

from .data_layout import permute_weights, reduction_tap
from .ff_mapping import Mapping


def derived(m: Mapping) -> dict:
    """Every scalar the kernel needs, from the mapping alone."""
    wl = m.workload
    M, C, P, Q, R, S = (wl["M"], wl["C"], wl["P"], wl["Q"], wl["R"], wl["S"])
    H, W = m.input_extent()      # a TUPLE (H, W), not a dict
    crs = C * R * S
    n_chunk = crs // m.rows
    n_mb = M // m.cols
    if crs % m.rows:
        raise ValueError(f"rows={m.rows} does not divide C*R*S={crs}")
    if M % m.cols:
        raise ValueError(f"cols={m.cols} does not divide M={M}")
    return {"M": M, "C": C, "P": P, "Q": Q, "Rk": R, "Sk": S,
            "H": H, "W": W, "Crs": crs,
            "n_pos": P * Q, "n_chunk": n_chunk, "n_mb": n_mb,
            "n_pass": n_chunk * n_mb, "n_w": m.rows,
            "rows": m.rows, "cols": m.cols}


def accel_config(m: Mapping, base: dict) -> dict:
    """`base` is the baseline deploy's config; only the workload-dependent
    fields move, so the bundle/group_id wiring that the HACC shell contract
    depends on is carried over untouched rather than re-derived."""
    d = derived(m)
    cfg = json.loads(json.dumps(base))          # deep copy
    sizes = {"dram_in": d["C"] * d["H"] * d["W"] * 4,
             "dram_w": d["M"] * d["C"] * d["Rk"] * d["Sk"] * 4,
             "dram_out": d["M"] * d["P"] * d["Q"] * 4}
    for b in cfg["buffers"]:
        if b["name"] not in sizes:
            raise ValueError(f"unexpected buffer {b['name']!r} in the baseline config")
        b["size_bytes"] = sizes[b["name"]]
    # `n` and `n_pos` are the same quantity under two names in the baseline.
    want = {"n_w": d["n_w"], "n": d["n_pos"], "n_pass": d["n_pass"],
            "H": d["H"], "W": d["W"], "P": d["P"], "Q": d["Q"],
            "Rk": d["Rk"], "Sk": d["Sk"], "n_mb": d["n_mb"],
            "n_chunk": d["n_chunk"], "Crs": d["Crs"], "n_pos": d["n_pos"]}
    seen = set()
    for s in cfg["scalars"]:
        if s["name"] in want:
            s["value"] = want[s["name"]]
            seen.add(s["name"])
    missing = set(want) - seen
    if missing:
        raise ValueError(
            f"the baseline config has no scalar for {sorted(missing)}; a kernel "
            f"argument cannot be set by omission -- it would keep the baseline's "
            f"ex12 value and the design would compute the wrong shape")
    return cfg


def golden(m: Mapping, in_full, w_mapped):
    """The output in the HARDWARE's accumulation order, float32.

    `in_full` is (C, H, W) and `w_mapped` is (M, Crs) already in the mapping's
    (m, chunk, row) order -- the same bytes the kernel reads.
    """
    import numpy as np
    d = derived(m)
    P, Q, rows, n_chunk = d["P"], d["Q"], d["rows"], d["n_chunk"]
    out = np.zeros((d["M"], P, Q), dtype=np.float32)
    for ch in range(n_chunk):
        # One pass = one full psum chain through `rows` PEs, seeded at zero.
        acc = np.zeros((d["M"], P, Q), dtype=np.float32)
        for r in range(rows):
            c_in, rk, s = reduction_tap(m, ch, r)
            w = w_mapped[:, ch * rows + r].reshape(-1, 1, 1)
            acc += w * in_full[c_in, rk:rk + P, s:s + Q].reshape(1, P, Q)
        out += acc                               # the drain's BRAM accumulate
    return out


# The shipped vectors' quantisation, measured from
# deploy/systolic_m16wd/input_data: 8 distinct values each, inputs on a 0.25
# grid and weights on a 0.125 grid. Reproduced rather than reinvented so a new
# workload is compared the same way the validated one was.
IN_STEP, IN_LEVELS = 0.25, 8          # 0.25 .. 2.00
W_STEP, W_LEVELS = 0.125, 8           # 0.125 .. 1.000


def check_exact(m: Mapping) -> dict:
    """Is every partial sum exactly representable in float32 for this workload?

    Products land on a multiple of IN_STEP*W_STEP = 2^-5 and the largest sum is
    below `Crs * max_in * max_w`, so exactness needs
    `log2(max_sum / 2^-5) <= 24`. If that fails, a byte-for-byte comparison
    against the golden stops being a correctness test and starts depending on
    the accumulation order matching to the last bit -- which the RTL has never
    been checked against. Better to say so than to ship a test that is quietly
    measuring luck.
    """
    import math
    d = derived(m)
    unit = IN_STEP * W_STEP
    max_sum = d["Crs"] * (IN_STEP * IN_LEVELS) * (W_STEP * W_LEVELS)
    bits = math.log2(max_sum / unit)
    return {"exact": bits <= 24, "mantissa_bits_needed": round(bits, 1),
            "unit": unit, "max_sum": max_sum}


def write_input_data(m: Mapping, out_dir, seed: int = 0) -> dict:
    """dram_in.bin, dram_w.bin, golden_out.bin for this mapping."""
    import numpy as np
    d = derived(m)
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    ex = check_exact(m)
    if not ex["exact"]:
        raise ValueError(
            f"this workload needs {ex['mantissa_bits_needed']} mantissa bits "
            f"(float32 has 24), so partial sums would round and a byte-for-byte "
            f"golden comparison would no longer be a correctness test. Compare "
            f"with a tolerance instead, or narrow the value range.")
    rng = np.random.default_rng(seed)
    # float32 throughout, on the shipped grid: the kernel reads float32, and
    # generating in float64 and casting would put rounding back in.
    in_full = (IN_STEP * rng.integers(1, IN_LEVELS + 1,
                                      size=(d["C"], d["H"], d["W"]))
               ).astype(np.float32)
    w_full = (W_STEP * rng.integers(1, W_LEVELS + 1,
                                    size=(d["M"], d["C"], d["Rk"], d["Sk"]))
              ).astype(np.float32)
    # permute_weights RAISES unless the mapping covers every reduction tap
    # exactly once -- a mapping that double-counts one computes a plausible but
    # wrong convolution, which is far harder to spot than a crash.
    w_mapped = np.asarray(
        permute_weights(w_full.reshape(-1).tolist(), m, d["M"], d["C"],
                        d["Rk"], d["Sk"], d["rows"], d["n_chunk"]),
        dtype=np.float32).reshape(d["M"], d["Crs"])
    g = golden(m, in_full, w_mapped)
    (out / "dram_in.bin").write_bytes(in_full.tobytes())
    (out / "dram_w.bin").write_bytes(w_mapped.tobytes())
    (out / "golden_out.bin").write_bytes(g.tobytes())
    return {"dram_in": in_full.nbytes, "dram_w": w_mapped.nbytes,
            "golden_out": g.nbytes, "seed": seed, "exactness": ex, **d}


def load_mapping(stage1_dir) -> Mapping:
    """Rebuild the Mapping from a stage-1 bundle's FF_output.txt.

    The mapping is re-PARSED rather than reconstructed from mapping.json,
    because the parser is the one component whose output the rest of the
    pipeline is written against -- rebuilding a Mapping from the JSON summary
    would be a second, untested path to the same object.
    """
    from .ff_mapping import parse
    p = pathlib.Path(stage1_dir)
    spec = json.loads((p / "mapping.json").read_text())
    return parse((p / "FF_output.txt").read_text(), spec["workload"])


# ---------------------------------------------------------------------------
# DRAM traffic, and the AXI beat counts E6 reads off the card.
# ---------------------------------------------------------------------------

def dram_traffic(m: Mapping) -> dict:
    """Words moved across the DRAM boundary, derived from the mapping alone.

    VERIFIED against FactorFlow's own "Final MOPs per memory level" table on
    three workloads of different shape -- ex12 at 6x32, `128,128,28,28,3,3` at
    12x16 and `64,3,224,224,3,3` at 9x8 -- **exact on all three operands in all
    three cases**. That agreement is worth more than either model alone: it is
    an independent derivation from the hardware's own loop structure matching a
    search tool that knows nothing about the RTL.

        In_R  = n_pass * rows * n_pos
        W_R   = n_pass * cols * rows      (one beat per column per pass,
                                           `rows` of its 16 words used)
        Out_W = M * n_pos                 (each output written exactly once --
                                           the drain accumulates on chip)

    Substituting `n_pass = (M/cols) * (Crs/rows)` makes `rows` CANCEL out of
    In_R:

        In_R = M * Crs * n_pos / cols

    so activation traffic falls as 1/cols while the drain's LUT and BRAM rise
    with cols (E4: ~778 LUT and 8 tiles per column). **That is the trade-off the
    mesh search is actually resolving**, and until 2026-10-17 only one side of it
    was priced -- which is why the planner over-indulged wide-shallow meshes.
    """
    d = derived(m)
    return {"In_R": d["n_pass"] * d["rows"] * d["n_pos"],
            "W_R": d["n_pass"] * d["cols"] * d["rows"],
            "Out_W": d["M"] * d["n_pos"],
            "Our_R": 0}


def predicted_axi_beats(m: Mapping, wt_pipeline: bool = True,
                        packed_writeback: bool = True) -> dict:
    """What the three E6 counters read, CALIBRATED ON THE CARD 2026-10-17.

    My first version of this function predicted 150,528 / 3,072 / 200,704 and
    the card returned **215,040 / 6,144 / 12,544** -- every one wrong, and every
    one wrong by a clean factor, which is what made them diagnostic. All three
    now have exact closed forms:

    `ax_wr_beats = Out_W / 16`  (measured 12,544 = 200,704/16, exact)
        The drain writes FULL 512-bit beats. I had predicted one word per beat
        from the AXI-sideband comment about "200,704 single-word transactions
        that the interconnect is forbidden from merging" -- but that describes
        the hazard the cache bits exist to fix, not the drain's own behaviour.
        `packed_writeback` (#90) is in this design's stage list and does exactly
        what its name says.

    `ax_w_beats = n_pass * cols * 2`  (measured 6,144 = 2x3,072, exact)
        `wt_pipeline` (#117) issues **two** single-beat ARs per column.
        `gen_feeder_struct`'s own comment says so -- "Pipelined weights use two
        single-beat ARs per column, so the burst length is a constant" -- and I
        predicted one anyway.

    `ax_rd_beats = n_pass * n_groups * P * beats_per_row`  (measured 215,040, exact)
        where `beats_per_row = ceil((Q + S - 1)/16) + 1`. The feeder fetches one
        window PER FETCH GROUP PER P-ROW, spanning `Q + S - 1` words (58 for
        ex12), and a 58-word span at an arbitrary 16-word beat offset costs
        ceil(58/16) + 1 = **5** beats. I had divided In_R by 16 and by the group
        count, which ignored both the per-P-row structure and the alignment.

    AND THE FINDING THAT MATTERS, which no model had: at ex12 the feeder MOVES
    3,440,640 words to deliver 2,494,464 useful ones -- **72.5% read-bandwidth
    efficiency, 27.5% lost purely to beat alignment**. Memory records the feeder
    as a limiter (it delivers 6.46 words/cycle against the 12 the mesh wants);
    this says a quarter of what it does fetch is alignment waste. That is a
    concrete, quantified target, and it was invisible before there was a beat
    counter to see it.

    The `+1` is the unaligned case. It is validated at ONE geometry so far; a
    fetch that happened to be beat-aligned would cost ceil(span/16). E7 and E8
    test it at different P, Q and group counts.
    """
    import math
    from .data_layout import fetch_groups
    d = derived(m)
    t = dram_traffic(m)
    fg = fetch_groups(m, d["rows"], d["n_chunk"])
    n_groups = fg[3] if fg else d["rows"]
    span = d["Q"] + d["Sk"] - 1
    beats_per_row = math.ceil(span / 16) + 1
    rd = d["n_pass"] * n_groups * d["P"] * beats_per_row
    useful = d["n_pass"] * n_groups * d["P"] * span
    return {"ax_rd_beats": rd,
            "ax_w_beats": d["n_pass"] * d["cols"] * (2 if wt_pipeline else 1),
            "ax_wr_beats": t["Out_W"] // 16 if packed_writeback else t["Out_W"],
            "rows_per_fetch": d["rows"] // n_groups if n_groups else 1,
            "fetch_groups": n_groups,
            "span_words": span, "beats_per_row": beats_per_row,
            "useful_words": useful, "moved_words": rd * 16,
            "read_efficiency": useful / (rd * 16) if rd else 0.0}
