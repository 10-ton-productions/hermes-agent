#!/bin/bash
# Install the overlay-build runner on srv1713099. Usage: sudo deploy/host/hermes-ci-runner/install.sh <runner-version>
set -euo pipefail
V=${1:?runner version, e.g. 2.338.2}
here=$(cd "$(dirname "$0")" && pwd)
id hermes-ci >/dev/null 2>&1 || useradd --system --home-dir /var/lib/hermes-ci --shell /usr/sbin/nologin hermes-ci
install -d -m 700 -o hermes-ci -g hermes-ci /var/lib/hermes-ci
install -d -m 755 /opt/hermes-ci-runner
[ -f /opt/hermes-ci-runner/actions-runner.tar.gz ] || curl -fsSL -o /opt/hermes-ci-runner/actions-runner.tar.gz \
  "https://github.com/actions/runner/releases/download/v$V/actions-runner-linux-x64-$V.tar.gz"
install -m 755 "$here/reset.sh" /opt/hermes-ci-runner/reset.sh
install -m 644 "$here/hermes-ci-runner.service" /etc/systemd/system/hermes-ci-runner.service
systemctl daemon-reload
systemctl enable --now hermes-ci-runner.service
