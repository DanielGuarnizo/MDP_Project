#!/usr/bin/env bash
# chain_build.sh <wait-deploy> <next-deploy> <tmux-name>
# Two Vivado links at once exhausted 376 GB and killed all three running
# builds (BOTTLENECK_LOG #72), so the second build waits for the first to
# reach a terminal state rather than racing it.
set -uo pipefail
W="$1"; N="$2"; TAG="$3"
echo "[$(date +%H:%M:%S)] waiting for $W" >> "$N/chain.log"
while ! grep -qa BUILD_EXIT "$W/build/link.log" 2>/dev/null; do sleep 120; done
echo "[$(date +%H:%M:%S)] $W finished; xclbin $([ -f "$W/xo/panda.xclbin" ] && echo present || echo ABSENT)" >> "$N/chain.log"
sleep 60
echo "[$(date +%H:%M:%S)] launching $N" >> "$N/chain.log"
/home/dguarnizo/bin/build_when_free.sh "$N" "$TAG" 40 >> "$N/chain.log" 2>&1
echo "[$(date +%H:%M:%S)] launcher returned $?" >> "$N/chain.log"
