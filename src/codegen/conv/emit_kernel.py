from __future__ import annotations

import math
from itertools import product as iprod
from typing import List

from mapping_types import MappingInfo
from codegen.conv.dim_spec import _mixed_radix, _scalar_tree
from codegen.conv.port_spec import ConvBankSpec, _emit_headers_and_pragmas, _emit_top_signature
from codegen.conv.ctx import _SACtx, _build_sa_ctx


def _emit_acc_decl(ctx: _SACtx, unroll: bool) -> List[str]:
    spec = ctx.spec
    # Output loops that FF places INSIDE the innermost reduction run become
    # extra accumulator dimensions: each of their iterations produces a distinct
    # output, but all of them must survive the reduction loops enclosing them.
    # ex12_u55c: OutRegister M:2 sits inside WRegister C:4,R:3.
    extra_shape = "".join(f"[{sp[1]}]" for sp in ctx.acc_extra_specs)
    shape_str = extra_shape + "".join(f"[{f}]" for _, f, _ in spec.all_dims)
    if unroll:
        lines = [f"    {c}" for c in spec.loop_var_comments()]
        lines.append(f"    // {spec.N_PE} PE accumulators: accumulator{shape_str}")
        lines.append(f"    DTYPE accumulator{shape_str};")
    else:
        lines = [
            f"    // Accumulator: flat 1D at function scope → GCC SROA → {spec.N_out} scalar regs",
            f"    DTYPE accumulator{extra_shape}[{spec.N_out}];",
        ]
    return lines


def _emit_acc_init(ctx: _SACtx, unroll: bool, indent: str) -> List[str]:
    spec = ctx.spec; lvars = ctx.lvars
    lines = []
    if unroll:
        # Fully unrolled on purpose: every access to `accumulator` must have
        # constant indices, otherwise GCC SRA refuses to scalarize the array
        # and Bambu allocates it in BRAM, serializing all N_PE accumulates
        # through the memory port (observed: 3072-PE kernel -> ~3456 cycles
        # per inner iteration, independent of N_mul). Small N_PE only worked
        # because GCC happened to fully unroll the nounroll loop anyway.
        lines.append(f"{indent}// Zero {spec.N_PE} PE accumulators (fully unrolled so SRA keeps them in registers)")
        cur = indent
        for sp in ctx.acc_extra_specs:
            lines += [f"{cur}#pragma GCC unroll {sp[1]}",
                      f"{cur}for (int {sp[0]} = 0; {sp[0]} < {sp[1]}; ++{sp[0]}) {{"]
            cur += "  "
        for var, (_, fac, _) in zip(lvars, spec.all_dims):
            lines += [f"{cur}#pragma GCC unroll {fac}",
                      f"{cur}for (int {var} = 0; {var} < {fac}; ++{var}) {{"]
            cur += "  "
        _ex = "".join(f"[{sp[0]}]" for sp in ctx.acc_extra_specs)
        lines.append(f"{cur}accumulator{_ex}{''.join(f'[{v}]' for v in lvars)} = 0.0f;")
        for _ in range(len(spec.all_dims) + len(ctx.acc_extra_specs)):
            cur = cur[:-2]; lines.append(f"{cur}}}")
    else:
        # Sequential path. The accumulator must span the same acc_extra loops as
        # the unrolled one: FF places those output loops INSIDE the reduction
        # run, so without their own slots each iteration would overwrite the
        # previous one's partial sums (observed: 21 golden mismatches).
        lines.append(f"{indent}// Zero accumulator (nounroll — non-spatial init)")
        cur = indent
        for sp in ctx.acc_extra_specs:
            lines += [f"{cur}#pragma GCC nounroll",
                      f"{cur}for (int {sp[0]} = 0; {sp[0]} < {sp[1]}; ++{sp[0]}) {{"]
            cur += "  "
        _ex = "".join(f"[{sp[0]}]" for sp in ctx.acc_extra_specs)
        lines += [
            f"{cur}#pragma GCC nounroll",
            f"{cur}for (int accumulator_dim_index = 0; accumulator_dim_index < {spec.N_out}; "
            f"++accumulator_dim_index) accumulator{_ex}[accumulator_dim_index] = 0.0f;",
        ]
        for _ in ctx.acc_extra_specs:
            cur = cur[:-2]; lines.append(f"{cur}}}")
    return lines


def _emit_input_port_switch(port_var: str, input_ports: int, index_expr: str,
                             result_var: str, rhs_template: str, indent: str) -> List[str]:
    lines = [f"{indent}switch({port_var}) {{"]
    for i in range(input_ports):
        lines.append(f"{indent}  case {i}: {result_var} = dram_input_p{i}[{index_expr}]; break;")
    lines.append(f"{indent}  default: {result_var} = 0.0f; break;")
    lines.append(f"{indent}}}")
    return lines


def _emit_weight_port_switch(port_var: str, weight_ports: int, index_expr: str,
                              result_var: str, indent: str) -> List[str]:
    lines = [f"{indent}switch({port_var}) {{"]
    for i in range(weight_ports):
        lines.append(f"{indent}  case {i}: {result_var} = dram_weight_p{i}[{index_expr}]; break;")
    lines.append(f"{indent}  default: {result_var} = 0.0f; break;")
    lines.append(f"{indent}}}")
    return lines


def _weight_addr_exprs(ctx: _SACtx):
    """The four `{ctx.buf_prefix}_weight[M][C][R][S]` subscript expressions, plus the SA lane
    pairs the weight tile is indexed by.

    Single source of truth, shared by the in-place Phase-1 preload inside
    _emit_sa_compute_body and the hoisted preload emitted above the P/Q loops.
    Keeping one derivation matters: if the two ever disagreed the hoisted tile
    would be filled from different addresses than the compute body reads, and
    the golden reference would fail in a way that looks like an RTL bug.

    Every variable referenced here belongs to an M, C, R or S loop -- never P or
    Q -- which is exactly why the preload can be hoisted out of the P/Q loops.
    """
    spec, lvars = ctx.spec, ctx.lvars
    pairs = lambda d: [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm == d]
    c_sa, s_sa, m_sa = pairs('C'), pairs('S'), pairs('M')
    r_sa = pairs('R')
    non_q_pairs = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm != 'Q']

    C_sa_total = math.prod(f for _, f in c_sa) if c_sa else 1
    N_M_sp     = math.prod(f for _, f in m_sa) if m_sa else 1
    S_sa_total = math.prod(f for _, f in s_sa) if s_sa else 1
    R_sa_total = math.prod(f for _, f in r_sa) if r_sa else 1

    c_flat = _mixed_radix(c_sa) if c_sa else "0"
    s_flat = _mixed_radix(s_sa) if s_sa else "0"
    m_flat = _mixed_radix(m_sa) if m_sa else "0"
    r_sa_flat = _mixed_radix(r_sa) if r_sa else "0"

    c_inner = (f"({ctx.inner_c_var} * {C_sa_total} + ({c_flat}))"
               if ctx.inner_c_var else f"({c_flat})")
    c_global_expr = (f"({ctx.outer_c_var} * {ctx.inner_c_factor * C_sa_total} + {c_inner[1:-1]})"
                     if ctx.outer_c_var else c_inner)
    # Tile-local channel for the INPUT scratchpad: a C loop above the buffer
    # picks which channel block is resident, not a position inside it.
    c_local_expr = (f"({ctx.buf_c_var} * {ctx.inner_c_factor * C_sa_total} + {c_inner[1:-1]})"
                    if ctx.buf_c_var else c_inner)
    s_total_expr = (f"({ctx.outer_s_var} * {S_sa_total} + ({s_flat}))"
                    if ctx.outer_s_var else s_flat)
    m_total_expr = (f"({ctx.outer_m_var} * {N_M_sp} + ({m_flat}))"
                    if ctx.outer_m_var else f"({m_flat})")

    inner_r_fac = ctx.inner_r_factor
    parts = []
    if ctx.outer_r_var:
        parts.append(f"{ctx.outer_r_var} * {R_sa_total * inner_r_fac}")
    if r_sa_flat != "0":
        part = f"({r_sa_flat})"
        parts.append(f"{part} * {inner_r_fac}" if inner_r_fac > 1 else part)
    if ctx.inner_r_var:
        parts.append(ctx.inner_r_var)
    r_total_expr = " + ".join(parts) if parts else "0"

    return non_q_pairs, m_total_expr, c_global_expr, r_total_expr, s_total_expr


def _emit_hoisted_weight_preload(ctx: _SACtx, indent: str) -> List[str]:
    """Emit the Phase-1 weight preload ABOVE the P/Q loops.

    The weight scratchpad is indexed by (M,C,R,S) only, so the preload is invariant in the
    P and Q loops. Emitted in place it therefore re-reads every weight once per
    P/Q iteration -- measured 4x to 1000x more PE-register fills than the FF
    mapping calls for, on every CONV experiment.

    Hoisted, the tile must span every value consumed across the reduction and
    inner loops that remain inside it, so it gains one leading dimension per
    such loop (ctx.hoist_prefix_specs). The fill count then drops to exactly
    what FactorFlow predicts -- one fill per (PE, weight).

    Caller contract: emit this AFTER the M-carrying outer loops and BEFORE the
    P/Q loops. ctx.hoist_weights says whether the widened tile fits the device
    budget; when it does not, the in-place preload is used instead.
    """
    non_q_pairs, m_expr, c_expr, r_expr, s_expr = _weight_addr_exprs(ctx)
    prefix = ctx.hoist_prefix_specs
    w_shape = ("".join(f"[{s[1]}]" for s in prefix)
               + "".join(f"[{f}]" for _, f in non_q_pairs))
    w_idx = ("".join(f"[{s[0]}]" for s in prefix)
             + "".join(f"[{v}]" for v, _ in non_q_pairs))

    lines = [
        f"{indent}// ---- Phase 1 (hoisted): preload ALL weights this M-tile needs ----",
        f"{indent}// {ctx.hoist_reason}",
        f"{indent}// Invariant in the P/Q loops below, so filled once here instead",
        f"{indent}// of once per P/Q iteration.",
        f"{indent}DTYPE weight_tile{w_shape};",
    ]
    pre = indent
    for vname, fac, cmt, _dim, _lv in prefix:
        lines += [f"{pre}// {cmt}", f"{pre}#pragma GCC nounroll",
                  f"{pre}for (int {vname} = 0; {vname} < {fac}; ++{vname}) {{"]
        pre += "  "
    for v, f in non_q_pairs:
        lines += [f"{pre}#pragma GCC unroll {f}",
                  f"{pre}for (int {v} = 0; {v} < {f}; ++{v}) {{"]
        pre += "  "
    lines += [
        f"{pre}int global_channel_index = {c_expr};",
        f"{pre}weight_tile{w_idx} = {ctx.buf_prefix}_weight[{m_expr}][global_channel_index][{r_expr}][{s_expr}];",
    ]
    for v, _ in reversed(non_q_pairs):
        pre = pre[:-2]; lines.append(f"{pre}}}  // {v} (hoisted preload)")
    for vname, _f, _c, _d, _lv in reversed(prefix):
        pre = pre[:-2]; lines.append(f"{pre}}}  // {vname} (hoisted preload)")
    lines.append("")
    return lines


def _emit_sa_compute_body(ctx: _SACtx, r_var: str, indent: str,
                          hoisted: bool = False) -> List[str]:
    """Phase 1 (weight preload) + Phase 2a (multiply) + Phase 2b (accumulate).

    When `hoisted` is True the caller has already emitted the weight preload
    above the P/Q loops (see _emit_hoisted_weight_preload), so Phase 1 is
    skipped here and `weight_tile` is addressed with the extra leading
    subscripts of the reduction/inner loops that the hoisted tile spans.
    """
    spec = ctx.spec; lvars = ctx.lvars
    lines = []

    c_sa_pairs  = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm == 'C']
    s_sa_pairs  = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm == 'S']
    m_sa_pairs  = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm == 'M']
    q_sa_pairs  = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm == 'Q']
    non_q_pairs = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm != 'Q']
    # Inputs are indexed by (C, P, Q, S) and never by M, so the input-scratchpad read is
    # invariant across the M lanes -- the exact mirror of weights being
    # Q-invariant. Without an input_tile, each distinct input is re-read once per
    # M lane: N_M_sp-fold redundancy inside the innermost unrolled nest.
    non_m_pairs = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm != 'M']

    C_sa_total = math.prod(f for _, f in c_sa_pairs) if c_sa_pairs else 1
    N_M_sp     = math.prod(f for _, f in m_sa_pairs) if m_sa_pairs else 1
    N_Q_sp     = math.prod(f for _, f in q_sa_pairs) if q_sa_pairs else 1

    c_flat = _mixed_radix(c_sa_pairs) if c_sa_pairs else "0"
    s_flat = _mixed_radix(s_sa_pairs) if s_sa_pairs else "0"
    q_flat = _mixed_radix(q_sa_pairs) if q_sa_pairs else "0"
    m_flat = _mixed_radix(m_sa_pairs) if m_sa_pairs else "0"

    c_inner = (f"({ctx.inner_c_var} * {C_sa_total} + ({c_flat}))"
               if ctx.inner_c_var else f"({c_flat})")
    c_global_expr = (f"({ctx.outer_c_var} * {ctx.inner_c_factor * C_sa_total} + {c_inner[1:-1]})"
                     if ctx.outer_c_var else c_inner)
    # Tile-local channel for the INPUT scratchpad: a C loop above the buffer
    # picks which channel block is resident, not a position inside it.
    c_local_expr = (f"({ctx.buf_c_var} * {ctx.inner_c_factor * C_sa_total} + {c_inner[1:-1]})"
                    if ctx.buf_c_var else c_inner)

    S_sa_total   = math.prod(f for _, f in s_sa_pairs) if s_sa_pairs else 1
    s_total_expr = (f"({ctx.outer_s_var} * {S_sa_total} + ({s_flat}))"
                    if ctx.outer_s_var else s_flat)
    m_total_expr = (f"({ctx.outer_m_var} * {N_M_sp} + ({m_flat}))"
                    if ctx.outer_m_var else f"({m_flat})")

    # When the preload is hoisted above the P/Q loops the tile carries one extra
    # leading dimension per reduction/inner loop that stayed inside it, so reads
    # here must be prefixed with those loop variables.
    hoist_prefix_shape = "".join(f"[{s[1]}]" for s in ctx.hoist_prefix_specs) if hoisted else ""
    hoist_prefix_idx   = "".join(f"[{s[0]}]" for s in ctx.hoist_prefix_specs) if hoisted else ""

    w_shape   = hoist_prefix_shape + "".join(f"[{f}]" for _, f in non_q_pairs)
    w_idx_str = hoist_prefix_idx + "".join(f"[{v}]" for v, _ in non_q_pairs)
    n_w_elems = math.prod(f for _, f in non_q_pairs) if non_q_pairs else 1
    p_shape   = "".join(f"[{f}]" for _, f, _ in spec.all_dims)
    p_idx_str = "".join(f"[{v}]" for v in lvars)

    # r_total_expr: full R index combining outer_r + SA_r + inner_r across all levels
    r_sa_pairs  = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm == 'R']
    R_sa_total  = math.prod(f for _, f in r_sa_pairs) if r_sa_pairs else 1
    r_sa_flat   = _mixed_radix(r_sa_pairs) if r_sa_pairs else "0"
    inner_r_fac = ctx.inner_r_factor
    r_total_parts: list = []
    if ctx.outer_r_var:
        r_total_parts.append(f"{ctx.outer_r_var} * {R_sa_total * inner_r_fac}")
    if r_sa_flat != "0":
        part = f"({r_sa_flat})"
        r_total_parts.append(f"{part} * {inner_r_fac}" if inner_r_fac > 1 else part)
    if ctx.inner_r_var:
        r_total_parts.append(ctx.inner_r_var)
    r_total_expr = " + ".join(r_total_parts) if r_total_parts else "0"

    # ---- Phase 1: preload weights into weight_tile[] from the scratchpad (no Q loop) ----
    if hoisted:
        lines.append(
            f"{indent}// ---- Phase 1 hoisted above the P/Q loops "
            f"(weights are P/Q-invariant); weight_tile{w_shape} declared there ----"
        )
    else:
        lines += [
            f"{indent}// ---- Phase 1: preload weights — {n_w_elems} elems, no Q loop ----",
            f"{indent}// weight_tile{w_shape}: level-indexed, Q absent (weight is Q-independent)",
            f"{indent}DTYPE weight_tile{w_shape};",
        ]
        pre = indent
        for v, f in non_q_pairs:
            lines += [f"{pre}#pragma GCC unroll {f}", f"{pre}for (int {v} = 0; {v} < {f}; ++{v}) {{"]
            pre += "  "
        lines += [
            f"{pre}int global_channel_index = {c_global_expr};",
            f"{pre}weight_tile{w_idx_str} = {ctx.buf_prefix}_weight[{m_total_expr}][global_channel_index][{r_total_expr}][{s_total_expr}];",
        ]
        for v, _ in reversed(non_q_pairs):
            pre = pre[:-2]; lines.append(f"{pre}}}  // {v} (preload)")
    lines.append("")

    # ---- Phase 1b: preload inputs into input_tile[] (no M loop) ----
    # The input scratchpad is indexed by (C, P, Q, S) only, so one read serves all N_M_sp
    # M lanes. Reading it inside the M loop (as Phase 2a used to) costs N_M_sp
    # redundant BRAM reads per distinct input -- 3072 reads per iteration where
    # 384 suffice on ex12_u55c, which measured as ~12.5 reads/cycle and matched
    # that design's 245 cycles/iteration exactly.
    #
    # Symmetric to weight_tile, which already excludes Q for the same reason.
    # Cost is N_PE / N_M_sp elements (384 for ex12_u55c, 42 for eyeriss ex12).
    in_shape   = "".join(f"[{f}]" for _, f in non_m_pairs)
    in_idx_str = "".join(f"[{v}]" for v, _ in non_m_pairs)
    n_in_elems = math.prod(f for _, f in non_m_pairs) if non_m_pairs else 1
    # Tile-local: a loop ABOVE the buffer selects which tile is resident, not a
    # position inside it, so the input scratchpad is indexed with buf_p_var /
    # buf_q_var. Weights and the writeback keep the FULL composites.
    p_row = f"({ctx.buf_p_var} + {r_var})" if ctx.buf_p_var else r_var

    lines += [
        f"{indent}int output_col_base = {ctx.buf_q_var} * {N_Q_sp};" if ctx.buf_q_var else f"{indent}int output_col_base = 0;",
        f"{indent}// ---- Phase 1b: preload inputs — {n_in_elems} elems, no M loop ----",
        f"{indent}// input_tile{in_shape}: M absent (input is M-independent)",
        f"{indent}DTYPE input_tile{in_shape};",
    ]
    pre = indent
    for v, f in non_m_pairs:
        lines += [f"{pre}#pragma GCC unroll {f}", f"{pre}for (int {v} = 0; {v} < {f}; ++{v}) {{"]
        pre += "  "
    lines += [
        f"{pre}int local_channel_index = {c_local_expr};",
        f"{pre}int input_col = output_col_base + {q_flat} + {s_total_expr};",
        f"{pre}input_tile{in_idx_str} = {ctx.buf_prefix}_input[local_channel_index][{p_row}][input_col];",
    ]
    for v, _ in reversed(non_m_pairs):
        pre = pre[:-2]; lines.append(f"{pre}}}  // {v} (input preload)")
    lines.append("")

    # ---- Phase 2a: multiply — N_PE independent products ----
    lines += [
        f"{indent}// ---- Phase 2a: multiply — {spec.N_PE} independent products ----",
        f"{indent}// product{p_shape}: GCC SROA → {spec.N_PE} scalar float regs",
        f"{indent}DTYPE product{p_shape};",
    ]
    p2a = indent
    for v, (dm, f, _) in zip(lvars, spec.all_dims):
        lines += [f"{p2a}#pragma GCC unroll {f}", f"{p2a}for (int {v} = 0; {v} < {f}; ++{v}) {{  // {dm}:{f}"]
        p2a += "  "
    lines += [
        f"{p2a}DTYPE weight_value = weight_tile{w_idx_str};",
        f"{p2a}DTYPE input_value = input_tile{in_idx_str};",
    ]
    lines.append(f"{p2a}product{p_idx_str} = weight_value * input_value;")
    for v, (dm, f, _) in reversed(list(zip(lvars, spec.all_dims))):
        p2a = p2a[:-2]; lines.append(f"{p2a}}}  // {v} ({dm}:{f})")
    lines.append("")

    # ---- Phase 2b: accumulate — N_PE independent, no RAW chain ----
    lines.append(f"{indent}// ---- Phase 2b: accumulate — {spec.N_PE} independent, no RAW chain ----")
    p2b = indent
    for v, (dm, f, _) in zip(lvars, spec.all_dims):
        lines += [f"{p2b}#pragma GCC unroll {f}", f"{p2b}for (int {v} = 0; {v} < {f}; ++{v}) {{"]
        p2b += "  "
    _ex = "".join(f"[{sp[0]}]" for sp in ctx.acc_extra_specs)
    lines.append(f"{p2b}accumulator{_ex}{p_idx_str} += product{p_idx_str};")
    for v, (dm, f, _) in reversed(list(zip(lvars, spec.all_dims))):
        p2b = p2b[:-2]; lines.append(f"{p2b}}}  // {v}")
    lines.append("")

    return lines


def _emit_seq_compute_body(ctx: _SACtx, r_var: str, indent: str) -> List[str]:
    """Sequential compute body: all-nounroll, reads weights/inputs from gb scratchpads."""
    spec = ctx.spec; lvars = ctx.lvars
    lines = []

    out_loop_vars_f = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm in {'M', 'P', 'Q'}]
    bank_expr  = _mixed_radix(out_loop_vars_f)
    m_sa_pairs = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm == 'M']
    q_sa_pairs = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm == 'Q']
    m_flat     = _mixed_radix(m_sa_pairs) if m_sa_pairs else "0"
    q_flat     = _mixed_radix(q_sa_pairs) if q_sa_pairs else "0"
    N_M_sp_seq = math.prod(f for _, f in m_sa_pairs) if m_sa_pairs else 1
    m_total    = (f"({ctx.outer_m_var} * {N_M_sp_seq} + ({m_flat}))"
                  if ctx.outer_m_var else (m_flat if m_flat != "0" else "0"))
    s_seq_expr = f"({ctx.outer_s_var} * {ctx.S_sa} + s)" if ctx.outer_s_var else "s"

    def _c_setup(ind):
        if ctx.outer_c_var or ctx.inner_c_var:
            parts = []
            if ctx.outer_c_var: parts.append(f"{ctx.outer_c_var} * {ctx.inner_c_factor * ctx.C_sa}")
            if ctx.inner_c_var: parts.append(f"{ctx.inner_c_var} * {ctx.C_sa}")
            parts.append("c")
            lines.extend([f"{ind}  int global_channel_index = {' + '.join(parts)};"])
            # tile-local channel for the INPUT scratchpad (see the SA path)
            lparts = []
            if ctx.buf_c_var: lparts.append(f"{ctx.buf_c_var} * {ctx.inner_c_factor * ctx.C_sa}")
            if ctx.inner_c_var: lparts.append(f"{ctx.inner_c_var} * {ctx.C_sa}")
            lparts.append("c")
            lines.extend([f"{ind}  int local_channel_index = {' + '.join(lparts)};"])
        else:
            lines.extend([f"{ind}  int global_channel_index = c;",
                          f"{ind}  int local_channel_index = c;"])
        # tile-local, same reason as the SA path: a loop above the buffer
        # selects WHICH tile is resident, not a position inside it.
        q_rhs = f"{ctx.buf_q_var} * {ctx.N_Q_sp}" if ctx.buf_q_var else "0"
        lines.append(f"{ind}  int output_col_base = {q_rhs};")

    p_row = f"({ctx.buf_p_var} + {r_var})" if ctx.buf_p_var else r_var

    lines += [
        f"{indent}// SARows C:{ctx.C_sa} -- sequential (reduction)",
        f"{indent}#pragma GCC nounroll",
        f"{indent}for (int c = 0; c < {ctx.C_sa}; ++c) {{",
    ]
    _c_setup(indent)
    lines += [
        "",
        f"{indent}  // SARows S:{ctx.S_sa}",
        f"{indent}  #pragma GCC nounroll",
        f"{indent}  for (int s = 0; s < {ctx.S_sa}; ++s) {{",
    ]
    seq = indent + "    "
    for (var, fac), (dim, _, _) in zip(out_loop_vars_f, spec.out_dims):
        lines += [f"{seq}#pragma GCC nounroll",
                  f"{seq}for (int {var} = 0; {var} < {fac}; ++{var}) {{  // {dim}:{fac}"]
        seq += "  "
    lines += [
        f"{seq}DTYPE weight_value = {ctx.buf_prefix}_weight[{m_total}][global_channel_index][{r_var}][{s_seq_expr}];",
        f"{seq}DTYPE input_value = {ctx.buf_prefix}_input[local_channel_index][{p_row}][output_col_base + {q_flat} + {s_seq_expr}];",
        f"{seq}accumulator{''.join(f'[{sp[0]}]' for sp in ctx.acc_extra_specs)}[{bank_expr}] += weight_value * input_value;",
    ]
    for (var, fac), (dim, _, _) in reversed(list(zip(out_loop_vars_f, spec.out_dims))):
        seq = seq[:-2]; lines.append(f"{seq}}}  // {var} ({dim}:{fac})")
    lines += [f"{indent}  }}  // s", f"{indent}}}  // c", ""]
    return lines


def _emit_reduction_tree_block(ctx: _SACtx, indent: str) -> List[str]:
    """Scalar reduction tree: N_PE accumulators → N_out outputs."""
    spec = ctx.spec; lvars = ctx.lvars
    out_vars      = [v for v, (dm, _, _) in zip(lvars, spec.all_dims) if dm in {'M', 'P', 'Q'}]
    red_positions = [i for i, (dm, _, _) in enumerate(spec.all_dims) if dm not in {'M', 'P', 'Q'}]
    out_positions = [i for i, (dm, _, _) in enumerate(spec.all_dims) if dm in {'M', 'P', 'Q'}]
    red_factors   = [spec.all_dims[i][1] for i in red_positions]

    lines = [
        f"{indent}// ---- reduction: {spec.N_PE} acc → {spec.N_out} outputs ({spec.N_red} inputs each) ----",
        f"{indent}DTYPE reduced_output{''.join(f'[{f}]' for _, f, _ in spec.out_dims)};",
    ]
    red = indent
    for var, (dim, fac, _) in zip(out_vars, spec.out_dims):
        lines += [f"{red}#pragma GCC unroll {fac}", f"{red}for (int {var} = 0; {var} < {fac}; ++{var}) {{"]
        red += "  "

    values = []
    for combo in iprod(*[range(f) for f in red_factors]):
        idx = ["?"] * len(spec.all_dims)
        for k, i in enumerate(red_positions): idx[i] = str(combo[k])
        for k, i in enumerate(out_positions): idx[i] = out_vars[k]
        _ex = "".join(f"[{sp[0]}]" for sp in ctx.acc_extra_specs)
        values.append(f"accumulator{_ex}{''.join(f'[{x}]' for x in idx)}")

    stmts, final = _scalar_tree(values)
    for s in stmts:
        lines.append(f"{red}{s}")
    lines.append(f"{red}reduced_output{''.join(f'[{v}]' for v in out_vars)} = {final};")

    for var, (dim, fac, _) in reversed(list(zip(out_vars, spec.out_dims))):
        red = red[:-2]; lines.append(f"{red}}}  // {var} (reduction)")
    lines.append("")
    return lines


def _emit_writeback_block(ctx: _SACtx, unroll: bool, indent: str) -> List[str]:
    """Write reduced/accumulated values to output DRAM ports."""
    spec = ctx.spec; lvars = ctx.lvars
    out_loop_vars_f = [(v, f) for v, (dm, f, _) in zip(lvars, spec.all_dims) if dm in {'M', 'P', 'Q'}]
    cm_expr   = f"{ctx.outer_m_var}" if ctx.outer_m_var else "0"
    cp_expr   = f"{ctx.outer_p_var}" if ctx.outer_p_var else "0"
    cq_expr   = f"{ctx.outer_q_var}" if ctx.outer_q_var else "0"

    factors       = [f for _, f in out_loop_vars_f]
    output_ports  = ctx.output_ports
    folding_depth = ctx.folding_depth

    lines = [
        f"{indent}// OutRegister: write {ctx.n_out} outputs to {output_ports} port(s), folding={folding_depth}",
        f"{indent}int output_filter_tile = {cm_expr};",
        f"{indent}int output_row_tile = {cp_expr};",
        f"{indent}int output_col_tile = {cq_expr};",
        f"{indent}int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;",
    ]

    for combo in iprod(*[range(f) for f in factors]):
        bank = 0
        for i, idx in enumerate(combo):
            stride = 1
            for j in range(i + 1, len(factors)):
                stride *= factors[j]
            bank += idx * stride

        port        = bank % output_ports
        fold_offset = bank // output_ports

        _ex = "".join(f"[{sp[0]}]" for sp in ctx.acc_extra_specs)
        val  = f"reduced_output{''.join(f'[{idx}]' for idx in combo)}" if unroll else f"accumulator{_ex}[{bank}]"
        addr = "output_dram_offset" if folding_depth == 1 \
               else f"output_dram_offset * {folding_depth} + {fold_offset}"

        lines.append(f"{indent}dram_output_p{port}[{addr}] = {val};")

    return lines


def _emit_gb_static_decls(ctx: _SACtx) -> str:
    """Module-scope static arrays for GlobalBuffer scratchpads.

    Declared outside void top_level() so Bambu maps them to internal BRAM rather
    than AXI ports. Level-agnostic: correct whether GlobalBuffer is present in the
    FF hierarchy or not (preload always reads wt_ideal / in_ideal elements from AXI).
    """
    return (
        f"// Internal scratchpads — filled once per top_level call from AXI ports\n"
        f"static DTYPE {ctx.buf_prefix}_weight[{ctx.M}][{ctx.C}][{ctx.R}][{ctx.S}];\n"
        f"static DTYPE {ctx.buf_prefix}_input[{ctx.buf_C}][{ctx.buf_H}][{ctx.buf_W}];"
        + ("\n" + "\n".join(_emit_buf_output_decl(ctx)) if ctx.gb_out_specs else "")
    )


def _emit_weight_gb_preload(ctx: _SACtx, indent: str) -> List[str]:
    """Fill the on-chip weight scratchpad from AXI weight ports — exactly wt_ideal = M*C*R*S reads."""
    ip = ctx.input_ports
    lines = [
        f"{indent}// ---- GlobalBuffer weight preload: wt_ideal = {ctx.M}*{ctx.C}*{ctx.R}*{ctx.S} AXI reads ----",
        f"{indent}for (int _gm = 0; _gm < {ctx.M}; ++_gm) {{",
        f"{indent}  for (int _gc = 0; _gc < {ctx.C}; ++_gc) {{",
        f"{indent}    for (int _gr = 0; _gr < {ctx.R}; ++_gr) {{",
        f"{indent}      for (int _gs = 0; _gs < {ctx.S}; ++_gs) {{",
        f"{indent}        int weight_port_index = _gc % {ip};",
        f"{indent}        int _cb = _gc / {ip};",
        f"{indent}        int _wa = (_gm * (({ctx.C} + {ip} - 1) / {ip}) + _cb) * ({ctx.R} * {ctx.S}) + _gr * {ctx.S} + _gs;",
    ]
    lines += _emit_weight_port_switch("weight_port_index", ip, "_wa",
                                       f"{ctx.buf_prefix}_weight[_gm][_gc][_gr][_gs]", f"{indent}        ")
    lines += [
        f"{indent}      }}",
        f"{indent}    }}",
        f"{indent}  }}",
        f"{indent}}}",
        "",
    ]
    return lines


def _emit_input_gb_preload(ctx: _SACtx, indent: str) -> List[str]:
    """Fill ONE input tile from AXI, using global source addresses.

    Emitted inside the buffer-level loops, so it reloads per tile instead of
    staging the whole tensor once. Size comes from the mapping: everything at or
    below the buffer level, plus the convolution halo (a P tile of n rows with an
    R-tap filter touches n + R - 1 input rows).

    ex12_u55c: [64][58][58] = 215,296 operands -> [64][16][10] = 10,240 (21x).
    Global address = base * tile_extent + local, where `base` is the composite
    over loops ABOVE the buffer -- those pick which tile is resident.
    """
    ip = ctx.input_ports
    p_base = f"({ctx.buf_p_base}) * {ctx.buf_P} + " if ctx.buf_p_base else ""
    c_base = f"({ctx.buf_c_base}) * {ctx.buf_C} + " if ctx.buf_c_base else ""
    q_base = f"({ctx.buf_q_base}) * {ctx.buf_Q} + " if ctx.buf_q_base else ""
    lines = [
        f"{indent}// ---- input tile preload: [{ctx.buf_C}][{ctx.buf_H}][{ctx.buf_W}] "
        f"= {ctx.buf_C * ctx.buf_H * ctx.buf_W} elems (full tensor would be "
        f"{ctx.C * ctx.H * ctx.W}) ----",
        f"{indent}for (int _gc = 0; _gc < {ctx.buf_C}; ++_gc) {{",
        f"{indent}  for (int _gr = 0; _gr < {ctx.buf_H}; ++_gr) {{",
        f"{indent}    for (int _gw = 0; _gw < {ctx.buf_W}; ++_gw) {{",
        f"{indent}      int _sr = {p_base}_gr;   // global input row",
        f"{indent}      int _sw = {q_base}_gw;   // global input col",
        f"{indent}      if (_sr < {ctx.H} && _sw < {ctx.W}) {{",
        f"{indent}        int _sc = {c_base}_gc;   // global channel",
        f"{indent}        int input_port_index = _sc % {ip};",
        f"{indent}        int _cb = _sc / {ip};",
        f"{indent}        int _ia = _cb * ({ctx.H} * {ctx.W}) + _sr * {ctx.W} + _sw;",
    ]
    lines += _emit_input_port_switch("input_port_index", ip, "_ia",
                                      f"{ctx.buf_prefix}_input[_gc][_gr][_gw]", "", f"{indent}        ")
    lines += [
        f"{indent}      }} else {{",
        f"{indent}        {ctx.buf_prefix}_input[_gc][_gr][_gw] = 0.0f;  // halo past the edge",
        f"{indent}      }}",
        f"{indent}    }}",
        f"{indent}  }}",
        f"{indent}}}",
        "",
    ]
    return lines


def _emit_buf_output_decl(ctx: _SACtx) -> List[str]:
    """Module-scope partial-sum buffer, sized from FF's mapping.

    Needed because FactorFlow's loop order places reduction dims OUTSIDE output
    dims. For ex12_u55c the nest is

        DRAM[P:4,Q:7] -> BRAM[S:3,P:14] -> WRegister[C:4,R:3] -> OutRegister[M:2]

    so the reduction over S:3 encloses the P:14 and M:2 output loops: partial
    sums for every output inside it must survive the whole S loop. FF models
    exactly this as buffer-level output traffic
    (BRAM Out_R = Out_W = 602,112 = 200,704 x 3 passes).

    The generator previously sidestepped it by emitting reduction dims innermost
    -- correct, but a different dataflow from the one FF chose.

    Size = (output loops inside the outermost reduction) x (SA output lanes):
    7,168 elements / 28 KB for ex12_u55c, 24 for ex6_u55c.
    """
    if not ctx.gb_out_specs:
        return []
    shape = "".join(f"[{s[1]}]" for s in ctx.gb_out_specs) + \
            "".join(f"[{f}]" for _, f, _ in ctx.spec.out_dims)
    return [
        f"// Partial sums across the outermost reduction loop -- {ctx.gb_out_elems} elems",
        f"// ({ctx.gb_out_elems * 4} B). Required by FF's loop order; see _emit_buf_output_decl.",
        f"static DTYPE {ctx.buf_prefix}_output{shape};",
    ]


def _emit_buf_output_zero(ctx: _SACtx, indent: str) -> List[str]:
    """Zero the partial-sum buffer, just above the outermost reduction loop."""
    if not ctx.gb_out_specs:
        return []
    specs = list(ctx.gb_out_specs)
    out_v = [v for v, (dm, _, _) in zip(ctx.lvars, ctx.spec.all_dims) if dm in {'M', 'P', 'Q'}]
    lines = [f"{indent}// zero partial sums for this output tile"]
    cur = indent
    for vname, fac, _c, _d, _l in specs:
        lines += [f"{cur}#pragma GCC nounroll",
                  f"{cur}for (int z_{vname} = 0; z_{vname} < {fac}; ++z_{vname}) {{"]
        cur += "  "
    for v, (_dm, fac, _l) in zip(out_v, ctx.spec.out_dims):
        lines += [f"{cur}#pragma GCC unroll {fac}",
                  f"{cur}for (int z_{v} = 0; z_{v} < {fac}; ++z_{v}) {{"]
        cur += "  "
    idx = "".join(f"[z_{s[0]}]" for s in specs) + "".join(f"[z_{v}]" for v in out_v)
    lines.append(f"{cur}{ctx.buf_prefix}_output{idx} = 0.0f;")
    for _ in range(len(specs) + len(out_v)):
        cur = cur[:-2]; lines.append(f"{cur}}}")
    lines.append("")
    return lines


def _emit_buf_output_accumulate(ctx: _SACtx, unroll: bool, indent: str) -> List[str]:
    """Accumulate this pass's results into the partial-sum buffer (read-modify-write).

    Sources differ by path: the unrolled SA path has just run its reduction tree
    into `reduced_output`, while the sequential path accumulates straight into a
    flat `accumulator[]` and has no reduction tree at all.

    EMITTED AS A LOOP NEST, not one statement per lane. The flat form cost
    ex12_u55c (4096 PE) 3533 s in Bambu's Frontend::IrLowering against 0.93 s
    for ex5_u55c (2560 PE) -- 3800x for 1.6x the PEs. The difference is that
    ex12_u55c is the first kernel at scale with a partial-sum buffer at all, and
    the flat form wrote 514 distinct constant-subscript accesses into a `static`
    array; lowering those appears to be superlinear. _emit_buf_output_zero above
    already used loops, which is why zeroing the same buffer was never slow.
    The `#pragma GCC unroll` keeps the spatial lanes parallel, exactly as before.
    """
    if not ctx.gb_out_specs:
        return []
    spec = ctx.spec
    out_v = [v for v, (dm, _, _) in zip(ctx.lvars, spec.all_dims) if dm in {'M', 'P', 'Q'}]
    bidx_pre = "".join(f"[{sp[0]}]" for sp in ctx.gb_out_specs)

    lines = [f"{indent}// accumulate this pass into the partial-sum buffer"]
    cur = indent
    for v, (_dm, fac, _l) in zip(out_v, spec.out_dims):
        lines += [f"{cur}#pragma GCC unroll {fac}",
                  f"{cur}for (int a_{v} = 0; a_{v} < {fac}; ++a_{v}) {{"]
        cur += "  "
    cidx = "".join(f"[a_{v}]" for v in out_v)
    if unroll:
        src = f"reduced_output{cidx}"
    else:
        _ex = "".join(f"[{sp[0]}]" for sp in ctx.acc_extra_specs)
        bank = _mixed_radix([(f"a_{v}", f) for v, (_dm, f, _l) in zip(out_v, spec.out_dims)])
        src = f"accumulator{_ex}[{bank}]"
    lines.append(f"{cur}{ctx.buf_prefix}_output{bidx_pre}{cidx} += {src};")
    for _ in out_v:
        cur = cur[:-2]; lines.append(f"{cur}}}")
    lines.append("")
    return lines


def _emit_buf_output_drain(ctx: _SACtx, indent: str) -> List[str]:
    """Write the partial-sum buffer out to the DRAM output ports.

    Emitted after the outermost reduction loop closes -- at which point every
    output in the buffer is final. The buffer's own loops are closed by then, so
    they are re-opened here under their real variable names: the DRAM address is
    built from ctx.outer_m/p/q_var, which are composite expressions referencing
    exactly those variables.
    """
    if not ctx.gb_out_specs:
        return []
    spec = ctx.spec; lvars = ctx.lvars
    out_vars = [v for v, (dm, _, _) in zip(lvars, spec.all_dims) if dm in {'M', 'P', 'Q'}]
    factors  = [f for _, f, _ in spec.out_dims]
    op, fold = ctx.output_ports, ctx.folding_depth

    lines = [f"{indent}// drain partial-sum buffer -> DRAM ({ctx.gb_out_elems} elems)"]
    cur = indent
    for vname, fac, _c, _d, _l in ctx.gb_out_specs:
        lines += [f"{cur}#pragma GCC nounroll",
                  f"{cur}for (int {vname} = 0; {vname} < {fac}; ++{vname}) {{"]
        cur += "  "
    lines += [
        f"{cur}int output_filter_tile = {ctx.outer_m_var or '0'};",
        f"{cur}int output_row_tile = {ctx.outer_p_var or '0'};",
        f"{cur}int output_col_tile = {ctx.outer_q_var or '0'};",
        f"{cur}int output_dram_offset = (output_filter_tile * Ptiles + output_row_tile) * Qtiles + output_col_tile;",
    ]
    bidx_pre = "".join(f"[{s[0]}]" for s in ctx.gb_out_specs)
    # ONE EXPLICIT STORE PER LANE -- deliberately NOT a loop with a runtime
    # `switch` on the port index.
    #
    # A loop form was tried (commit 40c6edf) on the theory that flat
    # constant-subscript stores drove Bambu's frontend blow-up. That was
    # REFUTED: the cause was the accumulator losing SRA scalarisation (2d913b7),
    # and the loop form measured a no-op at the IR level -- GCC unrolls it
    # straight back, 53,920 vs 53,926 GIMPLE statements, identical memory-ref
    # counts.
    #
    # It also broke a real downstream contract. HACC's deploy generator recovers
    # the port -> (m, q_spatial) table by reading these literal assignments
    # (hacc_gen/gen_verify.py::parse_output_port_mapping). With a runtime switch
    # the mapping is no longer in the source and verify.py cannot be generated,
    # so a board run has nothing to check its results against.
    #
    # `_emit_buf_output_accumulate` keeps its loop form -- nothing parses it.
    for combo in iprod(*[range(f) for f in factors]):
        bank = 0
        for i, idx in enumerate(combo):
            stride = 1
            for j in range(i + 1, len(factors)):
                stride *= factors[j]
            bank += idx * stride
        port, fold_off = bank % op, bank // op
        addr = "output_dram_offset" if fold == 1 else f"output_dram_offset * {fold} + {fold_off}"
        val = f"{ctx.buf_prefix}_output{bidx_pre}{''.join(f'[{i}]' for i in combo)}"
        lines.append(f"{cur}dram_output_p{port}[{addr}] = {val};")
    for _ in ctx.gb_out_specs:
        cur = cur[:-2]; lines.append(f"{cur}}}")
    lines.append("")
    return lines

def _emit_top_level_sa(mapping: MappingInfo, bank: ConvBankSpec, unroll: bool = True,
                       axi_cache: dict | None = None,
                       weight_budget_elems: int | None = None) -> str:
    """
    Generalized SA-shaped kernel.
    unroll=True  → SA path: weight preload + multiply + accumulate + reduction tree.
    unroll=False → SEQ path: all-nounroll, inline weight reads, no preload.
    """
    ctx  = _build_sa_ctx(mapping, bank, weight_budget_elems)
    kind = "SA (weight-preload)" if unroll else "seq (all-nounroll)"

    code = [
        _emit_headers_and_pragmas(ctx.input_ports, ctx.input_ports, ctx.output_ports,
                                  ctx.physical_ports, axi_cache),
        _emit_gb_static_decls(ctx),
        _emit_top_signature(ctx.input_ports, ctx.input_ports, ctx.output_ports),
        "{",
    ]
    code += [
        f"    // {kind} Eyeriss CONV — loop structure mirrors FF mapping hierarchy",
        f"    const int M={ctx.M}, P={ctx.P}, Q={ctx.Q}, C={ctx.C}, R={ctx.R}, S={ctx.S};",
        f"    const int H={ctx.H}, W={ctx.W};",
        f"    const int Ptiles={ctx.Ptiles}, Qtiles={ctx.Qtiles};",
        f"    const int input_ports={ctx.input_ports};",
        "",
    ]
    code.extend(_emit_acc_decl(ctx, unroll))
    code.append("")

    indent = "    "
    # Weights: no loop above the buffer carries a weight dim in the mappings we
    # target, so the scratchpad holds the whole tensor and is filled once here.
    code.extend(_emit_weight_gb_preload(ctx, indent))

    # ---- Emit the temporal nest in FACTORFLOW'S LEVEL ORDER ---------------
    # The generator used to emit loops by ROLE (all output dims, then all
    # reduction dims), which is not the order FF chose. FF picks permutations
    # specifically to maximise per-level reuse, and the role-based nest could
    # even split one level's own loops apart (ex12_u55c: bram_0(S:3) landed in
    # the reduction group while bram_1(P:14) landed in the output group).
    #
    # Structure, for ex12_u55c
    #   DRAM[P:4,Q:7] -> BRAM[S:3,P:14] -> WRegister[C:4,R:3] -> OutRegister[M:2]:
    #
    #   for P:4, Q:7                  loops above the outermost reduction
    #     zero <buf>_output           partial sums for this output tile
    #     for S:3, P:14               down to the innermost reduction run
    #       zero accumulator          per-PE; spans OutRegister M:2
    #       for C:4, R:3              the innermost contiguous reduction run
    #         for M:2                 output loops FF places inside it
    #           compute
    #       for M:2                   reduce with M still live
    #         reduction tree -> reduced_output
    #         <buf>_output[...] += reduced_output[...]
    #     drain <buf>_output -> DRAM
    nest = ctx.ff_nest
    reset = ctx.ff_acc_reset_pos
    run_start, run_end = ctx.ff_inner_run
    use_buf = bool(ctx.gb_out_specs)

    # THE HOIST IS NOW DERIVED AGAINST ff_nest, so it is enabled again.
    #
    # It was disabled unconditionally here, with the note "assumes the old
    # role-based nest (M loops outside P/Q loops) ... re-deriving it against
    # ff_nest is separate work". That one line was the binding constraint on the
    # Bambu path: with the preload inside the P/Q loops, `WRegister.W_W`
    # measured 3,136x the mapping's figure, every MAC read its weight from a
    # monolithic BRAM array, and Bambu instantiated 4 multipliers for a 192-PE
    # mapping (against 192 adders, which are fed from SROA'd registers).
    #
    # `ctx.hoist_at` is the ff_nest index of the FIRST P/Q loop, and the tile is
    # widened by the weight-indexing loops at or below it -- so the placement is
    # legal by construction rather than by assumption. When the widened tile
    # does not fit the budget, `ctx.hoist_weights` is False and the in-place
    # preload is used exactly as before.
    hoist = ctx.hoist_weights if unroll else False

    # Which nest loops are currently OPEN. `_open`/`_close` are used by more
    # than one emission phase -- the compute nest and the writeback nest both
    # walk the output loops -- so "i == hoist_at" alone fires in both. In the
    # writeback nest the loops above hoist_at are closed, and the preload then
    # references an out-of-scope variable: `bram_0 undeclared` on ex1/ex3/ex8,
    # which is exactly the mapping class with R at the BUFFER level.
    #
    # Gating on the enclosing loops being open is order-independent, where a
    # one-shot flag would silently depend on the compute nest being emitted
    # first.
    _open_idx: set = set()
    _need_open = [j for j in range(ctx.hoist_at)
                  if nest[j][3] in ("M", "C", "R", "S")]

    def _open(i):
        nonlocal indent
        # The hoisted weight preload goes immediately above the first P/Q loop:
        # after every loop that indexes a weight is fixed, before the loops the
        # preload is invariant in.
        if (hoist and i == ctx.hoist_at
                and all(j in _open_idx for j in _need_open)):
            code.extend(_emit_hoisted_weight_preload(ctx, indent))
        _open_idx.add(i)
        # The input tile preload goes immediately before the FIRST buffer-level
        # loop, whichever emission phase that falls in. It must come after every
        # above-buffer loop (they select which tile is resident and appear in its
        # address expressions) and before the buffer-level loops (it walks the
        # whole tile via its own counters). Keying it off the loop index rather
        # than a phase boundary matters: on eyeriss-conv the buffer starts BELOW
        # the outermost reduction (nest dram_0(Q:2) dram_1(C:4) globalbuffer_0...),
        # and emitting it at the phase boundary referenced dram_1 before it existed.
        if i == _in_at:
            code.extend(_emit_input_gb_preload(ctx, indent))
        v, f, c, _d, _l = nest[i]
        # The accumulator's OWN extra dimensions (extra_pos == acc_extra_specs)
        # must be UNROLLED, not nounrolled. Every access to `accumulator` has to
        # carry compile-time-constant indices; one variable subscript makes GCC
        # SRA refuse to scalarize the whole array, Bambu puts it in BRAM, and
        # all N_PE accumulates serialize through one memory port. That is the
        # trap _emit_acc_init already guards against -- it emits `unroll` for
        # exactly these specs -- but this generic nest opener hardcoded
        # `nounroll` for every level, so the zero-init was scalarized while the
        # compute (`accumulator[outregister_0][...] += ...`) and the reduction
        # tree were not. The array was half in registers and half in memory.
        #
        # It also made ex12_u55c uncompilable. With an unknown offset, GCC's
        # alias oracle says every accumulator access may alias every other, and
        # Bambu's GCC plugin emits one `vuse` per aliasing reaching def for every
        # load (dumpGimple.c, walk_aliased_vdefs with no limit). Measured on the
        # 4096-PE kernel: 101,026,752 vuses and a 4.4 GB IR dump, against 12,532
        # vuses for a healthy kernel. Frontend passes that are quadratic in that
        # fan-out then ran 70x-7000x slower; VirtualAggregateDataFlowAnalysis
        # went from 96 s to >31 h without finishing.
        _pragma = f"#pragma GCC unroll {f}" if i in extra_pos else "#pragma GCC nounroll"
        code.extend([f"{indent}// {c}", f"{indent}{_pragma}",
                     f"{indent}for (int {v} = 0; {v} < {f}; ++{v}) {{"])
        indent += "  "

    def _close(i):
        nonlocal indent
        _open_idx.discard(i)
        indent = indent[:-2]
        code.append(f"{indent}}}  // {nest[i][0]}")

    extra_pos = [i for i in range(run_end + 1, len(nest)) if ctx.ff_roles[i] == 'out']

    # Input tile: load once per resident tile. It must sit AFTER the loops above
    # the buffer (they select which tile) but BEFORE the buffer-level loops (the
    # preload walks the whole tile via its own _gr/_gw counters, so repeating it
    # inside them would reload the same data -- placing it one level too deep on
    # ex12_u55c would cost 12M AXI reads against FF's 237,568).
    _buf_pos = [i for i, sp in enumerate(nest) if sp[4] == ctx.buf_level]
    _in_at = _buf_pos[0] if _buf_pos else len(nest)

    for i in range(reset):
        _open(i)
    if use_buf:
        code.extend(_emit_buf_output_zero(ctx, indent))
    for i in range(reset, run_start):
        _open(i)

    code.extend(_emit_acc_init(ctx, unroll, indent))
    code.append("")

    for i in range(run_start, run_end + 1):
        _open(i)
    for i in extra_pos:
        _open(i)

    if _in_at >= len(nest):
        code.extend(_emit_input_gb_preload(ctx, indent))

    # ---- Temporal R index ------------------------------------------------
    # FactorFlow may place R BELOW the SA (an inner_mem loop, e.g. WRegister
    # R:3) or AT the buffer level (a temporal loop above the SA, e.g.
    # alveo-u55c ex1/ex3/ex8: BRAM -> R:3). Only the inner one was ever wired
    # up: with R at the buffer, the loop was emitted and iterated, but nothing
    # connected it to the filter row, so every pass read row 0 and the kernel
    # computed R x (r=0 term) instead of sum-over-r. Silent, plausible-looking
    # wrong numbers -- 21 golden mismatches on all three shapes.
    #
    # S already had exactly this composition (`s_seq_expr` / `s_total_expr`);
    # R did not. This is the same fusion, applied to R.
    #
    # The composed index is BOTH global and tile-local, because ctx's buf_R
    # guard rejects a mapping that splits R above the buffer -- which is what
    # the two consumers need: the weight subscript wants the global filter row,
    # the input row `buf_p_var + r` wants the tile-local one.
    _r_parts = []
    if ctx.outer_r_var:
        _r_parts.append(f"{ctx.outer_r_var} * {ctx.inner_r_factor}"
                        if ctx.inner_r_factor > 1 else f"{ctx.outer_r_var}")
    if ctx.inner_r_var:
        _r_parts.append(f"{ctx.inner_r_var}")
    if not _r_parts:
        r_var = "filter_row_offset"
        code.append(f"{indent}int filter_row_offset = 0;  // R=1: no R loop at any level")
    elif len(_r_parts) == 1:
        r_var = _r_parts[0]
    else:
        r_var = f"({' + '.join(_r_parts)})"

    code.extend(_emit_sa_compute_body(ctx, r_var, indent, hoisted=hoist) if unroll
                else _emit_seq_compute_body(ctx, r_var, indent))

    for i in reversed(extra_pos):
        _close(i)
    for i in reversed(range(run_start, run_end + 1)):
        _close(i)
    code.append("")

    # Reduce with the inner output loops live again, so each of their iterations
    # reduces its own accumulator slice.
    for i in extra_pos:
        _open(i)
    if unroll:
        code.extend(_emit_reduction_tree_block(ctx, indent))
    if use_buf:
        code.extend(_emit_buf_output_accumulate(ctx, unroll, indent))
    else:
        code.extend(_emit_writeback_block(ctx, unroll, indent))
    for i in reversed(extra_pos):
        _close(i)

    for i in reversed(range(reset, run_start)):
        _close(i)

    if use_buf:
        code.extend(_emit_buf_output_drain(ctx, indent))

    for i in reversed(range(reset)):
        _close(i)

    code += ["}", ""]
    return "\n".join(code)


def _emit_top_level_seq(mapping: MappingInfo, bank: ConvBankSpec,
                        axi_cache: dict | None = None) -> str:
    return _emit_top_level_sa(mapping, bank, unroll=False, axi_cache=axi_cache)
