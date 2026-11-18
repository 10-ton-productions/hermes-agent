#!/bin/bash
# Switch production ff-hermes from v0.21.4 (bind-mounted patches) to the 10 Ton v0.23.2 image.
# Usage: sudo deploy/switch.sh <image-tag>      (prints every step; stops at the first failure)
# Rollback: sudo deploy/rollback.sh <preswitch-dir>   (the dir this script prints)
set -euo pipefail
TAG=${1:?image tag, e.g. hermes-agent-10ton:v0.23.2-10ton.<sha>}
REPO=$(cd "$(dirname "$0")/.." && pwd)
D=/docker/ff-hermes
C=ff-hermes-ff-hermes-1
TS=$(date -u +%Y%m%dT%H%M%SZ)
PRE=/root/backups/ff-hermes/preswitch-$TS
say() { printf '%s switch: %s\n' "$(date -u +%FT%TZ)" "$*"; }

docker image inspect "$TAG" >/dev/null
[ "$(docker inspect -f '{{.Config.Image}}' $C)" = "nousresearch/hermes-agent@sha256:eaa1c0b93eea54dadb8b072ffaffd569f93af444eacc2f3a0a2a9cca6932792b" ] \
  || { say "running image is not the expected v0.21.4 digest; refusing"; exit 1; }

say "1/7 pre-switch copies -> $PRE"
mkdir -p "$PRE"
cp -a $D/docker-compose.yml "$PRE/docker-compose.v0.21.4.yml"
docker inspect $C >"$PRE/container-inspect.json"

say "2/7 pause host guards (they honour /run/ff-hermes-switch.lock), stop the container"
install -m 755 "$REPO/deploy/host/ff-hermes-container-guard.sh" /usr/local/bin/ff-hermes-container-guard.sh
install -m 755 "$REPO/deploy/host/ff-hermes-gateway-guard.sh" /usr/local/bin/ff-hermes-gateway-guard.sh
touch /run/ff-hermes-switch.lock
sleep 30   # let a guard run already in flight finish
say "    stopping $C"
docker stop -t 60 $C >/dev/null

say "3/7 consistent copies of every state DB (container stopped, so plain copies are consistent)"
( cd $D/data && find . -name '*.db' -size +0 -not -path './backups/*' -not -path './state/hh-frame-lineage/*' -print0 \
    | cpio -0 -pdm --quiet "$PRE/db" )
du -sh "$PRE/db"

say "4/7 install new compose (old kept as docker-compose.v0.21.4.yml)"
cp -a $D/docker-compose.yml $D/docker-compose.v0.21.4.yml
sed "s|\${HERMES_IMAGE:?set HERMES_IMAGE in .env}|$TAG|" "$REPO/deploy/compose/docker-compose.yml" >$D/docker-compose.yml
grep -q "image: $TAG" $D/docker-compose.yml

say "5/7 start v0.23.2 (upstream migrations run on first open)"
( cd $D && docker compose up -d --force-recreate )
timeout 300 bash -c "until [ \"\$(docker inspect -f '{{.State.Health.Status}}' $C)\" = healthy ]; do sleep 5; done"
docker exec -u hermes -e HERMES_HOME=/opt/data -d $C sh -c '/opt/hermes/.venv/bin/hermes gateway run --no-supervise >> /opt/data/logs/gateway-guard.out 2>&1'

say "6/7 mcp-serve plugin (hermes mcp serve moved out of core in v0.23)"
docker exec -u hermes -e HERMES_HOME=/opt/data $C sh -c 'hermes plugins install mcp-serve >/dev/null 2>&1 || true; hermes plugins enable mcp-serve'

rm -f /run/ff-hermes-switch.lock
say "7/7 done. health: $(curl -s http://127.0.0.1:4861/api/health)"
say "ROLLBACK: sudo $REPO/deploy/rollback.sh $PRE"
