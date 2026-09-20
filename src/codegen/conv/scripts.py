from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Tuple


def _extract_float_mul(extra_args: list) -> Tuple[str, list]:
    """Split extra_args into (float_mul_val, other_args)."""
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


def _emit_compile_bambu_sh(bambu_cfg: Dict[str, Any], tb_sizes: Dict[str, int], n_pe: int = 0) -> str:
    """
    ./compile_bambu.sh [top_file.c [N_MUL [N_ADD]]]
    Defaults to top_level_sa.c; N_MUL/N_ADD override float-op counts.
    """
    clock = bambu_cfg.get("clock_period", 5)
    compiler = bambu_cfg.get("compiler", "I386_GCC8")
    opt = bambu_cfg.get("opt_level", 3)
    v = bambu_cfg.get("v", 4)
    extra_args = bambu_cfg.get("extra_args", []) or []
    device_name = (bambu_cfg.get("device") or {}).get("name", None)

    # --- Memory ports per on-chip array (Bambu --channels-number) -----------
    # THE lever on compute parallelism. Bambu gives every internal array
    # `channels_number` ports (allocation.cpp:2861,2904,2925); the scheduler can
    # then issue that many loads per cycle, and the module binder allocates one
    # FU per concurrently-live operation. With the default of 2 the multiplies
    # serialise behind operand fetch and collapse onto a handful of units.
    #
    # Measured on ex6_u55c (N_PE=96, 1,728 MACs), N_mul=96:
    #     channels  2 ->  21 multipliers, 1313 cycles
    #     channels  4 ->  32 multipliers, 1181 cycles
    #     channels  8 ->  64 multipliers, 1121 cycles
    #     channels 16 ->  96 multipliers, 1100 cycles   <- saturates at N_PE
    #     channels 32 ->  96 multipliers, 1081 cycles
    # Multipliers rise ~1:1 with ports until they equal N_PE, then stop -- the
    # design runs out of parallel work, not ports.
    #
    # Left UNSET by default (Bambu then uses 2). Raising it multiplies BRAM
    # ports and area, and board routing already fails at 17% LUT, so this is an
    # explicit per-experiment opt-in via config.json -> bambu.channels_number
    # until the routing budget is settled.
    channels_number = bambu_cfg.get("channels_number")
    channels_flag = ""
    if channels_number:
        channels_flag = f"  --channels-number={int(channels_number)} \\\n"

    # --- Range analysis (Bambu --range-analysis-mode) ---------------------
    # Bambu's RangeAnalysis narrows operator bitwidths. On a softfloat SA kernel
    # it has almost nothing to narrow -- the datapath is __float_mule8m23b /
    # __float_adde8m23b -- but it re-runs after every BitValue round and
    # dominates the frontend once the accumulator scalarises into thousands of
    # SSA values.
    #
    # Measured on ex1_u55c (192 PE, accumulator fix in place), same mapping,
    # same N_mul, only this flag differing:
    #     default   1240 cycles, area 428,696, frontend 170.6 s
    #     skip      1240 cycles, area 428,596, frontend  19.0 s
    # Identical cycles, area within 0.02%, frontend 9x faster. On the 4096-PE
    # ex12_u55c the default was projecting ~8-10 h in RangeAnalysis alone
    # (~1,380 s x 27 passes).
    #
    # `skip` makes RangeAnalysis::HasToBeExecuted() and ::Exec() return early
    # (Range_Analysis.cpp:6766,6793) in release builds too -- a supported mode,
    # not a debug-only one.
    #
    # Left UNSET by default: it is an optimisation Bambu runs for a reason and
    # the measurement above is one workload. Opt in per experiment via
    # config.json -> bambu.range_analysis_mode (e.g. "skip", or "noESSA").
    range_analysis_mode = bambu_cfg.get("range_analysis_mode")
    range_flag = ""
    if range_analysis_mode:
        range_flag = f"  --range-analysis-mode={range_analysis_mode} \\\n"

    float_mul_default, other_args = _extract_float_mul(extra_args)
    n_pe_str = str(n_pe) if n_pe else ""

    tb_flags = ""
    for name, sz in tb_sizes.items():
        tb_flags += f"  --tb-param-size={name}:{sz} \\\n"

    other_flags = ""
    for a in other_args:
        other_flags += f"  {a} \\\n"

    device_flag = f"  --device-name={device_name} \\\n" if device_name else ""

    return f"""#!/bin/bash
set -euo pipefail

# --- Verilator testbench build parallelism -------------------------------
# Bambu hardcodes `make -C ${{obj_dir}} -j 1` for the Verilator build
# (PandA-bambu/src/wrapper/simulation/verilator/VerilatorWrapper.cpp:227-230 --
# nThreadsMake is 1 unless --verilator-parallel is passed). A large SA kernel
# makes Verilator emit ~1700 .cpp files / ~2 GB of C++, and at the measured
# ~1 file/min that single-threaded build takes >26 h on an 80-core node.
#
# --verilator-parallel=N would fix the -j but is COUPLED: it also adds
# `--threads N` to verilator itself, changing the generated simulator. We want
# only the build parallelised, so the knob is exported here instead and picked
# up by the `make` shim at panda-install/bin/make (or by a patched bambu).
#
# Override per run:  VERILATOR_BUILD_JOBS=16 ./compile_bambu.sh ...
# Set to 1 to restore stock single-threaded behaviour.
export VERILATOR_BUILD_JOBS="${{VERILATOR_BUILD_JOBS:-$(( ($(nproc 2>/dev/null || echo 8) + 1) / 2 ))}}"

TOP="${{1:-top_level_sa.c}}"
TB="$(dirname "$0")/testbench_common.c"
N_MUL_DEFAULT="{float_mul_default}"
N_MUL="${{2:-$N_MUL_DEFAULT}}"
N_ADD_DEFAULT="{n_pe_str}"
N_ADD="${{3:-$N_ADD_DEFAULT}}"

# --- Bambu function resource constraints (-C) ----------------------------
# CRITICAL: -C must be ONE flag with a COMMA-SEPARATED list. Bambu's option
# handler calls setOption (PandA-bambu/src/BambuParameter.cpp:1229-1239), which
# OVERWRITES rather than appends -- so passing
#     -C=__float_mule8m23b_127nih=N  -C=__float_adde8m23b_127nih=M
# as two flags silently discards the FIRST one. Every run of this project did
# that, so only the ADDER was ever constrained; the multiplier was left
# unconstrained and therefore eligible for function proxying and aggressive
# sharing (fun_dominator_allocation.cpp:373-376). Measured consequence on
# ex12_u55c: 1536 adder instances vs 67 multiplier instances for a mapping that
# claims 3072 PEs.
#
# Verify after every run -- this must print ONE LINE PER FUNCTION:
#     grep "Constraining function" <bambu log>
CONSTRAINTS=""
if [[ -n "$N_MUL" ]]; then
  CONSTRAINTS="__float_mule8m23b_127nih=$N_MUL"
fi
if [[ -n "$N_ADD" ]]; then
  if [[ -n "$CONSTRAINTS" ]]; then
    CONSTRAINTS="${{CONSTRAINTS}},__float_adde8m23b_127nih=$N_ADD"
  else
    CONSTRAINTS="__float_adde8m23b_127nih=$N_ADD"
  fi
fi
CONSTRAINT_FLAG=""
if [[ -n "$CONSTRAINTS" ]]; then
  CONSTRAINT_FLAG="-C=$CONSTRAINTS"
fi

bambu "$TOP" \\
  --top-fname=top_level \\
  --generate-interface=INFER \\
  --compiler={compiler} \\
  --clock-period={clock} \\
{device_flag}  -O{opt} -v{v} \\
  --generate-tb="$TB" \\
{tb_flags}{channels_flag}{range_flag}{other_flags}${{CONSTRAINT_FLAG:+$CONSTRAINT_FLAG}} \\
  --simulate
"""


def _emit_run_compare_sh(bambu_cfg: Dict[str, Any], tb_sizes: Dict[str, int]) -> str:
    """
    One-command runner:
      - CPU correctness for seq + sa
      - Bambu cosim for seq + sa
      - prints only cycle counts
      - stores all bambu-generated files under Bambu_outputs/{seq,sa}
    """
    clock    = bambu_cfg.get("clock_period", 5)
    compiler = bambu_cfg.get("compiler", "I386_GCC8")
    opt      = bambu_cfg.get("opt_level", 3)
    v        = bambu_cfg.get("v", 4)
    extra_args = bambu_cfg.get("extra_args", []) or []
    device_name = (bambu_cfg.get("device") or {}).get("name", None)

    float_mul_default, other_args = _extract_float_mul(extra_args)

    tb_flags = ""
    for name, sz in tb_sizes.items():
        tb_flags += f'      --tb-param-size={name}:{sz} \\\n'

    other_flags = ""
    for a in other_args:
        other_flags += f'      {a} \\\n'

    device_flag = f'      --device-name={device_name} \\\n' if device_name else ""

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

  # NOTE: exactly ONE -C flag. Bambu's handler overwrites rather than appends
  # (BambuParameter.cpp:1229-1239), so a second -C would silently discard this
  # one. To constrain more functions, extend this into a comma-separated list
  # ("-C=fnA=N,fnB=M") -- never add a second flag. See _emit_compile_bambu_sh.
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
{device_flag}      -O{opt} -v{v} \\
      --generate-tb="../../../${{TB}}" \\
{tb_flags}{other_flags}${{float_mul_flag:+${{float_mul_flag}}}} \\
      --simulate
  ) > "${{log}}" 2>&1

  # Extract cycles from the log inside outdir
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
