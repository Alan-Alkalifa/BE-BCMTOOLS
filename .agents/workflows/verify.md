---
description: Run every CI quality gate locally before a push or pull request (lint, typecheck, tests, migrations, lock)
---

# /verify

Run from the repo root with `.venv` active (PowerShell). Stop at the first failure, fix the
cause (never the rule), then run that step again.

1. Dependencies match the lock:
   `python -m pip install --require-hashes --no-deps -r requirements-dev.txt`
2. Format and lint:
   `python -m ruff format .` then `python -m ruff check .`
   (`ruff check --fix .` for the automatic fixes; long lines and naming by hand).
3. Types: `python scripts/ci/typecheck.py`. A new error: fix it, or `# type: ignore[<code>]`
   with the reason when mypy is wrong. A "fixed" notice: run it with `--update` and commit the
   smaller `scripts/ci/mypy-baseline.txt`.
4. Tests: `python -m pytest -n auto -q`. For a quick loop first run only the module you
   changed (`python -m pytest -n auto tests/ra`), but finish with the whole suite.
5. Migrations: `python scripts/check_heads.py` (one head). If you added a migration and Docker
   runs: `docker compose up -d mysql`, then `flask db upgrade` and `flask db check`.
6. If `requirements*.in` changed: recompile both locks (commands at the top of
   `requirements.in`) and check that `git diff` shows only the packages you meant.
7. If `.github/`, `scripts/`, `Dockerfile` or compose files changed, and the tools are
   installed (Git Bash or WSL): `actionlint`, `shellcheck scripts/*/*.sh`,
   `hadolint Dockerfile`; otherwise CI's `lint` and `image` jobs check them.
8. `git status`: nothing generated is staged (`test-results/`, `.coverage*`, `graphify-out/`,
   `.env`), and no secret is in the diff (`git diff --cached`).

Report each step's result in one line. All green means CI's `lint`, `typecheck`, `test`,
`migrations` and `security` should pass; `image` and `secrets` run only in CI.
