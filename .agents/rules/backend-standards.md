---
trigger: always_on
---

# BE-BCMTOOLS backend standards

The BCM Tools API for CIMB Niaga: Flask 3, SQLAlchemy 2, Pydantic 2, Alembic (Flask-Migrate),
MySQL 8.4 (in-memory SQLite in tests), Redis sessions, gunicorn, Python 3.12. Modules: `auth`,
`admin`, `scca`, `ra` (RA HO, RA Branch, Sites), `bianca` (BIA), `tasks`.

## Where things go

| Path | Holds |
| --- | --- |
| `app/api/<module>/` | Routes on `api_bp`: permission decorator, `body(Schema)`, one service call, `jsonify`. No business logic. |
| `app/services/<module>/` | Business logic, queries, calculators, imports, reports. Testable without a request. |
| `app/models/<module>/` | SQLAlchemy models (`Mapped[...]`, `mapped_column`). |
| `app/schemas/<module>/` | Pydantic request schemas (`...In`). |
| `app/docs/openapi.yaml` | Every route, documented (tests/test_docs.py fails otherwise). |
| `migrations/versions/` | Alembic revisions, `YYYY_MM_DD_HHMM-<rev>_<slug>.py`; seed data in `migrations/data/`. |
| `tests/<module>/` | pytest, one `test_<module>_<area>.py` per area. |
| `scripts/ci/`, `.github/`, `deploy/`, `Dockerfile`, `compose*.yaml` | CI/CD and runtime (see the ci-cd-docker rule). |

## Non-negotiables

1. **Every gate passes before a push**: `lint`, `typecheck`, `test`, `migrations`, `image`,
   `security`, `secrets` (docs/ci-cd.md > Backend quality gates). Run `/verify`. Never disable a
   rule, skip a test or widen a baseline to get green: fix the cause.
2. **The API only grows**: new endpoints and optional fields. Never rename or remove what the
   deployed frontend uses (frontend and backend deploy independently).
3. **Migrations are additive and idempotent**, one head, never edited after they ran anywhere
   (expand first, contract in a later release). See the migrations rule.
4. **Access is checked on the API**: `@require_permission("<module>.<action>")` on every route
   that needs it; a hidden menu is not a check.
5. **Configuration comes from environment variables** (`app/config.py`). No secret, key or
   password in code, tests, fixtures or commits; a new variable goes into `.env.example.*` and
   docs/ci-cd.md.
6. **Dependencies are locked**: change `requirements*.in`, recompile the hashed lock files, never
   edit a lock by hand (`/add-dependency`).
7. **Small changes, one concern per commit**, on `DEV/<name>`, through a pull request into
   `DEV-BCMTOOLS`. Merge `DEV-BCMTOOLS` into your branch often (`/sync-dev`).
8. **Sites configuration is closed.** Administration > Sites configuration keeps only Disaster or
   incident and Earthquakes (`app/api/ra/sites_config.py`: `bmkg` and `hazard-types`; a test fails
   on another route). Don't add routes or settings to it. New live settings go to RA configuration
   as a live tab (`app/api/ra/live_sources.py` is the example), or to the page they belong to.

## Commands (PowerShell, from the repo root, `.venv` active)

```powershell
python -m ruff check . ; python -m ruff format .      # lint and format
python scripts/ci/typecheck.py                        # mypy: no error beyond the baseline
python -m pytest -n auto                              # the whole suite on every CPU
python scripts/check_heads.py                         # one migration head
```

Tools run at the versions in `requirements-dev.txt` (ruff 0.17, mypy, pytest-xdist); install
with `pip install --require-hashes --no-deps -r requirements-dev.txt`.

## Writing style

- Line length 100, ruff rules E, F, I, B, UP, S (`pyproject.toml`).
- Docstrings and comments in plain English say *what* the code is for and *why* (the business
  rule, the workbook cell, the regulation), as the existing modules do. No commented-out code.
- Names say what the thing is in BCM terms (`approve_on_behalf`, `residual_level`), not `data2`.
- Reuse what exists before writing a helper: `app/services/common.py`, `app/api/<module>/common.py`,
  `app/services/sanitize.py`, `app/services/reports/`.

## Skills in this repo (`.agents/skills/`)

- `ci-cd-and-automation`: any change to pipelines, gates or deploys.
- `security-review`: before a pull request that touches auth, permissions, uploads, imports,
  exports, SQL, secrets or external calls.
- `graphify`: a map of the code (`graphify-out/`, not in Git) to find what a change touches.

**On every task:** graphify before changing code (`graphify update .`, then query/explain/path);
security-review on the diff before every commit, fixing confirmed findings. These are a standing
step of every task, not only of a pull request.
