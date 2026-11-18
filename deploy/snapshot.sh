#!/bin/bash
# Refresh deploy/snapshots from the live Hermes home (run on srv1713099 with sudo rights).
# Live config, SOUL.md and the ACL map are runtime state under /opt/data and are edited in place
# (by people and by Hermes itself); these copies are history, with secrets redacted.
set -euo pipefail
D=${HERMES_DATA:-/docker/ff-hermes/data}
out=$(cd "$(dirname "$0")" && pwd)/snapshots
sudo cat "$D/SOUL.md" >"$out/SOUL.md"
sudo cat "$D/crew-profile-map.json" >"$out/crew-profile-map.json"
sudo cat "$D/config.yaml" \
  | sed -E 's/^(\s*(client_secret|api_key|token|secret|password)\s*:\s*).+$/\1<redacted: live value in \/opt\/data\/config.yaml>/I' \
  | sed -E 's/(Bearer )[A-Za-z0-9_.-]{20,}/\1<redacted>/' >"$out/config.yaml"
if grep -n -E '\b(sk-[A-Za-z0-9]|xox[abp]-|ghp_|AIza|GOCSPX|gbrain_at_)' "$out"/*; then
  echo "snapshot.sh: a secret-shaped value survived redaction; not safe to commit" >&2; exit 1
fi
