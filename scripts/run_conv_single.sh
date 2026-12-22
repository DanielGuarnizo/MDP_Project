#!/bin/bash
# run_conv_single.sh
# Sweep N_mul for CONV SA experiments using each experiment's
# compile_bambu.sh (SA only — seq is not run).
#
# Usage:
#   cd /workspace
#   bash scripts/run_conv_single.sh [ex1 ex2 ...]   # optional: limit to specific experiments
#
#   # Override which experiment directory to search and/or the N_mul sweep:
#   CONV_DIR=/abs/path/to/conv/dir N_MUL_LIST="4 168" bash scripts/run_conv_single.sh ex12
#
#   # Verilator testbench build parallelism (default: nproc/2; 1 = stock bambu):
#   VERILATOR_BUILD_JOBS=32 bash scripts/run_conv_single.sh ex12
#
# Output layout: <experiment>/Bambu_outputs/sa/<clock>ns/n<N_mul>/
# (clock period is read straight from each experiment's own compile_bambu.sh,
# so runs at different clock periods never collide or get mixed up.)
#
# Resume-safe: skips N_mul runs whose log already contains "Run 1 execution time".

set -uo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

# Default search directory for experiments; override with the CONV_DIR env var.
# U55C only. The default used to be experiments/eyeriss/conv, which was
# deleted on 2026-10-18 along with the rest of the non-U55C material.
CONV_DIR="${CONV_DIR:-$REPO_ROOT/tests/alveo_u55c/conv}"

# Verilator testbench build parallelism. Bambu hardcodes `make -j 1` for that
# build; on a large SA kernel (~1700 generated .cpp) it is a >26 h single-core
# compile. Exported so every experiment in the sweep inherits it. Set to 1 for
# stock behaviour. See compile_bambu.sh for the full rationale.
export VERILATOR_BUILD_JOBS="${VERILATOR_BUILD_JOBS:-$(( ($(nproc 2>/dev/null || echo 8) + 1) / 2 ))}"

# N_mul sweep per experiment (powers of 2 from 1 to U, plus U if not power of 2).
# Override for a specific invocation with the N_MUL_LIST env var (applies to
# every experiment named on the command line).
declare -A SWEEP
SWEEP[ex11]="1 2 4 8 16 32 64 128 168"   # U=96
SWEEP[ex12]="1 2 4 8 16 32 64 128 168"
SWEEP[ex1]="1 2 4 8 16 32 64 96"
SWEEP[ex6_5ns]="96"
SWEEP[ex12_u55c]="1 168"

# If experiments passed as args, use those; else run all
EXPERIMENTS=("${@:-ex12}")
if [[ ${#EXPERIMENTS[@]} -eq 1 && "${EXPERIMENTS[0]}" == *" "* ]]; then
  read -ra EXPERIMENTS <<< "${EXPERIMENTS[0]}"
fi

if [[ -n "${N_MUL_LIST:-}" ]]; then
  for EX in "${EXPERIMENTS[@]}"; do
    SWEEP[$EX]="$N_MUL_LIST"
  done
fi

extract_cycles () {
  local log="$1"
  grep -m1 "Run 1 execution time" "$log" 2>/dev/null | awk '{print $(NF-1)}'
}

# Read the clock period straight from the experiment's own compile_bambu.sh
# (this is the value actually passed to bambu, so it can never drift out of
# sync with config.json/what really ran).
get_clock_ns () {
  local exp_dir="$1"
  local val
  val="$(grep -oE -- '--clock-period=[0-9.]+' "$exp_dir/compile_bambu.sh" 2>/dev/null | head -1 | cut -d= -f2)"
  echo "${val:-unknown}ns"
}

TOTAL_START=$SECONDS
declare -A RESULTS

for EX in "${EXPERIMENTS[@]}"; do
  EXP_DIR="$CONV_DIR/$EX"

  if [[ ! -f "$EXP_DIR/compile_bambu.sh" ]]; then
    echo "[warn] $EXP_DIR/compile_bambu.sh not found — regenerate code first"
    continue
  fi

  CLOCK="$(get_clock_ns "$EXP_DIR")"

  echo ""
  echo "════════════════════════════════════════════════════════"
  echo "  $EX  (clock=${CLOCK})  →  ${SWEEP[$EX]:-}"
  echo "════════════════════════════════════════════════════════"

  for N_MUL in ${SWEEP[$EX]:-}; do
    LOG="$EXP_DIR/Bambu_outputs/sa/${CLOCK}/n${N_MUL}/bambu_sa_n${N_MUL}.log"

    # Resume: skip if already done
    if [[ -f "$LOG" ]] && grep -q "Run 1 execution time" "$LOG"; then
      echo "    N_mul=${N_MUL}: already done → $(extract_cycles "$LOG") cycles  [skip]"
      RESULTS["${EX}:${N_MUL}"]="$(extract_cycles "$LOG")"
      continue
    fi

    printf "    N_mul=%-4s running ... " "$N_MUL"
    t_start=$SECONDS

    # SA-only: set up outdir, run compile_bambu.sh from inside it
    outdir="${EXP_DIR}/Bambu_outputs/sa/${CLOCK}/n${N_MUL}"
    rm -rf "${outdir}"
    mkdir -p "${outdir}"
    (cd "${outdir}" && bash "${EXP_DIR}/compile_bambu.sh" "${EXP_DIR}/top_level_sa.c" "$N_MUL" "$N_MUL") \
      > "${LOG}" 2>&1
    rc=$?
    elapsed=$(( SECONDS - t_start ))

    if [[ -f "$LOG" ]] && grep -q "Run 1 execution time" "$LOG"; then
      cycles="$(extract_cycles "$LOG")"
      echo "${cycles} cycles  (${elapsed}s)"
      RESULTS["${EX}:${N_MUL}"]="$cycles"
    else
      echo "FAILED (rc=$rc, ${elapsed}s) → see $LOG"
      RESULTS["${EX}:${N_MUL}"]="FAILED"
    fi
  done
done

# ── Summary ──
echo ""
echo "════════════════════════════════════════════════════════"
echo "  SUMMARY — SA cycles"
echo "════════════════════════════════════════════════════════"
printf "%-6s" "N_mul"
for EX in "${EXPERIMENTS[@]}"; do printf "  %-12s" "$EX"; done
echo ""
printf "%-6s" "------"
for EX in "${EXPERIMENTS[@]}"; do printf "  %-12s" "------------"; done
echo ""

for N_MUL in ${SWEEP[$EX]:-}; do
  row=""; any=0
  for EX in "${EXPERIMENTS[@]}"; do
    if [[ " ${SWEEP[$EX]:-} " == *" ${N_MUL} "* ]]; then
      row+="  $(printf '%-12s' "${RESULTS[${EX}:${N_MUL}]:-}")"
      any=1
    else
      row+="  $(printf '%-12s' '-')"
    fi
  done
  [[ $any -eq 1 ]] && printf "%-6s%s\n" "$N_MUL" "$row"
done

echo ""
echo "Total elapsed: $(( SECONDS - TOTAL_START ))s"
