#!/bin/bash
# Keep the site reachable via Tailscale Funnel.
# Re-enables Tailscale Funnel on 443 if its config was lost (e.g. after a NAS reboot).
# Defaults match fnOS Tailscale paths; override via FNOS_* environment variables.

set -u

TS="${FNOS_TS:-/vol1/@appcenter/tailscale/bin/tailscale}"
SOCK="${FNOS_TS_SOCK:-/vol1/@appdata/tailscale/tailscaled.sock}"
ROOT="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
LOG="${FNOS_LOG:-$ROOT/logs/funnel-watchdog.log}"
ENDPOINT="${FNOS_ENDPOINT:-zht.tail004eb5.ts.net}"
LOCK="/tmp/ensure-funnel-${ENDPOINT//[^a-zA-Z0-9.-]/_}.lock"

# Avoid overlapping runs (e.g. @reboot + periodic job).
exec 9>"$LOCK"
flock -n 9 || exit 0

log() {
    printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG"
}

# Wait for tailscaled to come up after boot (up to ~2 minutes).
ready=0
for _ in $(seq 1 24); do
    if "$TS" --socket="$SOCK" status >/dev/null 2>&1; then
        ready=1
        break
    fi
    sleep 5
done
if [ "$ready" -ne 1 ]; then
    log "tailscaled not ready, skipping"
    exit 0
fi

# Already configured? Nothing to do.
if "$TS" --socket="$SOCK" funnel status 2>/dev/null \
        | grep -qF "https://${ENDPOINT} (Funnel on)"; then
    exit 0
fi

# Config missing - restore it. Fails quietly if 443 is occupied by fnOS nginx;
# the next periodic run will retry.
if out=$("$TS" --socket="$SOCK" funnel --bg --https=443 8080 2>&1); then
    log "re-enabled funnel on 443: $(printf '%s' "$out" | tr '\n' ' ')"
else
    log "failed to enable funnel: $(printf '%s' "$out" | tr '\n' ' ')"
fi
