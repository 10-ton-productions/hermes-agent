#!/bin/bash
# hermes-ci-runner reset (root, before every start): wipe the last job, mint a one-job JIT config.
# Scope: repo 10-ton-productions/hermes-agent-10ton only, label hermes-overlay (overlay build only;
# Dustin 2026-11-18 "Prod, overlay build only (Recommended)"). The gh token stays with root.
set -euo pipefail
REPO=10-ton-productions/hermes-agent-10ton
LABELS='["self-hosted","linux","x64","hermes-overlay"]'
S=/var/lib/hermes-ci
export GH_CONFIG_DIR=/home/claude/.config/gh-dustin GH_NO_UPDATE_NOTIFIER=1 HOME=/root
GH=/usr/bin/gh
install -d -m 700 -o hermes-ci -g hermes-ci "$S/runner" "$S/home"
find "$S/runner" "$S/home" -mindepth 1 -delete
tar -xzf /opt/hermes-ci-runner/actions-runner.tar.gz -C "$S/runner"
$GH api "repos/$REPO/actions/runners" -q '.runners[] | select(.name|startswith("hermes-overlay-")) | select(.status=="offline") | .id' \
  | xargs -r -I{} $GH api -X DELETE "repos/$REPO/actions/runners/{}" >/dev/null || true
name="hermes-overlay-$(date +%s)"
$GH api -X POST "repos/$REPO/actions/runners/generate-jitconfig" \
  --input <(printf '{"name":"%s","runner_group_id":1,"work_folder":"_work","labels":%s}' "$name" "$LABELS") \
  -q .encoded_jit_config > "$S/runner/.jit"
chmod 600 "$S/runner/.jit"; chown -R hermes-ci:hermes-ci "$S/runner"
