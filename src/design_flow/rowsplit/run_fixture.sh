#!/bin/bash
# run_fixture.sh <stage-2 dir> [latency]                  (legacy form: <dir> M C P Q R S [latency])
# The composed fixture of a stage-2 output: Bambu (the release the record names, bambu_target.py; the flow's is 2024.10) on
# every module stage 2 recorded (stage2.json "modules", its own flags, no simulation), the
# assembly from the recorded topology, fifo_nozero where the FIFO still has the zero-on-empty
# mux, and the whole kernel against the bit-exact golden in Verilator
# (/scratch/dguarnizo/ffsim64/vl/build_run.sh, make -j $JOBS) or, with SIM=xsim, in xsim.
# Writes <dir>/fixture/RESULT.txt (and axi.txt: per-bundle AR handshakes, beats asked, R beats); the Verilator count is xsim's minus 1 (to_vl.py).
# Env: SIM=verilator|xsim (default verilator), JOBS (default 8), LATENCY overrides the argument.
# (no set -u: Vivado's settings64.sh reads unset variables)
D=$(readlink -f ${1:?stage-2 dir})
if [ $# -ge 7 ]; then LEGACY="--M $2 --C $3 --P $4 --Q $5 --R $6 --S $7"; LAT=${8:-40}; else LEGACY=""; LAT=${2:-40}; fi
LAT=${LATENCY:-$LAT}; SIM=${SIM:-verilator}; JOBS=${JOBS:-8}
HERE=$(dirname $(readlink -f $0)); PY=/home/dguarnizo/workspace/MDP_Project/.venv/bin/python
# the release the record was generated for (bambu_target.record_release; BAMBU_RELEASE overrides)
read RELEASE SETTINGS DEVICE <<< "$($PY $HERE/bambu_target.py env $D/stage2.json)"
[ -n "$DEVICE" ] || { echo "no Bambu release for $D/stage2.json"; exit 1; }
F=$D/fixture; rm -rf $F; mkdir -p $F
MODS=$($PY -c "import json; r = json.load(open('$D/stage2.json')); print(' '.join(r.get('modules') or r['bambu']))")
echo "modules: $MODS  (Bambu $RELEASE: $SETTINGS, $DEVICE)" > $F/hls.txt
for m in $MODS; do
  # REUSE_HLS=1: keep a module whose Bambu run succeeded on its current conv.c (stage3_hls.sh)
  if [ "$REUSE_HLS" = 1 ] && grep -q "HLS_EXIT=0" $D/v_$m/hls.log 2>/dev/null && [ $D/v_$m/top_level.v -nt $D/v_$m/conv.c ]; then
    echo "  $m: reused" >> $F/hls.txt; continue; fi
  FL=$($PY $HERE/bambu_target.py flags $D/stage2.json $m)   # the device of $RELEASE
  (source $SETTINGS; cd $D/v_$m && /usr/bin/time -f "HLS_SECONDS=%e" timeout 7200 nice -n 10 $FL > hls.log 2>&1
   echo "HLS_EXIT=$?" >> hls.log) &
done; wait
for m in $MODS; do
  echo "  $m: $(grep -o 'HLS_EXIT=[0-9]*' $D/v_$m/hls.log) $(grep -o 'HLS_SECONDS=[0-9.]*' $D/v_$m/hls.log)" >> $F/hls.txt
  grep -q "HLS_EXIT=0" $D/v_$m/hls.log && [ -s $D/v_$m/top_level.v ] || { echo "HLS_FAIL $m" > $F/RESULT.txt; exit 1; }
done
# the post-HLS passes stage 2 recorded (stage2.json "post_hls"; POST_HLS_COALESCE for an experiment), before the assembly
bash $HERE/post_hls.sh $D >> $F/hls.txt 2>&1 || { echo POST_HLS_FAIL > $F/RESULT.txt; exit 1; }
bash /scratch/dguarnizo/polar/assemble_rowsplit.sh $D > $F/assemble.log 2>&1 || { echo ASSEMBLE_FAIL > $F/RESULT.txt; exit 1; }
# the one-line AXI cache's undriven index / zero-width tag address (cache_index_fix.py, as mk_deploy.sh)
python3 $HERE/cache_index_fix.py $D/verilog1/top_level.v $D/verilog1/top_level.v >> $F/assemble.log 2>&1 \
  || { echo CACHE_INDEX_FIX_FAIL > $F/RESULT.txt; exit 1; }
$PY $HERE/fixture.py $D $F/sim --verilog1 $D/verilog1 $LEGACY --latency $LAT > $F/fixture.log 2>&1 \
  || { echo FIXTURE_GEN_FAIL > $F/RESULT.txt; exit 1; }
# fifo_nozero patches the zero-on-empty dout mux of Bambu's dataflow_fifo (2024.10's; the
# 2026.11 FIFO has none): apply it only where that exact line is present, else ship as is.
if grep -qF "assign dout = (write_idx == read_idx) ? 'd0 : circ_fifo[read_idx];" $D/verilog1/top_level.v; then
  python3 /scratch/dguarnizo/polar/fifo_nozero.py $D/verilog1/top_level.v $F/sim/top_level.v >> $F/fixture.log 2>&1 \
    || { echo NOZERO_FAIL > $F/RESULT.txt; exit 1; }
else
  cp $D/verilog1/top_level.v $F/sim/top_level.v; echo "  fifo_nozero: skipped, no zero-on-empty line" >> $F/fixture.log
fi
cp $D/verilog1/*.mem $F/sim/ 2>/dev/null
if [ "$SIM" = xsim ]; then
  source /tools/Xilinx/Vivado/2024.2/settings64.sh >/dev/null 2>&1
  cd $F/sim
  xvlog -sv top_level.v axi_mem.v tb_rp2.v > xvlog.log 2>&1 || { echo XVLOG_FAIL > $F/RESULT.txt; exit 1; }
  xelab tb_rp2 -s snap -timescale 1ns/1ps -O2 > xelab.log 2>&1 || { echo XELAB_FAIL > $F/RESULT.txt; exit 1; }
  timeout 28800 nice -n 10 xsim snap -R > xsim.log 2>&1; echo "XSIM_EXIT=$?" >> xsim.log
  grep -E "TOP RTL|MISMATCH|TIMEOUT" xsim.log | tail -12 > $F/RESULT.txt
  grep -E "^AXI bundle" xsim.log > $F/axi.txt 2>/dev/null
else
  nice -n 10 bash /scratch/dguarnizo/ffsim64/vl/build_run.sh $F/sim $JOBS > $F/verilator.log 2>&1
  grep -E "TOP RTL|MISMATCH|TIMEOUT" $F/sim/vl/run.log 2>/dev/null | tail -12 > $F/RESULT.txt
  grep -E "^AXI bundle" $F/sim/vl/run.log > $F/axi.txt 2>/dev/null   # per-bundle AR/beat counters
  [ -s $F/RESULT.txt ] || head -5 $F/verilator.log > $F/RESULT.txt
fi
cat $F/RESULT.txt
