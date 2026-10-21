# BCM Tools — Backend

Flask API for BCM Tools. It signs users in with Microsoft Entra ID, calls Microsoft Graph on their behalf, and stores application data in MySQL.

The companion frontend lives in a separate repository (`bcm-frontend`). In every environment the browser talks only to the frontend; the frontend's nginx forwards `/api/*` and `/auth/*` to this service, so the session cookie is always first-party and the backend is never exposed directly.

---

## Contents

- [Tech stack](#tech-stack)
- [Architecture](#architecture)
- [Project structure](#project-structure)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Authentication](#authentication)
- [Microsoft Graph](#microsoft-graph)
- [API reference](#api-reference)
- [SCCA module](#scca-module)
- [RA module](#ra-module)
- [Database and migrations](#database-and-migrations)
- [Testing and linting](#testing-and-linting)
- [Docker images](#docker-images)
- [CI/CD](#cicd)
- [Azure setup](#azure-setup)
- [Compatibility with the frontend](#compatibility-with-the-frontend)
- [Troubleshooting](#troubleshooting)

---

## Tech stack

| Concern | Choice |
|---|---|
| Language | Python 3.12 |
| Web framework | Flask 3 (app factory + blueprints) |
| WSGI server | gunicorn 23 |
| Auth | MSAL for Python (OAuth 2.0 authorization code flow with PKCE, confidential client) |
| Sessions | Flask-Session 0.8, server-side in Redis |
| ORM / migrations | SQLAlchemy 2, Flask-SQLAlchemy, Flask-Migrate (Alembic) |
| Database | MySQL 8.4 (Azure Database for MySQL Flexible Server in Azure) |
| Graph HTTP client | httpx |
| Tests / lint | pytest, respx, ruff |

## Architecture

```mermaid
flowchart LR
    Browser --> FE["Frontend (nginx)"]
    FE -->|"/api, /auth"| API["Flask (gunicorn)"]
    API --> Redis[("Redis: sessions + MSAL token cache")]
    API --> MySQL[("MySQL")]
    API --> Entra["Entra ID"]
    API --> Graph["Microsoft Graph"]
```

Key design decisions:

- **Backend-for-frontend auth.** Access and refresh tokens never reach the browser. They live in the MSAL token cache, which is stored inside the server-side session in Redis. The browser only holds an `HttpOnly` session cookie (`bcm_session`).
- **Delegated Graph permissions.** Graph is always called as the signed-in user. Emails are sent from that user's mailbox. There is no unattended/background Graph access (see [Microsoft Graph](#microsoft-graph)).
- **Configuration from environment variables only.** The same image runs in every environment; Azure App Service supplies settings, with secrets as Key Vault references.
- **Stateless app instances.** Sessions are in Redis, so you can run several instances behind a load balancer.

## Project structure

```text
backend/
├── app/
│   ├── __init__.py        # create_app(): config, logging, extensions, blueprints, error handlers
│   ├── config.py          # Reads all settings from environment variables
│   ├── extensions.py      # db, migrate, server_session singletons
│   ├── log.py             # Logging to stdout, level from LOG_LEVEL
│   ├── errors.py          # JSON error responses for every 4xx/5xx
│   ├── auth.py            # /auth routes, token cache, login_required, require_role
│   ├── graph.py           # GraphClient: retries, paging, user/manager/mail helpers
│   ├── api/               # /api blueprint, one module per domain
│   │   ├── __init__.py    # api_bp; imports the route modules
│   │   ├── health.py      # /api/health, /api/health/ready
│   │   ├── common.py      # Shared request/response helpers
│   │   ├── ra.py          # /api/ra/* (RA locations and assessments)
│   │   ├── scca.py        # /api/scca/* (SCCA assessments)
│   │   └── users.py       # /api/me, /api/me/profile, /api/me/photo
│   ├── docs/              # Swagger UI at /api/docs; openapi.yaml is the API spec
│   ├── models/            # SQLAlchemy models (imported at startup for Alembic)
│   ├── schemas/           # Pydantic request bodies (invalid input → 422)
│   ├── services/          # Business logic, independent of Flask request/session
│   │   ├── users.py       # One module per small domain …
│   │   ├── common.py      # Helpers shared by the assessment modules
│   │   ├── ra/            # RA: calculator.py (pure scoring), formula.py, assessments.py, locations.py
│   │   └── scca/          # … a package when a domain has several modules
│   │       ├── assessments.py   # Create/update/delete, recompute, validation
│   │       ├── calculator.py    # Pure scoring (no Flask, no database)
│   │       ├── formula.py       # Loads the active formula version from the database
│   │       ├── recovery.py      # Allowed recovery values and gap checks
│   │       └── reports/         # Excel and PDF exports (see "Reports" below)
│   └── migrate.py         # Runs migrations under a MySQL lock (used at startup)
├── migrations/            # Alembic environment; revisions in migrations/versions/,
│   │                      # named YYYY_MM_DD_HHMM-<revision>_<slug>.py so they sort by date
│   └── data/              # Seed data loaded by data migrations (SCCA V4.2, RA 2025-r4)
├── tests/                 # pytest suite (no MySQL/Redis/Graph needed)
│                          # conftest.py: app, client, sign_in() and the signed_in fixture
│                          # scca_seed.py: V4.2 seed loader and the workbook's sample assessment
│                          # test_<domain>_<area>.py, e.g. test_scca_api.py, test_scca_reports.py
├── .github/workflows/     # ci.yml, deploy.yml, deploy-env.yml
├── compose.yaml           # Local dev stack: MySQL, Redis, backend (hot reload)
├── compose.ci.yaml        # Override: run the prod image instead of dev
├── Dockerfile             # Targets: dev, prod
├── docker-entrypoint.sh   # Optional migrations, then exec the command
├── gunicorn.conf.py
├── wsgi.py                # WSGI entry point (wsgi:app)
├── requirements.txt       # Runtime dependencies
├── requirements-dev.txt   # + pytest, respx, ruff
└── pyproject.toml         # ruff and pytest configuration
```

### Naming conventions

| What | Convention | Example |
|---|---|---|
| Python modules and packages | `snake_case`, named after the domain | `api/scca.py`, `services/scca/calculator.py` |
| A domain across layers | Same name in `api/`, `models/`, `schemas/`, `services/` | `scca` in all four |
| Route functions | `<domain>_<verb>_<thing>` | `scca_create_assessment`, `scca_download_report` |
| Database tables | `<domain>_<plural noun>` | `scca_assessments`, `scca_recovery_values` |
| Migrations | `YYYY_MM_DD_HHMM-<revision>_<slug>.py` (set in `alembic.ini`) | `2026_10_18_1420-a4c8e2b91d10_add_scca_reference_and_reason.py` |
| Seed data and templates | `<domain>_<what>_v<major>_<minor>` | `scca_formula_v4_2.json`, `scca_tools_v4_2.xlsx` |
| Tests | `tests/test_<domain>_<area>.py`; shared fixtures in `conftest.py` | `test_scca_reports.py` |

All text files use LF line endings (`.gitattributes`).

## Getting started

### Prerequisites

- Docker Desktop (with Docker Compose v2.24 or newer)
- An Entra ID app registration for local development (see [Azure setup](#app-registration-entra-id)) with redirect URI `http://localhost:3000/auth/callback`
- Optional, for running outside Docker: Python 3.12+

### 1. Configure Entra credentials

```powershell
Copy-Item .env.example .env
```

Fill in `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID` and `ENTRA_CLIENT_SECRET`. `.env` is git-ignored — never commit it.

Everything else (database, Redis, secret key) is preset for local use in `compose.yaml`.

### 2. Start the stack

```powershell
docker compose up --build
```

This starts:

| Service | Host port | Notes |
|---|---|---|
| `backend` | 8000 | Flask dev server with auto-reload; source is bind-mounted |
| `mysql` | 3307 | Host port is configurable with `MYSQL_HOST_PORT` (default 3307 avoids clashing with a locally installed MySQL on 3306) |
| `redis` | — | Internal only |

Migrations run automatically on startup (`RUN_MIGRATIONS=true`).

Check it is up:

```powershell
curl.exe http://localhost:8000/api/health
# {"status":"ok","version":"dev"}
```

### 3. Start the frontend

Run `docker compose up` in the frontend repository and open <http://localhost:3000>. The frontend dev server proxies `/api` and `/auth` to `http://localhost:8000`.

> Sign-in must go through `http://localhost:3000`, not port 8000: the redirect URI and the session cookie are both bound to the frontend origin (`PUBLIC_BASE_URL`).

### Running without Docker

You still need MySQL and Redis; the simplest option is to start only those from Compose.

```powershell
docker compose up -d mysql redis

python -m venv .venv
.\.venv\Scripts\pip install -r requirements-dev.txt

$env:SECRET_KEY = "local-dev-secret"
$env:PUBLIC_BASE_URL = "http://localhost:3000"
$env:DB_HOST = "127.0.0.1"; $env:DB_PORT = "3307"
$env:DB_NAME = "bcm"; $env:DB_USER = "bcm"; $env:DB_PASSWORD = "bcm"
$env:REDIS_URL = "redis://127.0.0.1:6379/0"   # expose Redis first: add ports ["6379:6379"] to compose.yaml
$env:ENTRA_TENANT_ID = "..."; $env:ENTRA_CLIENT_ID = "..."; $env:ENTRA_CLIENT_SECRET = "..."

.\.venv\Scripts\flask --app wsgi db upgrade
.\.venv\Scripts\flask --app wsgi run --port 8000 --debug
```

### Useful commands

```powershell
docker compose logs -f backend                         # follow logs
docker compose exec backend flask db migrate -m "msg"  # create a migration
docker compose exec backend pytest                     # run tests in the container
docker compose down                                    # stop (keeps the MySQL volume)
docker compose down -v                                 # stop and wipe the database
```

## Configuration

All configuration comes from environment variables, read once in `app/config.py`.

`APP_ENV` controls strictness:

- `local` (default): Entra variables may be empty (the app starts, sign-in fails); session cookie is not `Secure` so it works over plain HTTP.
- `dev`, `test`, `prod`: Entra variables are required (startup fails if missing) and the session cookie is `Secure`.

| Variable | Required | Example | Description |
|---|---|---|---|
| `APP_ENV` | No | `prod` | `local`, `dev`, `test` or `prod`. Default `local`. |
| `SECRET_KEY` | Yes | (random 64 chars) | Signs the session cookie. Unique per environment. |
| `PUBLIC_BASE_URL` | Yes | `https://bcm.example.co.id` | Public URL of the **frontend**. Used to build the OAuth redirect URI. No trailing slash. |
| `DB_HOST` | Yes¹ | `bcm-mysql-prod.mysql.database.azure.com` | MySQL host. |
| `DB_PORT` | No | `3306` | Default `3306`. |
| `DB_NAME` | Yes¹ | `bcm` | Database name. |
| `DB_USER` | Yes¹ | `bcm_app` | Database user. |
| `DB_PASSWORD` | Yes¹ | | Database password. |
| `DB_SSL_CA` | Azure | `/etc/ssl/certs/ca-certificates.crt` | Enables TLS to MySQL using this CA bundle. Required for Azure MySQL (the image's system bundle includes the needed root). |
| `DATABASE_URL` | No | `sqlite://` | Overrides all `DB_*` settings with a full SQLAlchemy URL. Used by tests. |
| `REDIS_URL` | Yes | `rediss://:<key>@bcm-redis.redis.cache.windows.net:6380/0` | Session store. Use `rediss://` (TLS) in Azure. |
| `ENTRA_TENANT_ID` | Yes² | | Directory (tenant) ID. |
| `ENTRA_CLIENT_ID` | Yes² | | Application (client) ID of the app registration. |
| `ENTRA_CLIENT_SECRET` | Yes² | | Client secret of the app registration. |
| `RUN_MIGRATIONS` | No | `true` | Run `alembic upgrade head` before starting the server. |
| `WEB_CONCURRENCY` | No | `3` | Number of gunicorn workers. Default `3`. |
| `API_DOCS_ENABLED` | No | `true` | Serve Swagger UI at `/api/docs/`. Default `true`, except `false` when `APP_ENV=prod`. |
| `LOG_LEVEL` | No | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. Applies to the app and gunicorn. Default `INFO`. |
| `APP_VERSION` | No | | Set at image build time to the git commit; returned by `/api/health`. |
| `MAP_TILE_URL` | No | `https://tile.openstreetmap.org/{z}/{x}/{y}.png` | Raster tile server for the RA location maps (`{z}/{x}/{y}` template). Default OpenStreetMap, which suits light internal use; point it at a company-approved provider for production. The frontend reads it from `/api/ra/map-settings`, so no rebuild is needed. |
| `MAP_TILE_ATTRIBUTION` | No | | HTML attribution the tile provider requires. Default the OpenStreetMap credit. |
| `MAP_MAX_ZOOM` | No | `19` | Highest zoom the tile server offers. |

¹ Unless `DATABASE_URL` is set. ² In `dev`, `test` and `prod`.

Fixed settings worth knowing (in `config.py`):

- Session lifetime: 8 hours. Cookie: `bcm_session`, `HttpOnly`, `SameSite=Lax`.
- Graph scopes requested at sign-in: `User.Read`, `Mail.Send` (MSAL adds `openid`, `profile`, `offline_access`).

Outbound HTTP (MSAL and Graph) honours the standard `HTTPS_PROXY` / `NO_PROXY` variables if the bank network requires an egress proxy.

## Authentication

### Sign-in flow

```mermaid
sequenceDiagram
    participant B as Browser
    participant F as Frontend (nginx)
    participant A as Flask
    participant E as Entra ID
    B->>F: GET /auth/login?next=/somewhere
    F->>A: proxy
    A->>A: create PKCE auth flow, store in session
    A-->>B: 302 to Entra authorize URL
    B->>E: sign in (MFA, conditional access)
    E-->>B: 302 to PUBLIC_BASE_URL/auth/callback?code=...
    B->>F: GET /auth/callback
    F->>A: proxy
    A->>E: exchange code for tokens
    A->>A: regenerate session ID, store user + token cache in Redis
    A-->>B: 302 to /somewhere, Set-Cookie bcm_session
```

Routes (all under `/auth`):

| Route | Behaviour |
|---|---|
| `GET /auth/login?next=/path` | Starts sign-in. `next` must be a relative path (open redirects are rejected and fall back to `/`). |
| `GET /auth/callback` | Completes sign-in. On failure redirects to `/login?error=signin_failed`. On success regenerates the session ID (prevents session fixation) and redirects to `next`. |
| `GET /auth/logout` | Signs out of BCM Tools only: clears the session (user and tokens) and redirects to `/login?signed_out=1`, where the frontend confirms the sign-out. The user stays signed in to their Microsoft account in the browser, so the next sign-in completes without a password prompt. |

After sign-in the session holds:

```json
{ "id": "<Entra object id>", "name": "...", "email": "<UPN>", "roles": ["BCM.Admin"] }
```

### Users table

Every successful sign-in also upserts a row in `users` (keyed by the Entra object ID, `entra_oid`), in `app/services/users.py`:

- From the ID token: `tenant_id`, `roles`.
- From Graph `GET /me` (covered by `User.Read`): name, email, UPN, job title, department, company, office, employee ID, phones, preferred language as columns, and the whole returned profile (including address and hire date) in the `graph_profile` JSON column. The fields requested are `PROFILE_FIELDS`.
- From Graph `GET /me/photos/240x240/$value` (falling back to `/me/photo/$value`, also covered by `User.Read`): the profile photo in `photo` (`MEDIUMBLOB`, loaded only when asked for) with `photo_content_type`. If the user has no photo it's cleared; if Graph fails, the previous photo is kept.
- `last_login_at`, `created_at`, `updated_at`.

If the Graph call fails, sign-in still succeeds and the row is filled from the ID token claims; the failure is logged as a warning.

### Protecting endpoints

```python
from app.auth import login_required, require_role


@api_bp.get("/plans")
@login_required  # 401 if not signed in
def list_plans(): ...


@api_bp.delete("/plans/<int:plan_id>")
@require_role("BCM.Admin")  # 401 if not signed in, 403 if role missing
def delete_plan(plan_id): ...
```

`require_role` accepts several roles and passes if the user has **any** of them.

### Roles

Roles are **Entra app roles**, not database rows. Define them on the app registration (for example `BCM.Admin`, `BCM.Coordinator`, `BCM.Viewer`) and assign them to users or groups in *Enterprise applications → Users and groups*. They arrive in the ID token's `roles` claim at sign-in.

Role changes take effect at the user's next sign-in.

## Microsoft Graph

`app/graph.py` wraps all Graph calls. Get a client for the current user inside a request:

```python
from app.graph import graph_client

with graph_client() as graph:
    me = graph.get_user(session["user"]["id"])
    manager = graph.get_manager(me["id"])  # None if the user has no manager
    reports = graph.get_direct_reports(me["id"])  # follows @odata.nextLink paging
    graph.send_mail(["someone@example.co.id"], "Subject", "<p>HTML body</p>")
```

Behaviour built into `GraphClient`:

- **Token handling.** `graph_client()` gets a token silently from the session's MSAL cache, refreshing it if needed. If that's impossible (session expired, consent revoked) the request aborts with `401` and the frontend sends the user back to sign in.
- **Throttling.** Responses `429`, `503` and `504` are retried up to 3 times, honouring `Retry-After`.
- **Paging.** `get_all(url)` follows `@odata.nextLink` and returns every item.
- **Errors.** Other non-2xx responses raise `httpx.HTTPStatusError`.

Use `graph.request(method, url, ...)` or `graph.get_all(url)` for endpoints without a helper.

### Permissions

All delegated. Configure on the app registration under *API permissions*:

| Permission | Used for | Admin consent |
|---|---|---|
| `User.Read` | Sign-in, own profile | No |
| `Mail.Send` | Send mail as the signed-in user | No |

Neither needs admin consent. `GraphClient.get_user` for other users, `get_manager` and `get_direct_reports` need `User.Read.All` (admin consent); add it to `GRAPH_SCOPES` in `app/config.py` before using them.

### Limitation: no background jobs

Delegated permissions only work while a user is signed in. Scheduled jobs (e.g. a nightly directory sync, timed reminders) or sending from a shared mailbox need a separate app registration with **application** permissions, restricted with an Exchange application access policy. Keep Graph calls inside `graph.py` so that can be added later without touching business code.

## API reference

| Method | Path | Auth | Response |
|---|---|---|---|
| `GET` | `/api/health` | None | `{"status": "ok", "version": "<git sha>"}` — liveness; used by the deploy pipeline to detect the new version |
| `GET` | `/api/health/ready` | None | `{"status": "ready"}` — runs `SELECT 1` against MySQL; `500` if the database is unreachable |
| `GET` | `/api/me` | Signed in | Current user (`id`, `name`, `email`, `roles`); `401` if not signed in |
| `GET` | `/api/me/profile` | Signed in | The user's row from the `users` table (Microsoft profile from the last sign-in); `404` if none saved yet |
| `GET` | `/api/me/photo` | Signed in | The user's profile photo saved at sign-in, with an `ETag` (`304` when unchanged); `404` if they have no photo |
| | `/api/scca/*` | Signed in | SCCA assessments; see [SCCA module](#scca-module) |
| | `/api/ra/*` | Signed in | RA locations and assessments; see [RA module](#ra-module) |

Every error response is JSON of the form `{"error": "<code>"}`: `unauthenticated` (401), `forbidden` (403), `not_found` (404), `method_not_allowed` (405), and so on, with `internal_server_error` (500) for unhandled exceptions (the traceback is logged, never returned). Invalid request bodies return `422` with `{"error": "validation_failed", "details": {"<field>": "<message>"}}`. All responses carry `X-Content-Type-Options: nosniff` and `Cache-Control: no-store`.

### Swagger UI

Interactive docs are at <http://localhost:3000/api/docs/> (open them through the frontend so "Try it out" sends your session cookie; sign in first at `/auth/login` to call protected endpoints). The spec is `app/docs/openapi.yaml`, served at `/api/docs/openapi.yaml`. Swagger UI's files come from the `swagger-ui-bundle` package, so no CDN is needed.

Docs are off in `prod` by default (`API_DOCS_ENABLED`).

### Adding an endpoint

1. Put HTTP handling in a route module under `app/api/` (e.g. `app/api/plans.py` using `api_bp`) and add it to the import in `app/api/__init__.py`.
2. Put business logic in `app/services/`, without importing Flask's `request` or `session`, so it's easy to test.
3. Protect it with `@login_required` or `@require_role(...)`.
4. Document it in `app/docs/openapi.yaml`. `tests/test_docs.py` fails if an `/api` or `/auth` route is missing from the spec.
5. Add tests in `tests/`.

## SCCA module

The System Criticality Categorisation Assessment reproduces the workbook *SCCA Tools V4.2 for CIMB Niaga*. Each assessment has the application header, 18 rated questions with justifications (`SCC_Rating`), upstream and downstream systems (`A3 Interdependency`), and the result with an optional upgrade/downgrade, application details, five recovery-value blocks and eight sign-off names (`SCC_Result`). Sign-offs are names only; there is no approval workflow yet.

### Scoring

The questions are Confidentiality C1–C5, Integrity I1–I5, Availability A1–A4 and Potential Loss P1–P4. Some only allow certain ratings (for example C1 allows 1, 3 and 5), exactly as the workbook's drop-downs do.

1. Each question scores `rating / 5 × weight`, and a dimension's score is the sum of its questions.
2. Confidentiality uses 0.2 per question, unless a question is rated 5: then the first such question (in order C1..C5) gets 0.70 and the others 0.075. Integrity uses 0.2 each and Availability 0.25 / 0.30 / 0.25 / 0.20.
3. CIA score = 0.3 × C + 0.3 × I + 0.4 × A.
4. Potential Loss uses 0.25 each, or 0.07 / 0.07 / 0.79 / 0.07 when P3 (Reputation) is rated 5.
5. Levels: at least 0.81 is 5, 0.61 is 4, 0.41 is 3, 0.21 is 2, otherwise 1. The CIA score is rounded to 2 decimals first; the Potential Loss score is not (as in the workbook).
6. The category comes from the CIA level × Potential Loss level matrix: Critical, Very Important, Important, Necessary or Other.
7. The final category is the computed one, or the override category on an upgrade or downgrade. Both need a justification and a CIM / MKK / RA reference (`cim_ref_no`).

Scores stay `null` until all 18 questions are rated. All arithmetic uses `Decimal`, so threshold comparisons are exact. `app/services/scca/calculator.py` is a pure function with no Flask or database code; `tests/test_scca_calculator.py` checks it against the workbook's sample (C 88%, I 64%, A 96%, CIA 84% level 5, Potential Loss 70% level 4, Critical) and every matrix cell.

### Formula versions

Questions, rating guidance, weights, thresholds, the matrix and the recovery standards are stored in `scca_formula_versions` and its child tables, not in code. The migration `2026_10_17_1240-7c2f5a1d9b30_seed_scca_formula_v4_2` loads V4.2 from `migrations/data/scca_formula_v4_2.json`, which was extracted from the workbook. Every assessment keeps the version it was created with, so a future V4.3 can be added with a new data migration and marked active without changing old results.

### Tables

| Table | Contents |
|---|---|
| `scca_assessments` | Header, application details, override, result snapshot, created/updated by |
| `scca_answers` | One rating and justification per question |
| `scca_interdependencies` | Upstream and downstream systems |
| `scca_recovery_values` | `current_it`, `business`, `regulatory`, `cimbn_standard` and `final` blocks |
| `scca_signoffs` | Name, designation and sub-directorate per sign-off role |

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/scca/formula` | Active version's questions, allowed ratings and guidance (to render the form) |
| `GET` | `/api/scca/recovery-standards` | CIMBN Recovery Architecture Standard per category |
| `POST` | `/api/scca/calculate` | Preview a result from `{"ratings": {...}}` without saving |
| `GET` | `/api/scca/assessments` | Paginated list; filters `q` (application name) and `category` (final) |
| `POST` | `/api/scca/assessments` | Create; answers and interdependencies are optional |
| `GET` | `/api/scca/assessments/{id}` | Full assessment and result |
| `PUT` | `/api/scca/assessments/{id}` | Update header, details, override, recovery values, sign-offs (only fields sent) |
| `PUT` | `/api/scca/assessments/{id}/answers` | Save ratings and justifications, then recompute |
| `PUT` | `/api/scca/assessments/{id}/interdependencies` | Replace upstream and downstream systems |
| `GET` | `/api/scca/assessments/{id}/report.xlsx` | Download the filled SCCA Tools V4.2 workbook |
| `GET` | `/api/scca/assessments/{id}/report.pdf` | Download the PDF report (workbook print layout) |
| `DELETE` | `/api/scca/assessments/{id}` | Creator or `BCM.Admin` only |

Request and response fields are documented in Swagger UI.

### Reports (Excel and PDF)

Both downloads are built from the saved assessment by `app/services/scca/reports/`:

| Module | Role |
|---|---|
| `context.py` | Reads the assessment into one `ReportData` object and holds the workbook's wording (hours as "2 hours", business hours as "08.00-18.00", ...) |
| `excel.py` | Cell map of the V4.2 workbook: header C1–C7, ratings E/F on `SCC_Rating`, 50 upstream + 50 downstream rows on `A3 Interdependency`, recovery values, application details, override tick boxes and sign-offs on `SCC_Result` |
| `xlsx_template.py` | Writes those cells straight into the workbook's XML, so charts, tick boxes, comments, drop-downs and print settings are kept (openpyxl would drop some of them) |
| `formula_engine.py` | Evaluates the workbook's 162 formulas and stores the results as cached values, so Excel shows the right numbers immediately, including in Protected View; the file also recalculates on open |
| `pdf.py` | ReportLab layout in the workbook's print order: `SCC_Rating` (with all rating guides, the chosen one highlighted), `A3 Interdependency`, then `SCC_Result` with the four rating charts, the categorisation matrix, recovery blocks and the eight sign-off boxes |

The template is the official workbook, `app/services/scca/reports/templates/scca_tools_v4_2.xlsx`. Every input cell is overwritten (blank when the assessment has no value), so its sample data never leaks into a report. To move to a newer workbook, replace the file and check the cell map in `excel.py`; `tests/test_scca_reports.py` checks that the engine reproduces every cached value in the template and that the workbook's Computation sheet agrees with `calculator.py` for 150 random rating sets.

## RA module

The Risk Assessment Location module reproduces the workbook *HO Risk Assessment Location – Version 2025 – r4* (the Location Risk Profile, LRP, scorecard). A **location** (an office building such as Griya CIMB Niaga 2) is kept once, with its **building profile**: the emergency contacts of Section B and the Location Continuity Plan (LCP) sheets — the units working in the building (Section C) with their business continuity strategy (Section F, same rows), the recovery team and the call tree. The profile is kept up to date on the location and shared by all of its RA cycles. Each RA cycle is an **assessment** of that location for a period (year), with the Location Incident Coordinator (LIC) and Commander (LICOM), the 33-hazard questionnaire of Section D, the gross and residual heat maps, the risk summary and four sign-offs, approved in turn by assigned BCM Tools users (see *Sign-off workflow*).

Because the profile lives on the location, an assessment always shows the building's current profile; it isn't frozen per year. Excel/PDF downloads are planned next.

The location incident team — LIC and LICOM, name and phone — is required on every assessment: it is asked for when the assessment is created (or copied from the earlier cycle) and can be changed but not cleared.

**RA Branch** is the same module for branches, from the workbook *Risk Assessment Location – Version 2025-2026 – Cabang rev4*. It shares every table and endpoint; formula versions and locations have a `kind` (`head_office` or `branch`) and list endpoints take `?kind=branch`. The differences, all decided by the kind:

| | RA (`head_office`) | RA Branch (`branch`) |
|---|---|---|
| Location | Building: name, address | Branch: name, address, region (required) |
| Profile | Contacts and the LCP sheets | Contacts only (the LCP endpoints answer `422`) |
| LIC / LICOM | Location incident commander / alternate | The BOSM / the NRSOH |
| Ratings | Gross and after mitigation (eleven inputs) | One risk: Historical, Probability and the four impacts after mitigation (six inputs) |
| Matrix | RA Summary sheet | Rating Code sheet |
| Sign-offs | Prepared, acknowledged by unit, reviewed, acknowledged by BCM | Prepared (BOSM), approved (BM), reviewed (NRSOH) |
| Reference | `RA-<period>-NNNN` | `RAB-<period>-NNNN` |

### Scoring

Each hazard has eleven ratings: Historical occurrence, Probability of occurrence and four impacts (Monetary, Human, Reputation, Infrastructure), then the probability and the four impacts after the existing mitigation. Every rating is `"N/A"`, 1–5, or empty.

1. Gross probability = the higher of Historical and Probability; gross impact = the highest of the four impacts. Residual probability is the after-mitigation probability; residual impact = the highest after-mitigation impact.
2. As with Excel's `MAX`, `N/A` is ignored, and a group that is all `N/A` rates 0 (not applicable). If any rating in a group is empty, that rating stays `null`.
3. The level comes from the RA Summary matrix (probability × impact → Low, Medium or High) when both ratings are at least 1. Not-applicable hazards are left off the heat maps.

   | Probability \ Impact | 1 | 2 | 3 | 4 | 5 |
   |---|---|---|---|---|---|
   | 5 | Medium | Medium | High | High | High |
   | 4 | Medium | Medium | Medium | High | High |
   | 3 | Low | Medium | Medium | High | High |
   | 2 | Low | Low | Medium | Medium | Medium |
   | 1 | Low | Low | Medium | Medium | Medium |

   The workbook's heat map colours Probability 2 × Impact 5 red, but its RA Summary table (used here, as agreed with BCM) says Medium.
4. Issues: an empty rating; a probability without an impact (or the reverse); and missing existing mitigation, unless the gross risk is 1 × 1 or not applicable (the workbook's note under the questionnaire). The action plan is optional, also for a High residual risk; the summary still points High residual risks to CIM follow-up (the workbook's Risk Summary note). Issues never block saving. An assessment is **complete** when all 33 hazards are rated without issues.
5. Warnings (informational): an after-mitigation rating higher than the gross one.

**RA Branch** rates one risk per hazard (the Cabang workbook's LRP(rating) sheet): probability = the higher of Historical and Probability (column J), impact = the highest of the four impacts after mitigation (column O), and the level from the branch matrix (Rating Code sheet). The same `N/A` and empty rules apply. Existing mitigation is needed for every applicable hazard (the branch workbook has no 1 × 1 exception); the action plan is optional. There are no warnings. Branch ratings are stored in the same columns: `historical`, `probability` and `residual_monetary` … `residual_infrastructure`; the gross impact and after-mitigation probability columns stay empty.

   | Probability \ Impact | 1 | 2 | 3 | 4 | 5 |
   |---|---|---|---|---|---|
   | 5 | Medium | High | High | High | High |
   | 4 | Medium | Medium | High | High | High |
   | 3 | Medium | Medium | Medium | Medium | High |
   | 2 | Low | Low | Medium | Medium | Medium |
   | 1 | Low | Low | Low | Medium | Medium |

`tests/test_ra_branch.py` checks every cell of the branch matrix and the branch rules end to end.

`app/services/ra/calculator.py` is pure (no Flask or database). `tests/test_ra_calculator.py` checks every matrix cell and that the Griya CIMB Niaga 2 sample (`tests/data/ra_sample_griya_niaga_2.json`, taken from the workbook) lands in the same cells of both heat maps as in the workbook. `tests/test_ra_lcp.py` saves the sample's contacts, occupants, recovery team and call tree on a location and checks the employee total against the workbook's TOTAL row (1,725).

### Sign-off workflow

An assessment is `draft`, `in_signoff` or `approved` (`app/services/ra/signoff.py`).

1. **Assign signers (draft).** Each sign-off role gets a BCM Tools user — someone who has signed in at least once — with a designation (their job title by default), through `PUT /api/ra/assessments/{id}` `signoffs: [{role, signer_id, designation}]`. "Copy from previous assessment" keeps last cycle's signers.
2. **Submit.** `POST …/submit` needs a complete assessment (every hazard rated without open issues) and a signer for every role. The assessment is locked: details, LIC/LICOM, ratings and signers can't change (422 with `details.status`). The location profile stays editable; it belongs to the location.
3. **Approve in order.** HO: prepared by → acknowledged by (unit) → reviewed by → acknowledged by (BCM). Branch: prepared by (BOSM) → approved by (BM) → reviewed by (NRSOH). `POST …/approve` (optional comment) is allowed for the signer of the current role or a `BCM.Admin` on their behalf (403 otherwise); it records the approval time and date and who pressed it. The last approval makes the assessment `approved`, locked for good.
4. **Return.** `POST …/return` with a required comment, by the current signer or a `BCM.Admin` (who can also reopen an approved assessment), sends it back to `draft`, clears the approvals and keeps the signers. The comment shows on the assessment until it is submitted again.

Every step is kept in `ra_signoff_events`. `GET /api/ra/assessments?awaiting=me` lists the assessments whose current step is the signed-in user's; `?status=` filters by status. Only drafts can be deleted by their creator; a `BCM.Admin` can delete any assessment. There are no e-mail notifications yet.

### Formula versions

Hazard categories, the 33 hazards, the rating guides (Lampiran Tables 1–3), the risk matrix and the suggested mitigation strategies (Table 4) are stored in `ra_formula_versions` and its child tables. The migration `2026_10_19_0350-5b7e3d2c9a41_seed_ra_formula_2025_r4` loads `migrations/data/ra_formula_v2025_4.json`, extracted from the workbook. Hazards have stable codes (`H01`–`H33`), so "copy from the previous assessment" also works across versions. RA Branch has its own version, `branch-2025-r4`, seeded by `2026_10_20_0310-3fa9b6e0c172_seed_ra_branch_formula_2025_r4` from `migrations/data/ra_formula_branch_v2025_4.json` (the HO hazards and Lampiran tables, which are identical in both workbooks, with the branch short names, instructions, sign-off statement, CIM note and matrix). Each kind has one active version.

### Tables

| Table | Contents |
|---|---|
| `ra_formula_versions` | Code, kind, name, active flag, instructions, sign-off statement, risk summary note |
| `ra_locations` | Kind, name (unique per kind), address, region (branches), map pin (`latitude`, `longitude`, WGS 84, six decimals, both or neither), active flag |
| `ra_assessments` | Location, period, `RA-<period>-NNNN` / `RAB-<period>-NNNN` reference, dates, LIC/LICOM, result snapshot (rated count, highest gross and residual level, completed at), sign-off status, current role, submitted / approved / returned (with comment) |
| `ra_ratings` | One row per hazard: the eleven ratings (0 = N/A, `NULL` = empty), mitigation, action plan, CIM reference, computed gross and residual ratings and levels |
| `ra_signoffs` | One row per role — HO: prepared by (LIC), acknowledged by (unit), reviewed by (Alt. LICOM), acknowledged by (BCM); branch: prepared by (BOSM), approved by (BM), reviewed by (NRSOH) — with the assigned signer (`users`), designation, and the approval (time, date, who pressed it, comment) |
| `ra_signoff_events` | Sign-off history: submitted, approved (per role), returned, with user, comment and time |
| `ra_location_contacts` | Section B: floor wardens, hospital, police, fire brigade, other |
| `ra_location_occupants` | Section C (floor, directorate, unit, company, employees, disabled, pregnant and due dates, shift work) and Section F (MTD, BCP yes/no, alternate work location yes/no, remarks) for the same unit |
| `ra_location_recovery_team` | Team (Location Recovery Team = level 1; Damage Assessment, Emergency Response and Core Support teams = level 2), role, name, mobile, home phone |
| `ra_location_call_tree` | Level 1–3, caller, contact, division, mobile, home phone |

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/ra/formula` | Active version of a kind (`?kind=branch`; default `head_office`): its inputs, sign-off roles, categories, hazards, rating guides, matrix and mitigation examples |
| `POST` | `/api/ra/calculate` | Preview hazard results, issues and warnings without saving (`?kind=`) |
| `GET` | `/api/ra/map-settings` | Tile server URL, attribution and max zoom for the location maps |
| `GET` / `POST` | `/api/ra/locations` | List (`kind`, `q`, `active`) / create (`kind`, `region` for branches) |
| `GET` / `PUT` / `DELETE` | `/api/ra/locations/{id}` | Detail with its profile and assessments / update / delete (creator or `BCM.Admin`; `409` while it has assessments — deactivate it instead) |
| `PUT` | `/api/ra/locations/{id}/contacts` | Replace the emergency contacts |
| `PUT` | `/api/ra/locations/{id}/occupants` | Head office only: replace the occupants and their continuity strategy (Sections C and F); disabled and pregnant counts can't exceed employees |
| `PUT` | `/api/ra/locations/{id}/recovery-team` | Replace the recovery team |
| `PUT` | `/api/ra/locations/{id}/call-tree` | Replace the call tree |
| `GET` | `/api/ra/assessments` | Paginated list of a kind; filters `q` (location or reference), `location_id`, `year`, `level` (highest residual), `status`, `awaiting=me` |
| `POST` | `/api/ra/assessments` | Create, on the formula of the location's kind; one per location and period; LIC/LICOM required unless `copy_from_id` copies them with the ratings, mitigation and action plans |
| `GET` / `PUT` / `DELETE` | `/api/ra/assessments/{id}` | Full assessment with summary and heat maps / header, LIC/LICOM and signers (draft only) / delete (creator while a draft, or `BCM.Admin`) |
| `PUT` | `/api/ra/assessments/{id}/ratings` | Save hazard ratings (only the fields sent), then recompute. Draft only |
| `POST` | `/api/ra/assessments/{id}/submit` | Submit a complete draft with every signer assigned |
| `POST` | `/api/ra/assessments/{id}/approve` | Approve the current step (its signer or `BCM.Admin`) |
| `POST` | `/api/ra/assessments/{id}/return` | Back to draft with a comment (current signer or `BCM.Admin`) |

## Database and migrations

Models use Flask-SQLAlchemy (`from app.extensions import db`). Schema changes are managed with Alembic through Flask-Migrate.

### Connect with DBeaver (local)

The Compose MySQL is published on the host at port `3307` (or `MYSQL_HOST_PORT`). Start it with `docker compose up -d`, then in DBeaver:

1. *Database → New Database Connection → MySQL → Next*.
2. *Main* tab:

   | Field | Value |
   |---|---|
   | Server Host | `localhost` |
   | Port | `3307` (or your `MYSQL_HOST_PORT`) |
   | Database | `bcm` |
   | Username / Password | `bcm` / `bcm` (admin: `root` / `root`) |

3. *Driver properties* tab: set `allowPublicKeyRetrieval` = `true` and `useSSL` = `false` (MySQL 8.4 requires these for a non-TLS local connection).
4. *Test Connection* (download the driver if prompted) → *Finish*.
5. Browse *bcm → Databases → bcm → Tables*. `users` holds signed-in users (filled at sign-in); don't edit `alembic_version`.

If another MySQL or MariaDB on your machine already uses the port, DBeaver connects to that server instead and fails with ``Access denied for user 'bcm'@'localhost'``. Check with:

```powershell
Get-NetTCPConnection -State Listen -LocalPort 3307 | ForEach-Object { Get-Process -Id $_.OwningProcess }
```

If anything other than `com.docker.backend`/`wslrelay` is listed, pick a free port by adding `MYSQL_HOST_PORT=3308` to `.env`, run `docker compose up -d`, and use that port in DBeaver. The backend container is unaffected; it reaches MySQL on the internal Docker network.

These credentials exist only in the local Compose stack. Azure MySQL is private (VNet only); connect to it from a machine inside the VNet with TLS required.

### Create a migration

1. Add or change a model in `app/models/` (e.g. `app/models/plan.py`) and import that module in `app/models/__init__.py` so it is loaded at startup.
2. Generate the revision against your local database:

   ```powershell
   docker compose exec backend flask db migrate -m "add plans table"
   ```

3. **Review the generated file** in `migrations/versions/`. Autogenerate misses some changes (renames, server defaults, some index changes).
4. Apply it: `docker compose exec backend flask db upgrade` (or restart the container).
5. Commit the revision with the model change.

### How migrations run in Azure

Each container runs `python -m app.migrate` on startup when `RUN_MIGRATIONS=true`. It takes a MySQL advisory lock (`GET_LOCK('bcm_migrations')`), so when several instances start at once only one applies migrations while the others wait (up to 5 minutes).

Rules that follow from this:

- Migrations run **before** the new code serves traffic, while old instances may still be running. Keep them **backward compatible** (expand first, contract in a later release): add nullable columns or columns with defaults; drop or rename only after no deployed code uses the old shape.
- Avoid long-running data migrations at startup; they delay the container becoming healthy.

## Testing and linting

```powershell
.\.venv\Scripts\pytest            # tests
.\.venv\Scripts\ruff check .      # lint
.\.venv\Scripts\ruff format .     # format (CI runs: ruff format --check .)
```

The test suite needs no external services:

- Database: in-memory SQLite (`DATABASE_URL=sqlite://`).
- Sessions: in-memory cachelib instead of Redis.
- Graph: HTTP mocked with `respx`.

Test a signed-in request by writing to the session directly:

```python
def test_something(client):
    with client.session_transaction() as session:
        session["user"] = {
            "id": "u1",
            "name": "Test",
            "email": "t@example.com",
            "roles": ["BCM.Admin"],
        }
    assert client.get("/api/me").status_code == 200
```

## Docker images

`Dockerfile` has two targets, both based on `python:3.12-slim` and running as the non-root user `appuser` (UID 10001):

| Target | Command | Use |
|---|---|---|
| `dev` | `flask run --debug` on port 8000, with dev dependencies | Local development (`compose.yaml`), source bind-mounted |
| `prod` | `gunicorn -c gunicorn.conf.py wsgi:app` on port 8000 | CI and Azure |

Both use `docker-entrypoint.sh`, which runs migrations when `RUN_MIGRATIONS=true` and then `exec`s the command.

Build and run the production image locally against MySQL and Redis (this is what CI does):

```powershell
docker compose -f compose.yaml -f compose.ci.yaml up -d --build --wait
curl.exe http://localhost:8000/api/health/ready
docker compose -f compose.yaml -f compose.ci.yaml down
```

Build with a version:

```powershell
docker build --target prod --build-arg APP_VERSION=$(git rev-parse HEAD) -t bcm-backend .
```

## CI/CD

```mermaid
flowchart LR
    PR["Pull request"] --> CI["CI: lint, tests, prod image check"]
    Main["Push to main"] --> CI2["CI"] --> Build["Build + push bcm-backend:SHA to ACR"]
    Build --> Dev["Deploy dev"] --> Test["Deploy test (approval)"] --> Prod["Deploy prod (approval)"]
```

| Workflow | Trigger | What it does |
|---|---|---|
| `ci.yml` | Pull requests; called by `deploy.yml` | `ruff check`, `ruff format --check`, `pytest`; then starts the **prod** image with MySQL and Redis and checks `/api/health` and `/api/health/ready` |
| `deploy.yml` | Push to `main`, manual | Runs CI, builds the image once, tagged with the commit SHA, pushes to ACR, then promotes the **same image** through `dev`, `test`, `prod` |
| `deploy-env.yml` | Called per environment | Points the App Service at the new image, then polls `BACKEND_URL/api/health` until it reports the new SHA and checks readiness |

Branching is trunk-based: short-lived feature branches, pull requests into `main`, protected `main`.

### GitHub configuration

Authentication to Azure uses OpenID Connect (federated credentials) — no Azure secrets are stored in GitHub.

**Repository variables** (*Settings → Secrets and variables → Actions → Variables*):

| Variable | Example | Purpose |
|---|---|---|
| `AZURE_TENANT_ID` | | Tenant of the deployment identity |
| `AZURE_SUBSCRIPTION_ID` | | Subscription containing the resources |
| `AZURE_CLIENT_ID` | | Identity used by the **build** job to push to ACR |
| `ACR_NAME` | `bcmacr` | Container registry name (without `.azurecr.io`) |
| `DEPLOY_RUNNER` | `bcm-vnet` | Label of the self-hosted runner inside the VNet. Leave empty to use `ubuntu-latest` (only works if ACR and App Service are reachable publicly) |

**Environments** `dev`, `test`, `prod` (*Settings → Environments*), each with:

| Variable | Example | Purpose |
|---|---|---|
| `AZURE_CLIENT_ID` | | Deployment identity for this environment (overrides the repository value) |
| `BACKEND_APP_NAME` | `bcm-api-dev` | App Service name |
| `BACKEND_URL` | `https://bcm-api-dev.azurewebsites.net` | Backend URL reachable **from the runner**, used for the post-deploy health check. Leave empty to skip the check |

Protection rules: require reviewers on `test` and `prod`; restrict `prod` to the `main` branch.

### Self-hosted runner

Because the backend, ACR and MySQL sit behind private endpoints, GitHub-hosted runners can't reach them. Register a self-hosted runner (preferably at the organization level, so the frontend repository can share it) on a VM inside the VNet with Docker, Azure CLI and `curl` installed, and set `DEPLOY_RUNNER` to its label.

## Azure setup

Per environment (`dev`, `test`, `prod`):

| Resource | Notes |
|---|---|
| App Service (Linux, container) | e.g. `bcm-api-<env>`. VNet integration for outbound; private endpoint for inbound; public access disabled. |
| Azure Database for MySQL Flexible Server 8.x | Private access (VNet). TLS required. |
| Azure Cache for Redis | Private endpoint; TLS port 6380. |
| Key Vault | Holds `SECRET_KEY`, `DB_PASSWORD`, `ENTRA_CLIENT_SECRET`, Redis key. |
| Application Insights | Optional, for logs and metrics. |

Shared: one Azure Container Registry (private endpoint) for both repositories.

### App Service settings

| Setting | Value |
|---|---|
| `WEBSITES_PORT` | `8000` |
| `APP_ENV` | `dev` / `test` / `prod` |
| `PUBLIC_BASE_URL` | Frontend URL for that environment |
| `RUN_MIGRATIONS` | `true` |
| `DB_HOST`, `DB_NAME`, `DB_USER` | |
| `DB_SSL_CA` | `/etc/ssl/certs/ca-certificates.crt` |
| `SECRET_KEY`, `DB_PASSWORD`, `REDIS_URL`, `ENTRA_CLIENT_SECRET` | Key Vault references: `@Microsoft.KeyVault(SecretUri=https://<vault>.vault.azure.net/secrets/<name>/)` |
| `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID` | |

Also:

- Give the App Service a **managed identity** with *Key Vault Secrets User* on the vault and *AcrPull* on the registry, and enable "use managed identity for ACR pull" (`acrUseManagedIdentityCreds`).
- Set the App Service **health check path** to `/api/health`.
- Run at least 2 instances in `prod`.

### App registration (Entra ID)

Create one app registration per environment (plus one for local development):

1. *Authentication → Web* redirect URI: `<PUBLIC_BASE_URL>/auth/callback` (local: `http://localhost:3000/auth/callback`). Front-channel logout URL is optional.
2. *Certificates & secrets*: create a client secret; store it in Key Vault. Track its expiry.
3. *API permissions*: add the delegated Graph permissions listed under [Permissions](#permissions) and **grant admin consent**.
4. *App roles*: define roles such as `BCM.Admin`, `BCM.Coordinator`, `BCM.Viewer` (allowed member types: users/groups).
5. *Enterprise applications → <app> → Users and groups*: assign groups to roles. Optionally set *Assignment required* so only assigned users can sign in.

### Deployment identity (GitHub → Azure)

For each environment create a user-assigned managed identity (or app registration) with a **federated credential**:

- Issuer: `https://token.actions.githubusercontent.com`
- Subject: `repo:<org>/<backend-repo>:environment:<env>` (and `repo:<org>/<backend-repo>:ref:refs/heads/main` for the build identity)
- Audience: `api://AzureADTokenExchange`

Grant it *AcrPush* on the registry (build identity) and *Website Contributor* on the App Service (environment identities). Put its client ID in the matching `AZURE_CLIENT_ID` variable.

## Compatibility with the frontend

The frontend and backend deploy independently, so at any moment production may run an older frontend with a newer backend, or the reverse.

- Only add to the API: new endpoints, new optional fields. Don't rename or remove fields the deployed frontend uses.
- Remove old fields/endpoints only after the frontend that stopped using them is in `prod`.
- Database migrations follow the same expand-then-contract rule (see [Database and migrations](#database-and-migrations)).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Container exits immediately with `set: Illegal option -` | `docker-entrypoint.sh` has Windows (CRLF) line endings. `.gitattributes` keeps files LF in git; if your editor converted it, re-save it with LF line endings. |
| `ports are not available ... 3306` | A local MySQL already uses 3306. The stack defaults to host port 3307; override with `$env:MYSQL_HOST_PORT = "3308"`. |
| DBeaver: ``Access denied for user 'bcm'@'localhost'`` | A local MySQL/MariaDB is listening on the same port, so DBeaver reached it instead of the container. Set `MYSQL_HOST_PORT=3308` in `.env`, `docker compose up -d`, and connect on 3308. See [Connect with DBeaver](#connect-with-dbeaver-local). |
| DBeaver: `Public Key Retrieval is not allowed` | Set driver property `allowPublicKeyRetrieval=true` (and `useSSL=false`). |
| `RuntimeError: Missing required environment variable: X` | Set `X`. In `dev`/`test`/`prod` the Entra variables are mandatory. |
| Sign-in fails with `AADSTS50011` (redirect URI mismatch) | The app registration's redirect URI must exactly equal `PUBLIC_BASE_URL + /auth/callback`. |
| Sign-in fails with `AADSTS65001` (consent required) | A requested scope needs admin consent that hasn't been granted (check `GRAPH_SCOPES` against *API permissions*). |
| Redirected to `/login?error=signin_failed` | See the backend logs (`Sign-in failed: ...`). A common cause is opening the backend on port 8000 directly instead of through the frontend on 3000, so the session cookie doesn't match. |
| Every API call returns 401 after sign-in in Azure | The cookie is `Secure`; the site must be served over HTTPS. Also check Redis is reachable (sessions live there). |
| `/api/health/ready` returns 500 in Azure | MySQL unreachable or TLS misconfigured. Check `DB_SSL_CA`, the private DNS zone, and the firewall/VNet rules. |
| Graph returns 403 | Missing permission or consent for that endpoint, or the user lacks access to the resource. |
| Roles missing in `/api/me` | The user isn't assigned an app role (directly or via group). Roles refresh at next sign-in. |
