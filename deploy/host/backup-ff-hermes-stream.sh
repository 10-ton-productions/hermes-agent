#!/bin/bash
# backup-ff-hermes-stream.sh (2026-10-27) - nightly Hermes home backup STREAMED to R2.
# Replaces the zip-on-disk backup-ff-hermes.sh (kept as a fallback), whose 30 GB zip no longer
# fits the disk. Pipeline: hermes-stream-backup.py (inside ff-hermes; Hermes' own walk + WAL-safe
# SQLite snapshots, one db staged at a time) | zstd | rclone rcat -> R2. Nothing but one db
# snapshot touches local disk. Verify = re-read the object from R2, decompress, list the tar,
# and match its member count to the manifest. A failed run deletes its partial object and alerts.
# Restore: rclone cat <obj> | zstd -dc | tar -x -C <empty HERMES_HOME>   (gateway stopped)
set -uo pipefail
R2=r2-ff:frame-forge-backup/infra-backups/ff-hermes
CT=ff-hermes-ff-hermes-1
HELPER=/usr/local/bin/hermes-stream-backup.py
LOG=/var/log/ff/backup-ff-hermes.log
STATE=/root/backups/ff-hermes
TS=$(date -u +%Y%m%d)
OBJ="ff-hermes-$TS.tar.zst"
WORK=$(mktemp -d /root/backups/.hsb-XXXX)
RCLONE=(/usr/local/bin/rclone --s3-chunk-size 64M --log-file "$LOG" --log-level NOTICE)
log() { printf '%s  stream: %s\n' "$(date -Is)" "$*" >>"$LOG"; }
alert() { /usr/local/bin/ff_alert.py hermes-backup "Hermes backup: $*" >/dev/null 2>&1 || true; }
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$STATE" "$(dirname "$LOG")"
exec 9>/var/lock/backup-ff-hermes-stream.lock
flock -n 9 || { log "another run holds the lock; skipped"; exit 0; }

log "start -> $R2/$OBJ"
docker cp "$HELPER" "$CT:/tmp/hermes-stream-backup.py" || { log "FAILED: docker cp helper"; alert "could not stage helper"; exit 1; }
docker exec -e HERMES_HOME=/opt/data "$CT" ionice -c3 /opt/hermes/.venv/bin/python3 /tmp/hermes-stream-backup.py \
    2>"$WORK/summary" | zstd -T2 -9 -q | "${RCLONE[@]}" rcat "$R2/$OBJ"
rc=("${PIPESTATUS[@]}")
summary=$(head -1 "$WORK/summary" 2>/dev/null)
if [ "${rc[0]}" != 0 ] || [ "${rc[1]}" != 0 ] || [ "${rc[2]}" != 0 ]; then
    log "FAILED rc=${rc[*]} summary=$summary $(tail -n +2 "$WORK/summary" | head -5 | tr '\n' ' ')"
    # a stream that wrote but reported failures is still a usable partial: keep it, flagged
    if [ "${rc[0]}" = 1 ] && [ "${rc[1]}" = 0 ] && [ "${rc[2]}" = 0 ]; then
        "${RCLONE[@]}" moveto "$R2/$OBJ" "$R2/${OBJ%.tar.zst}.PARTIAL.tar.zst"
        alert "finished with file failures; kept as ${OBJ%.tar.zst}.PARTIAL ($summary)"
    else
        "${RCLONE[@]}" deletefile "$R2/$OBJ" 2>/dev/null
        alert "stream failed rc=${rc[*]}; partial object deleted. Last good: $(sed -n 's/^last_verified_backup=//p' "$STATE/.last-good")"
    fi
    exit 1
fi

entries=$(printf '%s' "$summary" | python3 -c 'import json,sys; print(json.load(sys.stdin)["entries"])' 2>/dev/null)
size=$("${RCLONE[@]}" lsjson "$R2/$OBJ" 2>/dev/null | python3 -c 'import json,sys; j=json.load(sys.stdin); print(j[0]["Size"] if j else 0)')
listed=$("${RCLONE[@]}" cat "$R2/$OBJ" | zstd -dcq | tar -t 2>"$WORK/tarerr" | wc -l)
if [ -z "$entries" ] || [ "$listed" != "$((entries + 1))" ] || [ -s "$WORK/tarerr" ]; then
    log "VERIFY FAILED: $OBJ size=$size listed=$listed expected=$((entries + 1)) $(head -c 200 "$WORK/tarerr")"
    alert "verify failed for $OBJ (listed $listed, expected $((entries + 1))); object kept for inspection"
    exit 1
fi
printf 'last_verified_backup=%s\nverified_at=%s\nsize_bytes=%s\nentries=%s\nformat=tar.zst-stream\n' \
    "$OBJ" "$(date -Is)" "$size" "$entries" >"$STATE/.last-good"
log "OK $OBJ compressed=$size entries=$entries $summary"
# keep 7 nightly + 4 weekly on R2 (Dustin 2026-10-27); only after a verified backup
python3 /usr/local/bin/hermes-backup-prune.py 2>&1 | while read -r l; do log "prune: $l"; done
