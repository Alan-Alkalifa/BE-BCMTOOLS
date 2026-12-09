---
trigger: glob
globs: .github/**, scripts/**, deploy/**, Dockerfile, .dockerignore, .trivyignore, compose*.yaml, docker-entrypoint.sh, gunicorn.conf.py
---

# CI/CD, Docker and deploys

Use the `ci-cd-and-automation` skill for any change here. Guide: `docs/ci-cd.md`.

## Pipelines (`.github/workflows/`)

- The required checks are matched **by job name**: `lint`, `typecheck`, `test`, `migrations`,
  `image`, `security`, `secrets`. Renaming or removing one silently drops it from the branch
  rules; add a new check by name in `scripts/github/apply-settings.sh` too.
- Third-party actions are pinned to a full commit SHA with the version in a comment
  (`uses: actions/checkout@<sha> # v7.0.1`); never `@v4` or `@main`. Find the SHA with
  `git ls-remote --tags https://github.com/<owner>/<repo>` (the `^{}` line for annotated tags).
- Tools are downloaded only by `scripts/ci/install-tool.sh`, with version and SHA-256 together,
  in a step of their own: a tool is on PATH only from the next step (`GITHUB_PATH`).
- `permissions: contents: read` at the top; grant more per job, only what it needs. Every job
  has `timeout-minutes`.
- **Never put `${{ inputs.* }}`, `${{ github.event.* }}` or any user-controlled value inside a
  `run:` script.** Pass it through `env:` and quote it (`"$TAG"`); validate its shape.
- Secrets come from GitHub secrets or the server's `/opt/bcm/.env`, never from files in Git. CI
  uses throwaway credentials only.
- Shell scripts start with `set -euo pipefail` and pass shellcheck; workflows pass actionlint.

## Image (`Dockerfile`, `.dockerignore`)

- Base image pinned to a patch release (`python:3.12.16-slim-trixie`); Dependabot updates it.
  The build applies Debian's security updates (`apt-get upgrade`), so a fix published after
  the base image does not wait for its rebuild. Never `apt-get install` extra packages
  without a reason in the pull request.
- Dependencies only from the lock: `pip install --require-hashes --no-deps -r requirements.txt`.
- The app runs as `USER 10001:10001`; the code is owned by root and read-only to it; bytecode is
  compiled at build. Nothing in the image writes under `/app`.
- `.dockerignore` is an allow-list. A new file or folder the app reads at runtime must be added
  there (`!path/`), or it is missing in production while every test passes.
- No secrets, `.env` files, tests or docs in the image; no `HEALTHCHECK` in the image (each compose
  service declares its own).

## Compose and servers

- `deploy/compose.server.yaml` is what DEV and PROD run, through `scripts/server/deploy.sh`
  only. Keep its hardening: `cap_drop: [ALL]`, `no-new-privileges`, `init: true` on the
  scheduler, pinned `mysql`/`redis` images, logs capped, ports on 127.0.0.1.
- The scheduler loop (BMKG poll and `flask ra sync-emergency-places --if-due` every 2 minutes, the
  second silent when nothing is due; SCCA, RA and BIA reminders every 15th run; Media Cloud's
  history every 5th run) is
  in `compose.yaml` and `deploy/compose.server.yaml`; change both together.
- `deploy.sh` order stays: pull → backup → migrate once → start → health and version → smoke →
  watch (`MONITOR_SECONDS`) → keep, or start the previous tag. CI's `image` job runs this script
  with the real compose file (`scripts/ci/deploy-rehearsal.sh`), so a broken change shows on the
  pull request.
- PROD is reached only through `deploy-prod.yml` (approver, weekdays 09:00–16:00 WIB, the same
  tree green on DEV). Never deploy to PROD by hand except to recover, and say so in the team.
