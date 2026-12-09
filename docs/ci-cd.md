# CI/CD: DEV/name → DEV-BCMTOOLS → PROD-BCMTOOLS

The same path in both repos (FE-BCMTOOLS on Vercel, BE-BCMTOOLS on the on-premises servers).
The PRD is the Claude Doc *PRD: Production-grade CI/CD for BCM Tools*; this page is how to set it
up and use it.

| Step | What happens | Workflow |
| --- | --- | --- |
| Pull request DEV/name → DEV-BCMTOOLS | The checks below run; merging needs them green and 1 approval (squash) | `ci.yml` |
| Merge into DEV-BCMTOOLS | Backend: image `ghcr.io/<owner>/bcm-backend:<sha>` built once, deployed to the DEV server. Frontend: Vercel Preview, the DEV domain points at it. Both: health and smoke checks, then the commit gets the status `deploy-dev` | `deploy-dev.yml` |
| Release pull request DEV-BCMTOOLS → PROD-BCMTOOLS | Same checks plus `deploy-dev`; merge commit | `ci.yml` |
| Merge into PROD-BCMTOOLS | Gate: the merger is on `PROD_APPROVERS`, weekdays 09:00–16:00 WIB, the same files went green on DEV. Backend: the DEV image (no rebuild) on the PROD server. Frontend: Vercel production. Then tag `vYYYY.MM.DD` + GitHub Release | `deploy-prod.yml` |
| Something broke | Backend: `Roll back backend` (dev or prod, previous tag). Frontend: `Roll back frontend` (Vercel Instant Rollback) | `rollback.yml` |

Checks on every pull request (required by name in the branch rules):

- Backend (side by side, each with a time limit; details in *Backend quality gates* below):
  `lint` (ruff, lock files, actionlint, shellcheck, hadolint), `typecheck` (mypy, no new errors),
  `test` (pytest in four shards, coverage and results in the run's summary), `migrations` (empty
  MySQL 8.4 → `flask db upgrade`, one head, `flask db check`), `image` (prod image, Trivy scan,
  rehearsal of a server deploy, redeploy and rollback), `security` (pip-audit on the lock),
  `secrets` (gitleaks). CI also runs every Monday on DEV-BCMTOOLS.
- Frontend: `lint`, `typecheck`, `build`, `e2e` (Playwright UI on the nginx image), `security` (npm audit, a warning until `NPM_AUDIT_BLOCKING=true`), `secrets` (gitleaks).

## Backend quality gates

What each required check does, and what to do when it is red. No gate is skipped: fix the
cause, don't turn the rule off.

| Check | What it runs | When it is red |
| --- | --- | --- |
| `lint` | `ruff check`, `ruff format --check`; `scripts/ci/check-lock.sh` (the lock files match `requirements*.in`); actionlint on the workflows; shellcheck on the scripts; hadolint on the Dockerfile | `ruff check --fix . && ruff format .`; for the lock, the two `uv pip compile` commands in `requirements.in`; otherwise the message names the file and line |
| `typecheck` | `scripts/ci/typecheck.py`: mypy on `app/`, failing only on errors that are not in `scripts/ci/mypy-baseline.txt` (704 when it started) | fix the new error, or `# type: ignore[<code>]  # <why>` where mypy is wrong. After fixing old ones, `python scripts/ci/typecheck.py --update` and commit the smaller baseline |
| `test` | `scripts/ci/run-tests.sh` in four shards at once (`core`, `bianca`, `ra`, `scca`), each with pytest-xdist on every CPU; then the combined coverage, a results table and the failures in the run's summary, `coverage.xml` and JUnit files as artifacts | the summary lists each failure. A new test folder must be added to a shard in `run-tests.sh` (the check says so) |
| `migrations` | an empty MySQL 8.4 → one head → `flask db upgrade` → `flask db check` | see `docs/migrations.md` |
| `image` | builds the `prod` image; Trivy (HIGH/CRITICAL with a fix); then `scripts/ci/deploy-rehearsal.sh` runs `deploy/compose.server.yaml` through `scripts/server/deploy.sh` as a server does: first deploy, a second deploy with backup and migrations, the watch window, a rollback, and checks that the app runs as uid 10001 without capabilities and cannot change its code | Trivy: update the base image or the lock; accept a finding only in `.trivyignore` with a reason and a review date. Rehearsal: the step's logs and *Container logs* |
| `security` | `pip-audit` on the hashed `requirements.txt` | update the package in `requirements.in`, recompile the lock |
| `secrets` | gitleaks on the change | remove the secret and rotate it: it is in Git history now |

### Dependencies are locked

`requirements.in` and `requirements-dev.in` hold the ranges; `requirements.txt` and
`requirements-dev.txt` are compiled from them by uv with every version and hash pinned, for
Linux and Windows alike. The image and CI install the lock with `--require-hashes`, so a commit
always builds the same dependencies and a tampered package is refused. To add or update one:
change the `.in` file, run the two commands at the top of `requirements.in`, commit all four
files. Dependabot opens the weekly update pull requests; the Monday CI run's `security` check
catches a vulnerability published since.

### Pinned actions and tools

Every third-party action is pinned to a commit SHA, with the version in a comment (Dependabot
updates both). gitleaks, Trivy, hadolint and actionlint are downloaded by
`scripts/ci/install-tool.sh` and checked against the SHA-256 written there; update a tool by
changing its version and checksum together. The actions run on Node 24: a self-hosted runner
must be version **2.327.1 or newer**.

## Backend deploys: by hand now, by runner later

The repository variable **`BACKEND_RUNNERS`** chooses how the backend reaches DEV and PROD.

| `BACKEND_RUNNERS` | Deploy DEV | Deploy PROD | Roll back backend |
| --- | --- | --- | --- |
| not set (**today**: DEV and PROD on one PC with Docker Desktop) | CI, then status `deploy-dev`; you update DEV by hand | gate, CI, tag `vYYYY.MM.DD`; the run's summary lists the commands to update PROD by hand | refuses; check out the previous tag and rebuild (below) |
| `true` (a Linux server per environment with its self-hosted runner, step 3) | image built once, pushed to GHCR, deployed by `deploy.sh`: backup, migrations, health and smoke checks, then a 15-minute watch | the DEV image deployed by `deploy.sh` the same way, then the tag | starts the previous tag |

With the runners each deploy is a deployment of the GitHub environment `dev` or `prod`
(Settings > Environments): the history of what ran where, and on `prod` you can add required
reviewers as a second approval after the `PROD_APPROVERS` gate. The watch after a deploy
(`MONITOR_SECONDS`, repository variable, default 900; 0 turns it off) checks health every 30
seconds and rolls back to the previous tag by itself after three failures in a row or a restart
of the backend container.

By hand on the PC (PowerShell):

```powershell
# DEV, after a merge into DEV-BCMTOOLS
cd <BCMTOOLS>\backend;      git switch DEV-BCMTOOLS;  git pull --ff-only origin DEV-BCMTOOLS;  docker compose up -d --build
# PROD, after Deploy PROD tagged the release
cd <BCMTOOLS>\backend-prod; git switch PROD-BCMTOOLS; git pull --ff-only origin PROD-BCMTOOLS; docker compose up -d --build
curl.exe http://localhost:8002/api/health
# Roll back PROD: the previous tag (git tag --sort=-creatordate | Select-Object -First 3)
git switch --detach <previous tag>; docker compose up -d --build
```

The backend starts migrations itself (`RUN_MIGRATIONS=true`). Before a release with migrations,
back up the PROD database (DBeaver > Tools > Dump database, or `mysqldump` in the mysql container).
`compose.override.yaml`, `policy.yaml` and `.env` in `backend-prod` stay on the PC, never in Git.

## One-time setup

Do it in this order. Nothing here needs a secret written into a file in Git.

### 1. GitHub

1. If the repos are **private**, branch rules and environments need **GitHub Pro** (or Team) on
   the owner account. The PROD approval works on any plan: it is the `PROD_APPROVERS` check in
   `scripts/ci/prod-gate.sh`.
2. Install the GitHub CLI and `gh auth login` with an account that admins both repos.
3. From BE-BCMTOOLS:
   ```
   OWNER=Alan-Alkalifa PROD_APPROVERS=Alan-Alkalifa \
   DEV_DOMAIN=bcm-tools-dev.vercel.app PROD_URL=https://bcm-tools.vercel.app \
   bash scripts/github/apply-settings.sh
   ```
   It sets DEV-BCMTOOLS as the default branch, the rulesets for DEV-BCMTOOLS, PROD-BCMTOOLS and a
   read-only `main`, the variables, and asks for the four Vercel secrets (step 2 tells where they
   come from). Run it again after changing anything; it updates the same rules. **Run it again
   now**: the backend's required checks gained `typecheck`.
   Check afterwards that a pull request with a red check cannot be merged (the merge button is
   greyed out). If it can, the rules are not active: on a private repo they need GitHub Pro.
4. Delete the old Azure variables in both repos (Settings > Secrets and variables > Actions):
   `AZURE_*`, `ACR_NAME`, `*_APP_NAME`, `APP_URL`, `BACKEND_URL`, `DEPLOY_RUNNER`.

### 2. Vercel (frontend)

1. One project for FE-BCMTOOLS (framework Nuxt, build command `npm run build`). On the computer:
   `npx vercel link` in the frontend folder; `.vercel/project.json` then holds `orgId` and
   `projectId` (the folder is in `.gitignore`).
2. Environment variables (Settings > Environment Variables):

   | Name | Preview (= DEV) | Production |
   | --- | --- | --- |
   | `BACKEND_URL` | `https://<DEV ngrok domain>` | `https://<PROD ngrok domain>` |
   | `BACKEND_EDGE_KEY` (sensitive) | the DEV server's `BACKEND_EDGE_KEY` | the PROD server's `BACKEND_EDGE_KEY` |
3. Deployment Protection: Vercel Authentication on (Standard Protection). Then *Protection Bypass
   for Automation* → generate → that value is the GitHub secret `VERCEL_AUTOMATION_BYPASS_SECRET`
   (the smoke tests use it to open the protected DEV preview).
4. A token for GitHub Actions: Account Settings > Tokens, scope = the project's team → GitHub
   secret `VERCEL_TOKEN`.
5. The Hobby plan is for **personal, non-commercial use** and has no team members; check that with
   Vercel before PROD goes live (Pro is the paid plan).

### 3. Each server (DEV, then PROD)

1. Docker Engine with the compose plugin **2.20 or later**, and outbound HTTPS to `github.com`,
   `*.actions.githubusercontent.com`, `ghcr.io`, `pkg-containers.githubusercontent.com` and
   ngrok (`*.ngrok.com`, `*.ngrok-agent.com`).
2. A user for deploys, not root: `sudo useradd -m -G docker bcm-deploy`;
   `sudo mkdir -p /opt/bcm && sudo chown bcm-deploy: /opt/bcm`.
3. `/opt/bcm/.env` from `.env.example.production` (all of it, including the *CI/CD server
   deploys* part at the end): `APP_ENV=dev` or `prod`, own `SECRET_KEY`,
   `SETTINGS_ENCRYPTION_KEY`, `BACKEND_EDGE_KEY`, `NGROK_AUTHTOKEN`, `NGROK_URL`, database. Then
   `chmod 600 /opt/bcm/.env`. Keep `SETTINGS_ENCRYPTION_KEY` in the team's vault too.
   A building's address lists are read from `www.emsifa.com` (`WILAYAH_BASE_URL`,
   `WILAYAH_TIMEOUT_SECONDS`) and its nearby emergency places from `api.geoapify.com`, else
   `overpass-api.de` (`GEOAPIFY_API_KEY`, `GEOAPIFY_URL`, `GEOAPIFY_TIMEOUT_SECONDS`,
   `GEOAPIFY_GEOCODE_URL`, `GEOAPIFY_DAILY_CREDITS`, `EMERGENCY_PLACES_SCHEDULED`,
   `NEARBY_DAILY_LIMIT`, `OVERPASS_URL`, `OVERPASS_TIMEOUT_SECONDS`); allow all three, and run
   `flask ra sync-wilayah` once after the first deploy. Set the Geoapify key (free at
   `myprojects.geoapify.com`) and `OVERPASS_USER_AGENT` (the app's name and a team mailbox, as
   OpenStreetMap's usage policy asks).
4. Registry login as `bcm-deploy`: a GitHub token (classic) with only `read:packages`, then
   `echo <token> | docker login ghcr.io -u <github login> --password-stdin`.
5. The runner (GitHub > BE-BCMTOOLS > Settings > Actions > Runners > New self-hosted runner,
   Linux): follow the commands shown, as `bcm-deploy`, in `/home/bcm-deploy/actions-runner`; at
   `config.sh` give the label **`bcm-dev`** (DEV server) or **`bcm-prod`** (PROD server); then
   `sudo ./svc.sh install bcm-deploy && sudo ./svc.sh start`. Self-hosted runners stay on this
   **private** repo only: on a public repo anyone's pull request could run code on the server.
6. The first deploy: merge anything into DEV-BCMTOOLS (or Actions > Deploy DEV > Run workflow).
   The first run on a server has nothing to back up and no previous tag.

### 4. ngrok

One reserved domain per environment (dashboard.ngrok.com > Domains) and the authtoken of the
account on each server. Check that the plan includes two reserved domains and Traffic Policy.
`deploy/ngrok-policy.template.yml` keeps the endpoint to `/api/*` and refuses calls without
`x-bcm-edge-key`; deploy.sh writes it with the server's key on every deploy.

## Day to day

- **Feature:** push to DEV/name, open a pull request into DEV-BCMTOOLS, get the checks green and
  one approval, squash merge. DEV updates by itself in about 10–15 minutes.
- **Release:** a pull request DEV-BCMTOOLS → PROD-BCMTOOLS in each repo that changed (backend
  first), filled-in template, merge commit by someone on `PROD_APPROVERS`, weekdays 09:00–16:00
  WIB. Outside the window the run stops at the gate; run *Deploy PROD* by hand later.
- **Hotfix:** branch `hotfix/<name>` from PROD-BCMTOOLS → *Deploy DEV* by hand on that branch →
  pull request into PROD-BCMTOOLS → merge (outside the window: *Deploy PROD* by hand with the
  reason) → merge PROD-BCMTOOLS back into DEV-BCMTOOLS the same day.
- **Migrations:** only additive in one release (new tables, nullable columns, indexes). A rename or
  drop waits until no running version uses the old shape; a rollback starts old code on the new
  schema.

## When something goes wrong

- **A backend deploy fails its health check, or degrades in the 15 minutes after:** deploy.sh
  starts the previous tag again by itself and the run fails; the logs of the run show the
  container logs. The migrations of the failed release stay (they are additive), so the
  previous tag runs on the new schema.
- **Roll back the backend later:** Actions > *Roll back backend* > server, tag (empty = previous).
  No migration runs.
- **Roll back the frontend:** Actions > *Roll back frontend* (or the Vercel dashboard > Instant
  Rollback). After a rollback Vercel keeps the production domains on the old deployment: the next
  release must be promoted (`vercel promote <deployment url>`, or *Undo Rollback* in Vercel), and
  the deploy job says so if it times out on `/version.json`.
- **Restore the database:** backups are `/opt/bcm/backups/bcm-<time>-before-<tag>.sql.gz` (14 days).
  Stop the app, restore, start the matching tag:
  ```
  cd /opt/bcm && C="docker compose --project-name bcm --env-file .env -f compose.server.yaml"
  TAG=$(cat current.tag) BACKEND_IMAGE=ghcr.io/<owner>/bcm-backend $C stop backend scheduler ngrok
  gunzip -c backups/<file>.sql.gz | $C exec -T mysql sh -c 'mysql -u root -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE"'
  ```
  then *Roll back backend* to the tag in the backup's name. Only with BCM's agreement: changes made
  after the backup are lost.
- **Where things are on a server:** `/opt/bcm/.env`, `compose.server.yaml`, `ngrok-policy.yml`,
  `current.tag`, `previous.tag`, `backups/`.
