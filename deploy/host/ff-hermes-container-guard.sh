#!/bin/bash
# ff-hermes container guard: catch a container left in Created/Exited by an
# interrupted `docker compose up` (the in-container gateway-guard cannot see that).
# Layer: HOST. Must work when the container is down.
# Safety: acts only on a stable created/exited/dead state (3 samples, 5s apart)
# plus a fresh re-check right before start, so a deploy in flight is never fought.
DRY=0
[ "$1" = "--dry-run" ] && DRY=1
[ -e /run/ff-hermes-switch.lock ] && exit 0   # deploy/switch.sh or rollback.sh is mid-change
NAME=${GUARD_NAME:-ff-hermes-ff-hermes-1}
LOG=/var/log/ff-hermes-container-guard.log
[ -f "$LOG" ] && [ "$(stat -c%s "$LOG")" -gt 1048576 ] && mv -f "$LOG" "$LOG.1"
st() { docker inspect -f '{{.State.Status}}' "$NAME" 2>/dev/null || echo missing; }
s1=$(st); sleep 5; s2=$(st); sleep 5; s3=$(st)
ts=$(date -u +%FT%TZ)
echo "$ts watch=$s1/$s2/$s3" >>"$LOG"
[ "$s1" = "$s2" ] && [ "$s2" = "$s3" ] || exit 0          # unstable -> leave alone
case "$s3" in created|exited|dead|missing) ;; *) exit 0 ;; esac
s4=$(st)                                                    # fresh re-check
[ "$s4" = "$s3" ] || exit 0
echo "$ts confirmed=$s4 action=start" >>"$LOG"
if [ "$DRY" = 1 ]; then echo "DRY: would start $NAME (state=$s4)"; exit 0; fi
docker start "$NAME" >>"$LOG" 2>&1
sleep 25
echo "$ts after=$(st) restarts=$(docker inspect -f '{{.RestartCount}}' "$NAME" 2>/dev/null)" >>"$LOG"
