#!/bin/bash
# Roll ff-hermes back to v0.21.4 after deploy/switch.sh.
# Usage: sudo deploy/rollback.sh <preswitch-dir> [--restore-dbs]
#   default: old image + old compose (bind-mounted patches) on the CURRENT data - keeps everything
#            written since the switch. v0.21.4 opens a v0.23-migrated store (extra columns/tables are
#            ignored; the per-owner title index is the same one v0.21.4's patch creates).
#   --restore-dbs: also put back the pre-switch copies of every state DB (loses writes since the switch).
set -euo pipefail
PRE=${1:?preswitch dir printed by switch.sh}
D=/docker/ff-hermes; C=ff-hermes-ff-hermes-1
[ -f "$PRE/docker-compose.v0.21.4.yml" ] || { echo "no compose in $PRE" >&2; exit 1; }
touch /run/ff-hermes-switch.lock   # host guards stand down (installed by switch.sh)
docker stop -t 60 $C >/dev/null || true
if [ "${2:-}" = "--restore-dbs" ]; then
  ( cd "$PRE/db" && find . -name '*.db' -print0 | while IFS= read -r -d '' f; do
      rm -f "$D/data/$f-wal" "$D/data/$f-shm"; cp -a "$f" "$D/data/$f"; done )
  echo "restored $(cd "$PRE/db" && find . -name '*.db' | wc -l) databases"
fi
cp -a $D/docker-compose.yml "$PRE/docker-compose.v0.23.2-at-rollback.yml"
cp -a "$PRE/docker-compose.v0.21.4.yml" $D/docker-compose.yml
( cd $D && docker compose up -d --force-recreate )
rm -f /run/ff-hermes-switch.lock
sleep 20
docker exec -u hermes -e HERMES_HOME=/opt/data -d $C sh -c '/opt/hermes/.venv/bin/hermes gateway run --no-supervise >> /opt/data/logs/gateway-guard.out 2>&1'
echo "rolled back: $(docker inspect -f '{{.Config.Image}}' $C) health=$(curl -s -m 10 http://127.0.0.1:4861/api/health)"
echo "MCP clients: set ~/.claude.json hermes args back to [exec,-i,$C,hermes,mcp,serve]"
