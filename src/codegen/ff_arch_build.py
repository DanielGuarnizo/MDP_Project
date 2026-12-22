"""Build a FactorFlow architecture that is a MODEL OF THE REAL U55C ACCELERATOR.

WHY THIS REPLACES gen_ff_arch.py
  `gen_ff_arch.py` produced an architecture by regular-expression substitution
  over one of nine hand-copied template files in `ff_archs/`. Three consequences,
  all observed:

    * The templates and the flags were coupled by convention, not by check:
      running the generator against a `*_nobram.py` file (which is an OUTPUT,
      not a template) raises `could not locate the BRAM MemLevel to remove`.
    * Comments drifted away from the code they document. The shipped
      `u55c_12x16_fp32_nobram.py` carries 48 lines of BRAM size-sweep rationale
      for a level that had been deleted -- now dangling above a `FanoutLevel` --
      and asserts "FF charges a pipeline warmup of (mesh - 1) cycles per tile
      (model.py:133-135)", which is false: `model.py:95` resets
      `previous_fanout_pe_to_pe_warmup` every loop iteration, so `pe_to_pe` has
      ZERO effect on latency (verified, identical to the digit either way).
    * Nine files meant nine chances to disagree about one device.

  An architecture is now CONSTRUCTED, from measured numbers, in one place.

WHAT THE REAL HARDWARE IS, AND THEREFORE WHAT THIS DECLARES
  DRAM   HBM, reached through 3 AXI masters of 512 bits.
  BRAM   The drain's partial-sum store. `sdrain.v` declares `cols * 2` arrays of
         `n_pos` words with `(* ram_style = "block" *)`; measured on the routed
         192-PE design as 323 RAMB36 + 6 RAMB18 = 326 tiles. THE SHIPPED
         ARCHITECTURE DID NOT DECLARE IT, and that single omission is why
         FactorFlow's latency was 7.80x the board's (5,633,796 against a
         hardware `run` counter of 721,962). Declared properly, FF predicts
         662,006 -- 0.917x -- and its DRAM traffic becomes EXACTLY the
         hardware's on all three operands.
  mesh   rows reduce over the flattened (C,R,S); columns carry M only, because
         a row broadcasts its activation east so columns can differ only by
         weight. Both forward PE-to-PE.
  regs   One weight and one activation per PE, no local output accumulator.

  NOT DECLARED, deliberately: an on-chip staging buffer for activations or
  weights. The accelerator has none -- the feeder reads HBM straight into
  per-lane line buffers -- and declaring a level the hardware does not
  implement is what caused the routing failures of BOTTLENECK_LOG #68 and #69.
  The west-edge activation FIFOs and north-edge weight FIFOs are FIFOs, which
  FactorFlow models as bandwidth, not as capacity, so they are not levels.

TWO SEMANTICS OF FactorFlow THAT MUST NOT BE GOT WRONG
  * `MemLevel(bandwidth=N)` is split into `read = write = N/2` (levels.py:274).
    The generated store used to say `bandwidth = 2  # dual-port gather` and
    reach the model as 1.0 -- which made the on-chip store the binding level for
    EVERY workload in the E0 suite. This module therefore always passes
    `read_bandwidth` and `write_bandwidth` explicitly, never `bandwidth`.
  * Usable capacity is `size / multiple_buffering` (levels.py:698). A
    double-buffered store must declare the TOTAL of both buffers.
"""
from __future__ import annotations

import os
import sys

from .feasibility import (DEVICE, CALIB, PLATFORM_LUT, ROUTABLE_LUT_FRACTION,
                          PE_COST, check, drain_bram_tiles, in_mesh_pe_cost,
                          WORDS_PER_RAMB36_ROW)

_FF = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "..", "..", "FactorFlow")
if _FF not in sys.path:
    sys.path.insert(0, _FF)

from computations import conv_coupling_with_stride_and_batches  # noqa: E402
from levels import MemLevel, FanoutLevel, ComputeLevel          # noqa: E402
from arch import Arch                                           # noqa: E402
import resource_model as _R                                      # noqa: E402

DIMS = ("M", "C", "P", "Q", "R", "S")

# ── Measured hardware constants ────────────────────────────────────────────
# DRAM read rate, in OPERANDS per cycle, for fp32. The feeder was measured
# delivering 10.97 words/cycle (BOTTLENECK_LOG #116) against the 12 the mesh
# wants.
#
# This replaces the shipped `read_bandwidth = 5.65`, which was `15.06 x 3/8`:
# an 8-bundle figure measured on the MONOLITHIC BAMBU kernel, linearly rescaled
# to 3 bundles, itself flagged PROVISIONAL and predating the 512-bit cache. It
# describes a different accelerator, and it is 1.94x low. The difference is
# load-bearing: at 5.65 the design looks DRAM-bound by 13x, at 10.97 FF lands
# within 8.3% of the board.
DRAM_READ_WORDS_PER_CC_FP32 = 10.97
# Write side: one 512-bit beat per cycle is 16 fp32 words. The drain issues one
# beat per output position and the measured cost is 13.03 cycles per position
# (#131), so the write channel is not the limiter; 16 is the bus capability.
DRAM_WRITE_WORDS_PER_CC_FP32 = 16.0
# A 512-bit beat carries 512/bits operands, so the same beat rate is more
# OPERANDS per cycle at a narrower precision. INFERRED from the bus width, not
# measured at any precision but fp32 -- which is why a non-fp32 build is
# refused elsewhere.
PRECISION_BITS = {"fp32": 32, "fp16": 16, "int8": 8}

PE_LATENCY = 19          # fp_mac Full_Usage / Rate=1, instrumented (#122)

# Energy figures below are PLACEHOLDERS carried from the Eyeriss 65 nm SRAM
# model. No Accelergy model exists for U55C BRAM or HBM, so ENERGY AND EDP FROM
# THIS ARCHITECTURE ARE NOT TRUSTWORTHY -- rank on latency and traffic only.
E_DRAM, E_BRAM, E_IN, E_W, E_OUT, E_MAC = 128.0, 1.34, 0.69, 1.97, 1.34, 0.21


def max_bram_positions(cols: int, device: dict = None,
                       tile_budget: int = None) -> int:
    """Largest output-position count the drain's BRAM can hold, for `cols`.

    The hardware allocates `cols * 2` arrays of `n_pos` words, and
    `feasibility.drain_bram_tiles` converts that to tiles with the measured
    2.52 port-replication factor. This inverts it.

    WHY THIS EXISTS: `gen_ff_arch.py` sized the level at the FULL `P*Q` and
    raised when it did not fit -- "the drain accumulator needs 3957 BRAM tiles
    for cols=16, n_pos=50176, and the device has 2016" (E0, the dilated case).
    That is backwards. A memory level states what the DEVICE HAS; FactorFlow
    then tiles the loops into it. Sizing a level by the workload turns a
    tiling problem into a refusal.
    """
    device = device or DEVICE
    budget = tile_budget if tile_budget is not None else device["bram"]
    rows_of_ram = 1
    while drain_bram_tiles(cols, rows_of_ram * WORDS_PER_RAMB36_ROW) <= budget:
        rows_of_ram += 1
    rows_of_ram -= 1
    if rows_of_ram < 1:
        return 0
    return rows_of_ram * WORDS_PER_RAMB36_ROW


def legal_meshes(workload: dict, budget: int) -> list:
    """Every (rows, cols) this generator can emit within a PE budget.

    rows must divide C*R*S and cols must divide M. Violating it gave the 12x8
    design `n_mb = 64//12 = 5` instead of 8, so the drain wrote only output
    channels 0..39 (BOTTLENECK_LOG #75).
    """
    crs = workload["C"] * workload["R"] * workload["S"]
    m = workload["M"]
    out = []
    for r in (d for d in range(1, min(budget, crs) + 1) if crs % d == 0):
        for c in (d for d in range(1, min(budget, m) + 1) if m % d == 0):
            if r * c <= budget:
                out.append((r, c))
    return out


def choose_mesh(workload: dict, budget: int, aspect: float = 1.0) -> tuple:
    """Largest legal mesh within `budget`, tie-broken towards `aspect`.

    For ex12 at budget 203 this returns 12x16: seven legal shapes reach 192 PEs
    (192x1, 96x2, 48x4, 24x8, 12x16, 6x32, 3x64) and 12/16 = 0.75 is nearest to
    square. That is the deployed mesh, so the choice is checked, not asserted.
    """
    cands = legal_meshes(workload, budget)
    if not cands:
        crs = workload["C"] * workload["R"] * workload["S"]
        raise ValueError(
            f"no legal mesh fits a budget of {budget} PEs: rows must divide "
            f"Crs={crs} and cols must divide M={workload['M']}")
    return min(cands, key=lambda rc: (-(rc[0] * rc[1]),
                                      abs((rc[0] / rc[1]) - aspect)))


def max_pes(precision: str = "fp32", device: dict = None,
            routability: bool = True, allow_unmeasured: bool = False) -> int:
    """How many PEs of this precision the device can hold AND route.

    This is an UPPER BOUND used to enumerate candidate meshes; the real gate is
    `feasibility.check(rows, cols)`, which prices a specific shape. The bound
    must therefore not be optimistic, and after E4 it cannot ignore the drain:
    `CALIB["lut_per_col"]` charges ~778 LUT per drain column, and a `pes`-PE
    mesh cannot have arbitrarily few columns -- the feeder fetches a column's
    weights as one 512-bit beat, so `rows <= feeder_max_rows()` = 16 and
    therefore `cols >= pes/16`. Charging the drain at that minimum keeps the
    value an upper bound over shapes while still accounting for the hardware
    the mesh cannot be built without.

    Before E4 this divided the budget by the per-PE cost alone, which omitted
    the drain entirely and over-stated the device -- the unsafe direction.
    """
    from .systolic.mesh import feeder_max_rows
    device = device or DEVICE
    lut_pe, dsp_pe = in_mesh_pe_cost(precision, allow_unmeasured)
    lut_budget = device["lut"] * (ROUTABLE_LUT_FRACTION if routability else 1.0)
    if routability:
        lut_budget -= PLATFORM_LUT
    lut_budget -= CALIB["lut_fixed"]
    # cols >= pes / feeder_max_rows(), so the drain costs at least
    # lut_per_col * pes / max_rows -- fold it into the effective per-PE slope.
    eff_pe = lut_pe + CALIB["lut_per_col"] / feeder_max_rows()
    return max(0, min(int(lut_budget // eff_pe), int(device["dsp"] // dsp_pe)))


# The C generator's register budgets (src/codegen/conv/ctx.py). Mirrored here
# because the architecture handed to FactorFlow must not permit a mapping the
# generator will refuse. If those change, these must change with them.
WEIGHT_BUDGET_ELEMS = 8192     # ctx.py: onchip_weight_budget_elems default
ACC_BUDGET_ELEMS = 16384       # ctx.py: _DEFAULT_ACC_BUDGET_ELEMS


def build_arch(workload: dict, precision: str = "fp32", device: dict = None,
               rows: int = None, cols: int = None, aspect: float = 1.0,
               allow_unmeasured: bool = False, axi_masters: int = 3,
               bram_tile_budget: int = None, name: str = None,
               drain_accumulator: bool = True):
    """An Arch describing the real accelerator for this workload and precision.

    Returns `(arch, meta)`. `meta` records every derived quantity and its
    provenance so the caller can put it in a bundle.

    `drain_accumulator` SAYS WHICH HARDWARE THIS DESCRIBES. It is not a tuning
    knob, and getting it wrong is the #68/#69 failure -- declaring a memory the
    hardware does not implement, which cost two bitstreams.

      True  -- the structural path. Its drain HAS a partial-sum store: 326
               measured BRAM tiles, `size = 2*cols*n_pos`, double-buffered.
               Declaring it is what moved FactorFlow's latency from 7.80x over
               the board to 0.92x and made its DRAM traffic match the hardware
               exactly on all three operands.

      False -- the BAMBU path. There is no drain. Bambu keeps each PE's
               accumulator in REGISTERS, so a mapping that holds partial sums
               for the whole output tile is not buildable there: with the
               accumulator level declared, FactorFlow puts the reduction
               OUTERMOST (`DRAM C:16`) and the output loops beneath it
               (`BRAM Q:56, P:56`), which asks the C generator for
               192 x 3,136 = 602,112 registers against a 16,384 budget. Without
               it, FactorFlow puts the reduction innermost (`WRegister C:8,
               R:3`) and the output loops above, which is what the register
               accumulator needs.

    So the same workload and mesh yield two different mappings, and that is
    correct: the two paths have different memories, and the architecture must
    describe the one being built.
    """
    device = device or DEVICE
    missing = [d for d in DIMS if d not in workload]
    if missing:
        raise ValueError(f"workload is missing {missing}; needs {list(DIMS)}")
    if precision not in PRECISION_BITS:
        raise ValueError(f"unknown precision {precision!r}; "
                         f"known: {sorted(PRECISION_BITS)}")

    budget = max_pes(precision, device, True, allow_unmeasured)
    if rows is None or cols is None:
        rows, cols = choose_mesh(workload, budget, aspect)

    crs = workload["C"] * workload["R"] * workload["S"]
    if crs % rows or workload["M"] % cols:
        raise ValueError(
            f"{rows}x{cols} is illegal for this workload: rows must divide "
            f"Crs={crs} (remainder {crs % rows}) and cols must divide "
            f"M={workload['M']} (remainder {workload['M'] % cols})")
    if rows * cols > budget:
        raise ValueError(f"{rows}x{cols} = {rows*cols} PEs exceeds the "
                         f"{precision} budget of {budget}")

    n_pos = workload["P"] * workload["Q"]
    # THE BRAM LEVEL IS SIZED BY THE DEVICE, NOT BY THE WORKLOAD. If the whole
    # output tile fits we declare exactly it; otherwise we declare what the
    # device holds and let FactorFlow tile P and Q into it.
    n_pos_max = max_bram_positions(cols, device, bram_tile_budget)
    if n_pos_max < 1:
        raise ValueError(
            f"a {cols}-column drain cannot hold even {WORDS_PER_RAMB36_ROW} "
            f"positions within {bram_tile_budget or device['bram']} BRAM tiles")
    bram_positions = min(n_pos, n_pos_max)
    bram_tiled = bram_positions < n_pos
    # size is the TOTAL of both buffers; FactorFlow's usable capacity is
    # size/multiple_buffering (levels.py:698).
    bram_words = 2 * cols * bram_positions
    bram_tiles = drain_bram_tiles(cols, bram_positions)

    verdict = check(rows, cols, device, True, precision, allow_unmeasured,
                    n_pos=bram_positions, _suggest=False)
    if not verdict.feasible:
        raise ValueError(f"derived mesh is infeasible:\n{verdict}")

    # PER-PE REGISTER CAPACITY, FOR THE BAMBU PATH ONLY.
    #
    # With a drain, partial sums live in its BRAM and the per-PE registers hold
    # one value each -- which is why every register level is pinned to factor 1
    # in that architecture. Bambu has no drain: the C generator declares
    # `weight_tile[...]` and `accumulator[...]` as arrays that GCC's SROA keeps
    # in registers, and the generated nest takes its INNER reduction loops from
    # the register levels. Pinned to 1, FactorFlow cannot put the reduction
    # there, so it puts it at DRAM with the output loops beneath it -- and the
    # generator then refuses, because that asks for N_PE x n_pos registers
    # (192 x 3,136 = 602,112 against a 16,384 budget).
    #
    # The budgets are the C generator's own, divided by the PE count because a
    # MemLevel below a FanoutLevel is per-instance in FactorFlow. They model how
    # many values stay in registers before the tool spills to BRAM, so they are
    # a property of the toolchain, not a free parameter.
    pes = rows * cols
    w_per_pe = max(1, WEIGHT_BUDGET_ELEMS // pes)
    acc_per_pe = max(1, ACC_BUDGET_ELEMS // pes)

    bits = PRECISION_BITS[precision]
    scale = 32.0 / bits          # operands per beat relative to fp32
    bundles = axi_masters / 3.0  # the measured figure is for 3 masters
    dram_rd = DRAM_READ_WORDS_PER_CC_FP32 * scale * bundles
    dram_wr = DRAM_WRITE_WORDS_PER_CC_FP32 * scale * bundles

    # The drain reads each column's accumulator to add into it (cols/cycle) and
    # the gather reads two words per cycle for write-out (#111/#118). Writes are
    # one psum per column per cycle.
    bram_rd = float(cols + 2)
    bram_wr = float(cols)

    levels = [
        MemLevel(
            name="DRAM",
            dataflow_constraints=[],
            size=2**64 - 1,
            value_access_energy=E_DRAM,
            read_bandwidth=dram_rd,
            write_bandwidth=dram_wr,
            factors_constraints={},
            bypasses=[],
        ),
        *([MemLevel(
            name="BRAM",
            dataflow_constraints=[],
            size=bram_words,
            value_access_energy=E_BRAM,
            read_bandwidth=bram_rd,
            write_bandwidth=bram_wr,
            factors_constraints={},
            # Outputs only. Weights land in per-PE registers through wbuf, and
            # activations stream through the feeder's run-ahead ring, which is a
            # FIFO -- bandwidth, not capacity.
            bypasses=["in", "w"],
            multiple_buffering=2,
        )] if drain_accumulator else []),
        FanoutLevel(
            name="SACols",
            mesh=cols,
            dims=["M"],
            pe_to_pe=True,
            factors_constraints={},
        ),
        FanoutLevel(
            # R MUST NOT BE SPATIAL ON THE BAMBU PATH.
            #
            # The C emitter looks for S at SARows and R at a register level --
            # the arrangement every one of its fixtures uses. Given R:3 at
            # SARows it finds no R loop anywhere, emits
            # `int filter_row_offset = 0;  // R=1: no R loop at any level`, and
            # silently computes 1/3 of the convolution. MEASURED: the CPU golden
            # check read 47.5 against 150.0, a factor of 3.16.
            #
            # So the architecture is constrained to stop offering R as a spatial
            # dimension, which pushes it to WRegister where the emitter reads
            # it. This is a GENERATOR limit expressed in the architecture, not a
            # hardware fact -- recorded as such so it is removed when the
            # emitter learns to place R from a fanout level.
            name="SARows",
            mesh=rows,
            dims=["S", "C", "R"],
            pe_to_pe=True,
            factors_constraints=({} if drain_accumulator else {"R": 1}),
        ),
        MemLevel(
            name="InRegister",
            dataflow_constraints=["S", "R", "Q", "P", "C", "M"],
            size=2,
            value_access_energy=E_IN,
            read_bandwidth=2.0, write_bandwidth=2.0,
            factors_constraints={d: 1 for d in DIMS},
            bypasses=["w", "out"],
        ),
        MemLevel(
            name="WRegister",
            dataflow_constraints=["R", "C", "S", "Q", "P", "M"],
            # With a drain: one weight per PE. Without one: the generator's
            # weight_tile, which is where the inner reduction loops come from.
            size=2 if drain_accumulator else w_per_pe,
            value_access_energy=E_W,
            read_bandwidth=2.0, write_bandwidth=2.0,
            factors_constraints=({d: 1 for d in DIMS} if drain_accumulator
                                 else {d: 1 for d in DIMS
                                       if d not in ("C", "R", "S")}),
            bypasses=["in", "out"],
        ),
        MemLevel(
            name="OutRegister",
            dataflow_constraints=["M", "S", "R", "Q", "P", "C"],
            # Without a drain this IS the accumulator: the partial sums a PE
            # holds across its inner reduction run.
            size=2 if drain_accumulator else acc_per_pe,
            value_access_energy=E_OUT,
            read_bandwidth=2.0, write_bandwidth=2.0,
            factors_constraints=({d: 1 for d in DIMS} if drain_accumulator
                                 else {d: 1 for d in DIMS if d != "M"}),
            bypasses=["in", "w"],
        ),
        ComputeLevel(
            name="Compute",
            mesh=1,
            compute_energy=E_MAC,
            cycles=1,
        ),
    ]

    arch = Arch(levels,
                coupling=conv_coupling_with_stride_and_batches,
                name=name or f"U55C {rows}x{cols} {precision}")
    # Opt in to the resource model. Without this the penalty returns 1.0 --
    # "no opinion" -- because every number in resource_model.py was measured on
    # THIS generator and says nothing about Eyeriss, Simba, TPU or Gemmini.
    arch.resource_family = _R.MODELLED_FAMILY

    meta = {
        "rows": rows, "cols": cols, "pes": rows * cols,
        "precision": precision,
        "precision_measured": PE_COST[precision][2],
        "pe_budget": budget,
        "lut": verdict.need["lut"], "dsp": verdict.need["dsp"],
        "bram_tiles": bram_tiles,
        "bram_words": bram_words,
        "bram_positions": bram_positions,
        "bram_positions_max": n_pos_max,
        "bram_tiled": bram_tiled,
        "n_pos": n_pos,
        "n_chunk": crs // rows, "n_mb": workload["M"] // cols,
        "n_pass": (crs // rows) * (workload["M"] // cols),
        "dram_read_bw": dram_rd, "dram_write_bw": dram_wr,
        "bram_read_bw": bram_rd, "bram_write_bw": bram_wr,
        "axi_masters": axi_masters,
        "resource_family": _R.MODELLED_FAMILY,
        "energy_is_placeholder": True,
    }
    return arch, meta


# ── Emitting a file FactorFlow's CLI can load ──────────────────────────────
# `main_cli.py` accepts an architecture as a `.py` path and reads its `arch`
# attribute (verified at main_cli.py:158-178), and `src/main.py:159` passes that
# argument by value -- so nothing needs a registry entry. The emitted file is a
# CALL INTO THIS MODULE, not a copy of an architecture: six lines instead of the
# 220-line regex-patched duplicates, so there is exactly one definition of the
# device.
_TEMPLATE = '''"""AUTO-GENERATED by src/codegen/ff_arch_build.py -- do not hand-edit.

{banner}
"""
import sys
sys.path.insert(0, {src!r})
from codegen.ff_arch_build import build_arch

workload = {workload!r}
arch, meta = build_arch(workload, precision={precision!r}, rows={rows!r},
                        cols={cols!r}, allow_unmeasured={unmeas!r},
                        drain_accumulator={drain!r})
'''


def banner(workload: dict, meta: dict) -> str:
    wl = "  ".join(f"{d}={workload[d]}" for d in DIMS)
    macs = 1
    for d in DIMS:
        macs *= workload[d]
    L = [f"workload    {wl}  ({macs:,} MACs)",
         f"precision   {meta['precision']}"
         f"{'' if meta['precision_measured'] else '  [INFERRED per-PE cost, NOT synthesised]'}",
         f"budget      {meta['pe_budget']} PEs (30% routability ceiling applied)",
         f"mesh        {meta['rows']} rows x {meta['cols']} cols = {meta['pes']} PEs",
         f"uses        {meta['lut']:,.0f} LUT, {meta['dsp']:,.0f} DSP, "
         f"{meta['bram_tiles']:.0f} BRAM tiles",
         f"BRAM level  {meta['bram_words']:,} words = 2 buffers x {meta['cols']} cols "
         f"x {meta['bram_positions']:,} positions",
         f"n_pass      {meta['n_pass']} = n_chunk {meta['n_chunk']} x n_mb {meta['n_mb']}"]
    if meta["bram_tiled"]:
        L.append(f"TILED       the output has {meta['n_pos']:,} positions but BRAM holds "
                 f"{meta['bram_positions_max']:,}, so FactorFlow must tile P/Q.")
        L.append("            Way-2 RTL cannot execute a tiled output yet -- stage 2 refuses.")
    L.append("")
    L.append("Energy figures are PLACEHOLDERS (65 nm SRAM); rank on latency and traffic.")
    return "\n".join(L)


def write_arch_file(path: str, workload: dict, meta: dict, precision: str,
                    rows: int, cols: int, allow_unmeasured: bool = False,
                    drain_accumulator: bool = True) -> None:
    src = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    with open(path, "w") as f:
        f.write(_TEMPLATE.format(banner=banner(workload, meta), src=src,
                                 workload=workload, precision=precision,
                                 rows=rows, cols=cols, unmeas=allow_unmeasured,
                                 drain=drain_accumulator))


def parse_workload(text: str) -> dict:
    v = [int(x) for x in text.split(",")]
    if len(v) != 6:
        raise ValueError("workload must be M,C,P,Q,R,S")
    return dict(zip(DIMS, v))


def from_config(config_path: str) -> dict:
    """Read workload and precision out of a run config.

    Moved here from the deleted `gen_ff_arch.py`. The architecture used to be
    NAMED in config.json ("alveo-u55c-conv"), which fixed the mesh for every
    workload and meant a new problem needed a mesh chosen by hand. The config
    says WHAT (workload, precision); the mesh is DERIVED.

    NOTE the argument order: a config's `factorflow.args` is FactorFlow's own
    CLI order, `M P Q C R S`, not our `M,C,P,Q,R,S`.
    """
    import json
    cfg = json.load(open(config_path))
    ff = cfg.get("factorflow", {})
    args = ff["args"]
    if len(args) < 6:
        raise ValueError(f"{config_path}: factorflow.args needs at least M P Q C R S")
    M, P, Q, C, R, S = args[:6]
    target = ff.get("target", "structural")
    if target not in ("structural", "bambu"):
        raise ValueError(
            f"{config_path}: factorflow.target must be 'structural' or "
            f"'bambu', not {target!r}. It says which hardware the architecture "
            f"describes and the two give different mappings; there is no "
            f"default that is right for both.")
    return {
        "workload": {"M": M, "C": C, "P": P, "Q": Q, "R": R, "S": S},
        "precision": ff.get("precision", "fp32"),
        "allow_unmeasured": bool(ff.get("allow_unmeasured", False)),
        "aspect": float(ff.get("aspect", 1.0)),
        # Which path this config targets. `drain_accumulator=True` for the
        # structural accelerator (its drain holds partial sums in BRAM),
        # False for Bambu (no drain; the PE accumulator is registers).
        "target": target,
        # A pinned mesh, when the config fixes one. None lets plan.choose rank.
        "rows": ff.get("rows"),
        "cols": ff.get("cols"),
    }


def main(argv=None) -> None:
    import argparse, json
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--workload", required=True, help="M,C,P,Q,R,S")
    ap.add_argument("--precision", default="fp32", choices=sorted(PRECISION_BITS))
    ap.add_argument("--rows", type=int, default=None)
    ap.add_argument("--cols", type=int, default=None)
    ap.add_argument("--aspect", type=float, default=1.0)
    ap.add_argument("--axi-masters", type=int, default=3)
    ap.add_argument("--bram-tile-budget", type=int, default=None)
    ap.add_argument("--allow-unmeasured", action="store_true",
                    help="permit a precision whose per-PE cost is INFERRED, not synthesised")
    ap.add_argument("--out", default=None, help="write a FactorFlow-loadable .py here")
    a = ap.parse_args(argv)

    wl = parse_workload(a.workload)
    arch, meta = build_arch(wl, precision=a.precision, rows=a.rows, cols=a.cols,
                            aspect=a.aspect, axi_masters=a.axi_masters,
                            bram_tile_budget=a.bram_tile_budget,
                            allow_unmeasured=a.allow_unmeasured)
    print(banner(wl, meta))
    if a.out:
        write_arch_file(a.out, wl, meta, a.precision, meta["rows"], meta["cols"],
                        a.allow_unmeasured)
        print(f"\nwritten to {a.out}")
    print()
    print(json.dumps(meta, indent=2, default=str))


if __name__ == "__main__":
    main()
