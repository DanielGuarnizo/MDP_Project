#!/usr/bin/env bash
# board_run.sh <deploy-dir> <tag>  -- wait for the build, run on the Alveo,
# validate against the golden. Stages only runtime artifacts: a bare `scp -r`
# of a deploy follows build/ and drags a multi-GB tree onto the board node's
# quota (BOTTLENECK_LOG #49).
set -uo pipefail
D="$1"; TAG="$2"; R="$D/BOARD_RESULT.txt"
say(){ echo "[$(date +%H:%M:%S)] $*" >> "$R"; }
: > "$R"
say "=== $TAG waiting for build ==="
while ! grep -qa BUILD_EXIT "$D/build/link.log" 2>/dev/null; do sleep 60; done
# BUILD_EXIT is the exit of `tee`, not of v++ -- a failed build still records 0
# with nine ERROR lines in the same log. Judge by the artefact and the errors.
if [ ! -f "$D/xo/panda.xclbin" ] || grep -qaE "^ERROR" "$D/build/link.log"; then
    say "BUILD FAILED ($(grep -ac '^ERROR' "$D/build/link.log") error lines, xclbin $([ -f "$D/xo/panda.xclbin" ] && echo present || echo absent))"
    grep -aE "^ERROR" "$D/build/link.log" | head -3 >> "$R"; exit 1
fi
say "build OK $(stat -c %s "$D/xo/panda.xclbin") bytes"
grep -aE "All user specified timing constraints are met|Timing constraints are not met" \
  "$D/build/vpp/reports/link/imp/impl_1_hw_bb_locked_timing_summary_routed.rpt" 2>/dev/null | head -1 >> "$R"
ST=$(mktemp -d); mkdir -p "$ST/xo"
cp "$D/xo/panda.xclbin" "$ST/xo/" && cp "$D/accel_config.json" "$ST/" && cp -r "$D/input_data" "$D/host" "$ST/"
timeout 900 scp -q -o BatchMode=yes -r "$ST" "hacc-u55c-01:~/$TAG" || { say "scp FAILED"; exit 1; }
rm -rf "$ST"
# The harness opens the CU in exclusive mode, so two runs must not overlap.
# Both builds finish within minutes of each other, so without a lock the second
# would fail on a busy card and look like a design fault.
LOCK=/tmp/alveo_u55c.lock
say "waiting for exclusive board access ..."
exec 9>"$LOCK"
flock 9
say "running on the Alveo ..."
# Reset the card before EVERY run. XRT does not reprogram an xclbin it already has
# loaded, so done_port survives from the previous run, the kernel returns in ~0.14 ms
# having done nothing, and the host reads back stale HBM. That produced a PASS with
# 200,704 bit-exact values and a 14,258-cycle runtime (#81). The manual experiments
# all reset; this runner did not.
timeout 1800 ssh -o BatchMode=yes hacc-u55c-01 "bash -lc '
source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
xbutil reset --device 0000:c4:00.1 --force >/dev/null 2>&1; sleep 6
cd ~/$TAG/host && cmake -B build -DCMAKE_BUILD_TYPE=Release >/tmp/${TAG}c.log 2>&1 && cmake --build build -j8 >/tmp/${TAG}m.log 2>&1 || { echo HARNESS_BUILD_FAIL; tail -12 /tmp/${TAG}m.log; exit 1; }
cd ~/$TAG && mkdir -p out && ./host/build/bambu_application xo/panda.xclbin accel_config.json input_data out 2>&1 | tail -25
'" >> "$R" 2>&1
timeout 300 scp -q -o BatchMode=yes "hacc-u55c-01:~/$TAG/out/dram_out.bin" "$D/dram_out.bin" 2>/dev/null
if [ -f "$D/dram_out.bin" ]; then
  RUNLOG="$R" python3 - "$D/dram_out.bin" "$D/input_data/golden_out.bin" >> "$R" 2>&1 <<'PY'
import struct, sys
g=open(sys.argv[1],'rb').read(); e=open(sys.argv[2],'rb').read()
n=min(len(g),len(e))//4
G=struct.unpack(f'<{n}f',g[:n*4]); E=struct.unpack(f'<{n}f',e[:n*4])
bad=[i for i in range(n) if abs(G[i]-E[i])>1e-2*max(1.0,abs(E[i]))]
exact=sum(1 for i in range(n) if G[i]==E[i])
print(f"VALIDATION: {n} values, {len(bad)} mismatches, {exact} bit-exact")
for i in bad[:4]: print(f"  [{i}] got={G[i]:.4f} exp={E[i]:.4f}")
# A data check cannot detect "the kernel never ran": a stale readback can match the
# golden exactly. The cycle count can -- the floor is MACs/N_PE (#81).
import re, os
MACS, N_PE = 115605504, 96
floor = MACS // N_PE
cyc = None
log = os.environ.get("RUNLOG", "")
if log and os.path.exists(log):
    m = re.findall(r"Kernel cycles\s*:\s*(\d+)", open(log, errors="replace").read())
    if m: cyc = int(m[-1])
if cyc is not None and cyc < floor:
    print(f"IMPLAUSIBLE: {cyc:,} cycles is below the {floor:,} floor (MACs/N_PE) -- "
          f"the kernel did not run; treat any match as a stale readback")
    print("RESULT: FAIL")
else:
    if cyc is not None:
        print(f"cycle-count plausibility: {cyc:,} >= {floor:,} floor  OK")
    print("RESULT:", "PASS" if not bad else "FAIL")
PY
else say "no output retrieved"; fi
say "=== $TAG done ==="
