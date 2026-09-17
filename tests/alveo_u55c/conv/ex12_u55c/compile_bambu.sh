#!/bin/bash
set -euo pipefail

# --- Verilator testbench build parallelism -------------------------------
# Bambu hardcodes `make -C ${obj_dir} -j 1` for the Verilator build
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
export VERILATOR_BUILD_JOBS="${VERILATOR_BUILD_JOBS:-$(( ($(nproc 2>/dev/null || echo 8) + 1) / 2 ))}"

TOP="${1:-top_level_sa.c}"
TB="$(dirname "$0")/testbench_common.c"
N_MUL_DEFAULT=""
N_MUL="${2:-$N_MUL_DEFAULT}"
N_ADD_DEFAULT="4096"
N_ADD="${3:-$N_ADD_DEFAULT}"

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
    CONSTRAINTS="${CONSTRAINTS},__float_adde8m23b_127nih=$N_ADD"
  else
    CONSTRAINTS="__float_adde8m23b_127nih=$N_ADD"
  fi
fi
CONSTRAINT_FLAG=""
if [[ -n "$CONSTRAINTS" ]]; then
  CONSTRAINT_FLAG="-C=$CONSTRAINTS"
fi

bambu "$TOP" \
  --top-fname=top_level \
  --generate-interface=INFER \
  --compiler=I386_GCC8 \
  --clock-period=8 \
  --device-name=xcu55c-2Lfsvh2892-VVD \
  -O3 -v4 \
  --generate-tb="$TB" \
  --tb-param-size=dram_input_p0:54272 \
  --tb-param-size=dram_input_p1:54272 \
  --tb-param-size=dram_input_p2:54272 \
  --tb-param-size=dram_input_p3:54272 \
  --tb-param-size=dram_input_p4:54272 \
  --tb-param-size=dram_input_p5:54272 \
  --tb-param-size=dram_input_p6:54272 \
  --tb-param-size=dram_input_p7:54272 \
  --tb-param-size=dram_input_p8:54272 \
  --tb-param-size=dram_input_p9:54272 \
  --tb-param-size=dram_input_p10:54272 \
  --tb-param-size=dram_input_p11:54272 \
  --tb-param-size=dram_input_p12:54272 \
  --tb-param-size=dram_input_p13:54272 \
  --tb-param-size=dram_input_p14:54272 \
  --tb-param-size=dram_input_p15:54272 \
  --tb-param-size=dram_weight_p0:9216 \
  --tb-param-size=dram_weight_p1:9216 \
  --tb-param-size=dram_weight_p2:9216 \
  --tb-param-size=dram_weight_p3:9216 \
  --tb-param-size=dram_weight_p4:9216 \
  --tb-param-size=dram_weight_p5:9216 \
  --tb-param-size=dram_weight_p6:9216 \
  --tb-param-size=dram_weight_p7:9216 \
  --tb-param-size=dram_weight_p8:9216 \
  --tb-param-size=dram_weight_p9:9216 \
  --tb-param-size=dram_weight_p10:9216 \
  --tb-param-size=dram_weight_p11:9216 \
  --tb-param-size=dram_weight_p12:9216 \
  --tb-param-size=dram_weight_p13:9216 \
  --tb-param-size=dram_weight_p14:9216 \
  --tb-param-size=dram_weight_p15:9216 \
  --tb-param-size=dram_output_p0:25600 \
  --tb-param-size=dram_output_p1:25600 \
  --tb-param-size=dram_output_p2:25600 \
  --tb-param-size=dram_output_p3:25600 \
  --tb-param-size=dram_output_p4:25600 \
  --tb-param-size=dram_output_p5:25600 \
  --tb-param-size=dram_output_p6:25600 \
  --tb-param-size=dram_output_p7:25600 \
  --tb-param-size=dram_output_p8:25600 \
  --tb-param-size=dram_output_p9:25600 \
  --tb-param-size=dram_output_p10:25600 \
  --tb-param-size=dram_output_p11:25600 \
  --tb-param-size=dram_output_p12:25600 \
  --tb-param-size=dram_output_p13:25600 \
  --tb-param-size=dram_output_p14:25600 \
  --tb-param-size=dram_output_p15:25600 \
  --tb-param-size=dram_output_p16:25600 \
  --tb-param-size=dram_output_p17:25600 \
  --tb-param-size=dram_output_p18:25600 \
  --tb-param-size=dram_output_p19:25600 \
  --tb-param-size=dram_output_p20:25600 \
  --tb-param-size=dram_output_p21:25600 \
  --tb-param-size=dram_output_p22:25600 \
  --tb-param-size=dram_output_p23:25600 \
  --tb-param-size=dram_output_p24:25600 \
  --tb-param-size=dram_output_p25:25600 \
  --tb-param-size=dram_output_p26:25600 \
  --tb-param-size=dram_output_p27:25600 \
  --tb-param-size=dram_output_p28:25600 \
  --tb-param-size=dram_output_p29:25600 \
  --tb-param-size=dram_output_p30:25600 \
  --tb-param-size=dram_output_p31:25600 \
${CONSTRAINT_FLAG:+$CONSTRAINT_FLAG} \
  --simulate
