# ff-hermes on srv1713099 — build, stage, switch, roll back

Branch `10ton/main` = upstream release tag (see `upstream.env`) + 10 Ton patch commits + `deploy/`.
The image is the upstream release image, pinned by digest, with the patched files copied in
(`build.sh`). Nothing is bind-mounted over `/opt/hermes` any more.
`uv` (pinned `UV_IMAGE` in `upstream.env`, copied to `/usr/local/bin/uv`) is baked in so production-toolkit `server/deploy.sh` can reinstall the tenton wheel in the `/opt/data` venvs.

## Patch series (rebased onto v1.0.0 on 2026-12-08, branch `upgrade/v1.0.0`; previously v0.23.6 on 2026-12-03)

Kept (one commit each, reason in the commit body):
- anthropic: native Anthropic requests read the key saved in FrameForge Admin settings › AI keys through `GET /api/v1/frameforge/ai-keys/anthropic`; the environment key remains the fallback. Set the same random `HERMES_AI_KEY_READ_TOKEN` in the Studio environment and in every Hermes profile's `.env` that uses native Anthropic (profile scopes do not inherit another profile's bearer). The endpoint URL is fixed to `https://frameforge.10ton.com`; no key or bearer belongs in git.
- dashboard-auth: SSO first, `prompt=login`, `/api/auth/verify` forwardAuth for `/cards`, foreign-issuer → re-login, profile ACL in the auth gate (now also on the session-token header path new in v0.23)
- profiles: per-user profile ACL (`hermes_cli/profile_acl.py`, map `/opt/data/crew-profile-map.json`)
- sessions: session privacy as one router dependency; no message previews on shared cards (v0.23.6: ported to the `store.sessions` API)
- state: per-owner unique session titles (index `idx_sessions_title_owner_unique`; v0.23.6: ported into `persistence/sqlite/_schema.py`, the old `hermes_state_schema.py` / `hermes_state_titles.py` are gone upstream; the unused `user_id=` title-lookup overloads were dropped)
- redact: `"Authorization": "Bearer …"` written as a JSON key (still leaks in upstream v0.23.6; regex now lives in `agent/redact_headers.py`)
- cli: CLI-created sessions attributed to the signed-in person
- active-sessions: a human claim preempts an automated one-shot turn
- providers: OpenAI-compatible routers use chat completions
- profiles: sidebar cache keyed by the caller's visible profiles
- cron: retry ladder recognises the provider-unreachable summary; run ledger keeps failures past eight hours

Hand-merged at v1.0.0 (the code moved; behaviour kept):
- `active_sessions.py`: upstream dropped the empty-key guard (an empty key now returns a disabled lease earlier), so the preempt block sits inside upstream's loop without the `if key:` wrapper
- `web_routers/profiles.py`: upstream moved the sidebar cache to `_sidebar_singleflight_cache(fingerprint=...)` around `_sidebar_sessions_payload`; the ACL filter and the cache key (`_acl_cache_token`) ride on that function's `request` argument
- `web_routers/sessions.py`: privacy gate and `_timeline_session_id(viewer)` kept next to upstream's transcript pool, `Response` and `tool_preview_chars`
- the privacy gate only guards the `legacy` dashboard sessions path: v1.0.0 defaults `dashboard.sessions` to `gateway`, so the config must pin `dashboard.sessions: legacy`
- `.github/workflows`: every upstream workflow stays deleted, including the ones v1.0.0 added

Dropped at v0.23.6:
- skills: `find_all_skills(include_editorial=)` (upstream no longer passes it)

Dropped at v0.23.2 (upstream covers them):
- bot_mode_dm truncation refusal / lane-busy / refusal receipts → compression markers are refused at the tool-dispatch boundary (`agent/tool_dispatch_helpers.py`), and DM delivery is now an async hand-off with a chain gate
- anthropic `sk-ant-usr-` keys → upstream #133856
- v0.22 client compat shims (`confirm_deep_truncate`, `idempotency_key`) → declared upstream

Known upstream divergence: tests that name `idx_sessions_title_unique` fail by design.

## Build

```
deploy/build.sh            # prints the tag and image id
```

## Staging

```
sudo rsync … /docker/ff-hermes/data/ /home/claude/hermes-staging/data/   # see "staging copy" below
sudo deploy/staging-prepare.sh /home/claude/hermes-staging/data          # blank messaging tokens, pause cron
sudo HERMES_IMAGE=<tag> docker compose -p ff-hermes-staging --env-file /docker/ff-hermes/.env \
  -f deploy/compose/docker-compose.staging.yml up -d
```

### v1.0.0 trial findings (2026-12-09, image `v1.0.0-10ton.b4dfe364b8`, copy 13 GB with caches/media excluded)

These are cutover steps, not just staging notes:

- `staging-prepare.sh` misses two Slack **user** tokens kept outside `.env`: `state/hermes-slack-user.json` and `state/slack-users/*.json`. Blank them on any copy.
- Set `dashboard.sessions: legacy` in `config.yaml` **before** the first v1.0.0 start. v1.0.0 defaults to `gateway`, and the session-privacy patch only guards the legacy path.
- The `state.db` schema is behind v1.0.0 (`no such column: sessions.project_id`). Because the 1.4 GB store is too big for the dashboard's 3 s online reconcile, session reads report the store unavailable until someone runs `hermes sessions repair` as the install owner (`docker exec -u hermes -e HERMES_HOME=/opt/data <c> /opt/hermes/.venv/bin/hermes sessions repair`). On the copy it took **42 s** and recovered all 4718 sessions. It writes a `state.db.malformed-backup-*` copy the same size as the store, so plan for disk.
- Never run the `hermes` CLI as root inside the container. Even `--help` creates root-owned lease dirs under `installs/`, and after that every `hermes` command run as the install owner fails with "install state is not writable".
- On first boot v1.0.0 downloads the default plugin `google` (the Gemini provider moved there) for every profile, and installs `qqbot` and `weixin` in the background. Production needs outbound network at cutover.
- A `dashboard` container no longer starts per-profile gateways ("reconcile: skipping (dashboard container)"). All 28 profiles show as stopped until the host guard (`ff-hermes-gateway-guard.sh`) starts them. Check that the guard's `gateway run --no-supervise` call still works on v1.0.0 before cutover.
- Bundled skill sync updated `hermes-agent` and `arxiv` and kept the user-modified `computer-use`. Skill counts match production: 171 shared, 253 profile-local, 19 production-toolkit, 33 dev-kit-core.
- Config schema migrates 56 → 57 on boot, with backups written under `backups/config/`.

### v1.0.0 production cutover (2026-12-09 13:23–13:40Z, Dustin's go "Switch now")

1. Pre-upgrade copies went to `/root/backups/ff-hermes/preupgrade-v100-20261209/`: the old compose (`docker-compose.v0236.yml`), the old `config.yaml.v0236`, the container inspect, and the new compose.
2. `touch /run/ff-hermes-switch.lock` paused the host guards, then `docker stop -t 60 ff-hermes-ff-hermes-1`.
3. With the container stopped, every `*.db` (98 files, 4.9 GB) was copied with cpio into `.../db`.
4. Set `dashboard.sessions: legacy` in `data/config.yaml` and `chown 99:100 data/pending_messages` (it was root-owned, so pending-message recovery failed). Swapped the image tag in the compose file.
5. `docker compose up -d --force-recreate`. The container took **6.5 min** to become healthy because the schema reconciled during that first boot, so `hermes sessions repair` afterwards reported "opens cleanly — no repair needed".
6. Started the gateway the way the guard does, then removed the lock. Slack (profile frameforge) and api_server connected about 2 min later, and all 28 profile gateways showed running.
7. Verified: one-shot "OK" from anthropic haiku (default), Ark (animation) and openai-api through ff-gateway; fleet-wake cron ran ok after the restart; `mcp-serve` plugin enabled; the host MCP bridge answers `channels_list`.

Rollback (until 2026-12-10 13:30Z only): put back `docker-compose.v0236.yml` and `config.yaml.v0236`, restore the `db/` tree over `data/` with the container stopped, and `docker compose up -d --force-recreate`.

After a day stable, with Dustin's OK, the `db/` tree, the staging copy and the pre-v1 snapshot were deleted on 2026-12-10 13:30Z. The compose and config backups and `container-inspect.json` remain in `/root/backups/ff-hermes/preupgrade-v100-20261209/`. The v0.23.6 image is gone too: the box's nightly `/etc/cron.d/docker-image-prune` runs `docker image prune -af --filter until=24h`, which removes any image no container uses once it is a day old. So a rollback is no longer a tag swap. It means rebuilding `v0.23.6-10ton.b121a3df1a` from that commit with `deploy/build.sh` (its `deploy/upstream.env` pins the upstream digest, which must still pull), and restoring `/opt/data` from the nightly R2 backup taken before the cutover, `r2-ff:frame-forge-backup/infra-backups/ff-hermes/ff-hermes-20261209.tar.zst` (written 03:25Z, about 10 hours before the switch; that job keeps 7 nightly plus 4 weekly copies, so this one ages out after about a month). Anything written after it is lost. Treat it as a new, planned change, not an emergency step.

For the next upgrade: a rollback image only survives the prune while a container references it. Re-tagging does not help, because `until=24h` compares the image's build time, not its tag time. Keep it with a stopped container that points at it (`docker create --name hermes-rollback-<version> <image>`; `prune -a` keeps images any container uses, running or not), or save it with `docker save` next to the data backup. Remove that container once the rollback window closes.

## Switch-over and rollback

Patch upgrades on the same data (v0.23.2 → v0.23.6): back up, set the new tag in
`/docker/ff-hermes/docker-compose.yml`, `docker compose up -d`, restart the gateway; rollback = the old tag.
See gbrain `projects/frameforge/handoffs/hermes-upgrade-v0236`. For the v0.21.4 switch see the gbrain handoff `projects/infra/handoffs/hermes-upgrade` for the exact commands used, the
state.db copy path and the old image digest. Rollback restores `compose/docker-compose.v0.21.4.yml`
(with the `.patched` files still in `/docker/ff-hermes`) and the pre-switch `state.db` copy.

## CI: the production overlay-build runner (exception)

Production runs no CI (2026-11-18), with ONE narrow exception approved by Dustin on 2026-11-18
("Prod, overlay build only (Recommended)"): `hermes-ci-runner.service` on srv1713099 builds this
repo's overlay image and nothing else.
- User `hermes-ci` (docker group), state `/var/lib/hermes-ci`, tarball + reset in `/opt/hermes-ci-runner`
  (installed by `deploy/host/hermes-ci-runner/install.sh <version>`). Ephemeral JIT runner, one job per
  start, registered only on `10-ton-productions/hermes-agent-10ton` with label `hermes-overlay`;
  CPUQuota 100%, MemoryMax 2G.
- Workflow `.github/workflows/10ton-image.yml` runs `deploy/build.sh` on pushes to `10ton/main`; the
  image lands in production's docker as `hermes-agent-10ton:<upstream>-10ton.<sha>`. Deploying it is
  still the manual, announced `deploy/switch.sh`.
- Upstream's workflows and dependabot config are removed on this branch.
- Off: `sudo systemctl disable --now hermes-ci-runner`.
