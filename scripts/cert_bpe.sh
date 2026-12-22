#!/usr/bin/env bash
# cert_bpe.sh [cycles] -- the Bambu-arithmetic arm against the shipped best.
#
# ARMS, four, so that the datapath and the clock are separable:
#   m16db  fp_mac IP,  unpatched clock -- the control, comparable to #149's
#   oc116  fp_mac IP,  patched to 116  -- the 108.2x headline, 6.3820 ms
#   bpe12b Bambu MACs, unpatched (106) -- same mapping as oc116
#   bpe111 Bambu MACs, patched to 111  -- same fabric as bpe12b, clock only
#
# The patch ceiling differs between the datapaths and that is a MEASURED fact,
# not an oversight: intra-kernel WNS is 1.430 ns on m16wd (-> 116.69 MHz) and
# 1.028 ns on bpe12b (-> 111.46 MHz). The softfloat MAC reaches latency 3 by
# making each stage deep, where the IP's 19 stages are each short, so the Bambu
# design trades clock for cycles. Which way that trade lands is exactly what
# this series measures -- v++ auto-scaled bpe12b to 106.3 MHz against m16wd's
# 108.8, so the unpatched arms differ too.
#
# WHY ONE HOST BINARY. ~/m16db and ~/m16wd were staged either side of the
# 2026-10-10 harness fix that moved the timer bracket off 16 AXI-lite writes and
# 13 printfs, and their binaries differ by md5. #149 proved that difference is
# 1.67% and DISJOINT -- larger than most effects measured here -- and that it
# was the whole of the "2.08% card difference". So every arm runs under
# $HOSTBIN. Hold the host binary fixed, not the card.
#
# WHY bpe12b USES oc116's INPUT DATA. `stage2.write_input_data` generates its
# vectors from a seed, so the bpe12b deploy's own dram_in/dram_w differ from the
# shipped ones even though both are ex12 on the same quantisation grid. Running
# the Bambu design on the SHIPPED vectors and comparing against the SHIPPED
# golden tests something stronger than self-consistency: that the Bambu
# datapath computes the same function, bit for bit, as the design it replaces.
# (bpe12b's accel_config.json is already byte-identical to cfg_full.json --
# checked -- so no config difference is folded in.)
#
# RESET EVERY RUN, and check the PF survived it: `xbutil reset --force` can drop
# the function off PCIe, and only a host reboot recovers it. Reachable is not
# usable.
set -o pipefail
C=${1:-3}
HOSTBIN=~/m16wd/host/bambu_application
ARMS=${ARMS:-"m16db oc116 bpe12b bpe111"}

source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
BDF=$(lspci -d 10ee: | awk '/\.1 /{print $1; exit}')
[ -z "$BDF" ] && { echo "NO_XILINX_PF_FOUND"; exit 9; }
[ -x "$HOSTBIN" ] || { echo "NO_HOSTBIN $HOSTBIN"; exit 9; }
for a in $ARMS; do
  [ -f ~/$a/xo/panda.xclbin ] || { echo "MISSING ~/$a/xo/panda.xclbin"; exit 9; }
done
echo "## one host binary for every arm: $(md5sum $HOSTBIN | cut -c1-12)  BDF=$BDF"
echo "## arms: $ARMS   cycles: $C"
# The golden every arm is judged against is the SHIPPED one, not each arm's own.
GOLD=~/oc116/input_data/golden_out.bin
echo "## golden: $GOLD  $(md5sum $GOLD | cut -c1-12)"

for i in $(seq 1 $C); do
  for a in $ARMS; do
    xbutil reset --device 0000:$BDF --force >/dev/null 2>&1; sleep 6
    lspci -d 10ee: | grep -q "$BDF" || { echo "PF_GONE $BDF -- host reboot needed"; exit 9; }
    O=/tmp/bpe_$a; rm -rf $O; mkdir -p $O
    # every arm reads oc116's input_data and cfg, so only the xclbin varies
    ( cd ~/$a && stdbuf -oL -eL timeout 240 $HOSTBIN xo/panda.xclbin \
        ~/oc116/cfg_full.json ~/oc116/input_data $O ) > /tmp/bpe_log_$a.txt 2>&1
    e=$?
    w=$(grep -a 'Kernel execution' /tmp/bpe_log_$a.txt | awk '{print $5}')
    # the HARDWARE run counter, not host time: "Kernel cycles" is wall-clock x
    # clock and overstates by the XRT overhead plus any clock mis-report.
    r=$(grep -a '\[cnt\] run' /tmp/bpe_log_$a.txt | awk '{print $3}')
    act=$(cat /sys/bus/pci/devices/0000:$BDF/icap.*/clock_freqs 2>/dev/null | head -1 | awk '{print $1}')
    if [ -f $O/dram_out.bin ]; then
      n=$(cmp -l $O/dram_out.bin $GOLD 2>/dev/null | wc -l)
      bx=$([ "$n" = 0 ] && echo "BITEXACT" || echo "DIFF:$n")
    else bx="NO_OUTPUT"; fi
    printf "cycle %d  %-7s wall %-9s run %-9s clock %3s  %s  [exit %s]\n" \
      "$i" "$a" "${w:-?}" "${r:-?}" "${act:-?}" "$bx" "$e"
  done
done
