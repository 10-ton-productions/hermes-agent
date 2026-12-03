# hermes-agent-10ton roadmap

| Item | Status | Owner | Next step | Detail |
|---|---|---|---|---|
| Production upgrade v0.23.2 → v0.23.6 (security bumps: oauthlib, opentelemetry, tornado) | in progress 2026-12-03 | session "hermes-upgrade-v0236" (DevKit card `hermes-upgrade-v0236`) | patched-area tests, then swap prod at a quiet moment holding the distill lock | branch `10ton/rebase-v0.23.6`, image `hermes-agent-10ton:v0.23.6-10ton.<sha>`, `deploy/RUNBOOK.md`, gbrain `projects/frameforge/handoffs/hermes-upgrade-v0236` |
