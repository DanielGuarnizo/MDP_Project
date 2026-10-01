#!/usr/bin/env bash
# simrun.sh <dir> <snapshot> <logfile>  -- launch xsim and record its PID.
# simrun.sh --stop <dir>                -- stop it by recorded PID only.
set -uo pipefail
if [ "${1:-}" = "--stop" ]; then
    f="$2/.simpid"
    [ -f "$f" ] || { echo "no .simpid in $2"; exit 0; }
    while read -r p; do kill "$p" 2>/dev/null && echo "stopped $p"; done < "$f"
    rm -f "$f"; exit 0
fi
d="$1"; snap="$2"; log="$3"
cd "$d" || exit 1
# Vivado's settings64.sh dereferences unset variables, so `set -u` turns
# sourcing it into a silent exit -- the script died here printing nothing
# and left no simulation running.
set +u
source /tools/Xilinx/Vivado/2024.2/settings64.sh >/dev/null 2>&1
set -u
setsid xsim "$snap" -R -log "x_$snap.log" > "$log" 2>&1 &
echo $! > "$d/.simpid"
pgrep -P $! >> "$d/.simpid" 2>/dev/null
echo "launched $snap in $d (pid $!)"
