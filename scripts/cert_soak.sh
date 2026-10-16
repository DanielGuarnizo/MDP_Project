#!/usr/bin/env bash
# cert_soak.sh <arm> [repeat] -- #149 phase B: a REAL thermal soak.
#
# One ordinary invocation runs the kernel for ~6.4 ms inside a ~15 s process, so
# a loop of invocations is a repeatability test and nothing more -- the die never
# leaves idle (38 C measured). ~/bambu_application_soak takes REPEAT=<n> and runs
# the kernel back to back in-process, and CHECK=1 verifies EVERY execution
# against the golden rather than only the last: without it one bad result among
# thousands is overwritten by the next good one and never seen, which is exactly
# the failure a soak is meant to catch.
#
# This binary is used ONLY here. All comparative timing in #148 used
# bambu_application / _patched, and mixing host binaries across arms is the
# mistake #137 recorded, so soak conclusions are within-binary: byte-exactness
# under load, and drift.
a=${1:-oc116}; N=${2:-20000}
source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
BDF=$(lspci -d 10ee: | awk '/\.1 /{print $1; exit}')
[ -z "$BDF" ] && { echo "NO_XILINX_PF_FOUND"; exit 9; }
T=/sys/bus/pci/devices/0000:$BDF/xmc.*/xmc_fpga_temp
H=/sys/bus/pci/devices/0000:$BDF/xmc.*/xmc_hbm_temp
rd() { cat $1 2>/dev/null | head -1; }

echo "## soak $a  REPEAT=$N  BDF=$BDF"
echo "## before: fpga $(rd $T) C   hbm $(rd $H) C"
xbutil reset --device 0000:$BDF --force >/dev/null 2>&1; sleep 6
lspci -d 10ee: | grep -q "$BDF" || { echo "PF_GONE $BDF"; exit 9; }
echo "## after reset: fpga $(rd $T) C   hbm $(rd $H) C"

# temperature sampler for the duration of the soak
( while :; do echo "$(date +%s) $(rd $T) $(rd $H)"; sleep 5; done ) > /tmp/soak_temp_$a.txt &
SAMP=$!
trap 'kill $SAMP 2>/dev/null' EXIT

O=/tmp/soak_out_$a; rm -rf $O; mkdir -p $O
( cd ~/$a && REPEAT=$N CHECK=1 stdbuf -oL -eL timeout 1800 \
    ~/bambu_application_soak xo/panda.xclbin cfg_full.json input_data $O ) \
  > /tmp/soak_log_$a.txt 2>&1
E=$?
kill $SAMP 2>/dev/null

echo "## exit=$E"
echo "## after soak: fpga $(rd $T) C   hbm $(rd $H) C"
echo "## peak fpga $(awk '{if($2>m)m=$2}END{print m}' /tmp/soak_temp_$a.txt) C   peak hbm $(awk '{if($3>m)m=$3}END{print m}' /tmp/soak_temp_$a.txt) C   samples $(wc -l < /tmp/soak_temp_$a.txt)"
echo "## actual clock: $(cat /sys/bus/pci/devices/0000:$BDF/icap.*/clock_freqs 2>/dev/null | head -1)"
grep -a 'CHECK on\|CHECK disabled\|REPEAT=' /tmp/soak_log_$a.txt | sed 's/^/   /'
echo "   --- every 1000th iteration (drift) ---"
grep -a '^\[soak\] *[0-9]' /tmp/soak_log_$a.txt | awk 'NR%1000==1' | sed 's/^/   /'
echo "   --- any mismatch ---"
grep -ac 'MISMATCH\|BAD at iteration' /tmp/soak_log_$a.txt | sed 's/^/   mismatch lines: /'
grep -a 'MISMATCH\|BAD at iteration' /tmp/soak_log_$a.txt | head -5 | sed 's/^/   /'
grep -a '^\[soak\] n=\|^\[soak\] VERIFIED' /tmp/soak_log_$a.txt | sed 's/^/   /'
G=~/$a/input_data/golden_out.bin
if [ -f $O/dram_out.bin ]; then
  n=$(cmp -l $O/dram_out.bin $G 2>/dev/null | wc -l)
  echo "   final readback: $([ "$n" = 0 ] && echo "BITEXACT over $(stat -c%s $O/dram_out.bin) B" || echo "DIFFERS: $n bytes")"
else
  echo "   final readback: NO OUTPUT"
fi
lspci -d 10ee: | grep -q "$BDF" && echo "   PF_OK" || echo "   PF_GONE_AFTER"
