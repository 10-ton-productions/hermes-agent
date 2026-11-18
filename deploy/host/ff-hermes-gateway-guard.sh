#!/bin/sh
# ff-hermes-gateway-guard.sh — keep the ff-hermes messaging gateway alive.
#
# WHY THIS EXISTS (2026-10-10): the ff-hermes container is a DASHBOARD container
# (`command: ["dashboard", ...]`), so `hermes_cli/container_boot.py` deliberately SKIPS
# per-profile gateway reconciliation ("reconcile: skipping (dashboard container ...)").
# Nothing on the host supervises the gateway either (no systemd unit, no other cron job).
# Result: after any `docker restart` / recreate the messaging gateway is simply GONE —
# Slack goes dark with no error anywhere, because the gateway process is what logs.
# `hermes gateway start` cannot help: it registers an s6 slot and then fails with
# "supervisor not listening" in a dashboard container.
#
# So: poll, and start the same detached command the box has always used.
#
# It runs as the `hermes` user (uid 99): running it as root creates root-owned files under
# /opt/data and the NEXT hermes-user start dies with
#   PermissionError: [Errno 13] Permission denied: '/opt/data/logs/gateway.log'
# which is exactly the silent failure that hid this outage.

[ -e /run/ff-hermes-switch.lock ] && exit 0   # deploy/switch.sh or rollback.sh is mid-change
set -u

CONTAINER=ff-hermes-ff-hermes-1
LOG=/var/log/ff-hermes-gateway-guard.log
PATTERN='[g]ateway run --no-supervise'

log() { echo "$(date -Is) $*" >> "$LOG"; }

# Container missing or stopped → nothing to guard (do not start Docker services from here).
if ! docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null | grep -q true; then
    exit 0
fi

# Already up? Nothing to do — this is the common case and must stay silent.
if docker exec "$CONTAINER" sh -c "ps -eo args | grep -q '$PATTERN'"; then
    exit 0
fi

log "gateway absent — starting it"
docker exec -u hermes -e HERMES_HOME=/opt/data -d "$CONTAINER" \
    sh -c '/opt/hermes/.venv/bin/hermes gateway run --no-supervise >> /opt/data/logs/gateway-guard.out 2>&1'
rc=$?
log "start rc=$rc"

# Verify rather than assume: a start that dies on a permission error still returns rc=0.
sleep 25
if docker exec "$CONTAINER" sh -c "ps -eo args | grep -q '$PATTERN'"; then
    log "RESULT: gateway running"
else
    log "RESULT: STILL ABSENT — inspect /opt/data/logs/gateway-guard.out inside the container"
fi
