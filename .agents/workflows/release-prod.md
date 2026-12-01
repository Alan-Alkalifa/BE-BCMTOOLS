---
description: Release DEV-BCMTOOLS to PROD-BCMTOOLS through the gated pipeline
---

# /release-prod

1. Check DEV: the latest `Deploy DEV` run on `DEV-BCMTOOLS` is green (status `deploy-dev`) and
   the changes were tried on the DEV site.
2. Read the migrations since the last tag (`git diff --stat <last vYYYY.MM.DD>..origin/DEV-BCMTOOLS
   -- migrations/`): all additive. A drop or rename stops the release.
3. New environment variables since the last tag: on the PROD server's `/opt/bcm/.env` (or the
   PROD PC's `backend-prod\.env`) before the release.
4. Open a pull request `DEV-BCMTOOLS` → `PROD-BCMTOOLS` with the template filled in: what
   changes for users, migrations, variables, rollback plan. Backend before frontend when both
   change.
5. Merge (merge commit) as someone on `PROD_APPROVERS`, weekdays 09:00–16:00 WIB. Outside the
   window only a hotfix: *Deploy PROD* by hand with the reason.
6. Watch *Deploy PROD*: gate, CI, deploy (with runners: backup, migrate, health, 15-minute
   watch), tag `vYYYY.MM.DD`. Without runners follow the commands in the run's summary.
7. After: `/api/health` reports the release; on a problem run *Roll back backend* (no
   migration runs) and tell the team.

Use the `ci-cd-and-automation` skill if anything in the pipeline itself must change.
