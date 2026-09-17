#!/bin/bash
set -euo pipefail

SEQ="top_level_seq.c"
SA="top_level_sa.c"
TB="testbench_common.c"

BAMBU_OUT_ROOT="Bambu_outputs"

# Optional first argument: N_MUL overrides -C=__float_mule8m23b_127nih=N
N_MUL_DEFAULT=""
N_MUL="${1:-$N_MUL_DEFAULT}"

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

run_bambu () {
  local tag="$1"   # seq / sa
  local top="$2"   # top_level_*.c

  local nmul_tag="n${N_MUL:-1}"
  local outdir="${BAMBU_OUT_ROOT}/${tag}/${nmul_tag}"
  local log="${outdir}/bambu_${tag}_${nmul_tag}.log"

  # NOTE: exactly ONE -C flag. Bambu's handler overwrites rather than appends
  # (BambuParameter.cpp:1229-1239), so a second -C would silently discard this
  # one. To constrain more functions, extend this into a comma-separated list
  # ("-C=fnA=N,fnB=M") -- never add a second flag. See _emit_compile_bambu_sh.
  local float_mul_flag=""
  if [[ -n "$N_MUL" ]]; then
    float_mul_flag="-C=__float_mule8m23b_127nih=$N_MUL"
  fi

  rm -rf "${outdir}"
  mkdir -p "${outdir}"

  (
    cd "${outdir}"
    bambu "../../../${top}" \
      --top-fname=top_level \
      --generate-interface=INFER \
      --compiler=I386_GCC8 \
      --clock-period=8 \
      --device-name=xcu55c-2Lfsvh2892-VVD \
      -O3 -v4 \
      --generate-tb="../../../${TB}" \
      --tb-param-size=dram_input_p0:431104 \
      --tb-param-size=dram_input_p1:431104 \
      --tb-param-size=dram_weight_p0:73728 \
      --tb-param-size=dram_weight_p1:73728 \
      --tb-param-size=dram_output_p0:28672 \
      --tb-param-size=dram_output_p1:28672 \
      --tb-param-size=dram_output_p2:28672 \
      --tb-param-size=dram_output_p3:28672 \
      --tb-param-size=dram_output_p4:28672 \
      --tb-param-size=dram_output_p5:28672 \
      --tb-param-size=dram_output_p6:28672 \
      --tb-param-size=dram_output_p7:28672 \
      --tb-param-size=dram_output_p8:28672 \
      --tb-param-size=dram_output_p9:28672 \
      --tb-param-size=dram_output_p10:28672 \
      --tb-param-size=dram_output_p11:28672 \
      --tb-param-size=dram_output_p12:28672 \
      --tb-param-size=dram_output_p13:28672 \
      --tb-param-size=dram_output_p14:28672 \
      --tb-param-size=dram_output_p15:28672 \
      --tb-param-size=dram_output_p16:28672 \
      --tb-param-size=dram_output_p17:28672 \
      --tb-param-size=dram_output_p18:28672 \
      --tb-param-size=dram_output_p19:28672 \
      --tb-param-size=dram_output_p20:28672 \
      --tb-param-size=dram_output_p21:28672 \
      --tb-param-size=dram_output_p22:28672 \
      --tb-param-size=dram_output_p23:28672 \
      --tb-param-size=dram_output_p24:28672 \
      --tb-param-size=dram_output_p25:28672 \
      --tb-param-size=dram_output_p26:28672 \
      --tb-param-size=dram_output_p27:28672 \
${float_mul_flag:+${float_mul_flag}} \
      --simulate
  ) > "${log}" 2>&1

  # Extract cycles from the log inside outdir
  grep -E "Run 1 execution time" -m1 "${log}" | awk '{print $(NF-1)}'
}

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
echo "  $BAMBU_OUT_ROOT/seq/n${N_MUL:-1}/bambu_seq_n${N_MUL:-1}.log"
echo "  $BAMBU_OUT_ROOT/sa/n${N_MUL:-1}/bambu_sa_n${N_MUL:-1}.log"
echo "Bambu outputs:"
echo "  $BAMBU_OUT_ROOT/seq/n${N_MUL:-1}"
echo "  $BAMBU_OUT_ROOT/sa/n${N_MUL:-1}"
