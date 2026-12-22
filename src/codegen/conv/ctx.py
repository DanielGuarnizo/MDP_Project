from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List

from mapping_types import MappingInfo
from codegen.conv.dim_spec import (
    SADimSpec, _classify_sa_dims, _classify_levels,
    _level_short, _composite_tile_expr,
)
from codegen.conv.port_spec import ConvBankSpec


@dataclass
class _SACtx:
    """Pre-computed loop-structure facts threaded through SA/SEQ kernel emitters."""
    M: int; P: int; Q: int; C: int; R: int; S: int; H: int; W: int
    input_ports: int
    physical_ports: int
    spec: SADimSpec
    lvars: List[str]
    N_M_sp: int; N_Q_sp: int; N_P_sp: int
    Ptiles: int; Qtiles: int
    outer_out_specs: List       # [(vname, fac, comment, dim)]
    outer_red_specs: List       # [(vname, fac, comment, dim)]
    outer_q_var: Any; outer_q_factor: int
    outer_p_var: Any; outer_p_factor: int
    outer_m_var: Any; outer_m_factor: int
    outer_c_var: Any; outer_c_factor: int
    outer_s_var: Any; outer_s_factor: int
    outer_r_var: Any; outer_r_factor: int
    inner_loop_specs: List      # [(vname, fac, comment, dim)]
    inner_r_var: Any
    inner_r_factor: int
    inner_c_var: Any
    inner_c_factor: int
    C_sa: int; S_sa: int
    output_ports: int
    n_out: int
    folding_depth: int
    # --- weight-preload hoisting (see _build_sa_ctx) ---
    m_out_specs: List           # outer_out loops carrying M (outermost)
    pq_out_specs: List          # outer_out loops carrying P/Q (the invariant ones)
    hoist_weights: bool         # emit the preload above the P/Q loops?
    hoist_prefix_specs: List    # red+inner loops that widen weight_tile when hoisted
    hoist_tile_elems: int       # weight_tile element count if hoisted
    hoist_budget_elems: int     # per-device cap that decided it
    hoist_reason: str           # human-readable decision, printed by checks
    hoist_at: int               # ff_nest index the preload is emitted above
    # --- FF-ordered temporal nest (see _build_sa_ctx) ---
    buf_level: Any             # FF level the on-chip scratchpads implement
    buf_M: int; buf_C: int; buf_R: int; buf_S: int   # weight tile extents
    buf_p_var: Any; buf_q_var: Any                   # tile-local P/Q index expressions
    buf_p_base: Any; buf_q_base: Any                 # above-buffer part (which tile)
    buf_c_var: Any; buf_c_base: Any                  # tile-local / above-buffer channel index
    buf_P: int; buf_Q: int                           # output tile extents
    buf_H: int; buf_W: int                           # input tile extents (with halo)
    buf_prefix: str            # its lowercased name, used for bram_*/globalbuffer_*
    ff_nest: List              # every temporal loop, in FF level order
    ff_roles: List             # 'out' | 'red', positionally parallel to ff_nest
    ff_acc_reset_pos: int      # gb_output is zeroed just above this position
    ff_inner_run: tuple        # (start, end) of the innermost contiguous reduction run
    gb_out_specs: List         # output loops gb_output must span
    gb_out_elems: int          # its element count
    acc_extra_specs: List      # output loops inside the inner reduction run


# Default on-chip budget for a hoisted weight_tile, in DTYPE elements.
# Overridable per board via config.json -> bambu.device.onchip_weight_budget_elems,
# because how many values can live in registers before the tool spills them to
# BRAM is a property of the target device, not of the workload.
#
# 8192 floats (32 KB) is chosen to sit just above the largest tile that any
# current CONV experiment needs when hoisted (ex12_u55c: 4,608) and comfortably
# below the one that is hopeless (ex7: 128,000). It is the same order as the
# accumulator that already scalarises cleanly on ex12_u55c (3,072 registers).
_DEFAULT_WEIGHT_BUDGET_ELEMS = 8192

# The dimensions a weight address depends on: gb_weight[M][C][R][S]. A loop over
# P or Q does not index it, which is exactly why the preload can be hoisted out
# of those loops.
_WEIGHT_DIMS = ("M", "C", "R", "S")

# Cap on the per-PE accumulator, in DTYPE elements = N_PE * prod(acc_extra factors).
#
# The accumulator MUST live in registers: every access needs compile-time-constant
# indices so GCC SRA scalarises it. That is why the acc_extra loops are emitted
# `#pragma GCC unroll` (emit_kernel.py `_open`/`_emit_acc_init`) -- but unrolling
# them also replicates the whole compute body and reduction tree once per
# iteration, so a mapping with a large output loop inside the inner reduction run
# multiplies BOTH the register count and the code size.
#
# Above this cap the mapping is not register-realisable on the device, and the
# failure mode is silent and expensive: SRA gives up, Bambu puts the accumulator
# in BRAM, every PE accumulate serialises through one memory port, and Bambu's
# frontend goes quadratic on the resulting alias sets (measured on ex12_u55c
# before this was fixed: 101,026,752 vuse entries, a 4.4 GB IR dump, and
# VirtualAggregateDataFlowAnalysis running >31 h without finishing). Fail loudly
# instead.
#
# 16,384 sits at 2x the largest current experiment (ex12_u55c: 4096 PE x M:2 =
# 8,192) and well above the rest (eyeriss ex11/ex12: 2,688; ex5_u55c: 2,560).
_DEFAULT_ACC_BUDGET_ELEMS = 16384


def _build_sa_ctx(mapping: MappingInfo, bank: ConvBankSpec,
                  weight_budget_elems: int | None = None) -> _SACtx:
    d = mapping.dims
    M = int(d["M"]); P = int(d["P"]); Q = int(d["Q"])
    C = int(d.get("C", 1)); R = int(d.get("R", 1)); S = int(d.get("S", 1))
    H = P + R - 1; W = Q + S - 1

    spec  = _classify_sa_dims(mapping)
    lvars = spec.loop_vars()

    N_M_sp = math.prod(f for dm, f, _ in spec.out_dims if dm == 'M') or 1
    N_Q_sp = math.prod(f for dm, f, _ in spec.out_dims if dm == 'Q') or 1
    N_P_sp = math.prod(f for dm, f, _ in spec.out_dims if dm == 'P') or 1
    Qtiles = Q // N_Q_sp
    Ptiles = P // N_P_sp

    outer_mem, _fanout, inner_mem = _classify_levels(mapping)
    tiling = mapping.tiling
    _OUTPUT_DIMS = {"M", "P", "Q"}
    _REDUCTION_DIMS = {"C", "R", "S"}

    outer_q_terms: list = []; outer_p_terms: list = []; outer_m_terms: list = []
    _q_lvl: list = []; _p_lvl: list = []; _c_lvl: list = []   # owning level, parallel to the term lists
    outer_c_terms: list = []; outer_s_terms: list = []; outer_r_terms: list = []
    level_ctr: Dict[str, int] = {}
    outer_loop_specs: list = []

    for lvl in outer_mem:
        abbr = _level_short(lvl)
        for dim, fac in (tiling.get(lvl, {}) or {}).items():
            fac = int(fac)
            k = level_ctr.get(abbr, 0); level_ctr[abbr] = k + 1
            vname = f"{abbr}_{k}"
            # 5-tuple: the owning LEVEL is needed to find the on-chip buffer
            # boundary (the innermost outer_mem level). Everything below it is
            # what one buffer tile must hold.
            outer_loop_specs.append((vname, fac, f"{lvl}_{k} = {dim}:{fac}", dim, lvl))
            if dim == "Q": outer_q_terms.append((vname, fac)); _q_lvl.append(lvl)
            if dim == "P": outer_p_terms.append((vname, fac)); _p_lvl.append(lvl)
            if dim == "M": outer_m_terms.append((vname, fac))
            if dim == "C": outer_c_terms.append((vname, fac)); _c_lvl.append(lvl)
            if dim == "S": outer_s_terms.append((vname, fac))
            if dim == "R": outer_r_terms.append((vname, fac))

    # OutRegister output dims (M,P,Q) act as additional output tile loops
    for dim, fac in (tiling.get("OutRegister", {}) or {}).items():
        fac = int(fac)
        if dim in _OUTPUT_DIMS:
            k = level_ctr.get("outregister", 0); level_ctr["outregister"] = k + 1
            vname = f"outregister_{k}"
            outer_loop_specs.append((vname, fac, f"OutRegister_{k} = {dim}:{fac}", dim, "OutRegister"))
            if dim == "Q": outer_q_terms.append((vname, fac)); _q_lvl.append("OutRegister")
            if dim == "P": outer_p_terms.append((vname, fac)); _p_lvl.append("OutRegister")
            if dim == "M": outer_m_terms.append((vname, fac))

    outer_p_var, outer_p_factor = _composite_tile_expr(outer_p_terms)
    outer_q_var, outer_q_factor = _composite_tile_expr(outer_q_terms)
    outer_m_var, outer_m_factor = _composite_tile_expr(outer_m_terms)
    outer_c_var, outer_c_factor = _composite_tile_expr(outer_c_terms)
    outer_s_var, outer_s_factor = _composite_tile_expr(outer_s_terms)
    outer_r_var, outer_r_factor = _composite_tile_expr(outer_r_terms)

    M_tiles = (M + N_M_sp - 1) // N_M_sp
    if M_tiles > 1 and outer_m_var is None:
        outer_m_var = "m_tile"
        outer_loop_specs.insert(0, ("m_tile", M_tiles, "M tile (synthetic outer loop)", "M"))

    outer_out_specs = [(v, f, c, dm, lv) for v, f, c, dm, lv in outer_loop_specs if dm in _OUTPUT_DIMS]
    outer_red_specs = [(v, f, c, dm, lv) for v, f, c, dm, lv in outer_loop_specs if dm not in _OUTPUT_DIMS]

    # Put M-carrying output loops OUTERMOST, P/Q innermost.
    #
    # The Phase-1 weight preload reads gb_weight[M][C][R][S] -- it is invariant
    # in exactly the P and Q loops. With the FF-reported order those P/Q loops
    # sit ABOVE the M loop, so every enclosing point is also inside them and the
    # preload cannot be hoisted out: measured, every CONV experiment re-fills the
    # PE weight registers 4x-1000x more than the mapping calls for. Sorting M
    # first creates a legal insertion point between the M loops and the P/Q loops.
    #
    # Safe because all three accumulator events (zero-init, reduction tree,
    # writeback) happen at the innermost outer_out boundary regardless of order,
    # and the writeback address is a composite of all M/P/Q vars
    # (emit_kernel.py:_emit_writeback_block), not order-dependent. Each (m,p,q)
    # output tile is still visited exactly once; only the visit order changes.
    outer_out_specs.sort(key=lambda s: 0 if s[3] == "M" else 1)
    _m_out_specs = [s for s in outer_out_specs if s[3] == "M"]
    _pq_out_specs = [s for s in outer_out_specs if s[3] != "M"]

    inner_loop_specs: list = []
    inner_r_var = None; inner_r_factor = 1
    inner_c_var = None; inner_c_factor = 1
    inner_level_ctr: Dict[str, int] = {}
    for lvl in inner_mem:
        lvl_name = lvl.lower().replace(" ", "")
        for dim, fac in (tiling.get(lvl, {}) or {}).items():
            fac = int(fac)
            k = inner_level_ctr.get(lvl_name, 0); inner_level_ctr[lvl_name] = k + 1
            vname = f"{lvl_name}_{k}"
            if dim == "C": inner_c_var = vname; inner_c_factor = fac
            if dim == "R": inner_r_var = vname; inner_r_factor = fac
            # 4-tuple: the dim is needed to decide which loops the weight
            # preload is invariant in (it is invariant in exactly P and Q).
            inner_loop_specs.append((vname, fac, f"{lvl} → {dim}:{fac}", dim, lvl))

    sarows_til = tiling.get("SARows", {}) or {}
    C_sa = int(sarows_til.get("C", 1))
    S_sa = int(sarows_til.get("S", 1))

    n_out = spec.N_out
    output_ports = bank.output_ports
    folding_depth = math.ceil(n_out / output_ports)

    # On-chip scratchpad prefix, named after the FF level it implements, so the
    # generated C is consistent with the architecture: "bram_*" on
    # alveo-u55c-conv (whose buffer level is BRAM), "globalbuffer_*" on
    # eyeriss-conv. The old fixed "gb_*" prefix named a GlobalBuffer that the
    # u55c architecture does not have.
    buf_level = outer_mem[-1] if outer_mem else None
    buf_prefix = buf_level.lower().replace(" ", "") if buf_level else "buf"

    # Tile-LOCAL P/Q composites: the same mixed-radix expressions with the
    # above-buffer terms removed. A loop at a level ABOVE the buffer selects
    # WHICH tile is resident, not a position inside it, so indexing a tile-sized
    # scratchpad with the full composite would run off the end.
    # ex12_u55c: outer_p_var is "(dram_0 * 14 + bram_1)"; tile-local is "bram_1".
    _above_lv = set(mapping.spatial_levels[:mapping.spatial_levels.index(buf_level)]) if buf_level else set()
    _p_local = [tm for tm, lv in zip(outer_p_terms, _p_lvl) if lv not in _above_lv]
    _q_local = [tm for tm, lv in zip(outer_q_terms, _q_lvl) if lv not in _above_lv]
    buf_p_var, _ = _composite_tile_expr(_p_local)
    buf_q_var, _ = _composite_tile_expr(_q_local)
    # ...and the complementary ABOVE-buffer part, which selects WHICH tile is
    # resident. The preload needs it to compute global source addresses:
    #   global_row = buf_p_base * buf_P + local_row
    _p_abv = [tm for tm, lv in zip(outer_p_terms, _p_lvl) if lv in _above_lv]
    _q_abv = [tm for tm, lv in zip(outer_q_terms, _q_lvl) if lv in _above_lv]
    buf_p_base, _ = _composite_tile_expr(_p_abv)
    buf_q_base, _ = _composite_tile_expr(_q_abv)
    # Channels need the same split. eyeriss-conv puts C:4 at DRAM, ABOVE the
    # GlobalBuffer, so the channel index into a tile-sized scratchpad must drop
    # that term too -- indexing [16] with a 0..63 expression runs off the end
    # (21 golden mismatches on ex7/ex11/ex12). alveo-u55c-conv never exposed
    # this: its DRAM carries only P and Q.
    _c_local = [tm for tm, lv in zip(outer_c_terms, _c_lvl) if lv not in _above_lv]
    _c_abv   = [tm for tm, lv in zip(outer_c_terms, _c_lvl) if lv in _above_lv]
    buf_c_var, _ = _composite_tile_expr(_c_local)
    buf_c_base, _ = _composite_tile_expr(_c_abv)

    # ---- On-chip scratchpad tile sizes, from the mapping ------------------
    # The generator used to allocate WHOLE TENSORS regardless of the mapping,
    # because no level told it a tile size. With a buffer level declared, the
    # tile is what sits AT OR BELOW that level -- dims carried by levels ABOVE
    # it index which tile, not what is inside one.
    #
    # ex12_u55c (buffer = BRAM, only DRAM above it, carrying P:4 Q:7):
    #   weight 36,864 -> 36,864   (M,C,R,S are all at/below BRAM: genuinely whole)
    #   input 215,296 -> 10,240   (21x: P 56->14, Q 56->8)
    #   TOTAL 259,328 -> 54,272   against a declared BRAM of 54,432.
    # FF had already sized its mapping to fit; the codegen simply was not
    # honouring it.
    _above = set(mapping.spatial_levels[:mapping.spatial_levels.index(buf_level)]) if buf_level else set()
    _ext = {}
    for _l, _t in tiling.items():
        if _l in _above:
            continue
        for _d, _f in _t.items():
            _ext[_d] = _ext.get(_d, 1) * int(_f)
    buf_M = _ext.get('M', 1); buf_C = _ext.get('C', 1)
    buf_R = _ext.get('R', 1); buf_S = _ext.get('S', 1)
    buf_P = _ext.get('P', 1); buf_Q = _ext.get('Q', 1)
    # halo: a P tile of n rows with an R-tap filter touches n + R - 1 input rows
    buf_H = buf_P + buf_R - 1
    buf_W = buf_Q + buf_S - 1

    # R and S must live at or below the buffer level. They set the input tile's
    # halo (buf_H = buf_P + buf_R - 1, buf_W = buf_Q + buf_S - 1), so a split
    # would make the tile too small while the compute still indexes it with the
    # inner r/s loops -- a silent overflow.
    #
    # M is deliberately NOT guarded: the weight scratchpad is declared at FULL
    # size and indexed globally, so a mapping that splits M across the buffer
    # boundary (eyeriss ex7: DRAM carries Q:5, M:2, C:20) costs memory but is
    # correct. C is handled by the tile-local channel index (buf_c_var).
    if buf_R != R or buf_S != S:
        _bad = "".join(d for d, a, b in (("R", buf_R, R), ("S", buf_S, S)) if a != b)
        raise NotImplementedError(
            f"input-tile halo along {_bad} is not implemented: the mapping places a "
            f"filter dim above level {buf_level}, so the tile would be undersized "
            f"while the compute still indexes it with the inner loops."
        )

    # ---- FF-ordered temporal nest ------------------------------------------
    # The generator historically emitted loops by ROLE (all output dims, then
    # all reduction dims), which is NOT FactorFlow's level order. FF chooses
    # permutations specifically to maximise per-level reuse, so discarding the
    # order discards part of what the mapper optimised -- and it makes any
    # per-level quantity ambiguous (the BRAM level's own loops can even end up
    # non-adjacent: for ex12_u55c the role-based nest split bram_0(S:3) into the
    # reduction group and bram_1(P:14) into the output group).
    #
    # ff_nest is every TEMPORAL loop (outer_mem + inner_mem + OutRegister) in
    # FF's level order; within a level, FF's own dataflow order is preserved
    # because ff_parser builds tiling dicts in print order.
    _lvl_rank = {l: i for i, l in enumerate(mapping.spatial_levels)}
    # Sort by (level, position WITHIN the level). The within-level index is the
    # numeric suffix of the loop variable, which ctx assigns from level_ctr in
    # tiling-dict order -- and ff_parser builds those dicts in FF's own print
    # order, i.e. FF's dataflow order. Sorting by level alone is NOT enough: the
    # input lists group all output dims before all reduction dims, which would
    # emit ex12_u55c's BRAM as (P:14, S:3) when FF specified (S:3, P:14) --
    # inverting the very order this function exists to preserve, and changing
    # gb_output from 7,168 elements to 512.
    def _within(s):
        tail = s[0].rsplit('_', 1)[-1]
        return int(tail) if tail.isdigit() else 0
    ff_nest = sorted(list(outer_out_specs) + list(outer_red_specs) + list(inner_loop_specs),
                     key=lambda s: (_lvl_rank.get(s[4], 99), _within(s)))
    _roles = ['red' if s[3] in _REDUCTION_DIMS else 'out' for s in ff_nest]

    # Accumulation happens at TWO levels, mirroring FF's own hierarchy:
    #   - the innermost CONTIGUOUS run of reduction loops accumulates in the
    #     per-PE register accumulator;
    #   - any reduction loop OUTSIDE that run needs partial sums to survive it,
    #     which is what FF models as output traffic at the buffer level
    #     (ex12_u55c: BRAM Out_R = Out_W = 602,112 = 200,704 x 3 passes).
    _red_pos = [i for i, r in enumerate(_roles) if r == 'red']
    if _red_pos:
        inner_run_end = _red_pos[-1]
        inner_run_start = inner_run_end
        while inner_run_start - 1 in _red_pos:
            inner_run_start -= 1
        outer_red_pos = [i for i in _red_pos if i < inner_run_start]
    else:
        # No reduction loop anywhere in the temporal nest (all reduction dims are
        # spatial, or the workload has none). Represent the run as EMPTY:
        # range(start, end+1) must yield nothing, so end = start - 1. Setting
        # both to len(ff_nest) made range() index one past the end (IndexError
        # on eyeriss ex4).
        inner_run_start = len(ff_nest)
        inner_run_end = inner_run_start - 1
        outer_red_pos = []

    # gb_output must span every output loop inside the OUTERMOST reduction loop.
    ff_acc_reset_pos = outer_red_pos[0] if outer_red_pos else inner_run_start
    gb_out_specs = [s for i, s in enumerate(ff_nest)
                    if i > ff_acc_reset_pos and _roles[i] == 'out']
    # the per-PE accumulator spans output loops inside the inner reduction run
    acc_extra_specs = [s for i, s in enumerate(ff_nest)
                       if i > inner_run_end and _roles[i] == 'out']
    _acc_extra_fac = math.prod(s[1] for s in acc_extra_specs) if acc_extra_specs else 1
    _acc_elems = spec.N_PE * _acc_extra_fac
    if _acc_elems > _DEFAULT_ACC_BUDGET_ELEMS:
        raise NotImplementedError(
            f"accumulator would need {_acc_elems:,} registers "
            f"(N_PE {spec.N_PE:,} x {_acc_extra_fac} from output loops "
            f"{[s[0] for s in acc_extra_specs]} inside the inner reduction run), "
            f"over the {_DEFAULT_ACC_BUDGET_ELEMS:,}-element budget. Unrolling those "
            f"loops keeps the accumulator in registers but replicates the compute "
            f"body {_acc_extra_fac}x; not unrolling them spills it to BRAM and "
            f"serialises every PE accumulate. See _DEFAULT_ACC_BUDGET_ELEMS."
        )
    _sa_out = math.prod(f for dm, f, _ in spec.all_dims if dm in _OUTPUT_DIMS) or 1
    gb_out_elems = math.prod(s[1] for s in gb_out_specs) * _sa_out

    # ---- weight-preload hoist decision ----
    # The preload is invariant in exactly the P/Q loops. Hoisting it above them
    # removes the redundant re-fills, but the tile must then hold every value
    # used across the reduction + inner loops that remain inside, so it grows by
    # their product. Hoist only when that fits the device budget; otherwise leave
    # the preload where it is (the refills stay, and banking gb_weight is the
    # separate lever that makes each one cheap).
    _non_q_facs = [f for (dm, f, _l) in spec.all_dims if dm != "Q"]
    _tile_now = math.prod(_non_q_facs) if _non_q_facs else 1

    # THE INSERTION POINT IS DERIVED FROM ff_nest, NOT ASSUMED.
    #
    # The old derivation was `outer_red_specs + inner_loop_specs`, which assumes
    # the preload is hoisted above EVERY reduction loop -- true only when the
    # P/Q loops are outermost, the role-based order this was written for. Under
    # FactorFlow's order a reduction loop can already sit above the P/Q loops,
    # and then hoisting above P/Q does not cross it: the tile must span only the
    # weight-indexing loops BELOW the insertion point.
    #
    # Measured consequence of the old form on the stage-1 Bambu mapping
    # (`DRAM R:3, C:8, Q:56, P:56 / WRegister C:2 / OutRegister M:4`): it
    # widened by R:3 x C:8 x C:2 x M:4 = 192, giving a tile of 36,864 -- the
    # ENTIRE weight tensor -- so the hoist declined, every MAC re-read its
    # weight from BRAM, and Bambu instantiated 4 multipliers for a 192-PE
    # mapping. Widening by only the loops below the first P/Q loop gives
    # 2 x 4 = 8, a tile of 1,536, which fits.
    #
    # Legality: the preload reads gb_weight[M][C][R][S]. Every loop ABOVE the
    # insertion point is fixed there, and the tile carries one dimension per
    # weight-indexing loop BELOW it, so each entry is written once with the
    # value that loop iteration will read. Correct by construction, and the CPU
    # golden check is the gate.
    _pq_nest_pos = [i for i, sp in enumerate(ff_nest)
                    if _roles[i] == 'out' and sp[3] in ("P", "Q")]
    hoist_at = _pq_nest_pos[0] if _pq_nest_pos else len(ff_nest)
    hoist_prefix_specs = [sp for i, sp in enumerate(ff_nest)
                          if i >= hoist_at and sp[3] in _WEIGHT_DIMS]
    _widen = math.prod(s[1] for s in hoist_prefix_specs) if hoist_prefix_specs else 1
    hoist_tile_elems = _tile_now * _widen
    budget = int(weight_budget_elems or _DEFAULT_WEIGHT_BUDGET_ELEMS)

    if not _pq_nest_pos:
        hoist_weights = False
        hoist_reason = "no P/Q loop in the nest -- preload is already not redundant"
    elif hoist_tile_elems <= budget:
        hoist_weights = True
        hoist_reason = (f"hoisted above nest[{hoist_at}] ({ff_nest[hoist_at][0]}): "
                        f"tile {_tile_now} x {_widen} = {hoist_tile_elems} "
                        f"elems ({hoist_tile_elems*4} B) <= budget {budget}")
    else:
        hoist_weights = False
        hoist_reason = (f"NOT hoisted: tile would be {_tile_now} x {_widen} = "
                        f"{hoist_tile_elems} elems ({hoist_tile_elems*4} B) > budget "
                        f"{budget} -- bank gb_weight instead")

    return _SACtx(
        M=M, P=P, Q=Q, C=C, R=R, S=S, H=H, W=W,
        input_ports=bank.input_ports,
        physical_ports=bank.physical_ports,
        spec=spec, lvars=lvars,
        N_M_sp=N_M_sp, N_Q_sp=N_Q_sp, N_P_sp=N_P_sp,
        Ptiles=Ptiles, Qtiles=Qtiles,
        outer_out_specs=outer_out_specs, outer_red_specs=outer_red_specs,
        outer_q_var=outer_q_var, outer_q_factor=outer_q_factor,
        outer_p_var=outer_p_var, outer_p_factor=outer_p_factor,
        outer_m_var=outer_m_var, outer_m_factor=outer_m_factor,
        outer_c_var=outer_c_var, outer_c_factor=outer_c_factor,
        outer_s_var=outer_s_var, outer_s_factor=outer_s_factor,
        outer_r_var=outer_r_var, outer_r_factor=outer_r_factor,
        inner_loop_specs=inner_loop_specs,
        inner_r_var=inner_r_var, inner_r_factor=inner_r_factor,
        inner_c_var=inner_c_var, inner_c_factor=inner_c_factor,
        C_sa=C_sa, S_sa=S_sa,
        output_ports=output_ports,
        n_out=n_out,
        folding_depth=folding_depth,
        m_out_specs=_m_out_specs, pq_out_specs=_pq_out_specs,
        hoist_weights=hoist_weights,
        hoist_prefix_specs=hoist_prefix_specs,
        hoist_at=hoist_at,
        hoist_tile_elems=hoist_tile_elems,
        hoist_budget_elems=budget,
        hoist_reason=hoist_reason,
        buf_level=buf_level, buf_prefix=buf_prefix,
        buf_M=buf_M, buf_C=buf_C, buf_R=buf_R, buf_S=buf_S,
        buf_p_var=buf_p_var, buf_q_var=buf_q_var,
        buf_p_base=buf_p_base, buf_q_base=buf_q_base,
        buf_c_var=buf_c_var, buf_c_base=buf_c_base,
        buf_P=buf_P, buf_Q=buf_Q, buf_H=buf_H, buf_W=buf_W,
        ff_nest=ff_nest, ff_roles=_roles,
        ff_acc_reset_pos=ff_acc_reset_pos,
        ff_inner_run=(inner_run_start, inner_run_end),
        gb_out_specs=gb_out_specs, gb_out_elems=gb_out_elems,
        acc_extra_specs=acc_extra_specs,
    )
