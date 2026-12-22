#!/usr/bin/env bash
# run_e678.sh [arms...] -- E6/E7/E8 on the U55C, one arm per built xclbin.
#
# Follows scripts/cert_db.sh (the pattern memory records as correct) and NOT
# one_arm*.sh. Run it ON the board host, inside a booking window.
#
# What it does that matters:
#   * checks the ssh agent FIRST. #140: an empty forwarded agent is
#     indistinguishable from a lapsed booking and cost a whole booked night.
#   * discovers the BDF rather than hardcoding it, and re-checks after every
#     reset: `xbutil reset --force` can drop the PF off PCIe (#card-reset).
#   * reads the ACHIEVED clock from icap/clock_freqs, never from metadata --
#     xbutil prints the REQUEST and XRT quantises to 5 MHz (#148).
#   * uses ONE host binary for every arm (#149: hold the host fixed, not the
#     card) and prints its md5 so the choice is auditable.
#   * reports the hardware `run` counter, never host wall time (#129).
#   * compares the three AXI beat counters against predictions derived from the
#     mappings BEFORE the build (board_predictions.json), so the result is
#     falsifiable rather than merely recorded.
set -u
# Default to the HOME copy: /home is NFS-shared with the board hosts (#144)
# but /scratch is a different mount and may not be, and this script runs ON the
# board host.
PRED=${PRED:-$HOME/board_predictions.json}
ARMS=${*:-"m16ax e7a e8_6x32"}
C=${CYCLES:-3}

echo "## ssh agent (#140 -- an empty agent looks exactly like a lapsed booking)"
if ! ssh-add -l >/dev/null 2>&1; then
    echo "   ssh-add -l FAILED: $(ssh-add -l 2>&1 | head -1)"
    echo "   NOT a reason to stop if you are already ON the board host, but if"
    echo "   this script was meant to reach it over ssh, stop and fix the agent."
else
    echo "   $(ssh-add -l | wc -l) identity(ies) present"
fi

# XRT lives at /opt/xilinx/xrt on the board hosts and /opt/xilinx/xrt_2024.2
# on the build hosts; try both rather than assume.
for _x in /opt/xilinx/xrt/setup.sh /opt/xilinx/xrt_2024.2/setup.sh; do
    [ -f "$_x" ] && { source "$_x" >/dev/null 2>&1; XRTSRC=$_x; break; }
done
[ -n "${XRTSRC:-}" ] || { echo "NO_XRT_SETUP_FOUND"; exit 9; }
echo "## XRT from $XRTSRC"
BDF=$(lspci -d 10ee: | awk '/\.1 /{print $1; exit}')
[ -z "$BDF" ] && { echo "NO_XILINX_PF_FOUND"; exit 9; }

# One binary for every arm. They are built from the same patched harness, so
# their md5s should agree; if they do not, say so rather than silently folding a
# host-side difference into the comparison.
HOSTBIN=""
for a in $ARMS; do
    b=~/$a/host/bambu_application
    [ -f "$b" ] || b=~/$a/build/host/bambu_application
    [ -f "$b" ] || continue
    [ -z "$HOSTBIN" ] && HOSTBIN=$b
    echo "   $a host md5 $(md5sum $b | cut -c1-12)"
done
[ -z "$HOSTBIN" ] && { echo "NO_HOST_BINARY_STAGED"; exit 9; }
echo "## driving every arm with $(md5sum $HOSTBIN | cut -c1-12)   BDF=$BDF"
echo

for i in $(seq 1 $C); do
for a in $ARMS; do
    D=~/$a
    [ -d "$D" ] || { echo "$a: NOT STAGED at $D"; continue; }
    xbutil reset --device 0000:$BDF --force >/dev/null 2>&1; sleep 6
    lspci -d 10ee: | grep -q "$BDF" || { echo "PF_GONE $BDF -- needs a host reboot"; exit 9; }
    O=/tmp/e678_$a; rm -rf $O; mkdir -p $O
    CFG=$(ls $D/accel_config.json $D/cfg_full.json 2>/dev/null | head -1)
    ( cd $D && DUMP_COUNTERS=1 stdbuf -oL -eL timeout 600 \
        $HOSTBIN xo/panda.xclbin "$CFG" input_data $O ) > /tmp/e678_log_$a.txt 2>&1
    e=$?
    run=$(grep -a '^\[cnt\] run' /tmp/e678_log_$a.txt | awk '{print $3}')
    rd=$(grep -a 'ax_rd_beats'  /tmp/e678_log_$a.txt | grep -a '^\[axi\]' | awk '{print $3}')
    wb=$(grep -a 'ax_w_beats'   /tmp/e678_log_$a.txt | grep -a '^\[axi\]' | awk '{print $3}')
    wr=$(grep -a 'ax_wr_beats'  /tmp/e678_log_$a.txt | grep -a '^\[axi\]' | awk '{print $3}')
    act=$(cat /sys/bus/pci/devices/0000:$BDF/icap.*/clock_freqs 2>/dev/null | head -1 | awk '{print $1}')
    G=$D/input_data/golden_out.bin
    if [ -f $O/dram_out.bin ]; then
        n=$(cmp -l $O/dram_out.bin $G 2>/dev/null | wc -l)
        bx=$([ "$n" = 0 ] && echo BITEXACT || echo "DIFF:$n")
    else bx=NO_OUTPUT; fi
    printf "cycle %d  %-9s run %-9s clock %-3s  %-10s [exit %s]\n" \
        "$i" "$a" "${run:-?}" "${act:-?}" "$bx" "$e"
    python3 - "$PRED" "$a" "${run:-0}" "${rd:-0}" "${wb:-0}" "${wr:-0}" <<'PY'
import json, sys
pred, arm, run, rd, wb, wr = sys.argv[1], sys.argv[2], *map(int, sys.argv[3:7])
try: p = json.load(open(pred))[arm]
except Exception as e:
    print(f"    (no prediction for {arm}: {e})"); raise SystemExit
b = p["beats"]
for nm, got, want in (("ax_rd_beats", rd, b["ax_rd_beats"]),
                      ("ax_w_beats",  wb, b["ax_w_beats"]),
                      ("ax_wr_beats", wr, b["ax_wr_beats"])):
    d = "" if not want else f"{100*(got-want)/want:+.2f}%"
    mark = "EXACT" if got == want else ("--" if got == 0 else d)
    print(f"    {nm:12s} measured {got:>10,}  predicted {want:>10,}   {mark}")
if run:
    m = p["model_cycles"]
    print(f"    {'run':12s} measured {run:>10,}  model     {m:>10,}   "
          f"{100*(run-m)/run:+.2f}%   floor {p['mac_floor']:,} "
          f"({run/p['mac_floor']:.3f}x)")
    print(f"    fill: per-pass {p['fill_per_pass']:,} vs per-position "
          f"{p['fill_per_position']:,}  (E7 separates these by 15.75x)")
PY
    echo
done
done
