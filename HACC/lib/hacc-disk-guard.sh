#!/usr/bin/env bash
# hacc-disk-guard.sh — keep the home quota from filling.
#
# WHY THIS EXISTS
#   The home NFS quota is INVISIBLE TO df: df reports terabytes free while
#   writes fail with "Disk quota exceeded". When it fills, it does not merely
#   break a build — it breaks VS Code Remote SSH, which cannot write its own
#   server files, and surfaces as a misleading "UnparsableOutput" error.
#
#   Two things regrow on their own and caused it:
#     1. ~/.vscode-server — VS Code reinstalls a full ~340 MB server on every
#        version bump and NEVER removes the old ones. Five had accumulated.
#     2. deploy/*/.ipcache — Vitis writes a ~1 GB IP cache per deploy, in the
#        deploy ROOT (not under build/), so symlinking build/ to scratch does
#        not catch it. 28 deploys held 4.6 GB.
#
# Safe by construction: skips the running VS Code server, and skips any deploy
# whose build is currently active.
set -uo pipefail

DEPLOY_DIR="${DEPLOY_DIR:-/home/dguarnizo/workspace/deploy}"
VSC="${HOME}/.vscode-server"
DRY="${DRY_RUN:-0}"
freed=0

say()  { printf '%s\n' "$*"; }
zap()  { # $1 = path
    local sz; sz=$(du -sm "$1" 2>/dev/null | cut -f1) || return 0
    if [ "$DRY" = "1" ]; then say "  would free ${sz}MB  $1"; else rm -rf -- "$1"; say "  freed ${sz}MB  $1"; fi
    freed=$((freed + sz))
}

# ---- 1. stale VS Code server versions ---------------------------------------
if [ -d "$VSC/cli/servers" ]; then
    # The commit hash of the RUNNING server, if any; never touch it.
    active=$(pgrep -u "$(id -u)" -af 'vscode-server/cli/servers/Stable-' 2>/dev/null \
             | grep -oE 'Stable-[0-9a-f]{40}' | head -1)
    for d in "$VSC"/cli/servers/Stable-*; do
        [ -d "$d" ] || continue
        if [ -n "$active" ] && [ "$(basename "$d")" = "$active" ]; then
            say "  keep (running)  $(basename "$d")"; continue
        fi
        # With no server running, keep the most recently used one.
        if [ -z "$active" ] && [ "$d" = "$(ls -1dt "$VSC"/cli/servers/Stable-* 2>/dev/null | head -1)" ]; then
            say "  keep (newest)   $(basename "$d")"; continue
        fi
        zap "$d"
    done
fi
[ -d "$VSC/data/CachedExtensionVSIXs" ] && zap "$VSC/data/CachedExtensionVSIXs"

# ---- 2. Vitis IP caches for deploys that are not building --------------------
if [ -d "$DEPLOY_DIR" ]; then
    while IFS= read -r c; do
        [ -d "$c" ] || continue
        deploy=$(dirname "$c")
        if pgrep -u "$(id -u)" -af 'v\+\+|vpl|vivado' 2>/dev/null | grep -qF "$deploy"; then
            say "  keep (building) $c"; continue
        fi
        zap "$c"
    done < <(find "$DEPLOY_DIR" -maxdepth 2 -name .ipcache -type d 2>/dev/null)
fi

say "total freed: ${freed} MB"

# ---- 3. report REAL headroom, since df cannot ------------------------------
used=$(du -sm "$HOME" 2>/dev/null | cut -f1)
say "home usage: $((used/1024)) GB  (df is meaningless here; this is the number that matters)"
probe="$HOME/.hacc-quota-probe"
if touch "$probe" 2>/dev/null; then rm -f "$probe"; say "write test: OK"
else say "write test: FAILED — quota is already full"; exit 1; fi
