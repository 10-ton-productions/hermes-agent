# hermes-agent-10ton roadmap

| Item | Status | Owner | Next step | Detail |
|---|---|---|---|---|
| Rebase onto upstream v1.0.0 "Olympus" (V2 of DevKit card `ff-hermes-staged-upgrade-to-upstream-hermes-agent-v1-0-0`) | Rebase verified (scoped tests green; 3 tests updated for 10 Ton behaviour); PR open, label `hold`; no deploy | DevKit card above | Next: trial container from the deploy staging compose on a COPY of `/docker/ff-hermes/data`, run the 53-row checklist; cutover only on Dustin's go | branch `upgrade/v1.0.0`, `deploy/RUNBOOK.md` (hand-merge notes), PR body UPGRADE-NOTES |
| Production upgrade v0.23.2 → v0.23.6 (security bumps: oauthlib, opentelemetry, tornado) | LIVE 2026-12-03 05:30Z | session "hermes-upgrade-v0236" (DevKit card `hermes-upgrade-v0236`) | point `10ton/main` at this branch (old main kept as `10ton/main-v0.23.2`); remove `/root/backups/ff-hermes/preupgrade-v0236-20261203T052518Z` after a week | branch `10ton/rebase-v0.23.6`, image `hermes-agent-10ton:v0.23.6-10ton.f8b0c38533`, `deploy/RUNBOOK.md`, gbrain `projects/frameforge/handoffs/hermes-upgrade-v0236` |
