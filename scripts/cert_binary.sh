#!/usr/bin/env bash
# cert_binary.sh [cycles] -- #149: is the "2.08% card difference" actually the
# HOST BINARY?
#
# Phase C drove m16db with m16wd's host binary and read 6.8643 ms. The recorded
# number for m16db on THIS card is 7.0100 ms, measured with m16db's own binary --
# and 6.8643 is within 0.04% of the 6.867 ms recorded on card -01. m16db was
# staged before the 2026-10-10 harness fix that moved the timer bracket off 16
# AXI-lite set_arg writes and 13 printfs, so its own binary reports a larger
# number for identical hardware.
#
# If that accounts for ~2%, then [[mdp-board-hosts-and-shared-home]]'s "the two
# cards read 2.08% apart, so only a same-card paired control is a result" rests
# on a confound and has to be downgraded. Same xclbin, same card, same session,
# same inputs, ONLY the host binary alternates.
C=${1:-3}
OLD=~/m16db/host/bambu_application    # pre-2026-10-10 bracket
NEW=~/m16wd/host/bambu_application    # post-fix bracket
source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
BDF=$(lspci -d 10ee: | awk '/\.1 /{print $1; exit}')
[ -z "$BDF" ] && { echo "NO_XILINX_PF_FOUND"; exit 9; }
echo "## m16db xclbin only, alternating host binary, BDF=$BDF"
echo "##   OLD $(md5sum $OLD | cut -c1-12)   NEW $(md5sum $NEW | cut -c1-12)"

for i in $(seq 1 $C); do
  for tag in OLD NEW; do
    BIN=$([ $tag = OLD ] && echo $OLD || echo $NEW)
    xbutil reset --device 0000:$BDF --force >/dev/null 2>&1; sleep 6
    lspci -d 10ee: | grep -q "$BDF" || { echo "PF_GONE $BDF"; exit 9; }
    O=/tmp/bin_$tag; rm -rf $O; mkdir -p $O
    ( cd ~/m16db && stdbuf -oL -eL timeout 240 $BIN xo/panda.xclbin \
        cfg_full.json input_data $O ) > /tmp/bin_log_$tag.txt 2>&1
    e=$?
    w=$(grep -a 'Kernel execution' /tmp/bin_log_$tag.txt | awk '{print $5}')
    # the post-fix binary prints the host-side setup cost on its own line
    s=$(grep -a 'host arg setup' /tmp/bin_log_$tag.txt | awk '{print $(NF-1)}')
    n=$(cmp -l $O/dram_out.bin ~/m16db/input_data/golden_out.bin 2>/dev/null | wc -l)
    bx=$([ "$n" = 0 ] && echo BITEXACT || echo "DIFF:$n")
    printf "cycle %d  %-3s wall %-8s argsetup %-8s %s  [exit %s]\n" \
      "$i" "$tag" "$w" "${s:--}" "$bx" "$e"
  done
done
