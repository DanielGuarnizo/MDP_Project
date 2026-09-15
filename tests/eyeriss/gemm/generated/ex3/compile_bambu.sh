#!/bin/bash
set -euo pipefail

# --- Verilator testbench build parallelism -------------------------------
# Bambu hardcodes `make -C ${obj_dir} -j 1` for the Verilator build
# (VerilatorWrapper.cpp:227-230). See src/codegen/conv/scripts.py for the full
# rationale; --verilator-parallel is deliberately NOT used because it also adds
# `--threads N` to verilator itself and changes the generated simulator.
# Override per run:  VERILATOR_BUILD_JOBS=16 ./compile_bambu.sh ...
export VERILATOR_BUILD_JOBS="${VERILATOR_BUILD_JOBS:-$(( ($(nproc 2>/dev/null || echo 8) + 1) / 2 ))}"

TOP="${1:-top_level_sa.c}"
TB="testbench_common.c"
N_MUL_DEFAULT=""
N_MUL="${2:-$N_MUL_DEFAULT}"

FLOAT_MUL_FLAG=""
if [[ -n "$N_MUL" ]]; then
  FLOAT_MUL_FLAG="-C=__float_mule8m23b_127nih=$N_MUL"
fi

bambu "$TOP" \
  --top-fname=top_level \
  --generate-interface=INFER \
  --compiler=I386_GCC8 \
  --clock-period=5 \
  -O3 -v4 \
  --generate-tb="$TB" \
  --tb-param-size=dram_w_b0:256 \
  --tb-param-size=dram_w_b1:256 \
  --tb-param-size=dram_in_b0:128 \
  --tb-param-size=dram_in_b1:128 \
  --tb-param-size=dram_out_b0:16 \
  --tb-param-size=dram_out_b1:16 \
  --tb-param-size=dram_out_b2:16 \
  --tb-param-size=dram_out_b3:16 \
  --tb-param-size=dram_out_b4:16 \
  --tb-param-size=dram_out_b5:16 \
  --tb-param-size=dram_out_b6:16 \
  --tb-param-size=dram_out_b7:16 \
${FLOAT_MUL_FLAG:+$FLOAT_MUL_FLAG} \
  --simulate
