#!/bin/bash
# Make a staging data copy inert toward the outside world before its container starts:
# blank every messaging-platform token (root and per-profile .env) and pause every cron job.
# Usage: sudo deploy/staging-prepare.sh /home/claude/hermes-staging/data
set -euo pipefail
D=${1:?staging data dir}
[ "$(readlink -f "$D")" != /docker/ff-hermes/data ] || { echo "refusing: that is the live data dir" >&2; exit 1; }
find "$D" -maxdepth 3 -name .env -type f -print0 | while IFS= read -r -d '' f; do
  sed -i -E 's/^((SLACK|TELEGRAM|DISCORD|WHATSAPP|SIGNAL|MATRIX|MATTERMOST|EMAIL|SMS|TWILIO)[A-Z_]*)=.*/\1=/' "$f"
done
# Slack user tokens (posting as a person) live outside .env, in state/hermes-slack-user.json and state/slack-users/.
{ grep -rlE 'xox[abp]-[0-9]' "$D/state" --include='*.json' 2>/dev/null || true; } | while IFS= read -r f; do
  sed -i -E 's/xox([abp])-[0-9A-Za-z-]+/xox\1-REDACTED-STAGING/g' "$f"
done
find "$D" -maxdepth 4 -path '*/cron/jobs.json' -type f -print0 | while IFS= read -r -d '' f; do
  python3 - "$f" <<'PY'
import json, sys
p = sys.argv[1]; d = json.load(open(p))
jobs = d.get("jobs", d) if isinstance(d, dict) else d
n = 0
for j in (jobs if isinstance(jobs, list) else []):
    if isinstance(j, dict) and j.get("enabled", True):
        j["enabled"] = False; j["paused_reason"] = "staging copy"; n += 1
json.dump(d, open(p, "w"), indent=2)
print(f"paused {n} cron jobs in {p}")
PY
done
left=$( { grep -rhoE '^(SLACK|TELEGRAM)[A-Z_]*=.+' --include=.env "$D" 2>/dev/null; grep -rhoE 'xox[abp]-[0-9]' "$D/state" --include='*.json' 2>/dev/null; true; } | wc -l)
echo "messaging tokens left: $left"
[ "$left" = 0 ]
