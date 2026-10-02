#!/usr/bin/env bash
# build_when_free.sh <deploy-dir> <tmux-name> [min_free_GB]
# Wait until the shared machine can actually host a Vivado link before starting.
# Three concurrent builds plus another user's 10 GB-per-process jobs exhausted
# 376 GB and killed all three with "AMD program terminated unexpectedly"
# (BOTTLENECK_LOG #72). Starting into 1 GB free just wastes hours and degrades
# the machine for whoever else is on it.
set -uo pipefail
D="$1"; NAME="$2"; MIN="${3:-40}"

# Refuse to link a .xo that is older than the RTL it was packaged from. This
# script runs xo_to_xclbin.sh, which LINKS an existing .xo and never repackages,
# so editing src/ and launching here silently builds the previous RTL. That cost
# a 4 h run on the wbuf index fix: the deploy had been copied, so panda.xo still
# held the unpatched feeder (BOTTLENECK_LOG #80).
XO="$D/xo/panda.xo"
if [ ! -f "$XO" ]; then
    echo "build_when_free: $XO missing -- run script_to_xo.tcl first" >&2; exit 1
fi
newer=$(find "$D/src" -name '*.v' -newer "$XO" -print 2>/dev/null | head -5)
if [ -n "$newer" ]; then
    echo "build_when_free: REFUSING -- these sources are newer than panda.xo:" >&2
    echo "$newer" | sed 's/^/  /' >&2
    echo "repackage first:  cd $D && vivado -mode batch -source script_to_xo.tcl" >&2
    exit 1
fi
while true; do
    free_g=$(free -g | awk 'NR==2{print $7}')
    load=$(awk '{printf "%d", $1}' /proc/loadavg)
    if [ "$free_g" -ge "$MIN" ] && [ "$load" -lt 60 ]; then
        echo "[$(date +%H:%M:%S)] ${free_g}G free, load ${load} -- starting" >> "$D/build_gate.log"
        tmux kill-session -t "$NAME" 2>/dev/null
        tmux new-session -d -s "$NAME" "cd $D && source /tools/Xilinx/Vivado/2024.2/settings64.sh >/dev/null 2>&1; source /tools/Xilinx/Vitis/2024.2/settings64.sh >/dev/null 2>&1; bash xo_to_xclbin.sh 2>&1 | tee build/link.log; echo BUILD_EXIT=\${PIPESTATUS[0]} >> build/link.log; sleep 86400"
        sleep 15
        nohup /home/dguarnizo/bin/board_run.sh "$D" "$NAME" >/dev/null 2>&1 &
        exit 0
    fi
    echo "[$(date +%H:%M:%S)] waiting: ${free_g}G free, load ${load} (need >=${MIN}G, load<60)" >> "$D/build_gate.log"
    sleep 300
done
