#!/usr/bin/env bash
# one_arm3.sh <arm> [cnt] [timeout_s] [cfg] -- runs on the BOARD host.
#
# one_arm2.sh plus #147: read the clock the DEVICE actually ended up running at,
# instead of trusting the xclbin metadata our host prints. The oc1xx arms differ
# from m16wd only in CLOCK_FREQ_TOPOLOGY, so "did the MMCM actually move?" has to
# be answered by the card, not by the file. The clocks are programmed when the
# xclbin is downloaded, i.e. inside the host run, so they are read AFTER it.
a=$1; cnt=$2; T=${3:-120}; CFG=${4:-cfg_full.json}
source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
BDF=$(lspci -d 10ee: | awk '/\.1 /{print $1; exit}')
[ -z "$BDF" ] && BDF=$(lspci -d 10ee: | awk 'NR==1{print $1}')
[ -z "$BDF" ] && { echo "NO_XILINX_PF_FOUND"; exit 9; }
echo "## using BDF=$BDF"
xbutil reset --device 0000:$BDF --force >/dev/null 2>&1; sleep 6
lspci -d 10ee: | grep -q "$BDF" || { echo "PF_GONE_AFTER_RESET $BDF"; exit 9; }
O=/tmp/out_$a; rm -rf $O; mkdir -p $O
[ "$cnt" = cnt ] && export DUMP_COUNTERS=1
HOSTBIN=./host/bambu_application
[ "$cnt" = cnt ] && [ -f ~/bambu_application_patched ] && HOSTBIN=~/bambu_application_patched
( cd ~/$a && stdbuf -oL -eL timeout $T $HOSTBIN xo/panda.xclbin "$CFG" input_data $O ) > /tmp/log_$a.txt 2>&1
E=$?
echo "## $a exit=$E cfg=$CFG host=$HOSTBIN"
grep -aE "Kernel cycles|Kernel execution|DATA_CLK|Kernel done|\[5\]|\[6\]" /tmp/log_$a.txt | sed 's/^/   /'
[ "$cnt" = cnt ] && grep -a '^\[cnt\]' /tmp/log_$a.txt | sed 's/^/   /'

# --- what the CARD says the kernel clock is, now that the xclbin is loaded.
#     #148: `xbutil examine --report clocks` prints clock_freqs_MAX -- the
#     frequency REQUESTED in the xclbin, NOT the one the MMCM landed on. It said
#     116 MHz for oc116 while the card ran at 115, and 108 for m16wd while the
#     card ran at 105. Read clock_freqs (actual) and keep _max beside it: the gap
#     between the two IS the quantisation, and it is what reconciled the timing.
ACT=$(cat /sys/bus/pci/devices/0000:$BDF/icap.*/clock_freqs 2>/dev/null | head -1 | tr '\n' ' ')
MAX=$(cat /sys/bus/pci/devices/0000:$BDF/icap.*/clock_freqs_max 2>/dev/null | head -1 | tr '\n' ' ')
echo "   [dev] clock_freqs     ACTUAL    (DATA KERNEL hbm): $ACT"
echo "   [dev] clock_freqs_max REQUESTED (DATA KERNEL hbm): $MAX"

G=~/$a/input_data/golden_out.bin
if [ ! -f $O/dram_out.bin ]; then echo "   NO OUTPUT WRITTEN (hang or crash)"
elif [ ! -f $G ]; then echo "   NO GOLDEN to compare"
else
  n=$(cmp -l $O/dram_out.bin $G 2>/dev/null | wc -l)
  s1=$(stat -c%s $O/dram_out.bin); s2=$(stat -c%s $G)
  if [ "$s1" != "$s2" ]; then echo "   SIZE MISMATCH out=$s1 golden=$s2 (differing=$n)"
  elif [ "$n" = 0 ]; then echo "   BITEXACT: 0 differing bytes over $s1 B"
  else echo "   BITEXACT: NO -- $n of $s1 bytes differ"; fi
fi
lspci -d 10ee: | grep -q "$BDF" && echo "   PF_OK" || echo "   PF_GONE_AFTER"
