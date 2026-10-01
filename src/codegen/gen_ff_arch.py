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
                          pe_cost, in_mesh_pe_cost, check,
                          bram_bandwidth_limit, check_level_consistency,
                          WORDS_PER_RAMB36)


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


def choose_mesh(budget: int, aspect: float = 1.0) -> tuple:
    """Pick rows x cols within `budget`.

    FactorFlow treats `mesh` as a PER-LEVEL upper bound with no notion of a
    budget on the product, so the two bounds must already multiply to something
    buildable.

    Shape matters more than squeezing out the last few PEs: maximising the
    product gave 7x29 for a budget of 203, and 29 divides nothing in a workload
    whose M is a power of two, so most of those columns would go unused. Aim at
    the aspect ratio and accept the rounding loss.
    """
    import math
    rows = max(1, int(round(math.sqrt(budget * aspect))))
    cols = max(1, budget // rows)
    while rows * cols > budget and rows > 1:
        rows -= 1
        cols = max(1, budget // rows)
    return rows, cols


def generate(template_path: str, out_path: str, *, device: dict = None,
             precision: str = "fp32", routability: bool = True,
             rows: int = None, cols: int = None, aspect: float = 1.0,
             allow_unmeasured: bool = False, bram_tiles: int = 0,
             axi_bundles: int = 3, drop_bram: bool = False) -> dict:
    """Write an FF architecture whose search space is exactly what can be built."""
    device = device or DEVICE
    budget = max_pes(device, precision, routability, allow_unmeasured)
    if rows is None or cols is None:
        rows, cols = choose_mesh(budget, aspect)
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
            "bram_tiles": bram_tiles, "bram_words": bram_words,
            "bram_bandwidth": bram_bw, "dram_read_bw": rd, "dram_write_bw": wr}
