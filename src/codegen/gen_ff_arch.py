"""Generate a FactorFlow architecture FROM measured hardware limits.

WHY THIS REPLACES GATING
  Gating rejects an infeasible mapping after FactorFlow has spent its search on
  it, and tells FF nothing. `arch_alveo_u55c_conv` declares 64x64 = 4,096
  spatial lanes, so every mapping FF produced for it assumed hardware that
  cannot be built -- the search space itself was wrong.

  Deriving the architecture from the device, the precision and the MEASURED
  per-PE cost makes every mapping FF returns buildable by construction. The gate
  then becomes a cross-check that should never fire, rather than a filter that
  routinely does.

WHAT THE ARCHITECTURE MUST SAY ABOUT THIS MESH
  Two things the shipped description had wrong, which no amount of search could
  have corrected:
    SACols dims=['M']          a row broadcasts its activation east, so columns
                               can only differ by weight -- they cannot carry Q
    SARows dims=['S','C','R']  rows reduce, and a row index is a tap over the
                               flattened (C,R,S) reduction -- R belongs here
  and the register levels are all 1, because the PE holds one weight per pass
  and has no local output accumulator.
"""
from __future__ import annotations
import re
from .feasibility import (DEVICE, CALIB, PLATFORM_LUT, ROUTABLE_LUT_FRACTION,
                          drain_bram_tiles,
                          extrapolation_note,
                          pe_cost, in_mesh_pe_cost, check,
                          bram_bandwidth_limit, check_level_consistency,
                          WORDS_PER_RAMB36, PE_COST)


def max_pes(device: dict = None, precision: str = "fp32",
            routability: bool = True, allow_unmeasured: bool = False) -> int:
    """How many PEs of this precision the device can hold."""
    device = device or DEVICE
    # in-mesh cost, the same definition check() uses -- the lone-PE figure
    # under-counts by ~22% and yields a budget the gate then rejects.
    lut_pe, dsp_pe = in_mesh_pe_cost(precision, allow_unmeasured)
    lut_budget = device["lut"] * (ROUTABLE_LUT_FRACTION if routability else 1.0)
    if routability:
        lut_budget -= PLATFORM_LUT
    lut_budget -= CALIB["lut_fixed"]
    by_lut = int(lut_budget // lut_pe)
    by_dsp = int(device["dsp"] // dsp_pe)
    return max(0, min(by_lut, by_dsp))


def choose_mesh(budget: int, workload: dict = None, aspect: float = 1.0) -> tuple:
    """Pick the largest LEGAL rows x cols within `budget`.

    Legality is not optional. Rows carry the flattened (C,R,S) reduction and
    columns carry M, so a mesh is only buildable when

        rows divides Crs = C*R*S        and        cols divides M

    `HACC/gen_run_config.py` already refuses anything else, and violating it is
    what gave the 12x8 design `n_mb = 64//12 = 5` instead of 8, so the drain
    wrote only output channels 0..39 (BOTTLENECK_LOG #75).

    Without the workload this function used to return the nearest-to-square
    shape, which for a budget of 203 is 14x14 -- and 14 divides neither 576 nor
    64, so the toolchain could emit a mesh that cannot be built at all. Worse,
    196 PEs at the measured per-PE LUT cost exceeds the routable budget, so it
    could not have routed either.

    Among legal shapes: maximise the PE count first, then prefer the one closest
    to `aspect`. Shape still matters -- maximising the product alone gave 7x29,
    and 29 divides nothing in a power-of-two M -- but divisibility now makes that
    preference principled rather than a heuristic.
    """
    import math
    if not workload:
        # No workload: fall back to nearest-to-square and say so. Callers that
        # care about buildability must pass the workload.
        rows = max(1, int(round(math.sqrt(budget * aspect))))
        cols = max(1, budget // rows)
        while rows * cols > budget and rows > 1:
            rows -= 1
            cols = max(1, budget // rows)
        return rows, cols

    crs = workload["C"] * workload["R"] * workload["S"]
    m = workload["M"]
    row_opts = [d for d in range(1, min(budget, crs) + 1) if crs % d == 0]
    col_opts = [d for d in range(1, min(budget, m) + 1) if m % d == 0]
    best = None
    for r in row_opts:
        for c in col_opts:
            if r * c > budget:
                continue
            key = (-(r * c), abs((r / c) - aspect))
            if best is None or key < best[0]:
                best = (key, r, c)
    if best is None:
        raise ValueError(
            f"no legal mesh fits budget {budget}: rows must divide Crs={crs} "
            f"and cols must divide M={m}")
    return best[1], best[2]


def generate(template_path: str, out_path: str, *, device: dict = None,
             precision: str = "fp32", routability: bool = True,
             rows: int = None, cols: int = None, aspect: float = 1.0,
             allow_unmeasured: bool = False, bram_tiles: int = 0,
             axi_bundles: int = 3, drop_bram: bool = False,
             workload: dict = None, accumulator: bool = True) -> dict:
    """Write an FF architecture whose search space is exactly what can be built."""
    device = device or DEVICE
    budget = max_pes(device, precision, routability, allow_unmeasured)
    if rows is None or cols is None:
        # Pass the workload so the mesh is LEGAL, not merely square: rows must
        # divide Crs and cols must divide M, or the design cannot be built
        # (BOTTLENECK_LOG #75).
        rows, cols = choose_mesh(budget, workload, aspect)
    if workload:
        crs = workload["C"] * workload["R"] * workload["S"]
        if crs % rows or workload["M"] % cols:
            raise ValueError(
                f"{rows}x{cols} is illegal for this workload: rows must divide "
                f"Crs={crs} (remainder {crs % rows}) and cols must divide "
                f"M={workload['M']} (remainder {workload['M'] % cols})")
    if rows * cols > budget:
        raise ValueError(f"{rows}x{cols} = {rows*cols} PEs exceeds the budget of {budget}")

    v = check(rows, cols, device, routability, precision, allow_unmeasured)
    if not v.feasible:
        raise ValueError(f"derived mesh is still infeasible:\n{v}")

    src = open(template_path).read()

    # On-chip staging level. size and bandwidth must describe the SAME memory:
    # the shipped arch declared 54,432 words with 1,512 words/cycle, 16x more
    # than ~47 tiles can deliver, so every mapping assumed a buffer that cannot
    # exist (BOTTLENECK_LOG #68). bram_tiles=0 is the honest default for a
    # design with no staging buffer -- the feeder reads HBM straight into
    # per-lane line buffers.
    if drop_bram and bram_tiles:
        raise ValueError("drop_bram and bram_tiles are mutually exclusive")
    bram_words = bram_tiles * WORDS_PER_RAMB36
    bram_bw = bram_bandwidth_limit(bram_words) if bram_tiles else 0
    if bram_tiles:
        problems = check_level_consistency(bram_words, bram_bw)
        if problems:
            raise ValueError("generated BRAM level is inconsistent: " + "; ".join(problems))
        src = re.sub(r'(name = "BRAM",.*?size = )\d+', rf'\g<1>{int(bram_words)}', src, count=1, flags=re.S)
        src = re.sub(r'(name = "BRAM",.*?read_bandwidth = )[\d.]+', rf'\g<1>{bram_bw:.1f}', src, count=1, flags=re.S)
        src = re.sub(r'(name = "BRAM",.*?write_bandwidth = )[\d.]+', rf'\g<1>{bram_bw:.1f}', src, count=1, flags=re.S)

    if drop_bram:
        # Remove the level outright. It declared a 213 KB staging buffer with a
        # bandwidth 16x what its own size could provide, and nothing in this
        # design corresponds to it: the feeder reads HBM straight into 6 KB of
        # per-lane line buffers. Leaving it in means FF assigns temporal factors
        # to a level the hardware cannot implement, which is exactly why the
        # generated datapath ignored them (BOTTLENECK_LOG #68, #69).
        m = re.search(r'\n    MemLevel\(\s*\n\s*name = "BRAM",.*?\n    \),', src, re.S)
        if not m:
            raise ValueError("could not locate the BRAM MemLevel to remove")
        src = src[:m.start()] + src[m.end():]

    # ---- The drain's partial-sum accumulator ------------------------------
    # DECLARED BY DEFAULT since 2026-10-10 (BOTTLENECK_LOG #129). Every arch in
    # this family is named `*_nobram*` because on 2026-10-02 the accelerator
    # measured 0 BRAM and 0 URAM -- true then, false since the double-buffered
    # drain (#120). `sdrain.v` declares `cols * 2` arrays of `n_pos` words with
    # `(* ram_style = "block" *)`: 100,352 fp32 words at 12x16, measured as 326
    # BRAM tiles. An architecture that omits it is not describing this hardware.
    #
    # Declaring it does NOT change what FactorFlow chooses for the mesh: run on
    # ex12 with and without the level, FF returns the same 12x16, the same
    # SACols M:16 and the same SARows, and simply moves C:16, P:56, Q:56 out of
    # DRAM and into this level -- filling it to exactly its declared capacity
    # (3,136 positions x 16 columns = 50,176). That is what the hardware does,
    # so the level makes the description more faithful at no cost in the mapping.
    #
    # size: FF units are operands. ONE logical buffer -- the second is double
    #   buffering, which FF expresses through multiple_buffering, not size.
    # bandwidth: the dual-port gather reads TWO words per cycle (#111/#118,
    #   measured 1.146x on the board).
    # bypasses: outputs only. Weights land in registers through wbuf and
    #   activations stream through the feeder's run-ahead ring, which is a FIFO,
    #   not a tiling buffer -- FF models that as bandwidth, not capacity.
    # The level's size is cols * P * Q, so without a workload it cannot be
    # sized. Rather than raise (some callers legitimately generate an arch to
    # inspect the mesh or the DRAM bandwidth) or omit it silently, the omission
    # is recorded in the returned metadata so it cannot pass unnoticed.
    acc_emitted, acc_reason = False, "not requested"
    if accumulator and not workload:
        acc_reason = "no workload given, so n_pos = P*Q is unknown"
    if accumulator and workload:
        n_pos = workload["P"] * workload["Q"]
        acc_words = cols * n_pos
        acc_tiles = drain_bram_tiles(cols, n_pos)
        if acc_tiles > device["bram"]:
            raise ValueError(
                f"the drain accumulator needs {acc_tiles:.0f} BRAM tiles for "
                f"cols={cols}, n_pos={n_pos}, and the device has {device['bram']}")
        acc_level = (
            '    MemLevel(\n'
            '        name = "Accumulator",\n'
            '        dataflow_constraints = [],\n'
            f'        size = {acc_words},'
            f'      # cols {cols} x n_pos {n_pos}; ~{acc_tiles:.0f} BRAM tiles measured\n'
            '        value_access_energy = 1.34,   # PLACEHOLDER, as for every level here\n'
            '        bandwidth = 2,                # dual-port gather, #111\n'
            '        factors_constraints = {},\n'
            "        bypasses = ['in', 'w']\n"
            '    ),\n')
        m = re.search(r'\n    FanoutLevel\(\s*\n\s*name = "SACols",', src)
        if not m:
            raise ValueError("could not find SACols to insert the Accumulator above")
        src = src[:m.start() + 1] + acc_level + src[m.start() + 1:]
        acc_emitted, acc_reason = True, f"cols {cols} x n_pos {n_pos} = {acc_words} operands"

    # DRAM bandwidth is a property of the AXI interface we actually instantiate.
    # The shipped value was derived for 8 bundles; this kernel has 3.
    rd = 15.06 * axi_bundles / 8.0
    wr = 4.57 * axi_bundles / 8.0
    src = re.sub(r'(name = "DRAM",.*?read_bandwidth = )[\d.]+', rf'\g<1>{rd:.2f}', src, count=1, flags=re.S)
    src = re.sub(r'(name = "DRAM",.*?write_bandwidth = )[\d.]+', rf'\g<1>{wr:.2f}', src, count=1, flags=re.S)
    # Spatial levels: sizes from the budget, dims from what the mesh can host.
    src = re.sub(r'(name = "SACols",\s*\n\s*)mesh = \d+', rf'\1mesh = {cols}', src, count=1)
    src = re.sub(r'(name = "SACols",\s*\n\s*mesh = \d+,\s*\n\s*)dims = \[[^\]]*\]',
                 r"\1dims = ['M']", src, count=1)
    src = re.sub(r'(name = "SARows",\s*\n\s*)mesh = \d+', rf'\1mesh = {rows}', src, count=1)
    src = re.sub(r'(name = "SARows",\s*\n\s*mesh = \d+,\s*\n\s*)dims = \[[^\]]*\]',
                 r"\1dims = ['S', 'C', 'R']", src, count=1)
    for lvl in ("InRegister", "WRegister", "OutRegister"):
        src = re.sub(rf'(name = "{lvl}".*?factors_constraints = )\{{[^}}]*\}}',
                     r"\1{'M': 1, 'C': 1, 'P': 1, 'Q': 1, 'R': 1, 'S': 1}",
                     src, count=1, flags=re.S)
    for lvl in ("SACols", "SARows"):
        src = re.sub(rf'(name = "{lvl}".*?factors_constraints = )\{{[^}}]*\}}',
                     r"\1{}", src, count=1, flags=re.S)

    hdr = (f'"""AUTO-GENERATED by src/codegen/gen_ff_arch.py -- do not hand-edit.\n\n'
           f'Search space derived from MEASURED hardware limits, so every mapping\n'
           f'FactorFlow returns here is buildable by construction:\n\n'
           f'  device      {device["lut"]:,} LUT, {device["dsp"]:,} DSP\n'
           f'  precision   {precision} -> {in_mesh_pe_cost(precision, True)[0]:.0f} LUT, '
           f'{in_mesh_pe_cost(precision, True)[1]} DSP per PE (in-mesh)\n'
           f'  budget      {budget} PEs'
           f'{" (routability ceiling applied)" if routability else " (raw capacity)"}\n'
           f'  mesh        {rows} rows x {cols} cols = {rows*cols} PEs\n'
           f'  uses        {v.need["lut"]:,.0f} LUT, {v.need["dsp"]:,.0f} DSP\n\n'
           f'The shipped arch_alveo_u55c_conv asked for 64x64 = 4,096 lanes, which\n'
           f'is 13.2x over in fp32 -- the search space itself was unbuildable.\n"""\n')
    src = re.sub(r'^""".*?"""\n', hdr, src, count=1, flags=re.S)
    open(out_path, "w").write(src)
    return {"rows": rows, "cols": cols, "pes": rows * cols, "budget": budget,
            "lut": v.need["lut"], "dsp": v.need["dsp"], "precision": precision,
            "accumulator": acc_emitted, "accumulator_note": acc_reason,
        "bram_tiles": bram_tiles, "bram_words": bram_words,
            "bram_bandwidth": bram_bw, "dram_read_bw": rd, "dram_write_bw": wr}


def _parse_workload(text: str) -> dict:
    v = [int(x) for x in text.split(",")]
    if len(v) != 6:
        raise ValueError("workload must be M,C,P,Q,R,S")
    return dict(zip(("M", "C", "P", "Q", "R", "S"), v))


def from_config(config_path: str) -> dict:
    """Read workload and precision out of a run config.

    The architecture used to be named in `config.json` ("alveo-u55c-conv"), which
    fixed the mesh for every workload and meant a new problem needed a new mesh
    chosen by hand. The config now says WHAT (workload, precision) and the mesh is
    DERIVED from the device's resources and the workload's divisibility.
    """
    import json
    cfg = json.load(open(config_path))
    ff = cfg.get("factorflow", {})
    wl = dict(zip(("M", "C", "P", "Q", "R", "S"), ff["args"]))
    return {
        "workload": wl,
        "precision": ff.get("precision", "fp32"),
        "allow_unmeasured": bool(ff.get("allow_unmeasured", False)),
        "aspect": float(ff.get("aspect", 1.0)),
    }


def main() -> None:
    import argparse
    import json

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("template", help="an ff_archs/*.py to transform")
    ap.add_argument("out", help="where to write the derived architecture")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--config", help="read workload+precision from a run config.json")
    src.add_argument("--workload", help="M,C,P,Q,R,S")
    ap.add_argument("--precision", default=None, choices=sorted(PE_COST))
    ap.add_argument("--aspect", type=float, default=None)
    ap.add_argument("--allow-unmeasured", action="store_true", default=None,
                    help="permit a precision whose per-PE cost is INFERRED, not synthesised")
    ap.add_argument("--rows", type=int, default=None)
    ap.add_argument("--cols", type=int, default=None)
    ap.add_argument("--bram-tiles", type=int, default=0)
    ap.add_argument("--no-accumulator", action="store_true",
                    help="omit the drain's partial-sum accumulator MemLevel "
                         "(it IS in the hardware -- only for reproducing pre-#129 archs)")
    ap.add_argument("--keep-bram", action="store_true",
                    help="keep the BRAM MemLevel (default drops it: the accelerator has none)")
    ap.add_argument("--axi-bundles", type=int, default=3)
    ap.add_argument("--no-routability", action="store_true")
    a = ap.parse_args()

    if a.config:
        c = from_config(a.config)
        wl, prec = c["workload"], a.precision or c["precision"]
        aspect = a.aspect if a.aspect is not None else c["aspect"]
        unmeas = c["allow_unmeasured"] if a.allow_unmeasured is None else a.allow_unmeasured
    else:
        wl, prec = _parse_workload(a.workload), a.precision or "fp32"
        aspect = 1.0 if a.aspect is None else a.aspect
        unmeas = bool(a.allow_unmeasured)

    meta = generate(a.template, a.out, precision=prec, rows=a.rows, cols=a.cols,
                    aspect=aspect, allow_unmeasured=unmeas,
                    bram_tiles=a.bram_tiles, axi_bundles=a.axi_bundles,
                    drop_bram=not a.keep_bram, workload=wl,
                    accumulator=not a.no_accumulator,
                    routability=not a.no_routability)
    note = extrapolation_note(meta["pes"])
    lut_pe, dsp_pe = in_mesh_pe_cost(prec, unmeas)
    crs = wl["C"] * wl["R"] * wl["S"]
    print(f"precision {prec}: {lut_pe:,.0f} LUT + {dsp_pe} DSP per PE"
          f"{'' if PE_COST[prec][2] else '   [INFERRED, not synthesised]'}")
    print(f"budget {meta['budget']} PEs -> mesh {meta['rows']}x{meta['cols']} = {meta['pes']} PEs")
    print(f"  rows {meta['rows']} divides Crs={crs}: {crs % meta['rows'] == 0}")
    print(f"  cols {meta['cols']} divides M={wl['M']}: {wl['M'] % meta['cols'] == 0}")
    print(f"  LUT {meta['lut']:,.0f}  DSP {meta['dsp']:,.0f}  BRAM tiles {meta['bram_tiles']}")
    if note:
        print()
        print(note)
    print(f"written to {a.out}")
    print(json.dumps(meta, indent=2, default=str))


if __name__ == "__main__":
    main()
