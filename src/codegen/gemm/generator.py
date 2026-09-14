#!/usr/bin/env python3
"""Eyeriss GEMM code generator: sequential baseline + SA-shaped kernel."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Tuple, Any

from mapping_types import MappingInfo
from harness.gemm_harness import make_gemm_testbench, gemm_tb_param_sizes


# =========================
# Verification helpers
# =========================

def _verify_sa_structure_gemm(bank: "GemmBankSpec", sa_text: str, name: str) -> None:
    acc_match = re.search(r'DTYPE\s+accumulator\[(\d+)\]', sa_text)
    if not acc_match:
        raise ValueError(f"[verify_sa] {name}: 'DTYPE accumulator[N]' not found")
    code_m_sf = int(acc_match.group(1))
    if code_m_sf != bank.m_sf:
        raise ValueError(
            f"[verify_sa] {name}: accumulator size {code_m_sf} != bank.m_sf {bank.m_sf}"
        )
    if 'DTYPE weight_tile[' not in sa_text:
        raise ValueError(f"[verify_sa] {name}: 'DTYPE weight_tile[' not found (Phase 1 missing)")
    print(f"[struct_check] {name} sa: PASS  "
          f"(m_sf={bank.m_sf}, m_sarows={bank.m_sarows}, m_sacols={bank.m_sacols}, k_sa={bank.k_sa})")


def _cpu_golden_check(out_dir: Path, name: str) -> None:
    import subprocess as _sp
    tb = out_dir / "testbench_common.c"
    for variant in ("seq", "sa"):
        src = out_dir / f"top_level_{variant}.c"
        exe = out_dir / f"cpu_{variant}"
        r = _sp.run(
            ["gcc", "-O2", "-o", str(exe), str(src), str(tb), "-lm"],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise RuntimeError(
                f"[cpu_check] {name} {variant}: compile FAILED\n{r.stderr}"
            )
        r = _sp.run([str(exe)], capture_output=True, text=True)
        ok = "SUCCESS" in r.stdout
        print(f"[cpu_check] {name} {variant}: {'PASS' if ok else 'FAIL'}")
        if not ok:
            raise RuntimeError(
                f"[cpu_check] {name} {variant}: golden mismatch\n{r.stdout}"
            )


# =========================
# Public API
# =========================

def generate_experiment(mapping: MappingInfo, config: Dict[str, Any], out_dir: Path) -> None:
    """
    Eyeriss-GEMM generator runner.

    Writes into out_dir:
      - top_level_seq.c
      - top_level_sa.c
      - testbench_common.c
      - compile_bambu.sh
      - run_compare.sh
    """
    arch = (getattr(mapping, "arch", "") or "").lower().strip()
    wl   = (getattr(mapping, "workload", "") or "").upper().strip()
    if arch != "eyeriss" or wl != "GEMM":
        raise ValueError(
            f"[eyeriss_gemm_generator] Expected arch='eyeriss' workload='GEMM', "
            f"got arch={arch!r} workload={wl!r}"
        )

    bank = _infer_gemm_bank_spec(mapping)
    seq_c = _emit_top_level_seq(mapping, bank)
    sa_c  = _emit_top_level_sa(mapping, bank)
    tb_c  = make_gemm_testbench(mapping, bank)
    tb_sizes = gemm_tb_param_sizes(mapping, bank)

    bambu_cfg  = config.get("bambu", {}) or {}
    compile_sh = _emit_compile_bambu_sh(bambu_cfg, tb_sizes)
    compare_sh = _emit_run_compare_sh(bambu_cfg, tb_sizes)

    _write(out_dir / "top_level_seq.c",     seq_c)
    _write(out_dir / "top_level_sa.c",      sa_c)
    _write(out_dir / "testbench_common.c",  tb_c)
    _write(out_dir / "compile_bambu.sh",    compile_sh, make_executable=True)
    _write(out_dir / "run_compare.sh",      compare_sh, make_executable=True)

    for name in ("top_level_seq.c", "top_level_sa.c", "testbench_common.c",
                 "compile_bambu.sh", "run_compare.sh"):
        print(f"Wrote: {out_dir / name}")

    _verify_sa_structure_gemm(bank, sa_c, out_dir.name)
    _cpu_golden_check(out_dir, out_dir.name)


# =========================
# Internal types / helpers
# =========================

@dataclass(frozen=True)
class GemmBankSpec:
    """
    Banked memory layout for Eyeriss GEMM:
      - A[M×K] → 2 weight banks split by k%2
      - B[K×N] → 2 input  banks split by k%2
      - C[M×N] → m_sf output banks split by m%m_sf
    """
    in_banks: int        # 2 (B matrix)
    w_banks: int         # 2 (A matrix)
    m_sf: int            # m_sacols * m_sarows (total M spatial factor)
    m_sacols: int        # M factor at SACols
    m_sarows: int        # M factor at SARows
    k_sa: int            # K factor at SACols (all K unrolled)
    out_banks: int       # = m_sf
    M_tiles: int         # ceil(M / m_sf) — outer M tile count
    N: int               # total N
    K: int               # total K
    k_blks: int          # ceil(K/2) — per-bank K elements
    in_bank_elems: int   # k_blks * N
    w_bank_elems: int    # M * k_blks
    out_bank_elems: int  # M_tiles * N


def _infer_gemm_bank_spec(mapping: MappingInfo) -> GemmBankSpec:
    d = mapping.dims
    M = int(d["M"]); K = int(d["K"]); N = int(d["N"])

    sacols   = mapping.tiling.get("SACols", {}) or {}
    sarows   = mapping.tiling.get("SARows", {}) or {}
    m_sacols = int(sacols.get("M", 1))
    k_sa     = int(sacols.get("K", 1))
    m_sarows = int(sarows.get("M", 1))
    m_sf     = m_sacols * m_sarows

    k_blks         = (K + 1) // 2
    in_bank_elems  = k_blks * N
    w_bank_elems   = M * k_blks
    M_tiles        = (M + m_sf - 1) // m_sf
    out_bank_elems = M_tiles * N

    return GemmBankSpec(
        in_banks=2, w_banks=2,
        m_sf=m_sf, m_sacols=m_sacols, m_sarows=m_sarows,
        k_sa=k_sa, out_banks=m_sf,
        M_tiles=M_tiles, N=N, K=K,
        k_blks=k_blks,
        in_bank_elems=in_bank_elems,
        w_bank_elems=w_bank_elems,
        out_bank_elems=out_bank_elems,
    )


def _top_signature(bank: GemmBankSpec) -> str:
    args = [
        "DTYPE *dram_w_b0", "DTYPE *dram_w_b1",
        "DTYPE *dram_in_b0", "DTYPE *dram_in_b1",
    ]
    for i in range(bank.out_banks):
        args.append(f"DTYPE *dram_out_b{i}")
    return "void top_level(" + ", ".join(args) + ")"


def _headers_and_pragmas(mapping: MappingInfo, bank: GemmBankSpec) -> str:
    d = mapping.dims
    M = int(d["M"]); K = int(d["K"]); N = int(d["N"])
    lines = [
        "#define DTYPE float",
        f"#define M_TOTAL {M}",
        f"#define K_TOTAL {K}",
        f"#define N_TOTAL {N}",
        "",
        "/* AXI pragmas for parallel memory buses */",
        "#pragma HLS interface port = dram_w_b0  mode = m_axi offset = direct bundle = gmem_w0",
        "#pragma HLS interface port = dram_w_b1  mode = m_axi offset = direct bundle = gmem_w1",
        "#pragma HLS interface port = dram_in_b0 mode = m_axi offset = direct bundle = gmem_in0",
        "#pragma HLS interface port = dram_in_b1 mode = m_axi offset = direct bundle = gmem_in1",
    ]
    for i in range(bank.out_banks):
        lines.append(
            f"#pragma HLS interface port = dram_out_b{i}"
            f" mode = m_axi offset = direct bundle = gmem_out{i}"
        )
    lines.append("")
    return "\n".join(lines)


def _out_store_switch(bank_expr: str, out_banks: int,
                      idx_expr: str, val_expr: str, indent: str) -> str:
    s = [f"{indent}switch({bank_expr}) {{"]
    for i in range(out_banks):
        s.append(f"{indent}  case {i}: dram_out_b{i}[{idx_expr}] = {val_expr}; break;")
    s.append(f"{indent}  default: break;")
    s.append(f"{indent}}}")
    return "\n".join(s)


# =========================
# top_level_seq.c
# =========================

def _emit_top_level_seq(mapping: MappingInfo, bank: GemmBankSpec) -> str:
    """Sequential baseline: same loop structure as SA but all-nounroll, no weight preload."""
    return _emit_top_level_sa(mapping, bank, unroll=False)


# =========================
# top_level_sa.c
# =========================

def _emit_top_level_sa(mapping: MappingInfo, bank: GemmBankSpec,
                        unroll: bool = True) -> str:
    from codegen.conv.dim_spec import _classify_levels  # reuse level classifier

    d = mapping.dims
    M = int(d["M"]); K = int(d["K"]); N = int(d["N"])
    m_sf     = bank.m_sf
    m_sacols = bank.m_sacols
    m_sarows = bank.m_sarows
    k_sa     = bank.k_sa
    k_blks   = bank.k_blks
    M_tiles  = bank.M_tiles

    hdr = _headers_and_pragmas(mapping, bank)
    sig = _top_signature(bank)

    outer_mem, _fanout, inner_mem = _classify_levels(mapping)
    tiling = mapping.tiling

    # Collect outer temporal loop specs
    outer_n_vars: list[tuple[str, int]] = []  # (varname, factor) outermost→innermost
    outer_m_var: str | None = None
    outer_k_var: str | None = None
    outer_output_specs: list[tuple[str, int, str]] = []   # M/N outer loops (output coords)
    outer_k_specs:      list[tuple[str, int, str]] = []   # K outer loops (reduction — inside zero/write)
    level_ctr: dict[str, int] = {}

    for lvl in outer_mem:
        lvl_name = lvl.lower().replace(" ", "")
        for dim, fac in (tiling.get(lvl, {}) or {}).items():
            fac = int(fac)
            k = level_ctr.get(lvl_name, 0); level_ctr[lvl_name] = k + 1
            vname = f"{lvl_name}_{k}"
            spec = (vname, fac, f"{lvl}_{k} = {dim}:{fac}")
            if dim == "K":
                outer_k_specs.append(spec)
                outer_k_var = vname
            else:
                outer_output_specs.append(spec)
                if dim == "N": outer_n_vars.append((vname, fac))
                if dim == "M": outer_m_var = vname

    # If M_tiles > 1 and no outer memory level provided M tiling, emit a synthetic loop
    if M_tiles > 1 and outer_m_var is None:
        outer_m_var = "m_tile"
        outer_output_specs.insert(0, ("m_tile", M_tiles, "M tile (synthetic outer loop)"))

    outer_loop_specs = outer_output_specs + outer_k_specs  # kept for closing-brace loop

    # Inner sequential loops (InRegister / WRegister — usually K tiling)
    inner_loop_specs: list[tuple[str, int, str]] = []
    inner_k_var: str | None = None
    inner_level_ctr: dict[str, int] = {}
    for lvl in inner_mem:
        lvl_name = lvl.lower().replace(" ", "")
        for dim, fac in (tiling.get(lvl, {}) or {}).items():
            fac = int(fac)
            ki = inner_level_ctr.get(lvl_name, 0); inner_level_ctr[lvl_name] = ki + 1
            vname = f"{lvl_name}_{ki}"
            inner_loop_specs.append((vname, fac, f"{lvl} → {dim}:{fac}"))
            if dim == "K": inner_k_var = vname

    # N index expression: combine all outer N loop variables with proper strides
    if not outer_n_vars:
        n_global_expr = "0"
    elif len(outer_n_vars) == 1:
        n_global_expr = outer_n_vars[0][0]
    else:
        parts = []
        for i, (vname, _) in enumerate(outer_n_vars):
            stride = 1
            for _, f in outer_n_vars[i + 1:]:
                stride *= f
            parts.append(f"{vname} * {stride}" if stride > 1 else vname)
        n_global_expr = " + ".join(parts)

    kind = "SA (weight-preload)" if unroll else "sequential baseline"
    code = [hdr, sig, "{"]
    code.append(f"    // {kind} Eyeriss GEMM -- loop structure mirrors FF mapping hierarchy")
    code.append(f"    const int M={M}, K={K}, N={N};")
    code.append(f"    const int m_sf={m_sf}, m_sacols={m_sacols}, m_sarows={m_sarows};")
    code.append(f"    const int k_sa={k_sa}, k_blks={k_blks}, M_tiles={M_tiles};")
    code.append("")

    # Flat accumulator at function scope → GCC SROA → m_sf scalar regs
    code.append(f"    // Accumulator: flat 1D at function scope → GCC SROA → {m_sf} scalar regs")
    code.append(f"    DTYPE accumulator[{m_sf}];")
    code.append("")

    indent = "    "

    # Output-coordinate outer loops (M/N dims) — open before zero
    for vname, fac, cmt in outer_output_specs:
        code.append(f"{indent}// {cmt}")
        code.append(f"{indent}#pragma GCC nounroll")
        code.append(f"{indent}for (int {vname} = 0; {vname} < {fac}; ++{vname}) {{")
        indent += "  "

    # Zero accumulator (nounroll — non-spatial init)
    code.append(f"{indent}// Zero accumulator (nounroll — non-spatial init)")
    code.append(f"{indent}#pragma GCC nounroll")
    code.append(f"{indent}for (int accumulator_reset_index = 0; accumulator_reset_index < {m_sf}; ++accumulator_reset_index) accumulator[accumulator_reset_index] = 0.0f;")
    code.append("")

    # Outer K-reduction loops (after zero so acc accumulates across K tiles)
    for vname, fac, cmt in outer_k_specs:
        code.append(f"{indent}// {cmt}")
        code.append(f"{indent}#pragma GCC nounroll")
        code.append(f"{indent}for (int {vname} = 0; {vname} < {fac}; ++{vname}) {{")
        indent += "  "

    # Inner sequential loops — all nounroll
    for vname, fac, cmt in inner_loop_specs:
        code.append(f"{indent}// {cmt} (sequential)")
        code.append(f"{indent}#pragma GCC nounroll")
        code.append(f"{indent}for (int {vname} = 0; {vname} < {fac}; ++{vname}) {{")
        indent += "  "

    def _k_global_expr(kci_var: str) -> str:
        if outer_k_var:
            return f"{outer_k_var} * {k_sa} + {kci_var}"
        elif inner_k_var:
            return f"{inner_k_var} * {k_sa} + {kci_var}"
        else:
            return kci_var

    m_tile_expr  = outer_m_var if outer_m_var else "0"
    p            = "#pragma GCC unroll" if unroll else "#pragma GCC nounroll"

    # SA body loop variable names — follow level-name convention
    sarows_var   = "sarows_0"          # SARows M loop
    sacols_m_var = "sacols_0"          # SACols M loop
    sacols_k_var = "sacols_1"          # SACols K loop
    m_lane_var   = "output_row_lane_index"  # flat M-lane index (sarows_0 * m_sacols + sacols_0)

    if unroll:
        # ---- Phase 1: preload A (weights) into local regs ----
        code.append(f"{indent}// ---- Phase 1: preload A weights for this k-tile ----")
        code.append(f"{indent}// weight_tile[{m_sarows}][{m_sacols}][{k_sa}] → GCC SROA → {m_sarows*m_sacols*k_sa} scalar regs")
        code.append(f"{indent}DTYPE weight_tile[{m_sarows}][{m_sacols}][{k_sa}];")
        code.append(f"{indent}#pragma GCC unroll {m_sarows}")
        code.append(f"{indent}for (int {sarows_var} = 0; {sarows_var} < {m_sarows}; ++{sarows_var}) {{")
        code.append(f"{indent}  #pragma GCC unroll {m_sacols}")
        code.append(f"{indent}  for (int {sacols_m_var} = 0; {sacols_m_var} < {m_sacols}; ++{sacols_m_var}) {{")
        code.append(f"{indent}    int global_m_index = {m_tile_expr} * {m_sf} + {sarows_var} * {m_sacols} + {sacols_m_var};")
        code.append(f"{indent}    #pragma GCC unroll {k_sa}")
        code.append(f"{indent}    for (int {sacols_k_var} = 0; {sacols_k_var} < {k_sa}; ++{sacols_k_var}) {{")
        code.append(f"{indent}      int global_k_index = {_k_global_expr(sacols_k_var)};")
        code.append(f"{indent}      int k_bank_selector = global_k_index & 1;")
        code.append(f"{indent}      int k_block_index  = global_k_index >> 1;")
        code.append(f"{indent}      weight_tile[{sarows_var}][{sacols_m_var}][{sacols_k_var}] = (k_bank_selector==0) ? dram_w_b0[global_m_index * k_blks + k_block_index]")
        code.append(f"{indent}                                                  : dram_w_b1[global_m_index * k_blks + k_block_index];")
        code.append(f"{indent}    }}  // {sacols_k_var}")
        code.append(f"{indent}  }}  // {sacols_m_var}")
        code.append(f"{indent}}}  // {sarows_var}")
        code.append("")
        code.append(f"{indent}// ---- Phase 2: compute using local w_tile + AXI B reads only ----")

    # Compute body (Phase 2 for SA, single-phase for seq)
    code.append(f"{indent}// SARows M:{m_sarows} × SACols M:{m_sacols} × SACols K:{k_sa}")
    code.append(f"{indent}{p} {m_sarows}")
    code.append(f"{indent}for (int {sarows_var} = 0; {sarows_var} < {m_sarows}; ++{sarows_var}) {{")
    code.append(f"{indent}  {p} {m_sacols}")
    code.append(f"{indent}  for (int {sacols_m_var} = 0; {sacols_m_var} < {m_sacols}; ++{sacols_m_var}) {{")
    code.append(f"{indent}    int {m_lane_var} = {sarows_var} * {m_sacols} + {sacols_m_var};")
    if not unroll:
        if outer_m_var:
            code.append(f"{indent}    int global_m_index = {m_tile_expr} * {m_sf} + {m_lane_var};")
        else:
            code.append(f"{indent}    int global_m_index = {m_lane_var};")
    code.append(f"{indent}    {p} {k_sa}")
    code.append(f"{indent}    for (int {sacols_k_var} = 0; {sacols_k_var} < {k_sa}; ++{sacols_k_var}) {{")
    code.append(f"{indent}      int global_k_index = {_k_global_expr(sacols_k_var)};")
    code.append(f"{indent}      int k_bank_selector = global_k_index & 1;")
    code.append(f"{indent}      int k_block_index  = global_k_index >> 1;")
    if unroll:
        code.append(f"{indent}      DTYPE weight_value = weight_tile[{sarows_var}][{sacols_m_var}][{sacols_k_var}];  // local reg — off AXI path")
    else:
        code.append(f"{indent}      DTYPE weight_value = (k_bank_selector==0) ? dram_w_b0[global_m_index * k_blks + k_block_index]")
        code.append(f"{indent}                                                 : dram_w_b1[global_m_index * k_blks + k_block_index];")
    code.append(f"{indent}      DTYPE input_value = (k_bank_selector==0) ? dram_in_b0[k_block_index * N + {n_global_expr}]")
    code.append(f"{indent}                                                : dram_in_b1[k_block_index * N + {n_global_expr}];")
    code.append(f"{indent}      accumulator[{m_lane_var}] += weight_value * input_value;")
    code.append(f"{indent}    }}  // {sacols_k_var}")
    code.append(f"{indent}  }}  // {sacols_m_var}")
    code.append(f"{indent}}}  // {sarows_var}")
    code.append("")

    # Close inner sequential loops
    for vname, _fac, _cmt in reversed(inner_loop_specs):
        indent = indent[:-2]
        code.append(f"{indent}}}  // {vname}")
    code.append("")

    # Close outer K-reduction loops (before write, so full K sum is in acc)
    for vname, _fac, _cmt in reversed(outer_k_specs):
        indent = indent[:-2]
        code.append(f"{indent}}}  // {vname}")
    if outer_k_specs:
        code.append("")

    # Output write: loop over m lanes and write accumulator to banked ports
    out_p = "#pragma GCC unroll" if unroll else "#pragma GCC nounroll"
    code.append(f"{indent}// Write accumulator to banked output ports")
    code.append(f"{indent}{out_p} {m_sf}")
    code.append(f"{indent}for (int {m_lane_var} = 0; {m_lane_var} < {m_sf}; ++{m_lane_var}) {{")
    code.append(f"{indent}  int output_dram_offset = {m_tile_expr} * N + {n_global_expr};")
    code.append(_out_store_switch(m_lane_var, bank.out_banks, "output_dram_offset", f"accumulator[{m_lane_var}]", f"{indent}  "))
    code.append(f"{indent}}}  // {m_lane_var}")

    # Close output-coordinate outer loops
    for vname, _fac, _cmt in reversed(outer_output_specs):
        indent = indent[:-2]
        code.append(f"{indent}}}  // {vname}")

    code.append("}")
    code.append("")
    return "\n".join(code)


# =========================
# Bambu scripts
# =========================

def _extract_float_mul(extra_args: list) -> Tuple[str, list]:
    pat = re.compile(r"^-C=__float_mule8m23b_127nih=(\d+)$")
    val = ""
    other = []
    for a in extra_args:
        m = pat.match(a.strip())
        if m:
            val = m.group(1)
        else:
            other.append(a)
    return val, other


def _emit_compile_bambu_sh(bambu_cfg: Dict[str, Any], tb_sizes: Dict[str, int]) -> str:
    clock    = bambu_cfg.get("clock_period", 5)
    compiler = bambu_cfg.get("compiler", "I386_GCC8")
    opt      = bambu_cfg.get("opt_level", 3)
    v        = bambu_cfg.get("v", 4)
    extra_args = bambu_cfg.get("extra_args", []) or []

    float_mul_default, other_args = _extract_float_mul(extra_args)

    tb_flags = ""
    for name, sz in tb_sizes.items():
        tb_flags += f"  --tb-param-size={name}:{sz} \\\n"

    other_flags = ""
    for a in other_args:
        other_flags += f"  {a} \\\n"

    return f"""#!/bin/bash
set -euo pipefail

# --- Verilator testbench build parallelism -------------------------------
# Bambu hardcodes `make -C ${{obj_dir}} -j 1` for the Verilator build
# (VerilatorWrapper.cpp:227-230). See src/codegen/conv/scripts.py for the full
# rationale; --verilator-parallel is deliberately NOT used because it also adds
# `--threads N` to verilator itself and changes the generated simulator.
# Override per run:  VERILATOR_BUILD_JOBS=16 ./compile_bambu.sh ...
export VERILATOR_BUILD_JOBS="${{VERILATOR_BUILD_JOBS:-$(( ($(nproc 2>/dev/null || echo 8) + 1) / 2 ))}}"

TOP="${{1:-top_level_sa.c}}"
TB="testbench_common.c"
N_MUL_DEFAULT="{float_mul_default}"
N_MUL="${{2:-$N_MUL_DEFAULT}}"

FLOAT_MUL_FLAG=""
if [[ -n "$N_MUL" ]]; then
  FLOAT_MUL_FLAG="-C=__float_mule8m23b_127nih=$N_MUL"
fi

bambu "$TOP" \\
  --top-fname=top_level \\
  --generate-interface=INFER \\
  --compiler={compiler} \\
  --clock-period={clock} \\
  -O{opt} -v{v} \\
  --generate-tb="$TB" \\
{tb_flags}{other_flags}${{FLOAT_MUL_FLAG:+$FLOAT_MUL_FLAG}} \\
  --simulate
"""


def _emit_run_compare_sh(bambu_cfg: Dict[str, Any], tb_sizes: Dict[str, int]) -> str:
    clock    = bambu_cfg.get("clock_period", 5)
    compiler = bambu_cfg.get("compiler", "I386_GCC8")
    opt      = bambu_cfg.get("opt_level", 3)
    v        = bambu_cfg.get("v", 4)
    extra_args = bambu_cfg.get("extra_args", []) or []

    float_mul_default, other_args = _extract_float_mul(extra_args)

    tb_flags = ""
    for name, sz in tb_sizes.items():
        tb_flags += f'      --tb-param-size={name}:{sz} \\\n'

    other_flags = ""
    for a in other_args:
        other_flags += f'      {a} \\\n'

    return f"""#!/bin/bash
set -euo pipefail

SEQ="top_level_seq.c"
SA="top_level_sa.c"
TB="testbench_common.c"

BAMBU_OUT_ROOT="Bambu_outputs"

# Optional first argument: N_MUL overrides -C=__float_mule8m23b_127nih=N
N_MUL_DEFAULT="{float_mul_default}"
N_MUL="${{1:-$N_MUL_DEFAULT}}"

echo
echo "============================================================"
echo "[CPU] correctness for $SEQ"
echo "============================================================"
gcc -O2 -o cpu_seq "$SEQ" "$TB" -lm
./cpu_seq

echo
echo "============================================================"
echo "[CPU] correctness for $SA"
echo "============================================================"
gcc -O2 -o cpu_sa "$SA" "$TB" -lm
./cpu_sa

run_bambu () {{
  local tag="$1"   # seq / sa
  local top="$2"   # top_level_*.c

  local nmul_tag="n${{N_MUL:-1}}"
  local outdir="${{BAMBU_OUT_ROOT}}/${{tag}}/${{nmul_tag}}"
  local log="${{outdir}}/bambu_${{tag}}_${{nmul_tag}}.log"

  local float_mul_flag=""
  if [[ -n "$N_MUL" ]]; then
    float_mul_flag="-C=__float_mule8m23b_127nih=$N_MUL"
  fi

  rm -rf "${{outdir}}"
  mkdir -p "${{outdir}}"

  (
    cd "${{outdir}}"
    bambu "../../../${{top}}" \\
      --top-fname=top_level \\
      --generate-interface=INFER \\
      --compiler={compiler} \\
      --clock-period={clock} \\
      -O{opt} -v{v} \\
      --generate-tb="../../../${{TB}}" \\
{tb_flags}{other_flags}${{float_mul_flag:+${{float_mul_flag}}}} \\
      --simulate
  ) > "${{log}}" 2>&1

  grep -E "Run 1 execution time" -m1 "${{log}}" | awk '{{print $(NF-1)}}'
}}

echo
echo "============================================================"
echo "[BAMBU] cycles (seq)"
echo "============================================================"
SEQ_CYCLES="$(run_bambu "seq" "$SEQ")"
echo "seq cycles: $SEQ_CYCLES"

echo
echo "============================================================"
echo "[BAMBU] cycles (sa)"
echo "============================================================"
SA_CYCLES="$(run_bambu "sa" "$SA")"
echo "sa cycles: $SA_CYCLES"

echo
echo "==================== SUMMARY ===================="
echo "seq cycles: $SEQ_CYCLES"
echo " sa cycles: $SA_CYCLES"
echo "================================================="
echo "Logs:"
echo "  $BAMBU_OUT_ROOT/seq/n${{N_MUL:-1}}/bambu_seq_n${{N_MUL:-1}}.log"
echo "  $BAMBU_OUT_ROOT/sa/n${{N_MUL:-1}}/bambu_sa_n${{N_MUL:-1}}.log"
echo "Bambu outputs:"
echo "  $BAMBU_OUT_ROOT/seq/n${{N_MUL:-1}}"
echo "  $BAMBU_OUT_ROOT/sa/n${{N_MUL:-1}}"
"""


def _write(path: Path, content: str, make_executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if not content.endswith("\n"):
        content += "\n"
    path.write_text(content)
    if make_executable:
        mode = path.stat().st_mode
        path.chmod(mode | 0o111)
