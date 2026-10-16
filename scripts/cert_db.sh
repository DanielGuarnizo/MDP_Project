#!/usr/bin/env bash
# cert_db.sh [cycles] -- #149 phase C: oc116 vs m16db vs m16wd, same session.
#
# The 108.2x headline currently rests on a HISTORICAL m16db number for this card
# (7.0100 ms, n=3), not a same-session paired control. This fixes that.
#
# ONE host binary drives all three xclbins. ~/m16db/host/bambu_application and
# ~/m16wd/host/bambu_application have different md5s -- m16db was staged before
# the 2026-10-10 harness fix that moved the timer bracket off 16 AXI-lite writes
# and 13 printfs -- so letting each arm use its own binary would fold a host-side
# difference into the arm comparison. That is the mistake #137/#132 recorded.
# Inputs and cfg_full.json are already byte-identical between the arms (checked).
C=${1:-3}
HOSTBIN=~/m16wd/host/bambu_application
source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
BDF=$(lspci -d 10ee: | awk '/\.1 /{print $1; exit}')
[ -z "$BDF" ] && { echo "NO_XILINX_PF_FOUND"; exit 9; }
echo "## one host binary for every arm: $(md5sum $HOSTBIN | cut -c1-12)  BDF=$BDF"

for i in $(seq 1 $C); do
  for a in m16db m16wd oc116; do
    xbutil reset --device 0000:$BDF --force >/dev/null 2>&1; sleep 6
    lspci -d 10ee: | grep -q "$BDF" || { echo "PF_GONE $BDF"; exit 9; }
    O=/tmp/db_$a; rm -rf $O; mkdir -p $O
    ( cd ~/$a && stdbuf -oL -eL timeout 240 $HOSTBIN xo/panda.xclbin \
        cfg_full.json input_data $O ) > /tmp/db_log_$a.txt 2>&1
    e=$?
    w=$(grep -a 'Kernel execution' /tmp/db_log_$a.txt | awk '{print $5}')
    act=$(cat /sys/bus/pci/devices/0000:$BDF/icap.*/clock_freqs 2>/dev/null | head -1 | awk '{print $1}')
    mx=$(cat /sys/bus/pci/devices/0000:$BDF/icap.*/clock_freqs_max 2>/dev/null | head -1 | awk '{print $1}')
    G=~/$a/input_data/golden_out.bin
    if [ -f $O/dram_out.bin ]; then
      n=$(cmp -l $O/dram_out.bin $G 2>/dev/null | wc -l)
      bx=$([ "$n" = 0 ] && echo "BITEXACT" || echo "DIFF:$n")
    else bx="NO_OUTPUT"; fi
    printf "cycle %d  %-6s wall %-8s clock %3s (req %3s)  %s  [exit %s]\n" \
      "$i" "$a" "$w" "$act" "$mx" "$bx" "$e"
  done
done
