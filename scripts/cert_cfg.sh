#!/usr/bin/env bash
# cert_cfg.sh -- #149 phase A: does oc116 (115 MHz, 10 MHz above what v++ shipped)
# produce bit-identical output to m16wd (105 MHz, inside closure) on EVERY config?
#
# Only cfg_full has a golden, and the other configs are sub-problems that write a
# partial dram_out, so golden comparison is not available for them. It is also
# not the question: the two arms are the SAME bitstream at different clocks, so
# the test that matters is whether the faster clock changes the result. m16wd is
# the reference, cfg_full is additionally checked against the real golden.
#
# Each config exercises a different shape -- n_pass 4/48/96/192, n_pos 64/256/
# 784/3136, n_chunk 1/48 -- so this covers timing patterns cfg_full never hits.
BDF=$(lspci -d 10ee: | awk '/\.1 /{print $1; exit}')
[ -z "$BDF" ] && { echo "NO_XILINX_PF_FOUND"; exit 9; }
source /opt/xilinx/xrt/setup.sh >/dev/null 2>&1
G=~/m16wd/input_data/golden_out.bin
HOSTBIN=~/m16wd/host/bambu_application

run_one() {           # run_one <arm> <cfg> <outfile>
  local a=$1 cfg=$2 dst=$3
  xbutil reset --device 0000:$BDF --force >/dev/null 2>&1; sleep 6
  lspci -d 10ee: | grep -q "$BDF" || { echo "PF_GONE $BDF"; return 9; }
  local O=/tmp/cert_$a; rm -rf $O; mkdir -p $O
  ( cd ~/$a && stdbuf -oL -eL timeout 240 $HOSTBIN xo/panda.xclbin "cfg/$cfg" \
      input_data $O ) > /tmp/cert_log_${a}_${cfg}.txt 2>&1
  local e=$?
  [ -f $O/dram_out.bin ] && cp $O/dram_out.bin "$dst"
  echo "$e"
}

printf "%-12s %-10s %-10s %-9s %-9s %s\n" config m16wd_ms oc116_ms delta ref_vs_gold oc116_vs_m16wd
for cfg in cfg_full.json cfg_np48.json cfg_np96.json cfg_pq8.json cfg_pq16.json \
           cfg_pq28.json cfg_tiny.json; do
  e1=$(run_one m16wd "$cfg" /tmp/ref_$cfg.bin)
  e2=$(run_one oc116 "$cfg" /tmp/oc_$cfg.bin)
  w1=$(grep -a 'Kernel execution' /tmp/cert_log_m16wd_${cfg}.txt | awk '{print $5}')
  w2=$(grep -a 'Kernel execution' /tmp/cert_log_oc116_${cfg}.txt | awk '{print $5}')
  d=$(awk -v a="$w1" -v b="$w2" 'BEGIN{if(a>0&&b>0)printf "%+.2f%%",100*(b-a)/a; else print "-"}')

  gold="n/a"
  if [ "$cfg" = cfg_full.json ] && [ -f /tmp/ref_$cfg.bin ]; then
    n=$(cmp -l /tmp/ref_$cfg.bin $G 2>/dev/null | wc -l)
    gold=$([ "$n" = 0 ] && echo "EXACT" || echo "DIFF:$n")
  fi

  cross="MISSING"
  if [ -f /tmp/ref_$cfg.bin ] && [ -f /tmp/oc_$cfg.bin ]; then
    s1=$(stat -c%s /tmp/ref_$cfg.bin); s2=$(stat -c%s /tmp/oc_$cfg.bin)
    if [ "$s1" != "$s2" ]; then cross="SIZE $s1/$s2"
    else
      n=$(cmp -l /tmp/ref_$cfg.bin /tmp/oc_$cfg.bin 2>/dev/null | wc -l)
      cross=$([ "$n" = 0 ] && echo "IDENTICAL ($s1 B)" || echo "DIFFER:$n of $s1")
    fi
  fi
  printf "%-12s %-10s %-10s %-9s %-9s %s  [exit %s/%s]\n" \
    "${cfg%.json}" "$w1" "$w2" "$d" "$gold" "$cross" "$e1" "$e2"
done
