# BCM Tools — Backend

Flask API for BCM Tools. Users sign in with an ID (their email address) and a password; roles, permissions and the menu live in the database; email goes out over SMTP; application data is in MySQL. The sign-in check is ready to move to LDAP later.

The companion frontend lives in a separate repository (`bcm-frontend`). In every environment the browser talks only to the frontend; the frontend's nginx forwards `/api/*` to this service, so the session cookie is always first-party and the backend is never exposed directly.

---

## Contents

- [Tech stack](#tech-stack)
- [Architecture](#architecture)
- [Project structure](#project-structure)
- [Getting started](#getting-started)
- [Environments: DEV and PROD](#environments-dev-and-prod)
- [Configuration](#configuration)
- [Authentication](#authentication)
- [Roles, permissions and menus](#roles-permissions-and-menus)
- [Email (SMTP)](#email-smtp)
- [API reference](#api-reference)
- [SCCA module](#scca-module)
- [RA module](#ra-module)
- [BIA, BCP and Organization structure](#bia-bcp-and-organization-structure)
- [Database and migrations](#database-and-migrations)
- [Testing and linting](#testing-and-linting)
- [Docker images](#docker-images)
- [CI/CD](#cicd)
- [Compatibility with the frontend](#compatibility-with-the-frontend)
- [Troubleshooting](#troubleshooting)

---

## Tech stack

| Concern | Choice |
|---|---|
| Language | Python 3.12 |
| Web framework | Flask 3 (app factory + blueprints) |
| WSGI server | gunicorn 23 |
| Auth | ID and password, Argon2id hashes (`argon2-cffi`); a provider switch for LDAP later; CSRF token per session |
| Sessions | Flask-Session 0.8, server-side in Redis |
| ORM / migrations | SQLAlchemy 2, Flask-SQLAlchemy, Flask-Migrate (Alembic) |
| Database | MySQL 8.4 (a container next to the backend, or the bank's database server) |
| Email | `smtplib` (STARTTLS or SSL); several SMTP providers (Gmail, Resend, ...) in the database, one active; passwords and API keys encrypted with Fernet (`cryptography`) |
| Tests / lint | pytest (xdist, coverage), ruff, mypy (baseline) |

## Architecture

```mermaid
flowchart LR
    Browser --> FE["Frontend (Vercel)"]
    FE -->|"/api + x-bcm-edge-key"| NG["ngrok endpoint (one per environment)"]
    NG --> API["Flask (gunicorn)"]
    API --> Redis[("Redis: sessions, rate limits")]
    API --> MySQL[("MySQL: users, roles, menus, settings, SCCA")]
    API --> SMTP["SMTP provider (Gmail or Resend now, bank relay later)"]
```

Key design decisions:

- **Server-side sessions.** The browser only holds an `HttpOnly` session cookie (`bcm_session`); the session (user id, CSRF token, permission codes) is in Redis. Writes need the session's CSRF token.
- **Access in the database.** Roles, permissions and menus are rows, managed in Administration; the API checks a permission on every endpoint, the menu only hides what the API already refuses.
- **Secrets in the database are encrypted** (SMTP passwords and API keys) with `SETTINGS_ENCRYPTION_KEY` from the environment.
- **Configuration from environment variables only.** The same image runs in every environment; each environment's `.env` (never in Git) supplies the settings, and the frontend's Vercel project holds `BACKEND_URL` and `BACKEND_EDGE_KEY`.
- **One way in per environment.** Vercel's middleware forwards `/api` to that environment's ngrok endpoint with `x-bcm-edge-key`; ngrok's traffic policy refuses anything else.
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
│   ├── auth.py            # Session guard: login_required, require_permission, CSRF, current_user()
│   ├── cli.py             # flask rbac / users / mail / settings / scca commands
│   ├── api/               # /api blueprint. Each layer below has one sub-folder per module:
│   │   ├── __init__.py    #   api_bp; imports the route modules
│   │   ├── auth/          #   users.py: /api/auth/*, /api/me*, /api/users · health.py: /api/health*
│   │   ├── admin/         #   users, roles, menus, mail (SMTP providers), audit, applications; common.py
│   │   ├── ra/            #   config.py (formula, calculate, map settings), locations.py,
│   │   │                  #   assessments.py (incl. sign-off), crisis.py (map, disasters, guidebook)
│   │   └── scca/          #   assessments.py: /api/scca/assessments, formula, calculate, config
│   │                      #   workflow.py: monitoring, approvals, BCM board, settings
│   │                      #   config.py: /api/admin/scca-config/*, signers
│   ├── docs/              # Swagger UI at /api/docs; openapi.yaml is the API spec
│   ├── models/            # SQLAlchemy models (__init__.py imports them all, for Alembic)
│   │   ├── auth/          #   user.py, passwords.py (history, reset links)
│   │   ├── admin/         #   rbac.py (roles, permissions, menus), mail.py (SMTP, outbox), audit.py,
│   │   │                  #   application.py (the application master)
│   │   └── scca/          #   constants.py, config.py (versions and their parts), assessment.py
│   ├── schemas/           # Pydantic request bodies (invalid input → 422)
│   │   ├── common.py      #   Schema base and text types
│   │   ├── auth/          #   account.py (sign-in, passwords)
│   │   ├── admin/         #   users, roles, menus, mail, applications
│   │   └── scca/          #   assessment.py, config.py
│   ├── services/          # Business logic, independent of Flask request/session
│   │   ├── auth/          #   users.py (sign-in, lockout, reset links, admin changes), passwords.py, ratelimit.py
│   │   ├── admin/         #   rbac.py (permission catalogue, default roles and menus, sync()),
│   │   │                  #   mail.py (SMTP, outbox, layout), audit.py, secrets.py (settings encryption),
│   │   │                  #   applications.py (application master, its link to SCCA)
│   │   ├── common.py      #   Helpers shared by the assessment modules (RA uses them)
│   │   ├── ra/            #   calculator.py (pure scoring), formula.py, assessments.py, locations.py,
│   │   │                  #   signoff.py, access.py (permission codes), crisis.py, playbook.py
│   │   └── scca/
│   │       ├── assessments.py   # Create/update, recompute, validation
│   │       ├── calculator.py    # Pure scoring (no Flask, no database)
│   │       ├── formula.py       # Loads a formula version (active, draft, by code) from the database
│   │       ├── config.py        # A version's choice lists, sign-off steps and rating notes
│   │       ├── admin_config.py  # Versions, the draft's edits, four-eyes publish, impact, diff
│   │       ├── signers.py       # Who may sign; live default and fixed signers
│   │       ├── recovery.py      # Allowed recovery values and gap checks
│   │       ├── demo.py          # flask scca seed-demo: demo applications and SCCAs (not in production)
│   │       └── reports/         # Excel and PDF exports (see "Reports" below)
│   └── migrate.py         # Runs migrations under a MySQL lock (used at startup)
├── migrations/            # Alembic environment; revisions in migrations/versions/,
│   │                      # named YYYY_MM_DD_HHMM-<revision>_<slug>.py so they sort by date
│   └── data/              # Seed data loaded by data migrations (SCCA V4.2, RA 2025-r4 HO and branch, RA starter disaster guidebook)
├── tests/                 # pytest suite (no MySQL/Redis/SMTP needed)
│   ├── conftest.py        # app, client, make_user(), sign_in(), signed_in and outbox fixtures
│   ├── test_config.py, test_docs.py, test_errors.py  # app-wide
│   ├── auth/              # test_auth.py
│   ├── admin/             # test_admin.py
│   └── scca/              # scca_seed.py (V4.2 seed loader, the workbook's sample), test_scca_<area>.py
├── .github/workflows/     # ci.yml, deploy-dev.yml, deploy-prod.yml, deploy-server.yml, rollback.yml, codeql.yml
├── .github/actions/python/ # CI: Python 3.12 + the locked dev dependencies
├── .agents/               # Rules, workflows (/verify, /add-endpoint, ...) and skills for coding agents
├── CLAUDE.md, .claude/    # Claude Code: loads .agents/rules; /commands and skill copies (scripts/agents/sync_claude.py)
├── compose.yaml           # Local dev stack: MySQL, Redis, backend (hot reload), ngrok profile
├── compose.ci.yaml        # Override: run the prod image instead of dev (CI)
├── compose.prod.yaml      # PROD on one PC: copy to compose.override.yaml (Environments)
├── deploy/                # compose.server.yaml, ngrok-policy.template.yml: DEV/PROD servers
├── scripts/               # server/deploy.sh, github/apply-settings.sh; ci/: prod-gate, release-tag,
│                          # run-tests (shards), typecheck (+ mypy-baseline.txt), check-lock,
│                          # deploy-rehearsal, install-tool (pinned tool checksums), test_summary
├── docs/ci-cd.md          # CI/CD setup and day-to-day use
├── Dockerfile             # Targets: dev, prod (non-root, code read-only, locked dependencies)
├── .dockerignore          # Allow-list: only what the image runs
├── .trivyignore           # Accepted image vulnerabilities (reason + review date)
├── docker-entrypoint.sh   # Optional migrations, then exec the command
├── gunicorn.conf.py
├── wsgi.py                # WSGI entry point (wsgi:app)
├── requirements.in        # Runtime dependencies (ranges) → requirements.txt (pinned, hashed)
├── requirements-dev.in    # + pytest, ruff, mypy, pip-audit, uv → requirements-dev.txt
└── pyproject.toml         # ruff, pytest, mypy and coverage configuration
```

### Naming conventions

| What | Convention | Example |
|---|---|---|
| Python modules and packages | `snake_case`; each layer has one sub-folder per module (`auth`, `admin`, `scca`) | `api/scca/assessments.py`, `services/scca/calculator.py` |
| A module across layers | Same sub-folder name in `api/`, `models/`, `schemas/`, `services/`, `tests/` | `scca` in all five |
| Route functions | `<domain>_<verb>_<thing>` | `scca_create_assessment`, `scca_download_report` |
| Database tables | `<domain>_<plural noun>` | `scca_assessments`, `scca_recovery_values` |
| Migrations | `YYYY_MM_DD_HHMM-<revision>_<slug>.py` (set in `alembic.ini`) | `2026_10_18_1420-a4c8e2b91d10_add_scca_reference_and_reason.py` |
| Seed data and templates | `<domain>_<what>_v<major>_<minor>` | `scca_formula_v4_2.json`, `scca_tools_v4_2.xlsx` |
| Tests | `tests/<module>/test_<module>_<area>.py` (unique file names); shared fixtures in `tests/conftest.py` | `tests/scca/test_scca_reports.py` |

All text files use LF line endings (`.gitattributes`).

## Getting started

### Prerequisites

- Docker Desktop (with Docker Compose v2.24 or newer)
- Optional, for running outside Docker: Python 3.12+

### 1. Configure (optional)

Everything (database, Redis, secret keys, the first administrator `alanalkalifa77@gmail.com`) is preset for local use in `compose.yaml`. For host ports and optional settings, `Copy-Item .env.example.dev .env` and edit it; `.env` is git-ignored — never commit it. Values set in `compose.yaml` win over `.env`.

### 2. Start the stack

```powershell
docker compose up --build
```

This starts:

| Service | Host port | Notes |
|---|---|---|
| `backend` | 8000 | Flask dev server with auto-reload; source is bind-mounted. Host port is configurable with `BACKEND_HOST_PORT` (default 8000) |
| `mysql` | 3307 | Host port is configurable with `MYSQL_HOST_PORT` (default 3307 avoids clashing with a locally installed MySQL on 3306) |
| `redis` | — | Internal only |

Migrations run automatically on startup (`RUN_MIGRATIONS=true`), then `flask rbac sync` and the first-administrator bootstrap. The first time, the log prints the administrator's temporary password:

```powershell
docker compose logs backend | Select-String "Temporary password"
```

Check it is up:

```powershell
curl.exe http://localhost:8000/api/health
# {"status":"ok","version":"dev"}
```

### 3. Start the frontend

Run `docker compose up` in the frontend repository and open <http://localhost:3000>. The frontend dev server proxies `/api` to `http://localhost:8000`. Sign in with `alanalkalifa77@gmail.com` and the temporary password, then choose your own. Next, in **Administration > Email settings**, enter the Gmail app password (or the Resend API key), send a test email and choose the provider that sends.

> Use the app through `http://localhost:3000`, not port 8000: the session cookie and the links in emails are bound to the frontend origin (`PUBLIC_BASE_URL`).

### Expose the backend with ngrok

To let a frontend on another machine (a teammate's laptop, a test server) use this backend, publish it on a public HTTPS URL with ngrok. The frontend keeps proxying `/api` (same origin), so no CORS or cookie changes are needed.

1. Create a free account at <https://dashboard.ngrok.com>, copy **Your Authtoken**, and claim the free **static domain** (Domains) so the URL stays the same.
2. Add to `backend/.env` (never commit it):

   ```dotenv
   NGROK_AUTHTOKEN=<your authtoken>
   NGROK_URL=https://<your-name>.ngrok-free.app
   # The backend is now public: use your own session key, keep the API docs off, refuse plain passwords.
   SECRET_KEY=<python -c "import secrets; print(secrets.token_urlsafe(48))">
   API_DOCS_ENABLED=false
   SEAL_SECRETS=required
   # The URL people open the frontend on (links in emails).
   PUBLIC_BASE_URL=http://localhost:3000
   ```

3. Start the stack with the ngrok service and read the URL:

   ```powershell
   docker compose --profile ngrok up -d
   docker compose logs ngrok | Select-String "url="
   curl.exe https://<your-name>.ngrok-free.app/api/health
   ```

   Requests show live at <http://localhost:4040>. Stop the tunnel with `docker compose stop ngrok`.
4. On the frontend machine, set `BACKEND_URL=https://<your-name>.ngrok-free.app` in the frontend's `.env` (Docker) or `NUXT_DEV_BACKEND_URL` (`npm run dev`) and open <http://localhost:3000> there (frontend README > Run against a remote backend).

> Anyone with the URL reaches the API. Change the bootstrap administrator's temporary password, don't seed demo users with a guessable password, and stop the tunnel when you're done. Changing `SECRET_KEY` signs everyone out.

> This is the quick way for one developer. DEV and PROD each have their own ngrok account, domain and edge-key policy: see [Environments: DEV and PROD](#environments-dev-and-prod).

### Running without Docker

You still need MySQL and Redis; the simplest option is to start only those from Compose.

```powershell
docker compose up -d mysql redis

python -m venv .venv
.\.venv\Scripts\pip install --require-hashes --no-deps -r requirements-dev.txt

$env:SECRET_KEY = "local-dev-secret"
$env:PUBLIC_BASE_URL = "http://localhost:3000"
$env:DB_HOST = "127.0.0.1"; $env:DB_PORT = "3307"
$env:DB_NAME = "bcm"; $env:DB_USER = "bcm"; $env:DB_PASSWORD = "bcm"
$env:REDIS_URL = "redis://127.0.0.1:6379/0"   # expose Redis first: add ports ["6379:6379"] to compose.yaml
$env:BOOTSTRAP_ADMIN_EMAIL = "alanalkalifa77@gmail.com"

.\.venv\Scripts\python -m app.migrate     # migrations, rbac sync, first administrator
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

## Environments: DEV and PROD

Two environments, kept apart in everything: code branch, Docker project, database, ngrok account and domain, edge key and Vercel environment. Code reaches PROD only through DEV ([docs/ci-cd.md](docs/ci-cd.md)).

| | DEV | PROD |
|---|---|---|
| Branch | `DEV-BCMTOOLS` (work on `DEV/<name>`) | `PROD-BCMTOOLS` |
| Folder on the PC | `BCMTOOLS\backend` | `BCMTOOLS\backend-prod` (a clone on `PROD-BCMTOOLS`) |
| Docker project | `bcm-backend` (default) | `bcm-prod` (`COMPOSE_PROJECT_NAME`) |
| Backend / MySQL on the PC | `127.0.0.1:8001` / `3308` | `127.0.0.1:8002` / `3309` |
| Mode | `compose.yaml` as is: `APP_ENV=local`, Flask dev server, source mounted | `compose.yaml` + `compose.override.yaml` (a copy of `compose.prod.yaml`): `APP_ENV=prod`, gunicorn, secrets from `.env` |
| ngrok | DEV account, its own domain, compose profile `ngrok` (inspector 4040) | PROD account, `divisive-eleonore-pseudosacrilegiously.ngrok-free.dev`, profile `ngrok` (inspector 4041) with `policy.yaml` |
| Vercel (frontend) | Preview: `BACKEND_URL` = DEV ngrok domain, `BACKEND_EDGE_KEY` = DEV key | Production: `BACKEND_URL` = PROD ngrok domain, `BACKEND_EDGE_KEY` = PROD key |
| Later, on servers | DEV server, `deploy/compose.server.yaml`, deployed by `deploy-dev.yml` | PROD server, same, deployed by `deploy-prod.yml` |

### PROD on one PC (until the PROD server is ready)

1. A second clone on the PROD branch, next to `backend`:
   ```powershell
   cd ..
   git clone -b PROD-BCMTOOLS https://github.com/Alan-Alkalifa/BE-BCMTOOLS.git backend-prod
   cd backend-prod
   ```
2. `.env`: copy `.env.example.production` to `.env`, fill in every `change-me` (each secret: `openssl rand -base64 48`, or the PowerShell line in the template), and set these lines so it doesn't collide with DEV:
   ```dotenv
   COMPOSE_PROJECT_NAME=bcm-prod
   BACKEND_HOST_PORT=8002
   MYSQL_HOST_PORT=3309
   COMPOSE_PROFILES=ngrok
   NGROK_AUTHTOKEN=<the PROD ngrok account's token>
   NGROK_URL=<the PROD ngrok domain, without https://>
   PUBLIC_BASE_URL=https://<the PROD Vercel domain>
   ```
   Keep `SECRET_KEY`, `SETTINGS_ENCRYPTION_KEY`, `DB_PASSWORD` and `MYSQL_ROOT_PASSWORD` in your password vault too.
3. Production mode: `Copy-Item compose.prod.yaml compose.override.yaml`.
4. The ngrok policy with the PROD edge key (the same key goes into Vercel > Production > `BACKEND_EDGE_KEY`):
   ```powershell
   $key = Read-Host "PROD edge key"      # or generate one, see the .env template
   (Get-Content deploy\ngrok-policy.template.yml -Raw).Replace('__BACKEND_EDGE_KEY__', $key) | ForEach-Object { [IO.File]::WriteAllText("$PWD\policy.yaml", $_) }
   ```
5. Keep the local files out of Git: `Add-Content .git\info\exclude "compose.override.yaml"; Add-Content .git\info\exclude "policy.yaml"`.
6. Start and check:
   ```powershell
   docker compose up -d --build
   docker compose ps                                        # bcm-prod-*: backend, mysql, redis, scheduler, ngrok
   curl.exe http://localhost:8002/api/health                # {"status":"ok",...}
   curl.exe https://<PROD ngrok domain>/api/health          # Forbidden: correct, no edge key
   curl.exe https://<PROD Vercel domain>/api/health         # {"status":"ok",...} through Vercel
   docker compose logs backend | Select-String "Temporary password"
   ```
7. Sign in on the PROD Vercel site (not localhost: the cookie is HTTPS-only) and change the temporary password. Import the real users in **Administration > Users > Import from HR file**; demo data is refused on PROD.

After a `git pull` in `backend-prod` (a release merged into `PROD-BCMTOOLS`): `docker compose up -d --build`. There is no source mount in production mode.

### Keeping DEV and PROD apart

- Never run `docker compose` for PROD without `COMPOSE_PROJECT_NAME=bcm-prod` in its `.env`: the default name is DEV's, and the two folders would share containers and the database.
- One ngrok agent per domain. Use each account's own authtoken; when running ngrok by hand, give each its own config (`ngrok config add-authtoken <token> --config "$HOME\ngrok-prod.yml"`, then `--config` on `ngrok http`).
- Different `SECRET_KEY`, `SETTINGS_ENCRYPTION_KEY`, database passwords and edge keys in each `.env`. A PROD key in DEV, or the reverse, lets one environment's frontend reach the other's backend.
- `docker compose down -v` wipes **that folder's** database: check `docker compose config --format json | Select-String '"name"'` first.

### PROD on the server

When the PROD server is ready, PROD moves to `deploy/compose.server.yaml` under `/opt/bcm`, deployed by GitHub Actions through the server's self-hosted runner (backup, migrate, health check, automatic rollback). The same `.env` content works there with `COMPOSE_PROFILES=db` and without the PC-only lines (`COMPOSE_PROJECT_NAME`, ports). Setup: [docs/ci-cd.md](docs/ci-cd.md). To move the data, restore a backup of the PC's PROD database on the server.

## Configuration

All configuration comes from environment variables, read once in `app/config.py`. Templates: `.env.example.dev` (local development) and `.env.example.production` (deployed environments, every variable below).

`APP_ENV` controls strictness:

- `local` (default): `SETTINGS_ENCRYPTION_KEY` falls back to `SECRET_KEY`; the session cookie is not `Secure` so it works over plain HTTP.
- `dev`, `test`, `prod`: `SETTINGS_ENCRYPTION_KEY` is required (startup fails if missing) and the session cookie is `Secure`.

| Variable | Required | Example | Description |
|---|---|---|---|
| `APP_ENV` | No | `prod` | `local`, `dev`, `test` or `prod`. Default `local`. |
| `SECRET_KEY` | Yes | (random 64 chars) | Signs the session cookie. Unique per environment. |
| `PUBLIC_BASE_URL` | Yes | `https://bcm.example.co.id` | Public URL of the **frontend**. Used for links in emails (SCCA, invitations, password resets). No trailing slash. |
| `DB_HOST` | Yes¹ | `mysql` | MySQL host: `mysql` for the container next to the backend, or the bank's database server. |
| `DB_PORT` | No | `3306` | Default `3306`. |
| `DB_NAME` | Yes¹ | `bcm` | Database name. |
| `DB_USER` | Yes¹ | `bcm_app` | Database user. |
| `DB_PASSWORD` | Yes¹ | | Database password. |
| `DB_SSL_CA` | No | `/etc/ssl/certs/ca-certificates.crt` | Enables TLS to MySQL using this CA bundle, when the database server requires TLS. |
| `DATABASE_URL` | No | `sqlite://` | Overrides all `DB_*` settings with a full SQLAlchemy URL. Used by tests. |
| `REDIS_URL` | Yes | `redis://redis:6379/0` | Session store. `rediss://` for a Redis that requires TLS. |
| `SETTINGS_ENCRYPTION_KEY` | Yes² | (random 64 chars) | Encrypts secrets stored in the database (SMTP passwords and API keys). Keep it stable; after changing it run `flask settings rotate-key`. |
| `BOOTSTRAP_ADMIN_EMAIL` | No | `alanalkalifa77@gmail.com` | Made an active Administrator when migrations run; a new account's temporary password is printed once. |
| `BOOTSTRAP_ADMIN_NAME` | No | `Alan Alkalifa` | Display name for a new bootstrap account. |
| `RUN_MIGRATIONS` | No | `true` | Run `alembic upgrade head` before starting the server. |
| `WEB_CONCURRENCY` | No | `3` | Number of gunicorn workers. Default `3`. |
| `API_DOCS_ENABLED` | No | `true` | Serve Swagger UI at `/api/docs/`. Default `true`, except `false` when `APP_ENV=prod`. |
| `SEAL_SECRETS` | No | `required` | `required` or `optional`: whether passwords must arrive sealed (see [Authentication](#authentication)). Default `required` in `dev`/`test`/`prod`, `optional` in `local`. |
| `SESSION_MAX_HOURS` | No | `12` | A session ends this many hours after sign-in, however active it is (idle limit: 1 hour). |
| `TRUSTED_PROXY_HOPS` | No | `1` | Proxies in front of gunicorn that append to `X-Forwarded-For`. `1` = nginx alone; **`2` = Vercel → ngrok**. Sets the client IP used by rate limits and the audit log; too low makes every user share the proxy's IP, too high lets clients forge theirs. |
| `LOG_LEVEL` | No | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. Applies to the app and gunicorn. Default `INFO`. |
| `APP_VERSION` | No | | Set at image build time to the git commit; returned by `/api/health`. |
| `BMKG_BASE_URL` | No | `https://data.bmkg.go.id/DataMKG/TEWS` | Where `flask ra poll-bmkg` reads BMKG's earthquake feeds (https only). The server must be allowed to reach it. |
| `BMKG_TIMEOUT_SECONDS` | No | `10` | Timeout of each BMKG request. |
| `DIBI_BASE_URL` | No | `https://dibi.bnpb.go.id` | Where the RA's past disasters are read (BNPB's DIBI, https only). The server must be allowed to reach it. |
| `DIBI_TIMEOUT_SECONDS` | No | `180` | Timeout of each DIBI request. A year DIBI doesn't answer in time is read again month by month. |
| `DIBI_SCHEDULED` | No | `true` | `flask ra run-reminders` reads DIBI when due. `false` stops it. |
| `WHO_DON_BASE_URL` | No | `https://www.who.int` | Where WHO's Disease Outbreak News is read (https only). |
| `WHO_DON_COUNTRY` | No | `Indonesia` | Items naming this country in their title count. |
| `WHO_DON_COUNTRY_ID` | No | Indonesia's | WHO's id of the country (`regionscountries`). Items carrying it count. |
| `WHO_DON_SCHEDULED` | No | `true` | `flask ra run-reminders` reads WHO's news once a day. `false` stops it. |
| `OPENAQ_API_KEY` | No | empty | OpenAQ's API key (explore.openaq.org, Account). Without it air quality isn't read. |
| `OPENAQ_BASE_URL` | No | `https://api.openaq.org` | Where OpenAQ is read (https only). |
| `OPENAQ_SCHEDULED` | No | `true` | `flask ra run-reminders` reads OpenAQ when due. `false` stops it. |
| `WAQI_TOKEN` | No | empty | The World Air Quality Index project's token (aqicn.org/data-platform/token). Turns on WAQI's air quality stations on the building map, read live. It stays on the server. |
| `WAQI_API_URL` | No | `https://api.waqi.info` | Where WAQI's feed is read (https only). |
| `WAQI_TIMEOUT_SECONDS` | No | `10` | How long a WAQI read may take. |
| `WAQI_BOUNDS` | No | `-11.2,94.7,6.3,141.1` | The area whose WAQI stations are read, south,west,north,east (Indonesia with a margin, so some stations in Singapore, Malaysia, Timor-Leste and Papua New Guinea come too). |
| `BMKG_NOWCAST_URL` | No | `https://cuaca.bmkg.go.id/data/public/cap/feed/en/rss.xml` | BMKG's weather early warning feed (RSS of CAP alerts), in English. `…/feed/id/rss.xml` is the same feed in Indonesian. The server must be allowed to reach cuaca.bmkg.go.id and nowcasting.bmkg.go.id (the infographics). |
| `WEATHER_SCHEDULED` | No | `true` | `flask ra poll-bmkg` reads the weather warnings every 10 minutes. `false` stops it. |
| `GDELT_SCHEDULED` | No | `true` | `flask ra poll-bmkg` reads GDELT's disaster news for the map every hour, `flask ra run-reminders` each city's history when due. `false` stops both. No key is needed. The server must be allowed to reach api.gdeltproject.org. |
| `GDELT_GKG_URL` | No | `https://api.gdeltproject.org/api/v1/gkg_geojson` | GDELT's GKG GeoJSON API, for the map. |
| `GDELT_DOC_URL` | No | `https://api.gdeltproject.org/api/v2/doc/doc` | GDELT's DOC 2.0 API, for the hazard page's history. |
| `GDELT_GKG_GEONAME` | No | `Indonesia` | The map keeps news places in this country (GKG's `geoname:` filter). Empty reads every country (the places are still kept to Indonesia's box). |
| `GDELT_TIMEOUT_SECONDS` | No | `30` | How long a GDELT read may take. |
| `GDELT_DOC_BATCH` | No | `10` | City and hazard pairs read per run of `flask ra run-reminders` (two requests each, 5 seconds apart as GDELT asks). |
| `GDELT_TITLE_BATCH` | No | `100` | News pages read per run to check that an article's title names the hazard (8 at a time). The server must be allowed to reach the news sites. |
| `MEDIACLOUD_API_KEY` | No | (empty) | Media Cloud's free key (search.mediacloud.org). Without it the incident news history stays off. Never logged or shown. |
| `MEDIACLOUD_SCHEDULED` | No | `true` | The scheduler reads Media Cloud's history when due, every 10 minutes (`flask ra sync-mediacloud --if-due`). |
| `MEDIACLOUD_API_URL` | No | `https://search.mediacloud.org/api/` | Media Cloud's search API. |
| `MEDIACLOUD_TIMEOUT_SECONDS` | No | `60` | How long a Media Cloud read may take. |
| `SITES_SYNC_KEY` | No | (empty) | The key SPAPM's Sites app sends as `X-Sites-Sync-Key` to pull buildings and hazards (`GET /api/integrations/sites/buildings`), emergency places and users (`GET /api/integrations/sites/users`). Empty turns the endpoints off. Never logged. |
| `MEDIACLOUD_BATCH` | No | `10` | Requests per run (a page of up to 1,000 stories each), under Media Cloud's 4,000 a week. |
| `FIRMS_MAP_KEY` | No | (empty) | NASA FIRMS's free MAP_KEY (firms.modaps.eosdis.nasa.gov/api/map_key). Without it FIRMS's fire hotspots stay off. Never logged or shown. |
| `FIRMS_SCHEDULED` | No | `true` | `flask ra poll-bmkg` reads FIRMS's hotspots for the map every hour, `flask ra run-reminders` each building's history when due. The server must be allowed to reach firms.modaps.eosdis.nasa.gov. |
| `FIRMS_API_URL` | No | `https://firms.modaps.eosdis.nasa.gov/api` | FIRMS's API. |
| `FIRMS_TIMEOUT_SECONDS` | No | `60` | How long a FIRMS read may take. |
| `FIRMS_HISTORY_BATCH` | No | `150` | History requests per run of `flask ra run-reminders` (5 days each; FIRMS allows 5,000 per 10 minutes). |
| `SITES_URL` | No | (empty) | The Sites app's backend base URL, read for its disasters and incidents (`GET {SITES_URL}/api/integrations/bcmtools/events`). https only on a server; empty turns the source off. |
| `SITES_PULL_KEY` | No | `SITES_SYNC_KEY` | The key sent to the Sites app as `X-Sites-Sync-Key` (its `BCMTOOLS_SYNC_KEY`). By default the same shared secret as `SITES_SYNC_KEY`. Never logged. |
| `SITES_TIMEOUT_SECONDS` | No | `20` | How long one page of the Sites app may take (the whole read stops after 2 minutes). |
| `SITES_EVENTS_SCHEDULED` | No | `true` | `flask ra run-reminders` reads the Sites app when due. |
| `GDACS_SCHEDULED` | No | `true` | `flask ra poll-bmkg` reads GDACS's alerts for the map every hour, `flask ra run-reminders` the past year until it is in. No key. The server must be allowed to reach www.gdacs.org. |
| `GDACS_API_URL` | No | `https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH` | GDACS's event search. |
| `GDACS_TIMEOUT_SECONDS` | No | `60` | How long a GDACS read may take. |
| `GDACS_HISTORY_BATCH` | No | `40` | History requests per run (100 alerts a page). |
| `WILAYAH_BASE_URL` | No | `https://www.emsifa.com/api-wilayah-indonesia/v2` | Where the provinces, cities, districts, villages, postal codes and boundaries of a building's address are read (https only). The server must be allowed to reach it. See *Building address, region list and zip code area*. |
| `WILAYAH_TIMEOUT_SECONDS` | No | `10` | How long one read of the region list may take in all (keep it under gunicorn's 60 s). |
| `GEOAPIFY_API_KEY` | No | (empty) | The Geoapify key for the nearby hospitals, police and fire stations (free at [myprojects.geoapify.com](https://myprojects.geoapify.com)). A secret: sent only to Geoapify, never to the browser or a log. Without it the public Overpass server answers. See *Nearby emergency places*. |
| `GEOAPIFY_URL` | No | `https://api.geoapify.com/v2/places` | The Geoapify Places API (https only). The server must be allowed to reach it. |
| `GEOAPIFY_TIMEOUT_SECONDS` | No | `15` | How long one Geoapify request may take in all (a lookup is three; both providers together stop at 50 s). |
| `GEOAPIFY_GEOCODE_URL` | No | `https://api.geoapify.com/v1/geocode/search` | Geoapify's geocoding, asked once per city for its boundary (https only). |
| `GEOAPIFY_DAILY_CREDITS` | No | `2700` | The Geoapify credits a day (WIB) that live lookups and the night read together may not pass (the free plan gives 3,000). Live lookups are never held back by it; the night read and the urgent reads stop before it. |
| `EMERGENCY_PLACES_SCHEDULED` | No | `true` | The scheduler loop reads every city's emergency places at night (`flask ra sync-emergency-places --if-due`). `false` stops it. |
| `SITES_EMERGENCY_PLACES_SCHEDULED` | No | `true` | `flask ra run-reminders` pulls the Sites admin's corrections of the emergency places every 30 minutes. `false` stops it. |
| `NEARBY_DAILY_LIMIT` | No | `1000` | Answered calls to the providers per day (WIB). After them only the 7 day cache answers. `OVERPASS_DAILY_LIMIT` (its older name) is still read when this isn't set. |
| `OVERPASS_URL` | No | `https://overpass-api.de/api/interpreter` | OpenStreetMap's Overpass API, the fallback for the nearby places (https only). The server must be allowed to reach it. |
| `OVERPASS_TIMEOUT_SECONDS` | No | `30` | How long an Overpass call may take in all (the query itself is limited to 25 seconds; keep it under gunicorn's 60 s). |
| `OVERPASS_USER_AGENT` | No | `BCM Tools (CIMB Niaga)` | Sent with every Overpass call. OpenStreetMap's usage policy asks for the app's name and a contact: set e.g. `BCM Tools (CIMB Niaga) <a team mailbox>` on the servers. |
| `MAP_TILE_URL` | No | `https://tile.openstreetmap.org/{z}/{x}/{y}.png` | Raster tile server for the RA location maps (`{z}/{x}/{y}` template). Default OpenStreetMap, which suits light internal use; point it at a company-approved provider for production. The frontend reads it from `/api/ra/map-settings`, so no rebuild is needed. |
| `MAP_TILE_ATTRIBUTION` | No | | HTML attribution the tile provider requires. Default the OpenStreetMap credit. |
| `MAP_MAX_ZOOM` | No | `19` | Highest zoom the tile server offers. |

¹ Unless `DATABASE_URL` is set. ² In `dev`, `test` and `prod`.

Read by Docker Compose, ngrok and the deploy script, not by the app:

| Variable | Example | Description |
|---|---|---|
| `COMPOSE_PROJECT_NAME` | `bcm-prod` | Docker project name. DEV keeps the default `bcm-backend`; PROD on the same PC **must** use another name, or both folders share one set of containers and one database. |
| `COMPOSE_PROFILES` | `ngrok` | `ngrok` starts the ngrok service with `docker compose up -d` (PC). On a server with `deploy/compose.server.yaml`: `db` runs MySQL as a container. |
| `BACKEND_HOST_PORT` / `MYSQL_HOST_PORT` | `8002` / `3309` | Host ports. DEV on the PC: 8001 / 3308; PROD: 8002 / 3309. |
| `MYSQL_ROOT_PASSWORD` | | MySQL root password for the container (PROD and servers). |
| `NGROK_AUTHTOKEN` | | The ngrok account's token for this environment (DEV and PROD use different accounts). |
| `NGROK_URL` | `divisive-eleonore-pseudosacrilegiously.ngrok-free.dev` | This environment's ngrok domain; the frontend's `BACKEND_URL` is `https://` + this. |
| `BACKEND_EDGE_KEY` | | Same value as `BACKEND_EDGE_KEY` in Vercel (Preview for DEV, Production for PROD) and in `policy.yaml`. |

Fixed settings worth knowing (in `config.py`):

- Session lifetime: 1 hour. Cookie: `bcm_session`, `HttpOnly`, `SameSite=Lax`.
- Sign-in: 5 wrong passwords lock the account for 15 minutes; 10 attempts a minute per ID. Reset links: 30 minutes; invitations: 72 hours.
- SMTP providers are in the database (`smtp_providers`), not the environment. The backend needs outbound access to the active provider's host and port: `smtp.gmail.com:587` for Gmail, `smtp.resend.com:465` (or `587`) for Resend.
- MySQL sessions run in UTC (`SET time_zone = '+00:00'` on connect), so timestamps the database fills match the ones the app writes even when the server's clock is on WIB.

## Authentication

Users sign in with an **ID** (their email address, stored lowercase in `users.username`) and a **password**. There is no Microsoft Entra ID, MSAL or Graph any more.

```mermaid
sequenceDiagram
    participant B as Browser
    participant F as Frontend (nginx)
    participant A as Flask
    participant R as Redis
    B->>F: GET /api/auth/seal-key
    F-->>B: RSA public key + one-time nonce
    B->>F: POST /api/auth/login {sealed: ID + password encrypted}
    F->>A: proxy
    A->>A: open the seal, rate limit, lockout check, password check (users.auth_provider)
    A->>R: new session: user id, CSRF token, permission codes
    A-->>B: 200 user + csrf_token, Set-Cookie bcm_session
    B->>F: POST /api/... with X-CSRF-Token
    F->>A: proxy; each request reloads the user and their permissions
```

| Route | Behaviour |
|---|---|
| `POST /api/auth/login` | Signs in. Wrong ID, wrong password and inactive accounts all answer `401 invalid_credentials`. 5 wrong passwords lock the account for 15 minutes (`401 locked`). At most 10 attempts a minute per ID and 20 per IP (`429`). Regenerates the session ID (prevents session fixation). |
| `GET /api/auth/seal-key` | The RSA public key and a one-time nonce for sealing a password (below). `Cache-Control: no-store`; 60 a minute per IP. |
| `POST /api/auth/logout` | Clears the session. |
| `POST /api/auth/password` | Changes the user's own password. |
| `POST /api/auth/forgot` | Emails a single-use reset link valid for 30 minutes. Always `202`, so it doesn't reveal which IDs exist. Local users only. |
| `POST /api/auth/reset` | Sets a new password with a reset or invitation token. |
| `GET /api/me`, `GET /api/me/menu` | The user with roles, permission codes and `csrf_token`; the menu tree they may see. |

**Password policy (local users):** at least 12 characters with letters and digits, not one of the last 5 (`password_history`), hashed with Argon2id. LDAP users never have a local password: once the LDAP API integration exists, LDAP checks the password and applies its own policy (length, expiry, MFA).

**Sealed passwords.** Passwords never travel as readable JSON. The frontend encrypts them in the request body (`frontend/app/utils/seal.ts`, Web Crypto), so they don't show in the browser's developer tools, a TLS-terminating proxy, load balancer or WAF log, or a captured request. HTTPS still protects the whole request; sealing is a second layer (`services/auth/sealing.py`):

1. `GET /api/auth/seal-key` returns the current RSA-2048 public key (`kid`) and a nonce that lives 5 minutes. The key pair is kept in Redis, shared by every worker, its private half encrypted with `SETTINGS_ENCRYPTION_KEY`; a new pair is made every 12 hours.
2. The browser encrypts `{purpose, nonce, fields}` with a fresh AES-256-GCM key, wraps that key with RSA-OAEP (SHA-256) and sends `{"sealed": {"v": 1, "kid", "key", "iv", "data"}}` with the other, non-secret fields.
3. The endpoint opens it: known key, the endpoint's own purpose (a sealed login can't be sent as a password change), and a nonce used once (a captured request can't be replayed). Any failure is `400 sealed_invalid`; the frontend fetches a new key and tries once more.

| Purpose | Endpoint | Sealed fields |
|---|---|---|
| `login` | `POST /api/auth/login` | `username`, `password` |
| `change_password` | `POST /api/auth/password` | `current_password`, `password` |
| `reset_password` | `POST /api/auth/reset` | `token`, `password` |
| `user_password` | `POST /api/admin/users`, `POST /api/admin/users/{id}/reset-password` | `password` |
| `smtp_password` | `POST`/`PUT /api/admin/settings/mail/providers` | `password` (app password or API key) |

`SEAL_SECRETS=required` (default when `APP_ENV` is `dev`, `test` or `prod`) refuses a password sent in plain JSON with `400 sealed_invalid`. `optional` (the `local` default) also accepts plain ones, so the API tests and `curl` keep working on a developer machine. Web Crypto only runs on HTTPS pages or `localhost`, which the deployed site is anyway.

**Sessions.** Each session holds a stamp of the user's ID and password hash: a new password (own change, reset link or admin) or a new ID signs out the user's other sessions, and voids their unused reset and invitation links. The session that changed its own password gets a new ID and CSRF token. Sessions end after 1 hour idle and `SESSION_MAX_HOURS` after sign-in.

**Account enumeration.** An unknown ID (and an LDAP account, until the LDAP API exists) costs the same Argon2 check as a wrong password. Unknown IDs count failures and lock for 15 minutes after 5, exactly like a real account. `/api/auth/forgot` sends its email after answering, and allows 3 per ID per hour. The audit log keeps only the shape of an unknown ID (`a***@example.co.id`, else `[not an account]`), never the text typed. Rate-limit counts and their expiry are set in one Redis round trip.

**Reset links** are `/reset-password#token=…`: the fragment never reaches a server, so the token stays out of Vercel's and nginx's request logs (the page still reads `?token=` from older links). Sent reset emails are stored with `token=[redacted]`.

**API docs and CSP reports.** On a deployed server (`APP_ENV` dev or test, where `API_DOCS_ENABLED` defaults to on) `/api/docs` needs a signed-in session. `POST /api/csp-report` receives the frontend's report-only CSP violations and logs them as `bcm.csp` (16 KB, 30 per minute per IP).

**Managing users.** Without `admin.roles.manage`, `admin.users.manage` only gives or removes roles whose permissions the actor holds, and can't change the ID, password or status of a user holding permissions the actor lacks (the HR import skips such email changes).

**HR file columns.** *Import from HR file* reads these headers (any order, any case): `NIP` and `Email Address` (both required), `Emp Name`, `Directorate`, `Sub Directorate`, `Group`, `Division`, `Department`, `Job Name`, `Organization Level`, `Location`, `Town or City`, `Province`, `District` (optional; `Kecamatan` is accepted too), `DS NIP`, `DS Name` and `Email DS` (`No` and `Remark` are not stored). A missing column, like an empty cell, leaves that field as it is, so a file without a district never blanks one.

**Temporary passwords.** A password set by an administrator (or printed by the bootstrap) sets `must_change_password`. Until the user chooses their own, every endpoint except `/api/me`, `/api/me/menu`, `/api/auth/password` and `/api/auth/logout` answers `403 password_change_required`.

**CSRF.** The session has a random token, returned as `csrf_token`. Every POST, PUT and DELETE must send it as `X-CSRF-Token` (`403 csrf_failed` otherwise). The frontend does this for every `$fetch`.

**Session.** Redis, 1 hour, cookie `bcm_session` (`HttpOnly`, `SameSite=Lax`, `Secure` outside `local`). Each request reloads the user: a deactivated user is signed out at once, and a role change takes effect on the next request (`users.permissions_version`).

**LDAP later.** `users.auth_provider` is `local` or `ldap`. `services/auth/users.py::_check_password` is the one place the LDAP API integration plugs in; until then `ldap` users cannot sign in. Roles stay in BCM Tools: LDAP only supplies the password check and profile information.

### First administrator

When migrations run (`python -m app.migrate`, `RUN_MIGRATIONS=true`), `BOOTSTRAP_ADMIN_EMAIL` is made an active Administrator. A new account gets a temporary password printed once in the log:

```text
Administrator alanalkalifa77@gmail.com created. Temporary password: 9dkH4tlDb7k1Lx7l
```

Sign in with it at <http://localhost:3000>; you must set your own password first. Or run `flask users create-admin <email> --name "Full name"` yourself.

Existing users from the Entra ID era keep their row, SCCAs and sign-offs. Their ID is their email address and they have no password: an Administrator sends each a link from **Administration > Users** (Reset password / Send invitation again). The migration gives them **BCM User** (`BCM.Admin` holders also get **BCM Admin**), so nobody loses access they had.

### Protecting endpoints

```python
from app.auth import current_user, login_required, require_permission


@api_bp.get("/plans")
@login_required  # 401 if not signed in; 403 if a new password is required
def list_plans(): ...


@api_bp.delete("/plans/<int:plan_id>")
@require_permission("plans.manage")  # 401 if not signed in, 403 without the permission
def delete_plan(plan_id): ...
```

`require_permission` accepts several codes and passes if the user holds **any** of them. `current_user()` and `current_permissions()` give the request's user and codes.

## Roles, permissions and menus

Users hold **roles** (`user_roles`); roles grant **permissions** (`role_permissions`); each **menu** item names the permission needed to see it. All in the database, managed in **Administration**. A user with no role can sign in but opens nothing.

Permission codes are `module.action` and are defined in code, in `app/services/admin/rbac.py` (`PERMISSIONS`). Admins grant them to roles but cannot invent new ones. `flask rbac sync` (run with every migration) adds missing permissions, default roles and menus without touching what admins changed, and keeps every permission on the Administrator role.

| Permission | Allows |
|---|---|
| `scca.access` | The SCCA menu and every SCCA endpoint; open the SCCAs you take part in (assessor, contributor, sign-off) |
| `scca.create` | Create an assessment and search applications |
| `scca.view_all` | Open and list every SCCA |
| `scca.report.download` | Download the PDF and Excel of a final SCCA |
| `scca.monitor` | SCCA > Monitoring over **every** SCCA (without it, Monitoring shows only the user's own SCCAs) |
| `scca.approval.manage` | SCCA > Approval > BCM board: nudge, reassign a step, approve on behalf |
| `scca.settings.manage` | SCCA configuration > Reminders and escalation: reminder, escalation and renewal rules; default and fixed signers (also `scca.config.manage`) |
| `scca.config.view` | Administration > SCCA configuration: read every version, the calculator, impact and changes |
| `scca.config.manage` | Start, edit and discard the draft configuration version; request its publish |
| `scca.config.publish` | Approve the publish requested by **someone else** (four eyes) |
| `admin.users.manage` | Users: create, edit, roles, deactivate, unlock, reset password |
| `admin.roles.manage` | Roles and their permissions |
| `admin.menus.manage` | Menu items |
| `admin.settings.mail` | SMTP providers: add, edit, test, choose the active one |
| `admin.audit.view` | Sign-in, admin and email logs |

| Default role | Permissions |
|---|---|
| Administrator (system role) | All |
| BCM Admin | `sites.access`, `scca.access`, `scca.create`, `scca.view_all`, `scca.report.download`, `scca.monitor`, `scca.approval.manage`, `scca.settings.manage`, `scca.config.view`, `scca.config.manage`, `scca.config.publish`, `ra.access`, `ra.edit`, `ra.manage`, `ra_branch.access`, `ra_branch.edit`, `ra_branch.manage`, `sites.disaster.declare`, `sites.disaster.update`, `sites.incident.declare`, `sites.incident.update`, `sites.approve` |
| BCM Management (read-only) | `sites.access`, `scca.access`, `scca.view_all`, `scca.report.download`, `scca.monitor`, `scca.config.view`, `ra.access`, `ra_branch.access`, `sites.disaster.declare`, `sites.disaster.update`, `sites.incident.declare`, `sites.incident.update`, `sites.approve` |
| BCM User | `sites.access`, `scca.access`, `scca.create`, `scca.report.download`, `ra.access`, `ra.edit`, `ra_branch.access`, `ra_branch.edit` |
| Viewer | `sites.access`, `scca.access`, `ra.access`, `ra_branch.access` (sign-off users who only approve) |
| RA HQ User | `sites.access`, `ra.access`, `ra.edit` (head office RAs and buildings only) |
| RA Branch User | `sites.access`, `ra_branch.access`, `ra_branch.edit` (branch RAs and branches only) |

**Menus** (`menus`): code, label, icon, route, parent, order, active flag and permission. A group (a menu without a route) can hold pages and other groups, three groups deep (group > group > group > page); a menu can't move under itself or its own items, and a page can't be a parent. `GET /api/me/menu` returns the active items the user's permissions allow, as a tree; a group shows only when something under it does. Built-in items can be renamed, reordered and hidden but not deleted. Hiding an item never grants or removes access: the API checks the permission.

**Adding a module:** add its permission codes to `PERMISSIONS` (and to a default role if needed), its menu items to `DEFAULT_MENUS`, protect its endpoints with `require_permission`, and run `flask rbac sync` (or deploy: migrations run it).

**Audit.** `audit_events` records sign-ins (`auth.login`, `auth.login_failed`, `auth.locked`, `auth.password_changed`, `auth.reset_*`) and admin changes (`admin.user_*`, `admin.role_*`, `admin.menu_*`, `admin.mail_provider_*`) with who, when, IP and what changed. Passwords never appear in it.

**SCCA activity** is in the same table (`scca.*`), written in the same transaction as the change (`services/scca/activity.py`), and shown in **Audit log > SCCA activity**:

| Event | When | Detail |
|---|---|---|
| `scca.created` | An assessment is created | reason, category |
| `scca.updated` | A tab is saved (Application, Recovery, Result and sign-off, contributor) | `sections` and `fields` that changed; `category_from`/`category_to` when the category moved |
| `scca.ratings_saved` | Ratings are saved | as above |
| `scca.interdependencies_saved` | Interdependencies are saved | as above |
| `scca.submitted`, `scca.approved`, `scca.rejected`, `scca.recalled`, `scca.finalised` | Each approval step | sign-off `role`, `note` (first 300 characters) |
| `scca.comment_added` | A review comment | `tab`, `role`, `note` |
| `scca.report_downloaded` | The PDF or Excel report is downloaded | `format` |
| `scca.renewal_started` | Start renewal (logged on the new draft) | `renewal_of` |
| `scca.nudged`, `scca.reassigned`, `scca.approved_on_behalf` | BCM board actions | step, approver, from/to, reason, attachment name and SHA-256 |
| `scca.reminded`, `scca.escalated` | The reminder run | step, approver, working days waiting |
| `scca.renewal_notice` | A renewal or overdue email | `kind` (`renewal_90` / `renewal_30` / `renewal_7` / `overdue`), days |
| `scca.monitoring_exported` | An Excel export from Monitoring | view, filters, rows |
| `scca.settings_updated` | Reminder rules saved | what changed (from, to) |
| `scca.signer_changed` | A default or fixed signer is set | step, mode, from, to |
| `scca.version_moved` | A draft moves to the active configuration version | from and to version, what was cleared |
| `scca.config_draft_started`, `scca.config_changed`, `scca.config_publish_requested`, `scca.config_publish_withdrawn`, `scca.config_published`, `scca.config_discarded` | Administration > SCCA configuration | version, the part changed with before and after, whether a publish request was withdrawn, the version retired |

Each row keeps the reference number and application name of the time. A save that changes nothing writes nothing. `GET /api/admin/audit/events?kind=scca` (permission `admin.audit.view`) filters by `q` (user, ref. no. or application), `assessment_id` and `event`; without `kind` the endpoint returns sign-in and admin events only (`kind=ra` is RA activity, see the RA module). The migration `f1a7c3d9e5b2` copied the history kept before this log existed (creations, approval steps and comments, marked `backfilled`); earlier edits were never recorded.

## Email (SMTP)

Every email (SCCA approvals, invitations, password resets) goes out over SMTP. Admins keep several **SMTP providers** in `smtp_providers` and choose which one sends, in **Administration > Email settings**, without a redeploy. At most one provider is active; with none active, email is off.

| Provider | Host, port, security | Username | Password | From address |
|---|---|---|---|---|
| Gmail | `smtp.gmail.com`, `587`, STARTTLS | the Gmail address (`alanalkalifa77@gmail.com`) | a Google **app password** | the Gmail address |
| Resend | `smtp.resend.com`, `465`, SSL/TLS (or `587` STARTTLS) | `resend` | a Resend **API key** with Sending access (`re_…`) | an address on a domain verified in Resend, e.g. `noreply@bemlanja.com` |
| Other | any server (e.g. the bank's relay later) | as the server needs; empty for none | as the server needs | as the server allows |

Passwords and API keys are stored Fernet-encrypted with `SETTINGS_ENCRYPTION_KEY`, never returned by the API and never logged.

The migration keeps the existing Gmail row (active) and adds an inactive **Resend** row without a key. To switch to Resend:

1. In **Email settings**, on the Resend card, choose **Add API key** and paste the key.
2. Under **Send a test email**, pick Resend and send one to yourself. A provider can be tested before it is used.
3. Choose **Use this provider** on the Resend card. Gmail stops sending at once; switch back the same way.

From the command line:

```powershell
docker compose exec backend flask mail set-smtp --name Resend --host smtp.resend.com --port 465 --security ssl --username resend --from-address noreply@bemlanja.com
# prompts for the API key; nothing is written to files or the shell history; --no-activate to only save it
docker compose exec backend flask mail test alanalkalifa77@gmail.com --provider Resend
docker compose exec backend flask mail use Resend
docker compose exec backend flask mail list
```

Every email is an `email_outbox` row (to, reply-to, subject, body, status, attempts, last error, and the provider of the last attempt). It is sent at once through the active provider; a failure is kept on the row and never blocks the action that sent it (an SCCA approval still goes through). Failed emails can be sent again from **Audit log > Email outbox**, or with `flask mail retry` (3 attempts), through whichever provider is active then. SCCA emails are sent with **Reply-To** the person who acted.

Gmail allows a personal account about 500 recipients a day; Resend's limit depends on the plan. Changing `SETTINGS_ENCRYPTION_KEY` makes the stored passwords and keys unreadable: run `flask settings rotate-key` (prompts for the old key) right after.

### Operator commands

| Command | What it does |
|---|---|
| `flask rbac sync` | Add missing permissions, default roles and menus |
| `flask users create-admin EMAIL [--name NAME]` | Make EMAIL an Administrator (a new account gets a temporary password) |
| `flask users set-password EMAIL` | Set a temporary password (prompts) |
| `flask mail set-smtp --username U [--name N --host H --port P --security S --from-address A --no-activate]` | Add or update an SMTP provider by name and, by default, make it active (prompts for the password or API key) |
| `flask mail list` | Show the SMTP providers; `*` marks the active one |
| `flask mail use NAME` | Send every email through provider NAME |
| `flask mail test TO [--provider NAME]` | Send a test email through the active provider, or through NAME |
| `flask mail retry` | Send queued and failed emails again |
| `flask settings rotate-key` | Re-encrypt stored secrets after changing `SETTINGS_ENCRYPTION_KEY` |
| `flask scca run-reminders [--ignore-window]` | Send the approval reminders, escalations and renewal notices that are due (every 30 minutes) |
| `flask ra run-reminders [--ignore-window]` | The same for RA and RA Branch: sign-off reminders, escalations, renewal and overdue notices (every 30 minutes). Also reads BNPB's past disasters, WHO's outbreak news and OpenAQ's air quality when due (see *Past disasters from BNPB's DIBI*). And sends the Annual review assessment window emails, and reads the Sites app's disasters and incidents when due |
| `flask ra sync-sites-events [--full]` | Read the Sites app's disasters and incidents now: what changed since the last good read, or everything (see *Disasters and incidents from the Sites app*) |
| `flask ra window-transition --until YYYY-MM-DD` | Give the drafts of reasons now marked Windows only a last day to change and submit (see *Assessment windows*) |
| `flask ra sync-wilayah [--force]` | Read Indonesia's provinces, cities and districts into the region list's cache ahead of time (see *Building address, region list and zip code area*) |
| `flask ra sync-dibi [--year YYYY] [--all-years] [--from DIR]` | Read BNPB's past disasters from DIBI now (see *Past disasters from BNPB's DIBI*). `--all-years` reads every year of the window again: **run it once after migration `30f7dfc5a8fc`** so the rows read before keep every DIBI column (until then those columns show "—") |
| `flask ra poll-weather [--from DIR]` | Read BMKG's weather early warnings now (see *Weather early warnings from BMKG*). `flask ra poll-bmkg` also reads them every 10 minutes |
| `flask ra sync-outbreaks` | Read WHO's Disease Outbreak News about the country now (see *Outbreak news from WHO and air quality from OpenAQ*) |
| `flask ra sync-air-quality [--location-id ID] [--limit N]` | Read OpenAQ's PM2.5 near the buildings due, or one building, now |
| `flask ra sync-emergency-places [--all] [--city KEY] [--limit N] [--if-due]` | Read the hospitals, police stations and fire stations of each city from Geoapify into the emergency places table (see *Nearby emergency places*); `--if-due` is what the scheduler loop runs |
| `flask ra poll-bmkg [--from DIR]` | Read BMKG's earthquake feeds, keep the earthquakes of magnitude 5.0 or more or felt, and email BCM about a new one near a building or branch (every 2 minutes; see *Earthquakes from BMKG*) |
| `flask ra seed-demo --signer EMAIL [--reset]` | Ten demo buildings and branches (`DEMO …`), one per RA use case: renewal overdue, due in 30 and in 31–90 days, an RA waiting for EMAIL, one escalated, one returned, drafts, a new building and a branch deactivation waiting for approval, an open and a pending disaster. **Organization and access scope, as SCCA's demo:** every place has its Organization — the head office buildings belong to OTAAI (D01, D03, D05) or CEBB (D02, D04, D06, D09) with their Sub Directorate, Group, level, division and department; the branches get the region directory's directorate (Network & Digital Banking), region and area, their own region description, level D-3 and division. The demo users get HR profiles (NIP `DEMO-RA-…`, directorate, Sub Directorate, Group, division, level, supervisor), with OTAAI's D-1, D-2 and D-3 and CEBB's D-2 added. The default *Directorate heads* rule is added when there is none, and the example rule *D-3 overdue annual reviews (demo)* (head office, Annual review, overdue and due in 30 days) opens D01 to OTAAI's D-3. EMAIL becomes OTAAI's D-2 only when their HR fields are empty (it says so). It also marks reasons Windows only in the active versions and adds demo windows and exceptions (cases W1 to W4: open, closed with grace days, next, a read-only draft; `--no-windows` leaves the configuration alone; `reset-demo` removes them). Prompts for the demo users' password (`demo.ra.*@example.com`). Refused when `APP_ENV=production` |
| `flask ra reset-demo` | Delete the DEMO buildings and branches with their RAs and disasters, and the demo access rule (the demo users and the default rule stay) |
| `flask ra seed-buildings [--reset]` | Five dummy head office buildings (`DUMMY …`, Jakarta and Tangerang Selatan) with every tab of the building page filled in: details and organization, map pin, every kind of emergency contact, occupants picked from the division list (missing divisions are added), all four recovery teams and the call tree's three levels. Added by the demo BCM officer and approved by the demo BCM head, with no approval email, and no RA yet, so each is ready for a New building RA. Separate from `seed-demo`. Refused when `APP_ENV=production` |
| `flask ra reset-buildings` | Delete the DUMMY buildings with any RA or disaster made on them (the divisions and demo users stay) |
| `flask ra import-regions <DataRegion.xlsx>` / `--sample` | Fill the region directory for branches from the DataRegion workbook (replacing it), or with the sheet's structure without names; until the LDAP API integration supplies it |
| `flask scca seed-demo --signer EMAIL [--reset] [--wipe-all] [--fill-users]` | `--wipe-all` (asks to confirm) deletes **every** SCCA (demo or not, with its answers, comments, approvals, notices and attachments) and the demo applications before seeding; `--fill-users` gives every existing user a dummy HR profile (email kept; full name, job, department, NIP, mobile, Directorate › Sub Directorate › Group › Division, org level, town, province, direct supervisor's NIP, name and email, and the supervisor account linked when a user has that NIP; `EMAIL` keeps their own). Demo applications (`DEMO-…`) and 26 SCCAs covering every case in Manage, Approval, Monitoring and the access scope: two directorates (OTAAI, CEBB) with D-1/D-2 heads, overdue / due-in-30 / due-in-31–90 renewals, a free Active application for a System change and a generated annual review in each, and the example D-3 rule. EMAIL sees the Approval cases and becomes OTAAI's D-2 when their HR fields are empty (it says so). Prompts for the demo users' password. Refused when `APP_ENV=production` |
| `flask scca reset-demo` | Delete the demo SCCAs and `DEMO-` applications (the demo users stay) |

## API reference

| Method | Path | Auth | Response |
|---|---|---|---|
| `GET` | `/api/health` | None | `{"status": "ok", "version": "<git sha>"}` — liveness; used by the deploy pipeline to detect the new version |
| `GET` | `/api/health/ready` | None | `{"status": "ready"}` — runs `SELECT 1` against MySQL; `500` if the database is unreachable |
| `POST` | `/api/auth/login`, `/logout`, `/password`, `/forgot`, `/reset` | See [Authentication](#authentication) | Sign-in and passwords |
| `GET` | `/api/me` | Signed in | Current user (`id`, `username`, `name`, `email`, `roles`, `permissions`, `must_change_password`, `csrf_token`); `401` if not signed in |
| `GET` | `/api/me/menu` | Signed in | The menu tree the user's permissions allow |
| `GET` | `/api/me/profile` | Signed in | The user's record, roles and permissions, with the HR fields (NIP, Job Name, Directorate, Sub Directorate, Group, Division, Department, organization level, town or city, province, district) and the direct supervisor: `supervisor_nip`, `supervisor_name`, `supervisor_email`, and `supervisor` (their account, when a user has the DS NIP) |
| `GET` `PUT` `DELETE` | `/api/me/photo` | Signed in | The user's photo (`ETag`, `304` when unchanged; `404` without one); upload PNG/JPEG/WebP up to 2 MB as multipart `photo` |
| `GET` | `/api/users` | `scca.access`, `ra.access`, `ra_branch.access`, `bianca.access`, `bianca.config.manage` or `admin.users.manage` | Active users for pickers: the first 20 by name, and `total`; see [User search](#user-search) |
| `GET` | `/api/users/filter-options` | As `/api/users` | The values of the user search's filters |
| | `/api/admin/*` | `admin.*` permissions | Users, roles, permissions, menus, email settings, audit log |
| | `/api/scca/*` | `scca.*` permissions | SCCA assessments; see [SCCA module](#scca-module) |
| | `/api/ra/*` | `ra.*` permissions | RA locations, assessments, the location map and disasters; see [RA module](#ra-module) |

Every error response is JSON of the form `{"error": "<code>"}`, often with a `message` to show: `unauthenticated` (401), `forbidden`, `csrf_failed` or `password_change_required` (403), `too_many_requests` (429), `not_found` (404), `method_not_allowed` (405), and so on, with `internal_server_error` (500) for unhandled exceptions (the traceback is logged, never returned). Invalid request bodies return `422` with `{"error": "validation_failed", "details": {"<field>": "<message>"}}`. All responses carry `X-Content-Type-Options: nosniff` and `Cache-Control: no-store`.

### User search

`GET /api/users` serves every screen that picks a person. All parameters are optional and all of them must match:

| Parameter | Matches |
|---|---|
| `q` | Part of the name, email, ID, NIP, department or division |
| `permission` | Users holding the permission (`scca.access` for SCCA participants, `ra.access` / `ra_branch.access` for RA and RA Branch signers, LIC and LICOM); an unknown code is ignored |
| `levels` | Organization levels, comma-separated or repeated (`D-1,D-2`) |
| `directorate`, `sub_directorate`, `org_group` | The HR Directorate, Sub Directorate and Group, exactly |
| `province`, `city`, `district` | The HR Province, Town or City and District, exactly |

It answers `{"items": [...], "total": 134}`: at most 20 active users (`id`, `display_name`, `email`, `job_title`, `department`, `mobile_phone`, `division`, `directorate`, `org_level`, `sub_directorate`, `org_group`, `province`, `city`, `district`) and how many match in all.

`GET /api/users/filter-options` takes the same parameters except `q` and answers `{"directorates": [], "sub_directorates": [], "groups": [], "provinces": [], "cities": [], "districts": []}`: the distinct, sorted, non-empty values, as stored, among the active users who have the `permission` and `levels` and match every picked filter *except that list's own*. Picking a Directorate narrows Sub-directorate and Group, picking a Province narrows City and District, and a later pick narrows the earlier lists. `districts` stays empty until the HR file has the column.

On the server side, `users.search(term, permission, limit, levels, filters)` takes the same filters as an optional dict (`app/services/auth/users.py`). The frontend component is `UserFilters` (FE-BCMTOOLS, `docs/design-system.md`).

### Swagger UI

Interactive docs are at <http://localhost:3000/api/docs/> (open them through the frontend so "Try it out" sends your session cookie; sign in first on the frontend's `/login`; writes also need the `X-CSRF-Token` header with the `csrf_token` from `/api/me`). The spec is `app/docs/openapi.yaml`, served at `/api/docs/openapi.yaml`. Swagger UI's files come from the `swagger-ui-bundle` package, so no CDN is needed.

Docs are off in `prod` by default (`API_DOCS_ENABLED`).

### Adding an endpoint

1. Put HTTP handling in a route module in the module's folder under `app/api/` (e.g. `app/api/bcp/plans.py` using `api_bp`) and add it to the import in `app/api/__init__.py`. Models, schemas, services and tests go in the same-named folder of their layer.
2. Put business logic in `app/services/<module>/`, without importing Flask's `request` or `session`, so it's easy to test.
3. Protect it with `@login_required` or `@require_permission("<module>.<action>")`, adding new codes to `PERMISSIONS` in `app/services/admin/rbac.py`.
4. Document it in `app/docs/openapi.yaml`. `tests/test_docs.py` fails if an `/api` or `/auth` route is missing from the spec.
5. Add tests in `tests/`.

## SCCA module

The System Criticality Categorisation Assessment reproduces the workbook *SCCA Tools V4.2 for CIMB Niaga*. Each assessment has the application header, 18 rated questions with justifications (`SCC_Rating`), upstream and downstream applications (`A3 Interdependency`), and the result with an optional upgrade/downgrade, application details, five recovery-value blocks and the sign-off steps (`SCC_Result`), followed by a sequential approval flow.

The SCCA menu has three items, each for one job:

| Menu | Route | Needs | Backend |
|---|---|---|---|
| Monitoring | `/scca/monitoring` | `scca.access` (every SCCA with `scca.monitor`, otherwise the user's own) | `services/scca/monitoring.py`, `GET /api/scca/monitoring/*` |
| Manage | `/scca/manage` | `scca.access` | `GET /api/scca/assessments?mine=1`, `POST …/{id}/renew` |
| Approval | `/scca/approval` | `scca.access` (BCM board: `scca.approval.manage`) | `services/scca/approvals.py`, `GET /api/scca/approvals/*` and the BCM actions |

### Application master

`applications` (Administration > Applications, `scca.application.view` / `scca.application.manage`; `GET/POST /api/applications`, `GET/PATCH/DELETE /api/applications/{id}`) holds one row per application, with or without an SCCA: code (unique, upper case), name, category, RTO (hours), RPO (LDB / LST / NA), description, active. `services/admin/applications.py`:

- **The reason decides how an SCCA gets its application** (the reason's `lookup` rule in SCCA configuration > Lists). Annual review and System change pick an existing, active application (`application_id`; code and name are copied from the master). New application types a code that must not exist yet; the SCCA gets a new **inactive** row that follows the draft's code and name and becomes active when the SCCA is final. Switching a draft from New application to a review drops that row.
- **Upstream and downstream applications** (`scca_interdependencies.application_id`) are picked from the master too, several at once in a table (A3 Interdependency > Add applications): active, not the SCCA's own, once per direction, every field required except workaround and the gap notes (`gaps_note`, kept next to the automatic `gaps`). Category, RTO, RPO and DR capacity are the application's **current final SCCA**'s (`applications.characteristics`): read-only in the form, replaced on the server whatever a client sends, and stored on the row with that SCCA (`source_assessment_id`, migration `d8a4f2c6e1b9`), so the row keeps them when the application is reassessed. The form shows *Current SCCA <ref>, final <date>* under the name. **Only an application with a final SCCA can be added** (`422` on `interdependencies.N.application_id`: "… has no final SCCA yet."; greyed out in the table); a row listed before this rule without one keeps what the assessor entered. Seeded SCCAs aren't checked (`assessments.create(require_final_links=False)`).
- **A final SCCA writes its final characteristics** (category, RTO, RPO) to its application and logs `application.final_characteristics`. A manual edit is overwritten by the next final SCCA. The code can't change once an SCCA uses the application; an application in use can be deactivated, not deleted.
- `GET /api/scca/applications` (the Application tab's lookup, `scca.access`) returns active applications with the header of their latest SCCA and their final characteristics (`characteristics`: category, RTO, RPO, DR capacity in % from the latest final SCCA), which the forms fill in.

The migration `e3b7c1a9d4f2` started SCCA clean: it deleted every SCCA (with its children and its activity in the audit log) and kept the configuration, users, roles, menus and email settings. **Take a backup before running it on a database with SCCAs.**

### Submit checks and gaps

`approval.submit_problems` refuses Submit (`422`, keyed by tab) until every mandatory field is filled: the Application tab header, all 18 ratings, every interdependency field but workaround and gap notes, every recovery block the assessor fills in (`Current IT`, `Business`, `Final`; not Regulatory requirements, and not the CIMBN standard, which is the configuration's), the override fields when the category is changed, and a user on every required sign-off step. Gaps (rating-note warnings, interdependency gaps, recovery gaps against the business, regulatory and CIMBN standard values) never block Submit; the frontend shows the same gap check in Manage, Approval and Monitoring.

Long SCCA text (descriptions, justifications, workarounds, gap notes, comments, approval notes) is limited to 2,000 characters; the forms show a counter on every text field.

**Assessment date:** it can be back-dated within this year (WIB), not into an earlier year and not into the future (`422` on `assessment_date`), on create and when the date changes; a draft kept from an earlier year still saves, and renewals, generated annual reviews and `seed-demo` are not checked (`assessments.assessment_date_problem`).

**In revision:** a draft a signer rejected (`signoffs` with `rejected`, until it is resubmitted) has `in_revision: true` in the list, the detail and Monitoring's SCCA references, and reads *In revision* in Manage, Monitoring, the record header and the history (`sccaStatusKey`); Monitoring's Renewals `renewal_status` is `in_revision` and the exports write *in revision*.

**Rating tab:** under each question, only the guidance of the rating picked shows, above its justification; the score summary is on the Recovery and Result tabs.

### Monitoring

Counts **applications**, each by its latest SCCA (same application = same code, or the same name without a code). With `scca.monitor` (BCM, management) over every SCCA; everyone else sees the SCCAs they assess, contribute to or sign (`Filters.scope`, from `access.visible_to`), and Renewals also shows the applications their access scope opens (below). Filters (all views): assessment-date period, category, status (the application's state: has a final SCCA, or an open draft / approval), the application owner's Directorate, Sub Directorate, Division and Department (`GET /api/scca/monitoring/org-values`), search. Each overview card is the total of the view it opens. Every list takes `per_page` 10–100 (default 20).

- **Overview**: applications assessed, in approval, drafts, overdue renewals, due in 90 days, stuck approvals (waiting ≥ the escalation threshold); applications by final category; SCCAs finalised per month (last 12 months by default).
- **Renewals**: applications whose latest final SCCA is due within 90 days or overdue, with the renewal's status, owner, assessor and contributor. `bucket=overdue|due_30|due_90` lists one bucket (the KPI cards); `counts` always covers all three. Each row has `can_generate`.
- **Generate annual review** (`POST /api/scca/monitoring/renewals/generate`, `scca.create`; `services/scca/renewals.py`): one or many last final SCCAs and one contributor. The caller becomes the assessor of each new draft (`renewal_of` = the last final); the contributor is a user of the access rules' contributor levels (D-2 by default, `GET .../renewals/contributors`), from any directorate, not the caller. Allowed for BCM, for users an access rule lets generate for the application, and for the last final's editors. An application with an open SCCA is skipped; the answer is `{created, skipped, refused}`. The assessor and contributor are emailed; logged as `scca.renewal_generated`.
- **Register**: one row per application with its latest final SCCA, renewal date, open SCCA, owner, assessor, contributor and directorate. **SCCA(s)** (`GET /api/scca/monitoring/application-sccas?key=`, `.xlsx` → `SCCA-<code>-history.xlsx`) lists every SCCA of the application, the latest final marked *current* and the earlier finals *replaced*.
- **Bottlenecks**: every SCCA in approval by working days waiting, plus the average working days per sign-off step: from when the step became current (submit, the previous approval, or a reassign) to its approval, counted to the second on weekdays (`workdays.working_time`), over the approvals in the period (default the last 12 months).
- **Export**: `GET /api/scca/monitoring/{register|renewals|bottlenecks}.xlsx` with the same filters, all rows.

The application owner's department comes from `scca_assessments.application_owner_user_id`, set when the owner's name (or email) matches exactly one active user. A final SCCA also sets `applications.directorate` from the owner's directorate (BCM can edit it in Administration > Applications).

### User master and access scope

- **User master** (`users`): NIP (`employee_id`, unique), Directorate, Sub Directorate, Group, Division, Organization level (`org_level`, e.g. D-2), town, province and the direct supervisor (DS NIP / name / email, linked to `supervisor_id` by NIP). **Administration > Users > Import from HR file** (`POST /api/admin/users/import`, `?dry_run=1` previews; `services/auth/hr_import.py`) reads the HR export (.xlsx or .csv): rows match on NIP then email; a row without an email is skipped; new people get no role and no invitation; roles and passwords never change; supervisors are linked after every row; audited as `admin.users_imported`. LDAP will fill the same columns later. Sign-off rows take the designation from Job Name and the sub-directorate from Sub Directorate. With *Also email the approver's direct supervisor* on (default), an escalation also goes to the supervisor.
- **Reason rules** (everyone, BCM too; `services/scca/scope.py`): an **Annual review** can be started at any time for an active application with a final SCCA and no open SCCA, and links `renewal_of` to the latest final. A **System change** also needs the renewal not to be overdue. The server refuses anything else with `422` on `application_id`; `GET /api/scca/applications?reason=` marks each application `available` with a `problem`.
- **Access scope** (SCCA configuration > Access scope; `scca_access_rules`, `GET/POST /api/admin/settings/scca/access-rules`, `PUT/DELETE .../{id}`, `GET .../check?user_id=`; audited as `scca.access_rule_changed`): outside BCM (`scca.view_all` or `scca.approval.manage`), a user picks applications for an Annual review or a System change, sees Renewals rows, sees generated annual reviews in Manage (read-only, `my_role: directorate`) and generates, only for the applications an active rule opens to them. A rule covers organization levels or named users (named users need *Valid until*), the user's own directorate or picked directorates, reasons, categories, renewal statuses (Annual review only: overdue, due in 30, due in 31–90 days, active), whether they can generate and the contributor levels. The migration seeds *Directorate heads*: D-1 and D-2, own directorate, both reasons, generate. The last active rule can't be deleted or deactivated.

### Manage and Start renewal

Manage is for **drafts**: the frontend lists `GET /api/scca/assessments?mine=1&status=draft` (the SCCAs the user assesses or contributes to, including rejected ones), with `my_role` and a `next_step` ("Rate all 18 questions", …). Once submitted, an SCCA is followed in Approval and Monitoring. `needs_action=1` (still accepted) keeps drafts and final SCCAs whose renewal is due within 90 days with none started.

The list (`per_page` default 20) has the assessor, `renewal_of` and, for generated annual reviews the user's access scope opens, `my_role: directorate`.

**Start renewal** (on the SCCA in Monitoring; `POST /api/scca/assessments/{id}/renew`, `scca.create`, assessor or contributor of the application's latest final SCCA, at any time) copies the application tab, the 18 ratings and justifications, interdependencies, recovery values, contributor and sign-off users into a new draft linked by `renewal_of_id` (reason Annual review, assessment date today). Not copied: decisions, comments, the override. Refused with `409` and `open_id` while the application has an open SCCA.

### Approval: inbox, history, BCM board

Every list endpoint is **server-paginated**: `page` (default 1) and `per_page` (default 25, at most 100; Coming up 10), and the response has `items`, `page`, `per_page`, `total` and `pages`.

- **My inbox** (`/api/scca/approvals/inbox`): steps waiting for me, longest first, with working days waiting. **Coming up**: SCCAs where I sign a later step. **My history**: my approvals, rejections, steps approved on my behalf or reassigned away, and my comments; filters `decision`, `step`, `category`, `reason`, `q` (code, name or ref. no.), `from`, `to`.
- **BCM board** (`scca.approval.manage`): every SCCA in approval; filters `step`, `level` (ok, reminder, escalated), `approver_id`, `category`, `reason`, `q` and the Monitoring ones. **Nudge** emails the approver now (counts as a reminder, once per day). **Reassign** moves the step to another active user with `scca.access` (reason required) and restarts its clock. **Approve on behalf** needs a reason and an evidence file (PDF, PNG, JPG, Outlook .msg or .eml, checked by content, ≤ 10 MB, stored in `scca_attachments`); the step shows "on behalf, by …; evidence attached" in the PDF and Excel reports. Nobody acts on an SCCA they assess or contribute to (`403` with the reason).

### Reminders, escalation and renewal notices

`flask scca run-reminders` (Docker Compose runs it every 30 minutes in the `scheduler` service; on Windows without Docker, schedule it in Task Scheduler) sends what is due and records each send, so running it twice sends nothing new:

- A pending step (`scca_signoffs.pending_since`, set on submit, approval of the previous step and reassignment) gets a reminder after **3 working days**, then every **2**; at **7** the approver and every user with `scca.approval.manage` (plus extra addresses) get one escalation. Working days are Monday to Friday, WIB; holidays count as working days.
- The latest final SCCA of each application gets a renewal notice **90, 30 and 7 days** before its renewal date (assessor, contributor, application owner) until a renewal exists, and an **overdue** notice every **30 days** after it (copied to BCM) until a renewal is final (`scca_notices`).
- Emails go out on weekdays 08:00–17:00 WIB. Everything above is set in **Administration > SCCA configuration > Reminders and escalation** (`scca_settings`, `scca.settings.manage`). These rules are not part of a configuration version. The old menu Administration > SCCA settings was removed by migration `4e8a1c6d2f57`, which also gave `scca.config.view` to every role holding `scca.settings.manage`; `/admin/settings/scca` opens the tab.

### Access, contributor, sign-off and approval

| Who | Can |
|---|---|
| Assessor (the creator) | Edit while draft, pick **one contributor**, submit; once submitted, only read (no recall, no comments) |
| Contributor (`contributor_id`) | Edit while draft, submit; once submitted, only read |
| Sign-off users | Open it; approve or reject their own step when it is their turn |
| `scca.view_all` (BCM Admin role) | Open every assessment |
| No `scca.access` | Nothing, not even an SCCA they are a signer of, until an admin gives them a role |
| Anyone else | Nothing: `403`, and it is not in their list |

- **Contributor and sign-off steps** are picked from active users who hold `scca.access` (`GET /api/users?permission=scca.access`); anyone else is refused with `422`. Name, designation (job title) and sub-directorate (department) are copied from the profile when the user is picked. Approval order: System User/ User Lead → IT Support PIC → **BCM Reviewer** (BCM Tools step, not on the workbook form) → Enterprise Architecture → Service Level Mgt. → App Owner D-2 → D-1 → IT Support → BCM.
- **Application owner and IT support** are not typed. The assessor (`created_by`) is the application owner and the contributor is IT support; both are written as `<Sub Directorate> - <full name>` (the department when the sub directorate is empty) on every save and on renewal (`assessments.apply_people`). A generated annual review keeps its generator as assessor and owner. Saving a draft needs the contributor, country and vendor; Submit lists any of them still missing.
- **Submit** needs all 18 ratings, **a justification on every rating** (non-empty, no minimum length; "Write the justification of every rating: C2, I4.") and a user on all 9 steps. It locks editing (`409` on any change) and emails the first approver.
- **Approve** (optional note) moves to the next step and emails its user; the last approval makes the assessment `final` and emails the assessor and contributor. **Reject** needs a reason, returns it to `draft` and emails the assessor and contributor. There is **no recall**: once submitted, only an approver's rejection returns it to draft (old histories may still show `recalled`). Resubmitting restarts at step 1. Every action is stored in `scca_approval_events`.
- **Comments** (`scca_comments`) can be added only while in approval, and **not by the assessor or contributor** (they read them; `403`). **Result and sign-off** is open to every other user who can open the assessment. **Application, Rating, Interdependencies and Recovery** are for the **BCM reviewer** only, at the BCM reviewer step (`OPEN_COMMENT_TABS` in `models/scca/constants.py`). Someone picked for the BCM reviewer and another step comments as that other step while it is their turn there. **Comments on every tab** opens those four tabs to another step too; it is a **live per-step setting** (`scca_step_signers.comments_all_tabs`, migration `d2f8a6c4e1b7`; `GET/PUT /api/admin/settings/scca/step-comments[/{step}]`, audited as `scca.step_settings_changed`), read when the comment is made, so it applies at once to SCCAs already in approval of every version (before, it was frozen in each configuration version and SCCAs on an older version never got it). Left unset, a step uses its version's value.
- **Emails** go over SMTP from the sender in **Administration > Email settings**, with Reply-To the person who acted and a link to `PUBLIC_BASE_URL/scca/{id}?tab=result`, which the frontend sends to the reader's section (Manage for a draft they edit, Approval while in approval, otherwise Monitoring). A failed email never blocks the step; the response has `email_sent: false` and the email stays in the outbox with its error.
- **No one can delete an assessment** (there is no delete endpoint), so every record and its approval history stay. To change a submitted SCCA, an approver rejects it back to draft.
- The detail response has `permissions` (`can_edit`, `can_submit`, `can_decide`, `comment_tabs`, ...) so the frontend shows only what the user can do. Rules live in `app/services/scca/access.py`; the flow in `approval.py`; emails in `notifications.py`; step order and titles in `roles.py`.
- Reports: the PDF shows all 9 boxes with an "Approved dd-Mon-yyyy hh:mm WIB" stamp; the Excel workbook has 8 boxes (no BCM reviewer) and the stamp goes in each box's signature line.

### Scoring

The questions are Confidentiality C1–C5, Integrity I1–I5, Availability A1–A4 and Potential Loss P1–P4. Some only allow certain ratings (for example C1 allows 1, 3 and 5), exactly as the workbook's drop-downs do.

1. Each question scores `rating / 5 × weight`, and a dimension's score is the sum of its questions.
2. Confidentiality uses 0.2 per question, unless a question is rated 5: then the first such question (in order C1..C5) gets 0.70 and the others 0.075. Integrity uses 0.2 each and Availability 0.25 / 0.30 / 0.25 / 0.20.
3. CIA score = 0.3 × C + 0.3 × I + 0.4 × A.
4. Potential Loss uses 0.25 each, or 0.07 / 0.07 / 0.79 / 0.07 when P3 (Reputation) is rated 5.
5. Levels: at least 0.81 is 5, 0.61 is 4, 0.41 is 3, 0.21 is 2, otherwise 1. The CIA score is rounded to 2 decimals first; the Potential Loss score is not (as in the workbook).
6. The category comes from the CIA level × Potential Loss level matrix: Critical, Very Important, Important, Necessary or Other.
7. The final category is the computed one, or the override category on an upgrade or downgrade. Both need a justification and a CIM / MKK / RA reference (`cim_ref_no`).

Scores stay `null` until all 18 questions are rated. All arithmetic uses `Decimal`, so threshold comparisons are exact. `app/services/scca/calculator.py` is a pure function with no Flask or database code; `tests/scca/test_scca_calculator.py` checks it against the workbook's sample (C 88%, I 64%, A 96%, CIA 84% level 5, Potential Loss 70% level 4, Critical) and every matrix cell.

### Configuration versions

Everything an SCCA form offers or computes is stored per **version** (`scca_formula_versions` and its child tables), not in code:

| Part | Tables | Notes |
|---|---|---|
| Questions and guides | `scca_questions`, `scca_question_options` | Codes fixed (the weights refer to them); texts, allowed ratings, rating labels and the Indonesian guides change |
| Formula | `scca_weights` (sets `D:TYPE0`, `D:<code>=5`, `D`, and `CIA` for the C/I/A mix), `scca_level_thresholds`, `scca_category_matrix` | Each set adds up to 1; levels 1–5 rise from 0; 25 matrix cells |
| Recovery standards | `scca_recovery_standards` | Text for the forms and reports, numbers (`mtd_to_h`, `rto_to_h`, `uptime_min_pct`) for the gap checks, and `rpo`, `ha`, `dr_capacity` (%), `dr_type` per category (`rpo` migration `e4c1b7d9f3a2`). Every category, Other included, shows on the Recovery tab. An SCCA's **CIMBN recovery architecture standard** block **is** its final category's standard: availability/SLA (`uptime_min_pct`), RTO (`rto_to_h`), RPO, HA, DR capacity and DR type, every field read-only on the Recovery tab and set by the server on every draft save, whatever a client sends (`assessments.apply_cimbn_standard`); a value the standard leaves empty is empty ("Not set in SCCA configuration > Formula"). On the tab, Final system characteristics is edited with the other blocks and the CIMBN block sits beside the summary |
| Choice lists | `scca_list_items` | 13 lists: reason, deployment model, business days and hours, category, hours, RPO, HA, instance, DR type, DR capacity, processing mode, dependency. An item has a code (stored on the SCCA), a label (form), a report text (Excel cell and PDF) and rules (`attrs`: renewal, custom_due_date, rank, a3_rating, color, hours, counts_as_ha, percent, counts_for_a3, needs_workaround) |
| Sign-off steps | `scca_signoff_steps` | Order, title, short name, required (the last always), signer mode `chosen` / `default` / `fixed`, signer roles, Excel box 1–8, comments on every tab |
| Rating notes | `scca_rating_notes` | `follows`, `a3`, `i4` warnings under the questions |
| Renewal period | `scca_formula_versions.renewal_months` | 24 in V4.2 |

- **Status:** one `active`, at most one `draft`, the rest `retired`. A draft starts as a full copy of the active version; only the draft can be edited, and every edit withdraws a pending publish request.
- **Four eyes:** a user with `scca.config.manage` requests the publish (`problems` must be empty); another user with `scca.config.publish` approves it. The active version then retires.
- **SCCAs keep their version** (`scca_assessments.formula_version_id`): forms, checks, approval and reports read that version's configuration (`services/scca/config.py`). A draft can move to the active version (`POST .../move-version`): ratings, choices and sign-off users the new version no longer allows are cleared and listed.
- **Retired items stay valid** on the SCCAs that already store them; published codes are retired (inactive), never deleted. Category codes are fixed.
- **Signers:** `default` fills the live default signer in on a new SCCA (the assessor can change it); `fixed` applies the live fixed signer at Submit and nobody on the SCCA changes it (BCM reassigns the step if they are away). Live signers are in `scca_step_signers`, not in a version; they are picked under each default or fixed step on the Sign-off steps tab (`scca.config.manage` or `scca.settings.manage`). An optional step without a signer is skipped at Submit and reads "Not required" on the reports.

The migrations load V4.2 from `migrations/data/scca_formula_v4_2.json` (`7c2f5a1d9b30`) and `migrations/data/scca_config_v4_2.json` (`9d4b7e2a6c13`), both extracted from the workbook. `9d4b7e2a6c13` also prepares a **V4.3 draft** with the decided sign-off defaults: default signers for BCM Reviewer, Enterprise Architecture and Service Level Mgt.; a fixed signer for BCM acknowledgement; BCM steps limited to `bcm_admin` / `bcm_user`. Pick the signers on the Sign-off steps tab, then request and approve the publish.

### Tables

| Table | Contents |
|---|---|
| `scca_assessments` | Header, application details, override, result snapshot, created/updated by |
| `scca_answers` | One rating and justification per question |
| `applications` | The application master (see Application master) |
| `scca_interdependencies` | Upstream and downstream applications (`application_id`), with the automatic `gaps` and the assessor's `gaps_note` |
| `scca_recovery_values` | `current_it`, `business`, `regulatory`, `cimbn_standard` and `final` blocks |
| `scca_signoffs` | Picked user, profile snapshot (name, designation, sub-directorate), decision and note per sign-off step |
| `scca_comments` | Review comments per tab, written during approval |
| `scca_approval_events` | Submitted, approved, rejected, recalled, finalised, reassigned, approved on behalf, nudged, reminded, escalated (who, when, note, from/to user, evidence) |
| `scca_attachments` | Evidence files for approvals on behalf (content checked, SHA-256, ≤ 10 MB) |
| `scca_notices` | Renewal and overdue notices sent, so each goes out once |
| `scca_settings` | Reminder, escalation and renewal-notice rules (one row) |
| `scca_formula_versions` (+ questions, options, weights, thresholds, matrix, recovery standards, `scca_list_items`, `scca_signoff_steps`, `scca_rating_notes`) | Configuration versions (see above) |
| `scca_step_signers` | Live default and fixed signer per step code |

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/scca/config` | A version's whole configuration (`?version=`, default the active one; a draft needs `scca.config.view`) with the live default and fixed signers |
| `GET` | `/api/scca/formula` | A version's questions, allowed ratings and guidance (`?version=`) |
| `GET` | `/api/scca/recovery-standards` | CIMBN Recovery Architecture Standard per category (`?version=`) |
| `POST` | `/api/scca/calculate` | Preview a result from `{"ratings": {...}}` without saving (`?version=`) |
| `GET` | `/api/scca/applications` | Active applications of the master (`q` = code or name), with the header of their latest SCCA and their final characteristics |
| `GET`, `POST` | `/api/applications` | The application master, paged (`q`, `active`, `category`, `exclude`, `characteristics=1`); add (`scca.application.manage`) |
| `GET`, `PATCH`, `DELETE` | `/api/applications/{id}` | One application with its final characteristics; edit; delete one nothing refers to |
| `GET` | `/api/scca/assessments` | Paginated list of what the user may open; filters `q`, `category`, `reason`, `status`, `waiting=1` (my turn), `mine=1` (Manage), `needs_action=1` |
| `POST` | `/api/scca/assessments` | Create; answers and interdependencies are optional |
| `GET` | `/api/scca/assessments/{id}` | Full assessment and result |
| `PUT` | `/api/scca/assessments/{id}` | Update header, details, override, recovery values, sign-offs (only fields sent) |
| `PUT` | `/api/scca/assessments/{id}/answers` | Save ratings and justifications, then recompute |
| `PUT` | `/api/scca/assessments/{id}/interdependencies` | Replace upstream and downstream applications |
| `POST` | `/api/scca/assessments/{id}/move-version` | Move a draft to the active configuration version; returns `cleared` |
| `GET` | `/api/scca/assessments/{id}/report.xlsx` | Download the filled SCCA Tools V4.2 workbook (final only, else `409`) |
| `GET` | `/api/scca/assessments/{id}/report.pdf` | Download the PDF report, workbook print layout (final only, else `409`) |
| `POST` | `/api/scca/assessments/{id}/submit` | Assessor/contributor: start approval |
| `POST` | `/api/scca/assessments/{id}/approve` | Current step's user: approve (`{"note"}` optional) |
| `POST` | `/api/scca/assessments/{id}/reject` | Current step's user: reject (`{"note"}` required) |
| `POST` | `/api/scca/assessments/{id}/comments` | `{"tab", "body"}` while in approval |
| `POST` | `/api/scca/assessments/{id}/renew` | Start renewal (see above) |
| `GET` | `/api/scca/approvals/inbox` · `/upcoming` · `/history` | My inbox, coming up, my decision history |
| `GET` | `/api/scca/approvals/board` | BCM board (`scca.approval.manage`) |
| `POST` | `/api/scca/assessments/{id}/nudge` · `/reassign` · `/approve-on-behalf` | BCM actions (`scca.approval.manage`) |
| `POST` | `/api/scca/approvals/nudge` | BCM board > Send reminder (n): `{sent, skipped, failed}` |
| `POST` · `GET` | `/api/scca/monitoring/renewals/generate` · `/renewals/contributors` | Generate annual review and its contributor picker (`scca.create`) |
| `GET` | `/api/scca/monitoring/application-sccas` (`.xlsx`) · `/org-values` | Register > SCCA(s); the org filters |
| `GET`, `POST`, `PUT`, `DELETE` | `/api/admin/settings/scca/access-rules` (`/{id}`, `/check`) | Access scope rules |
| `GET` · `POST` | `/api/admin/users/org-values` · `/api/admin/users/import` | User org values; Import from HR file |
| `GET` | `/api/scca/assessments/{id}/attachments/{aid}` | Download evidence (anyone who can open the SCCA) |
| `GET` | `/api/scca/monitoring/overview` · `/renewals` · `/register` · `/bottlenecks` · `/departments` | Monitoring (`scca.access`, scoped; all with `scca.monitor`) |
| `GET` | `/api/scca/monitoring/{view}.xlsx` | Excel export of a Monitoring view |
| `GET`, `PUT` | `/api/admin/settings/scca` | Reminder rules, the Reminders and escalation tab (`scca.settings.manage`) |
| `GET` · `PUT {step}` | `/api/admin/settings/scca/step-comments` | Live *Comments on every tab* per step (`scca.settings.manage` or `scca.config.manage`) |
| `GET` · `PUT {step}` | `/api/admin/settings/scca/signers` | Default and fixed signers, on the Sign-off steps tab (`scca.settings.manage` or `scca.config.manage`) |
| `GET`, `POST` | `/api/admin/scca-config/versions` | Versions; start the draft (`scca.config.manage`) |
| `GET`, `PATCH`, `DELETE` | `/api/admin/scca-config/versions/{code}` | One version with `problems` and `can`; rename, notes, renewal months; discard the draft |
| `PUT` | `.../{code}/lists/{name}` · `/questions` · `/steps` · `/formula` · `/notes` | Edit the draft |
| `POST`, `GET` | `.../{code}/calculate` · `/impact` · `/diff` | Calculator, impact on the active version's SCCAs, changes against the version it was copied from |
| `POST` | `.../{code}/request-publish` · `/withdraw-request` · `/publish` | Four-eyes publish (`publish` needs `scca.config.publish` and another user) |

Request and response fields are documented in Swagger UI.

### Reports (Excel and PDF)

Both downloads are built from the saved assessment by `app/services/scca/reports/` (the workbook tools in `app/services/reports/` are shared with RA):

| Module | Role |
|---|---|
| `context.py` | Reads the assessment into one `ReportData` object and holds the workbook's wording (hours as "2 hours", business hours as "08.00-18.00", ...) |
| `excel.py` | Cell map of the V4.2 workbook: header C1–C7, ratings E/F on `SCC_Rating`, 50 upstream + 50 downstream rows on `A3 Interdependency`, recovery values, application details, override tick boxes and sign-offs on `SCC_Result` |
| `app/services/reports/xlsx_template.py` (shared with RA) | Writes those cells straight into the workbook's XML, so charts, tick boxes, comments, drop-downs and print settings are kept (openpyxl would drop some of them) |
| `app/services/reports/formula_engine.py` (shared with RA) | Evaluates the workbook's 162 formulas and stores the results as cached values, so Excel shows the right numbers immediately, including in Protected View; the file also recalculates on open |
| `pdf.py` | ReportLab layout in the workbook's print order: `SCC_Rating` (with all rating guides, the chosen one highlighted), `A3 Interdependency`, then `SCC_Result` with the four rating charts, the categorisation matrix, recovery blocks and the eight sign-off boxes; then **Gaps to explain** |
| `gaps.py` (`app/services/scca/`) | The gaps Manage shows (rating notes, interdependency and recovery gaps) for both reports |

Both reports carry everything on Manage except reviewer and approver comments and notes: the header names the contributor (IT Support), interdependencies show the application code, and the workbook gets an extra **SCCA details** sheet with what the form has no cell for (ref. no., configuration version, status, application code, reason, assessment and renewal dates, assessor (application owner), contributor (IT support), final category, sign-off steps without a box such as BCM Reviewer, and the gaps) after the official sheets (`xlsx_template.fill(..., extra_sheets=)`).

The template is the official workbook, `app/services/scca/reports/templates/scca_tools_v4_2.xlsx`. Every input cell is overwritten (blank when the assessment has no value), so its sample data never leaks into a report. To move to a newer workbook, replace the file and check the cell map in `excel.py`; `tests/scca/test_scca_reports.py` checks that the engine reproduces every cached value in the template and that the workbook's Computation sheet agrees with `calculator.py` for 150 random rating sets.

### Upload Excel and SCCA migration

Both read the SCCA Tools workbook with one reader (`services/scca/imports.py`): the cells the Excel report writes (`reports/excel.py`), read back. A workbook BCM Tools exported reads back to the same SCCA. `read_workbook` saves nothing and lists what it couldn't take as notes with their sheet and cell: an **error** stops a user's upload, a **warning** doesn't (the value is left out or converted, and says so: "4 jam" reads as 4 hours, "soon" is an error). Never taken from a workbook: the CIMBN block (the configuration's), an A3 row's category, RTO, RPO and DR capacity (the linked application's final SCCA's), the scores and category (calculated here), the status and the approvals.

**Upload Excel** (New assessment, and on an open draft in Manage; `scca.create` / the draft's editors):

- `GET /api/scca/imports/template` is the workbook of the active configuration, empty (with `?application_id=`, the header of that application from its latest SCCA). Its `SCCA details` sheet (title and configuration version) marks it as the BCM Tools template.
- `POST /api/scca/imports/preview` reads a filled workbook: ratings read, the calculated category, each A3 row and whether it can be linked, recovery blocks filled, and `problems`. Refused (`422` on `file`) when it isn't the template of the active configuration, its layout was changed (sheets, the 18 question codes), or it has macros or a password; 10 MB at most.
- `POST /api/scca/imports` creates the draft with the form's choices (`options`: reason, application or code and name, contributor, due date) through `assessments.create`, so every rule of New assessment holds (reason, access scope, the date within this year). An A3 row that can't be linked (not in the application list, inactive, no final SCCA) is left out and listed.
- `POST /api/scca/assessments/{id}/import` (and `/import/preview`) replaces an open draft's ratings, interdependencies, recovery values, override and application details; the application, reason, dates and people stay.

**SCCA migration** (Administration > SCCA migration, `scca.migrate`: Administrator and, on a new database, BCM Admin; `services/scca/migration.py`) brings signed workbooks in. A run takes the workbooks and an optional **manifest** (`GET /api/admin/scca-migration/manifest`): one row per workbook with what it doesn't say.

| The workbook lacks | Where it comes from |
| --- | --- |
| Application code | Manifest; else the workbook's name when it is exactly one application; else the row is blocked. A code that isn't in the application list creates the application (active) |
| Reason | Manifest; else New application for the application's first SCCA, then the renewal reason (Annual review) |
| Renewal date | Manifest; else the configured period after the assessment date |
| Approval | Manifest `Approved on`: every step with a name on the form reads *Approved outside BCM Tools* on that day; a step without one is skipped. No approved-on day: a draft |
| Assessor, signers, IT support as users | The user whose name or email is exactly that; else the name is kept as text and the administrator owns a draft |
| Status | Final when complete (18 ratings and justifications, the required recovery blocks) with an approved-on day; else draft, with the reasons listed |
| An older form (other questions) | A **record**: no ratings, the manifest's final category, RTO and RPO, the workbook attached (`record_only`) |

`POST .../preview` says what a run would do with each workbook and saves nothing (`state`: ready, blocked, skipped, unreadable; `?format=xlsx` for a report). A run saves the ready ones, each on its own, oldest first, in three passes: applications, SCCAs, then the A3 links (each takes its values from the linked application's final SCCA, which may be in the same run; a link to an application still without one keeps the workbook's values and is listed). `POST .../runs` does it in one call; the page sends it in parts because a proxy limits a request's size: `POST .../runs/start`, `POST .../runs/{id}/files` per workbook, `POST .../runs/{id}/finish`.

A migrated SCCA has `migrated_at`, `migration_run_id` and `approved_outside_on` (migration `f7a3d5c9e2b1`), shows the tag *Migrated*, keeps the workbook as an attachment (`purpose = migration_source`) and prints "Approved outside BCM Tools <date> (signed workbook)" in the reports. A final one sets its application's category, RTO and RPO when it is the application's newest final. Unlike the forms: old assessment dates are allowed, the reason and access scope rules aren't applied, a value that can't be read is left out, no emails are sent (renewal notices follow the usual schedule afterwards). A workbook for an application and assessment date already in BCM Tools is skipped. Logged as `scca.migrated` per SCCA and `scca.migration_run`.

`POST .../runs/{id}/undo` deletes the run's SCCAs, their attachments and the applications it created, and gives each application back the characteristics of its earlier final SCCA: for 7 days, while none of its SCCAs was changed, renewed or gives its values to another SCCA's A3 row.

Not built: mapping an unmatched person or A3 row to another one on the review page (fix the application list or the workbook and review again), and reading the ratings of older forms.

## RA module

The Risk Assessment Location module reproduces the workbook *HO Risk Assessment Location – Version 2025 – r4* (the Location Risk Profile, LRP, scorecard). A **location** (an office building such as Griya CIMB Niaga 2) is kept once, with its **building profile**: the emergency contacts of Section B and the Location Continuity Plan (LCP) sheets — the units working in the building (Section C) with their business continuity strategy (Section F, same rows), the recovery team and the call tree. The profile is kept up to date on the location and shared by all of its RA cycles. Each RA cycle is an **assessment** of that location for a period (year), with the Location Incident Coordinator (LIC) and Commander (LICOM), the 33-hazard questionnaire of Section D, the gross and residual heat maps, the risk summary and four sign-offs, approved in turn by assigned BCM Tools users (see *Sign-off workflow*).

Because the profile lives on the location, an assessment being worked on shows the building's current profile. At the **final approval** the RA keeps a copy of it (`ra_assessments.profile_snapshot`: contacts, occupants, recovery team and call tree, with the time taken), and its PDF and Excel show that copy from then on, even after the building's profile is edited; the PDF says "As at the final approval on …" above Section B and the continuity plan. Sent back to draft, the RA drops the copy and shows the current profile again. The migration `a7c2e5d9f1b3` gave the RAs already approved the building's profile as it was at the upgrade (the best record left), dated with their approval. An assessment downloads as the filled official workbook or as a PDF (see *Reports*).

The location incident team — LIC and LICOM — is required on every assessment, each a BCM Tools user from the directory (the name is copied for the reports) with a mobile number (the directory's mobile number when left empty, if it is a phone number). The two mobile numbers are phone numbers, never a note (`MobilePhone`, `phone_problem` in `schemas/ra/types.py`): digits with spaces, brackets, dots or dashes and an optional leading +, 8 to 15 digits ("0813 1226 2739", "+62 813-1226-2739"), else 422 *Use digits only, e.g. 0813 1226 2739. Spaces, + ( ) and - are allowed.* or *A phone number has 8 to 15 digits, …*, on create, update and import. The recovery team and call tree take text instead, as their sheets do. **The LIC is always the assessor**, the user who makes the RA (`created_by`): `lic_user_id` may be left out, and any other user is a 422 ("The LIC is the assessor: the person who makes the RA."), on create and on update; a copy from an earlier cycle makes whoever copies it the LIC (their own number, unless it was already theirs). The LICOM is picked (`licom_user_id`) when the assessment is created (or copied from the earlier cycle) and can be changed but not cleared. The LIC and the LICOM sign the steps RA configuration gives them (by default **Prepared by** and **Reviewed by**, `TEAM_SIGNER_MODES`); assessments from before keep their typed names until a user is picked.

**RA Branch** is the same module for branches, from the workbook *Risk Assessment Location – Version 2025-2026 – Cabang rev4*. It shares every table and endpoint; formula versions and locations have a `kind` (`head_office` or `branch`) and list endpoints take `?kind=branch`. The differences, all decided by the kind:

| | RA (`head_office`) | RA Branch (`branch`) |
|---|---|---|
| Building | Head office building: name, address, province, city, district, zip code (all required) | Branch: the same, plus its region and area from the region directory (below) |
| Profile | Contacts and the LCP sheets | The same: contacts, occupants, recovery team and call tree |
| LIC / LICOM | Location incident commander / alternate | The BOSM / the NRSOH |
| Ratings | Gross and after mitigation (eleven inputs) | One risk: Historical, Probability and the four impacts after mitigation (six inputs) |
| Matrix | RA Summary sheet | Rating Code sheet |
| Sign-offs | Prepared, acknowledged by unit, reviewed, acknowledged by BCM | Prepared (BOSM), approved (BM), reviewed (NRSOH) |
| Reference | `RA-<period>-NNNN` | `RAB-<period>-NNNN` |

### Monitoring, Manage and Approval

RA and RA Branch each have three menus, as SCCA does; every list takes `?kind=` (`head_office` by default) and is read-only for everyone with `ra.access`.

| Menu | Route | Needs | Backend |
|---|---|---|---|
| Monitoring | `/ra/monitoring`, `/ra-branch/monitoring` | `ra.access` | `services/ra/monitoring.py`, `GET /api/ra/monitoring/*` |
| Manage | `/ra/manage`, `/ra-branch/manage` | `ra.access` (New assessment: `ra.edit`) | `GET /api/ra/assessments?status=draft&mine=1` (the RAs I am the assessor or LICOM of, and the generated annual reviews my access scope opens, with `my_role`, `next_step` and `renewal_of`) |
| Approval | `/ra/approval`, `/ra-branch/approval` | `ra.access` (BCM board: `ra.manage`) | `GET /api/ra/approvals/*`, then `…/approve` and `…/return` on the assessment |

- **Monitoring** works per location: its current RA (the latest approved one), its renewal date (the due date, else the assessment date plus one year) and the RA being worked on (a draft or one in sign-off). Filters: `q` (name or reference), `region` (branches), `level` (highest residual of the current RA, or `none`), `state` (`approved`, `draft` = a draft never returned, `need_revision` = **Need revision**, a draft a signer returned that its assessor hasn't accepted yet, `in_revision` = **In revision**, accepted and being changed, `returned` = either (older links), `in_signoff`, `none` = never approved), and the assessment-date period (`date_from`, `date_to`): a location stays when either its current RA (the period it is registered for) or the RA being worked on falls in the period, so a building approved in 2025 with a 2026 renewal shows in both years; a location without an RA stays listed. **Overview**: locations, assessed, never approved, drafts, Need revision (`need_revision`), In revision (`in_revision`), `returned` (both), in sign-off, overdue renewals, due in 90 days, high residual; locations by residual level; RAs approved per month (12 months). **Renewals**: overdue or due within 90 days, with counts per bucket (`overdue`, `due_30`, `due_90`). **Register**: every active location, with the **Assessor** (`assessor`: who made the RA shown, as SCCA's; also the Assessor column of the List and Renewals exports, which used to show the LIC). **Bottlenecks**: every RA in sign-off by working days waiting at its current step (`step=` filters a role).

**Monitoring like SCCA's** (`services/ra/scope.py`, `services/ra/renewals.py`):

- **Who sees what.** With `ra.monitor` / `ra.manage` (RA Branch: `ra_branch.monitor` / `ra_branch.manage`), every location of the side. Everyone else sees the RAs they make, are the LIC or LICOM of or sign (the List, Overview and Approval), and Renewals also shows the locations their access scope opens for an Annual review. `ra.monitor` and `ra_branch.monitor` (`e4b9c2a7f1d3`) go to Administrator, BCM admin and BCM management, like `scca.monitor`.
- **Organization.** Each location has a Directorate, Sub Directorate, Group, Organization level, Division and Department (`ra_locations`: `directorate`, `sub_directorate`, `org_group`, `org_level` (migration `a7d2e9c4b1f8`), `division`, `department`, named as the user master's HR fields; `GET /api/ra/org-values` for the building form, `levels` among them). The form no longer asks for Division and Department; saved values are kept. A branch's Sub Directorate is its region and its Group its area (`f5c1d8b3a2e6` filled them in), and its Directorate comes from the region directory. While the directory is empty, a branch's Sub Directorate and Group are picked and its region and area follow them. Monitoring filters by all five (values from `GET /api/ra/monitoring/org-values`), and the List and Renewals exports have them as columns, with the LICOM.
- **One set of numbers.** Every Monitoring tab (Overview, Renewals, List, Approval and their Excel exports) uses the same filters and the same scope (BCM sees all; others see the buildings of the RAs they make, are LIC or LICOM of or sign, plus those their access scope opens for an Annual review). `monitoring.final_rows` is the one list of buildings with a final RA (the latest per building) and each one's renewal window; the Overview's Final and In renewal cards, Renewals' cards, its list and its export all come from it, and each other Overview card is the row count of the list it opens (`state=` on the List tab; Approval lists the RAs of the In approval rows). Windows are counted in days from today (WIB): overdue before today, `due_30` 0 to 30, `due_31_60` 31 to 60, `due_61_90` 61 to 90, later after that; `bucket=` (also on the export) narrows Renewals to one window. Before this, a user outside BCM saw 0 on the Overview's In renewal cards while Renewals listed the buildings their access scope opens.
- **Renewals** rows have the Directorate, Assessor, LICOM, `renewal_status` (the open RA's status, or `not_started`), `can_generate` and `licom_user_id` (the last final's LICOM), and the answer has `contributor_levels`. **Generate annual review** (`POST /api/ra/monitoring/renewals/generate`, `ra.edit` / `ra_branch.edit`, one or many last final RAs, with `licom_user_id`) makes a new Annual review draft copying each (details and signers, not the ratings: an annual review rates every hazard from scratch), dated today. The caller becomes its assessor and so its LIC, with their own mobile number unless they were its LIC already. Its LICOM is the user picked, as SCCA's contributor. A user of the access rules' LICOM levels (`contributor_levels`, D-2 by default) from any directorate, with the side's access and not the caller (`GET /api/ra/monitoring/renewals/contributors?kind=` is the picker, 422 on `licom_user_id` otherwise). Their profile's mobile is the LICOM mobile, so a row is refused when they have none. Allowed for BCM, for users an access rule lets generate for the location, and for the last final's assessor, LIC or LICOM. A location with an open RA is skipped. The answer is `{created, skipped, refused}`. The new draft's LIC and LICOM are emailed, and it is logged as `ra.renewal_generated`.
- **Who opens and edits an RA, as SCCA's** (16 Nov 2026, `scope.can_view`, `scope.is_editor`). BCM of the side (`ra.monitor` / `ra.manage`, RA Branch the ra_branch ones) opens every RA of it. Everyone else opens the RAs they are the assessor (the creator, who is its LIC), the LICOM or a signer of, and, read-only, a generated annual review of a location an access rule opens to them (SCCA's directorate view). Anything else is a 403 (*This RA opens for its assessor, its LICOM, its signers and BCM.*) on the RA, its reports and attachments, and it isn't listed. Only the assessor and the LICOM change a draft, submit it or move it to another version (403 *Only the assessor and the LICOM of this RA can change it.*), BCM included. Every RA reference the API sends (lists, Monitoring rows, building pages, the map, an event's affected places) carries `can_open`, so the frontend links only what opens.
- **Renews.** `ra_assessments.renewal_of_id` (migration `e2c8b4f1a7d3`) is the final RA an Annual review renews, the one it copies or else the building's last final RA, cleared when the reason changes. The migration links the Annual reviews made before to their building's last final RA made before them. Summaries have `renewal_of`.
- **List > RA(s)** (`GET /api/ra/monitoring/location-ras?location_id=`, `.xlsx` → `<building ID>-RA-history.xlsx`): every RA of the location, the latest final marked *current* and the earlier finals *replaced*.
- **Access scope** (RA configuration > Access scope; `ra_access_rules`, `GET/POST /api/admin/ra-config/access-rules`, `PUT/DELETE .../{id}`, `GET .../check?user_id=`; audited as `ra.access_rule_changed`): outside BCM, a user picks a location for an Annual review or a Structural change (`422` on `location_id` otherwise; `GET /api/ra/locations/scope?reason=` lists them for New assessment), sees its Renewals row and generates its annual review only when an active rule opens it to them. A rule covers organization levels or named users (named users need *Valid until*), the user's own directorate or picked directorates, head office buildings and/or branches, the reasons, renewal statuses (Annual review only), the highest residual of the location's last final RA (`risk_levels`, as SCCA's categories, empty for every level), whether they can generate and the LICOM levels of what they generate (`contributor_levels`, D-2 by default; both added by `e2c8b4f1a7d3`). **Check a user** also says whether they may be a generated annual review's LICOM (`can_be_contributor`). The migration seeds *Directorate heads*: D-1 and D-2, own directorate, both kinds, both reasons, generate. New building is not scoped. The last active rule can't be deleted or deactivated.
- **Need revision / In revision**, as SCCA's. An approver's rejection emails the assessor (who made the RA, its LIC) at once (`notifications.revision_requested`, subject *Rejected:*). The RA is a draft again and can be edited and submitted straight away. It is **Need revision** until a change to its content is saved: the header (`PUT /api/ra/assessments/{id}` with a changed field), ratings, an Excel upload or a version move (`signoff.mark_changed`). Changing only the signers is not a change. Then it is **In revision**, and `ra.revision_started` is in RA activity. `revision_accepted_at` / `revision_accepted_by` keep when and by whom that first change was saved. While Need revision, `flask ra run-reminders` reminds the assessor once each working day from the next one, inside the sending window (`reminders._revisions`, `revision_reminded_at`). Lists, Monitoring and the exports say *Need revision* or *In revision* (`revision_state`, `monitoring.status_label`). `POST …/accept-revision` (the former Accept revision button) still works for older screens. Migration `c6e2a8f4b1d7` added the three columns; drafts returned before it count as changed when they were returned.
- **Manage** lists the drafts the user is the assessor or LICOM of, including those returned for changes, and the generated annual reviews their access scope shows read-only, as SCCA's. Each row has the RA it **Renews**, **My role** (`my_role`: `assessor`, `licom` or `directorate`) and the **Next step** (`next_step`, e.g. *Rate all 33 hazards*, *Assign sign-off users*, *Ready to submit*, *Returned. Fix and resubmit*, *Waiting for Reviewed by (Budi), 2 working days*). A record opens at `/ra/manage/{id}` (editable); Monitoring opens any RA read-only at `/ra/monitoring/{id}`; Approval opens it on the Sign-off tab at `/ra/approval/{id}`. The old `/ra`, `/ra/new` and `/ra/{id}` links redirect (`/ra/{id}` picks the section from the RA's status and what the reader may do).
- **Approval**: **my inbox** (`/inbox`, steps whose signer is me, longest-waiting first), **coming up** (`/upcoming`, RAs where I sign a later step; 10 per page), **my history** (`/history`, what I submitted, approved or returned, approvals BCM gave on my behalf and steps moved away from me; `q=` searches the building, its ID or the RA code; `action=` filters: `approved`, `returned`, `submitted`, `reassigned`, `on_behalf`) and the **BCM board** (`/board`, `ra.manage`: every RA in sign-off, `q=` search and `step=` filter, with the reminders sent and escalations). From the board, as SCCA's, BCM sends the signer a reminder now (`POST /api/ra/assessments/{id}/nudge`), **changes the signer** of the waiting step (`/change-signer`: the new signer and a reason; they are emailed and the reminder clock starts again) or **approves on the signer's behalf** (`/approve-on-behalf`, multipart: a reason and the evidence, the signer's email or memo, kept in `ra_attachments`; the signer is emailed and the step shows "by … on their behalf; evidence attached" on the RA and both reports). Approve itself is for the signer; BCM can still return an RA from the record.
- **Step titles.** Like SCCA, a step is shown by who signs it (`step_title`, e.g. *Location Incident Coordinator (LIC)*), taken from the assessment's configuration version (`services/ra/texts.py`); `current_step_title` does the same for the open RA of a register row and `role_title` for history rows. **Sorting** (as SCCA's): Renewals, the List, Approval in Monitoring, My inbox, Coming up, My history, the BCM board and Manage (`GET /api/ra/assessments`) sort by any column with `?sort=<column>&dir=asc|desc`, by the frontend's column ids (`LOCATION_SORT`, `RENEWAL_SORT`, `SIGNOFF_SORT`, `HISTORY_SORT` in `api/ra/workflow.py`, `MANAGE_SORT` in `api/ra/assessments.py`). Every row is serialised, sorted and then paged (`common.sorted_rows`), so derived columns (My role, Next step, Assessor) sort too; residual and waiting levels sort by rank, empty values come last either way, and an unknown column keeps the default order. Beside each, `step_short`, `current_step_short` and `role_short` carry the step's short name (`texts.role_short`, e.g. *LIC*), which the tables show, like SCCA's. The Excel export uses the titles too. **Excel exports** (`GET /api/ra/monitoring/{register|renewals|bottlenecks}.xlsx`, same filters, every row): the List has one row per RA of each building, newest first (every RA of a building with several; one row with the RA columns empty for a building without any) and no RA count; `ids=12,15` limits it to the ticked buildings. Dates are Excel date cells (`d mmm yyyy`), statuses and buckets are words, a filter row sits on the header.

Working days are counted in WIB without weekends (`services/scca/workdays.py`). Every list is server-paginated (`page`, `per_page`, default 25, at most 100). The migration `d5a3c9e1f7b4` renames the *Assessments* menus to *Manage* (`/ra/manage`, `/ra-branch/manage`) and adds *Monitoring* and *Approval* to an existing database; `flask rbac sync` does the same for a fresh one.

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
4. Issues: an empty rating; a probability without an impact (or the reverse); and missing existing mitigation, unless the gross risk is 1 × 1 or not applicable (the workbook's note under the questionnaire). The action plan is optional, also for a High residual risk; the summary still points High residual risks to CIM follow-up (the workbook's Risk Summary note). Issues never block saving. **A hazard counts as rated only when every rating is given and it has no open issue** (so a hazard with all its numbers but no existing mitigation, where the workbook asks for one, is not rated yet): the summary's `rated`, the stored `rated_count` in Manage and Import from Excel's preview count it this way (migration `d7f3b9a2c5e8` recounted the drafts). The result's `is_rated` still only says the numbers are all there. An assessment is **complete** when all 33 hazards are rated.
5. Warnings (informational): an after-mitigation rating higher than the gross one.

**RA Branch** rates one risk per hazard (the Cabang workbook's LRP(rating) sheet): probability = the higher of Historical and Probability (column J), impact = the highest of the four impacts after mitigation (column O), and the level from the branch matrix (Rating Code sheet). The same `N/A` and empty rules apply. Existing mitigation is needed for every applicable hazard (the branch workbook has no 1 × 1 exception); the action plan is optional. There are no warnings. Branch ratings are stored in the same columns: `historical`, `probability` and `residual_monetary` … `residual_infrastructure`; the gross impact and after-mitigation probability columns stay empty.

   | Probability \ Impact | 1 | 2 | 3 | 4 | 5 |
   |---|---|---|---|---|---|
   | 5 | Medium | High | High | High | High |
   | 4 | Medium | Medium | High | High | High |
   | 3 | Medium | Medium | Medium | Medium | High |
   | 2 | Low | Low | Medium | Medium | Medium |
   | 1 | Low | Low | Low | Medium | Medium |

`tests/ra/test_ra_branch.py` checks every cell of the branch matrix and the branch rules end to end.

`app/services/ra/calculator.py` is pure (no Flask or database). `tests/ra/test_ra_calculator.py` checks every matrix cell and that the Griya CIMB Niaga 2 sample (`tests/data/ra_sample_griya_niaga_2.json`, taken from the workbook) lands in the same cells of both heat maps as in the workbook. `tests/ra/test_ra_lcp.py` saves the sample's contacts, occupants, recovery team and call tree on a location and checks the employee total against the workbook's TOTAL row (1,725).

### Access

RA (head office) and RA Branch are granted separately: `ra.access`, `ra.edit`, `ra.manage` open head office RAs and buildings; `ra_branch.access`, `ra_branch.edit`, `ra_branch.manage` open branch RAs and branches (`services/ra/access.py`); `ra.monitor` / `ra_branch.monitor` show every RA of the side in Monitoring (see *Monitoring like SCCA's*). Every route checks the side of the record or of `?kind=` (403 otherwise); `kind=all` lists the sides the user holds. The **Sites menu has its own permission**, `sites.access` (added as `location.access` by migration `c8e2f4a7d1b9`, granted to every role): it opens the Sites menu (Building map, Disaster, Incident, each with its Guidebook) and reads every building and branch, the map, disasters, incidents and the guidebook, without RA access (`access.LOCATION_READ`, the `location` level of `access.allows` / `kinds`). Adding and editing buildings, declaring disasters and approving keep their RA permissions. Without it, a side's RA access still reads that side's buildings (the RA pages link there), but the Sites menu is hidden. The LIC, LICOM and signers of an RA need access to its side. Upgrading an existing database (`d4a8c2f6b1e9`) gives every role holding `ra.*` the matching `ra_branch.*`, so nobody loses access; narrow roles in Roles and permissions, or use the RA HQ User and RA Branch User roles.

In Roles and permissions, `sites.access`, `sites.master`, `sites.disaster.declare`, `sites.disaster.update`, `sites.incident.declare`, `sites.incident.update`, `sites.approve`, `sites.config.view` and `sites.config.manage` form the **Sites** group (`module` `sites`). **Migration `d5a9e3c7f1b4` (18 Nov 2026)** renamed the group's codes to `sites.*`, keeping every grant and menu (they point at the permission's row): `location.access` → `sites.access`, `location.master` → `sites.master`, `ra.disaster.declare` / `ra.disaster.update` → `sites.disaster.declare` / `sites.disaster.update`, `ra.incident.declare` / `ra.incident.update` → `sites.incident.declare` / `sites.incident.update`, `ra.location.approve` → `sites.approve`. When `flask rbac sync` ran first and already added a new code, the old code's grants and menus move to it and the old code is deleted. It also added `sites.config.view` (to every role holding `ra.config.view`) and `sites.config.manage` (to every role holding `ra.config.manage`) with the menu Administration > Sites configuration. Before that, under the old codes, `a2d7e5c9f1b3` renamed `ra.crisis.declare` to `ra.disaster.declare` and gave `ra.incident.declare` to the same roles, `b7e3c1f9a4d2` split declaring from updating, closing and reopening (given to the roles that could declare), and `c4e8a1f6d2b9` let the users who work on RAs declare (BCM User, RA HQ User, RA Branch User get both declare permissions. A declared one still waits for someone else's approval).

| Permission | Allows | Default roles |
|---|---|---|
| `sites.access` | The Sites menu (Building map, Disaster, Incident, each with its Guidebook): reading every building and branch, the building map, disasters, incidents and the guidebook | Every role (the migration grants it to every existing role; take it off in Roles and permissions) |
| `sites.master` | Administration > Master building (`/admin/buildings`): the Buildings register, every building and branch | BCM Admin (migration `e4a8c2f6b9d1`) |
| `ra.access` / `ra_branch.access` | The RA (RA Branch) menus; opening its assessments and buildings (branches); approving or returning a step assigned to you | Every default role (RA HQ User: `ra.access` only; RA Branch User: `ra_branch.access` only) |
| `ra.edit` / `ra_branch.edit` | Creating and editing that side's buildings (branches) and assessments, submitting; deleting what you created | BCM Admin, BCM User, RA HQ User / RA Branch User |
| `ra.manage` / `ra_branch.manage` | On that side: deleting any building or assessment, changing a signer, approving on a signer's behalf, returning or reopening an RA, the BCM board; either one: editing the disaster and incident guidebooks, deleting a disaster declared by mistake | BCM Admin |
| `sites.disaster.declare` / `sites.incident.declare` (Sites group) | Declaring a disaster / an incident (it waits for approval) | BCM Admin, BCM Management, BCM User, RA HQ User, RA Branch User |
| `sites.disaster.update` / `sites.incident.update` (Sites group) | Updating, closing and reopening a disaster / an incident | BCM Admin, BCM Management |
| `sites.approve` (Sites group) | Approving or rejecting a new building, a building's deactivation or a declared disaster or incident that someone else asked for (four-eyes, like a configuration publish); with `ra.manage` (Administrator, BCM Admin) also one's own | BCM Admin, BCM Management |
| `sites.config.view` (Sites group) | Reading Administration > Sites configuration (`/admin/sites-config`): disaster or incident per hazard and earthquakes | BCM Admin, BCM Management |
| `sites.config.manage` (Sites group) | Changing Sites configuration | BCM Admin |
| `ra.config.view` | Reading Administration > RA configuration, including its live API settings tab | BCM Admin, BCM Management |
| `ra.config.manage` | Editing the draft version (its divisions, team diagrams and assessment windows too) and the live settings; requesting the publish | BCM Admin |
| `ra.config.publish` | Approving a publish someone else requested | BCM Admin |
| `ra.window.exception` / `ra_branch.window.exception` | The Window exceptions tab of RA HO / RA Branch > BCM Control Center: opening one building or branch outside the assessment windows | BCM Admin |
| `ra.control_center.view` / `ra_branch.control_center.view` | RA HO / RA Branch > BCM Control Center (migration `d4f6a8c0e2b5`) | BCM Admin |
| `ra.migrate` | Administration > RA migration, bringing signed RA and RA Branch workbooks in | BCM Admin (new databases), every role holding `scca.migrate` (migration `e6b2f8a4c1d7`) |

The codes live in `app/services/ra/access.py` and `app/services/admin/rbac.py` (`RA_GRANTS`). The migration `8f3c2d6e1a94` adds them, the grants and the RA and RA Branch menus to an existing database; `flask rbac sync` does the same for a fresh one.

**Menus.** RA and RA Branch each have Monitoring, Manage and Approval. **Task Management** (`/tasks`) is a top-level page after Sites, for everyone with SCCA, RA, RA Branch or BIA access. The places both share sit in a third group, **Sites** (13 Nov 2026, migration `e4b8d2f6a1c3`; called Location before): Building map (`/sites/map` since 25 Nov 2026, migration `c4a8e2f6b0d3`; `/locations/map` redirects) and the groups **Disaster** and **Incident**, each with Monitoring (`/disasters/monitoring`, `/incidents/monitoring`), Manage (`/disasters`, `/incidents`), Approval (`/disasters/approval`, `/incidents/approval`) and Guidebook (`/disasters/guidebook`, `/incidents/guidebook`: the steps of that type's hazards; 16 Nov 2026, migration `d9b2f5a7c3e1` moves Sites > Guidebook into Disaster and `flask rbac sync` adds Incident > Guidebook), all opened by `sites.access` (see *Disasters and incidents* below; `d1f6b3a8e5c2` removed Location > Disasters and added the two groups at the top level; `e4b8d2f6a1c3` moves them under Sites, and `flask rbac sync` adds them there when missing). `e4b8d2f6a1c3` also removes Location > Buildings: the Buildings register is Administration > **Master building** (`/admin/buildings`, `sites.master`), and a building's page is `/admin/buildings/{id}` in Master building (16 Nov 2026; links to `/locations/{id}` redirect there). A renewal task opens a new RA of the building (`/ra/manage/new?location_id=`). The menu tree is recursive (`menu_tree`), so a group can hold groups. `flask rbac sync` also deletes the retired menus (`RETIRED_MENUS`: Location > Disasters, Location > Buildings and Sites > Guidebook) and puts Disaster and Incident back under Sites when it finds them at the top level (`NESTED_MENUS`), so an older build sharing the database can't bring the old menus back. Migration `e4a8c2f6b9d1` renames Incidents and Incident guidebook to Disasters and Disaster guidebook (incidents are called disasters everywhere in the app; codes, API paths and audit event names keep `crisis` / `incident`). `f5b9d3a7c2e1` moves their routes from `/crises` to `/disasters` (the frontend redirects the old links, so emails sent before still work); approval emails and Task Management link to `/disasters/{id}`. The migration `7b2e4d9a1c63` moved those menus out of RA into the group (then called Locations) and removed RA Branch > Branches; `b4d8e2f6a1c3` renames its first two menus to Buildings and Building map and adds Administration > RA configuration (`/admin/ra-config`, `ra.config.view`); `d9e4a7c2b1f5` labels the group Location, as the breadcrumbs say (Home › Location › Buildings). A label an admin changed is kept. The routes and API paths keep their `locations` names. `f1c6a8e3d2b7` merges the application master's line (DEV-BCMTOOLS) with RA configuration; `a7d3f9b2c5e8` adds the four-eyes approval of buildings and disasters and `sites.approve`.

### Sign-off workflow

An assessment is `draft`, `in_signoff` or `approved` (`app/services/ra/signoff.py`).

The **sign-off steps** come from the assessment's configuration version (`ra_formula_versions.signoff_steps`, `services/ra/texts.py` `steps()`; NULL is the workbook's steps) and are set in RA configuration like SCCA's: steps are added, removed and reordered; each has a code, a title (`label`, the box heading, e.g. "Prepared by Location Incident Coordinator (LIC)") and a short name (`title`, who signs, e.g. "LIC"), as SCCA's steps have a title and a short name, Required or optional (the last is always required), who picks the signer and its box on the Excel report. Signer modes (`SIGNER_MODES`): `chosen` (picked on the Sign-off tab), `default` (BCM's default signer is filled in on a new RA and can be changed), `fixed` (BCM's fixed signer is put on the step at Submit and can't be picked on the RA), `lic` and `licom` (the LIC or LICOM of the Details tab; at most one step each). A step can be limited to role codes (`signer_roles`). The live default and fixed signers are kept per kind and step code in `ra_step_signers` (`services/ra/signers.py`, `GET/PUT /api/admin/ra-config/signers`), not per version. The workbook steps (title / short name): HO *Prepared by Location Incident Coordinator (LIC)* / LIC → *Acknowledged by Unit Critical Business Function* / Unit Critical Business Function → *Reviewed by Alternate Location Incident Commander (LICOM)* / LICOM → *Acknowledged by Business Continuity Management Head* / BCM Head; Branch *Prepared by BOSM* / BOSM (the LIC) → *Approved by Branch Manager (BM)* / Branch Manager → *Reviewed by NRSOH* / NRSOH (the LICOM); before them, while the building waits for approval, *Building approved by BCM Administrator* / Building Approver. The emails and the reports show a step by its title (`texts.role_title`). The Monitoring and Approval tables name it by its short name (`step_short`, `current_step_short`, `role_short`), as does Monitoring's average working days per step (`step_short` beside `step_title` in `GET /api/ra/monitoring/bottlenecks/step-averages`); the Excel and PDF boxes have the title as heading and the short name as designation when the signer has none. Migration `f6c1a9e3d5b7` (13 Nov 2026) rewords the stored steps: a step on its old default wording ("Prepared by" / "Location Incident Coordinator (LIC)") gets the new one, any other step titled only "… by" gets its short name added ("Checked by Operational Risk"). Migration `c5a8e1d3f7b2` updates the default building approval title in stored configuration versions.

1. **Assign signers (draft).** Each step gets a BCM Tools user holding the RA's side (`ra.access` for head office, `ra_branch.access` for branches) and, when the step limits it, one of its roles; the designation is their job title in the user directory. Chosen and default steps are set through `PUT /api/ra/assessments/{id}` `signoffs: [{role, signer_id}]` (sending an LIC, LICOM or fixed step there is a 422). "Copy from previous assessment" keeps last cycle's team and the signers of its chosen and default steps.
2. **Submit.** `POST …/submit` puts the fixed signers on their steps and needs a complete assessment (every hazard rated without open issues) and a signer on every required step (a fixed step without a fixed signer who may sign names the step). An optional step without a signer is skipped ("Not required" on the reports). The assessment is locked: details, LIC/LICOM, ratings and signers can't change (422 with `details.status`). The location profile stays editable; it belongs to the location.
3. **Approve in order.** The steps with a signer, in the version's order. `POST …/approve` (optional comment) is for the signer of the current step (403 otherwise); BCM approves for them with `…/approve-on-behalf` and evidence, or changes the signer of the waiting step, but not on an RA they made: as in SCCA, the **assessor** (the RA's creator, shown under Assessment date) cannot act for a signer of their own RA (`403` with the reason; `can_act_for_signer` is false and the BCM board row has `can_act: false`, reminders only); it records the approval time and date and who pressed it. The last approval makes the assessment `approved`, locked for good.
4. **Reject or reopen.** `POST …/return` with a required comment sends the RA back to `draft`, clears the approvals and keeps the signers. In approval it is a **rejection** (Need revision), by the current signer or by BCM (`ra.manage`, the Approval card's *Reject*, its dialog worded like the signer's); on a final RA, BCM's *Reopen* (`ra.manage`). Both are a `returned` event; a reopen has no step (`texts.is_reopen`), so the history, My history (`decision=rejected` / `reopened`), the email to the assessor (*Rejected:* / *Reopened:*), the activity log (`ra.assessment_returned` with `decision`) and the Excel downloads say **Rejected** or **Reopened** (11 Dec 2026; no change to what the action does). The comment shows on the assessment until it is submitted again.
5. **Review comments** (11 Dec 2026, migration `c8e2f4a6b0d3`, `services/ra/comments.py`, as SCCA's): while the RA is in approval, `POST …/comments` (`tab`: `details`, `hazards`, `summary`, `signoff`; `body`, cleaned, 2,000 characters at most) adds a comment to a tab (`ra_comments`). Its assessor (LIC / BOSM) and LICOM / NRSOH read the comments but can't add them; anyone else who can open the RA (signers, BCM) comments on **Sign-off**; the **current step's signer** comments on **every tab** when that step has *Comments on every tab*: its flag in the RA's configuration version (`comments_all_tabs` in each step of RA configuration > Sign-off steps, in the draft), overridden by the live per-step setting on the same tab (`GET/PUT /api/admin/ra-config/step-comments/{step}?kind=`, `ra_step_signers.comments_all_tabs`, logged as `ra.step_settings_changed`), like SCCA's `SccaStepSigner`. The detail returns `permissions.comment_tabs` and `comments`. Comments stay with the RA after a rejection (the assessor reads them while revising), are in My history as **My comments** (`decision=comment`) and in the sign-off history download (*Review comment · <tab>*), and each is logged as `ra.comment_added`.

Every step is kept in `ra_signoff_events`. `GET /api/ra/assessments?awaiting=me` lists the assessments whose current step is the signed-in user's; `?status=` filters by status and `?reason=` by reason.

**Reason for assessment** (`reason`, like SCCA's): Annual review (`annual_review`, renews the building's last final RA, so it needs one), New building (`new_building`, the building's first RA, so it needs none), Structural change (`structural_change`, like SCCA's System change: its renewal date `due_date` is required, not before the assessment date and at most one year after it). **The reason rule is SCCA's** (`services/ra/scope.py:reason_problem`, as `services/scca/scope.py`): an Annual review or a Structural change follows the building's final RA, at any time (not only near its renewal), while no other RA of the building is open (draft or in approval); a Structural change is refused when the renewal is overdue (start an Annual review instead). `422` on `location_id` with the reason ("… has no final RA yet.", "RA-2026-0007 is already open for …", "…'s renewal is overdue: start an Annual review instead of a Structural change."), on create, on a reason change (the RA's own draft doesn't count) and on Import from Excel. `GET /api/ra/locations/scope?reason=` also returns `problems` (by location id; `assessment_id=` for a reason change) for the New assessment picker and the Details tab. After a disaster was dropped (`c8e4a2f6d1b3` turned its RAs into Structural change, keeping their renewal date). **A New building's date, as SCCA's New application:** it can be back-dated within this year (WIB), not to an earlier year (`422` on `assessment_date`: "A new building's assessment date can be earlier this year, but not before 1 Jan 2026."), checked on `POST /api/ra/assessments`, on the Details tab when the date or the reason changes (a draft kept from an earlier year still saves as it is) and on Import from Excel (`assessment.assessment_date`); seeded and generated RAs are not checked (`assessments.new_building_date_problem`). Every reason but Structural change renews one year after the assessment date (a `due_date` sent with another reason is replaced by that date). The list is fixed (`models/ra/constants.py:REASONS`). Left out on `POST /api/ra/assessments` it is Annual review when the building has a final RA, otherwise New building; the app's form always sends it. It can be changed while the RA is a draft, shows in Manage, Monitoring, Approval and the PDF report, and filters Manage (`GET /api/ra/assessments?reason=`) and Monitoring (`?reason=`: the reason of the building's current RA or the one being worked on). Existing RAs were given New building for each building's first RA and Annual review for the later ones (`f3c7a1e5b9d2`).

**Region directory** (`ra_network_units`, `services/ra/regions.py`, migration `d2f7b9c4e6a1`): the Network organisation branches belong to, as HR's DataRegion sheet lists it (LDAP in production): Directorate › Sub Directorate › Group, with the organisation level (D-1 heads a Sub Directorate, D-2 a Group), the head (Emp Name), the office they work from (Location, e.g. `KC - Bandung - Asia Afrika - BAA`) and its Town or City. RA calls a Sub Directorate a branch's **region** and a Group its **area**; `ra_locations` keeps `directorate`, `region` and `area`. `GET /api/ra/regions` returns the regions with their heads and areas for the branch form. Until the LDAP API integration replaces `regions.units()`, the table is filled by `flask ra import-regions DataRegion.xlsx` (the first sheet with a *Sub Directorate* header; merged Directorate and Sub Directorate cells carry down; a row without a Group is the region's own row when it has a level, otherwise another person of the unit and skipped; each unit's first row is its head) or `--sample` (the structure, without names). With regions in the directory a new branch needs a region from it and, when the region has areas, one of its areas (422 otherwise), and its directorate is set from it; while the directory is empty the region and area follow the branch's Sub Directorate and Group (a client that sends them still sets them). Branches keep a region that is not in the directory until it is changed. `flask ra seed-demo` loads the sample when the directory is empty and gives the demo branches an area.

**A new building is entered with its RA** (13 Nov 2026). RA › Manage › New with the reason New building has no building picker (unless it was opened from a building's page): the building is entered on the same page, its details, map pin, emergency contacts and, for head office, occupants, recovery team and call tree, and `POST /api/ra/assessments/new-building` saves the building (waiting for approval), its profile and the RA in one transaction (`assessments.create_with_building`; the location services take `commit=False` for it). A wrong row anywhere saves nothing.

Each building in `GET /api/ra/locations` carries `final_assessment` (its last final RA, or null) beside `latest_assessment`, so New assessment can list only the buildings a reason fits (Annual review: one with a final RA; New building: one without any RA), as the API checks.

**Statuses** read as in SCCA everywhere, including the PDF report and the Excel exports: Draft, In approval, Final (`draft`, `in_signoff`, `approved` in the API). The RA (head office) menu group is **RA HO** (`e5a1c3d8f2b4`; a label an admin chose is kept).

**Building ID** (`ra_locations.code`): `HO-0001`, `HO-0002`, … for head office buildings and `BR-0001`, … for branches, given when the building is created and never changed or reused (`e1b5c9d3a7f2` numbered the existing ones by creation order; `b7d2f9c4e1a8` renamed `RA-HQ-…` / `RA-BR-…` to `HO-…` / `BR-…`, keeping the numbers). It shows under the building's name in Monitoring, the Buildings register and the pickers, is in the Excel exports, and searches (`q`) find it. **Deleting a building or a disaster is a soft delete** (`b6d2f8a4c1e7`): the row keeps `deleted_at` and `deleted_by` (audit `ra.building_deleted`, `ra.incident_deleted`), and is gone from every list, the map, Monitoring and the pickers; its URL answers 404. A deleted building's ID is never reused, but its name can be (names are unique among the buildings not deleted). The Buildings register (`GET /api/ra/locations?page=…`) sorts by `sort` (`updated_at`, `name`, `code`, `kind`, `province`, `city`, `district`, `assessments`) and `dir` (`asc`/`desc`), newest change first by default. Only drafts can be deleted by their creator; `ra.manage` can delete any assessment. Submitting and approving send no e-mail yet; the reminders below do, and so do BCM's signer changes and approvals on the signer's behalf (audit log: `ra.signer_changed`, `ra.approved_on_behalf`).

### Reminders, escalation and renewal notices

Like SCCA's (`app/services/ra/reminders.py`, `notifications.py`). `flask ra run-reminders` (Docker Compose runs it every 30 minutes in the `scheduler` service, after the SCCA one; on Windows without Docker, schedule it in Task Scheduler) sends what is due and records each send, so running it twice sends nothing new:

- **Reminders.** A step waiting `reminder_after_days` working days (since the submission, the last approval or its signer was changed) gets a reminder to its signer, then one every `reminder_every_days`. A reminder sent from the BCM board (`POST …/nudge`, `ra.manage`) counts as one. The count and last time are kept on the step (`ra_signoffs.reminders_sent`, `last_reminded_at`) and start over when the assessment is submitted again or returned.
- **Escalation.** After `escalate_after_days` the signer, everyone with `ra.manage` and the extra addresses get one escalation email (`escalated_at`).
- **Renewal notices.** The current approved RA of each active building gets a notice `renewal_notice_days` before its renewal date (default 90, 30 and 7; the due date, else the assessment date plus a year) to its LIC, LICOM and creator, until a new assessment of the building is started; once overdue, an overdue notice every `overdue_repeat_days`, copied to BCM and the extra addresses, until a renewal is approved (`ra_notices`).
- **Assessment window emails** (Annual review windows only; see *Assessment windows*).
- **Waiting for approval** (`app/services/ra/approvals.py`). A new building or branch, a building to make inactive and a declared disaster wait for someone else with `sites.approve` (four-eyes). When one starts waiting, every approver but the requester is emailed at once (`ra.approval_notice_sent`). The run then reminds them: a building after `reminder_after_days` working days and every `reminder_every_days`, escalated once to everyone with `ra.manage` and the extra addresses after `escalate_after_days`, inside the sending window; a disaster every `incident_reminder_hours` (default 1) and escalated after `incident_escalate_hours` (default 4), **at any hour**. The counts are kept on the record (`approval_reminders_sent`, `approval_reminded_at`, `approval_escalated_at`, cleared by a new request) and every send is RA activity.
- Emails go out on weekdays inside the sending window (`window_start_hour`–`window_end_hour`, WIB), except the disaster reminders, through Administration > Email settings, and stay in the email outbox.
- **Sites menu off = no Sites emails** (`app/services/menus.py > sites_shown`, Administration > Menus, code `locations`). While the Sites menu is off, a declared disaster or incident emails nobody (`ra.approval_notice_sent` with `sent: false`, `skipped: "Sites menu off"`), and the run sends no disaster or incident reminder or escalation. BMKG is still polled and stored, but the *declare a disaster?* email isn't sent: the earthquake is marked handled (`alerted_at` set, `alert_sent` false), so old alerts never go out later. Buildings waiting for approval are RA's and keep their emails. Switched back on, a waiting event gets one reminder at the next run (and its escalation, once, if already due), then the normal interval: no catch-up burst. With the menu on, nothing changes.

**Task Management** (`app/services/tasks.py`, `GET /api/tasks`, a top-level page at `/tasks` after Sites, menu `tasks`, shown with SCCA, RA, RA Branch or BIA access (`SHARED_MENU_GROUPS`); migrations `d1a7c3e9f5b2`, `e8b4d2f6a9c1`) is what waits for someone, **one tab per module by role** (`tabs`): SCCA with `scca.access`, RA HO with `ra.access`, RA Branch with `ra_branch.access`, BIA with `bianca.access` (25 Nov 2026), Sites (disasters and incidents waiting for approval) for whoever approves them (`sites.approve` or a manage permission). A building waiting for approval is in **RA HO or RA Branch**, by its type (13 Nov 2026: buildings are added with their RA; the module was `location` before), only for who opens Administration > Master building (`sites.master`, BCM admin): its task, its count on Home and its approval emails (notice, reminders, escalation) link to `/admin/buildings/{id}`, so only approvers with `sites.master` are emailed (16 Nov 2026); `module=` picks the tab (another falls back to the first). In each tab the module's BCM (`oversees`) sees every task: every SCCA in approval and its renewals (`scca.monitor` or `scca.approval.manage`), every RA HO / RA Branch in sign-off and its renewals (`ra.manage` / `ra_branch.manage`), every BIA in approval and its renewals (`bianca.monitor` or `bianca.approval.manage`), and whoever approves sees every building, disaster and incident waiting; everyone else sees what waits for them and what they are part of (below), and the renewals of what they are responsible for (an SCCA or BIA they created; an RA where they are the LIC, the LICOM or its creator). **Waiting for me** (`mine`) is only what waits for the user now: the waiting step is theirs. **In approval** is every record in approval that the user is part of (`involved`; 3 Dec 2026, before it was only the waiting step and what they started, so a signer of a later or an already approved step saw 0): **SCCA**: they sign any step that isn't skipped, or they created or submitted it; **RA HO / RA Branch**: they sign any step the RA goes through (not the building approver step of an RA that has none), or they are its LIC, LICOM, creator or submitter; **BIA**: they sign any step, or they created or submitted it; **Sites**: unchanged. A module's BCM sees everything in approval. A waiting step with **no user** can't move: the task says *No user picked*, has level `escalated` and counts as stuck. Each task has its type (`signoff`, `renewal`, `building`, `disaster`, `incident`; a disaster and an incident follow their hazard), level (`ok`, `reminder`, `escalated`, `overdue`, `due_30`, `due_90`), who must act, how long it has waited or how many days are left, and the page where it is done; filters `view` (`mine`: Waiting for me, `approval`: In approval, a sign-off, disaster or incident waiting), `type`, `level` (stuck, overdue, due) and `q`. Task Management sends **no reminders** (building and disaster approvers are the administrators; sign-off reminders follow the reminder rules and the Approval BCM board). **The cards** (`tasks.counts`) are the same on Home (`GET /api/tasks/summary`, one entry per tab) and in the tab's `counts`: `mine` and `in_approval` for everyone, and for the module's BCM (`oversees`, Overview Administrator on Home, Admin Task in Task Management) `stuck` (waiting past the escalation; in Sites escalated), `overdue_renewals` and `due_renewals` (not in Sites) and, in RA HO and RA Branch for who opens Master building, `building` (25 Nov 2026; before, Sites counted `disaster` and `incident` and a BCM user saw their own overdue renewals).

**RA activity** (`app/services/ra/activity.py`, Administration > Audit log > RA activity, `GET /api/admin/audit/events?kind=ra`): every change is an `ra.*` audit event whose detail names the record (`building`, `building_id`, `code`, `ref_no`, `kind`): a building's details (`ra.building_updated` with the changed `fields`), emergency contacts, occupants, recovery team and call tree (`ra.building_*_saved` with the rows before and after; a save that changes nothing writes nothing), its approval and deletion; an RA created, edited (fields and signers), its ratings (`hazards`), submitted, each step approved, returned, its signer changed, approved on behalf, deleted; disasters declared, approved, rejected, updated, noted, closed, reopened, deleted; approval notices, reminders and escalations; the guidebook and RA configuration. `group` (buildings, assessments, signoff, disasters, approvals, configuration), `building_id` (a building with its RAs and disasters) and `q` (user, building, building ID, RA or disaster ref.) filter it. The sign-in and admin view leaves `ra.*` out.

The rules are one row in `ra_settings`, edited in RA configuration > Reminders and escalation (`GET`/`PUT /api/admin/ra-config/settings`); they are live, not part of a version.

### BCM's review of RA HO (Dec 2026)

The rules below apply to RA HO and RA Branch alike; the API checks each one.

- **Assessment date**: from 1 January of the current year (WIB) to today, for every reason (`signoff.assessment_date_problem`: "Pick a date from 1 January <year> to today."). Create, import and a changed date on update are refused outside it; a draft already outside it gets `assessment_date_problem` in its detail and can't be submitted (`assessment_date`). The period stays the year of the date.
- **LICOM**: never the assessor (the LIC, `signoff.assessor_ids`), on Details (`licom_user_id`) and on the LICOM sign-off step (signer mode `licom`, or the `reviewed_by` step when its signer is chosen: `signoffs.<step>.signer_id`). A default from RA configuration that is the assessor is not filled in. Only the assessor changes the LICOM (403 "Only the assessor can change the LICOM."); the LICOM still edits their own mobile number. The detail has `is_assessor` and `licom_problem`; a draft with the assessor as LICOM can't be submitted.
- **Emergency contacts**: a contact keeps its nearby place (`osm_ref`) only while its name and address are the place's own (trimmed, case and repeated spaces ignored; `locations._still_the_place`). Changed, the link is dropped on save, so the place no longer counts as used (emergency places, BCM Sites). A phone number added keeps it.
- **Occupants**: employees with a disability, pregnant employees and due dates are no longer read or written (the API accepts and ignores them; the columns stay in the database, expand-only). The unit's directorate is its division's, from RA configuration; a unit saved before keeps its stored directorate until its division is chosen again.
- **Divisions**: each has a `directorate` (`ra_version_divisions.directorate`, per version), picked from the user directory's directorates (`divisions.directorate_options`, the list SCCA's access rules use, sent as `directorates` with the division list). Editing a division without one needs one, and a version with such divisions isn't published (the problem names them).
- **Existing mitigation measures**: required only when both the probability and the impact of the gross risk (a branch: its one risk) are 2 or more (`calculator.py`). Its help line is the version's *Existing mitigation note* (`mitigation_note_en`, Statements and notes).
- **Manage**: a rejected draft's status is Need revision (no change saved since) or In revision; its next step says where it was rejected ("Rejected at <step>: fix and resubmit"). `?state=draft|need_revision|in_revision` is the Status filter (and the export's); `status=draft` still lists every draft.

### One LICOM, one place (BCM's review, Dec 2026)

The LICOM step of the sign-off signs as the assessment's LICOM on Details, for RA HO and RA Branch; there is one person, never two.

- **How it is stored**: Details keeps `licom_user_id`, `licom_name` and `licom_phone`; the step keeps its own `signoffs` row (signer, name, designation, sub directorate). `signoff.set_licom` is the one place the LICOM changes after the first save: it sets both in the same transaction. `signoff.follow_team` makes the step follow Details on save, on Return for changes and on Submit.
- **Reassign (BCM, during approval)**: `POST …/change-signer` on the LICOM step makes the new signer the LICOM on Details too. Their mobile number comes from their profile; with none, `licom_phone` is empty and Submit asks for it (422 `licom_phone`: "Add the LICOM's mobile number."). The assessor is refused (422). The history and audit event name the old and new LICOM.
- **LIC step**: it always signs as the assessor, so `change-signer` on it is refused (422) and the screens don't offer it (`step_team.kind` / `awaiting_step_team.kind` = `lic`).
- **Sign-off picks**: a LICOM step picked on Sign-off (RA configuration "chosen") sets the Details LICOM as well.
- **Reject and Return for changes** keep the LICOM as Details has it; In revision the assessor changes it on Details and the step follows.
- **`flask ra repair-licom [--dry-run]`**: lists RAs that aren't final whose LICOM step signer differs from Details, or whose LICOM is the assessor (ref. no., status, Details LICOM, step signer). Fixes a draft, Need revision, In revision, and an RA in approval whose LICOM step isn't signed yet (the step follows Details; audit `ra.licom_repaired` per RA). A LICOM who is the assessor, or a step already signed, is left for BCM to fix by hand.
- **API**: the BCM board rows carry `step_team`, `assessor_id` and `licom_id`; the detail carries `awaiting_step_team` (`{kind: lic|licom, number}`). The frontend's dialog is "Reassign the LICOM?" (NRSOH on RA Branch), and its picker leaves out the assessor and the current LICOM.

### RA works like an SCCA (Dec 2026)

- **How RA works**: `ra_formula_versions.how_ra_works_en` (per version, RA configuration > Statements and notes, `texts.how_ra_works`): one step per line, shown as the Details tab's side card. The default has 7 lines (head office "LICOM", branch "NRSOH"); the last is "The assessor reviews the RA every year."
- **Organization**: `GET /api/ra/org-options?directorate=&sub_directorate=` returns the directorates, the sub directorates under the directorate and the groups of the sub directorate. A directorate is asked for (422 "Choose the directorate.") only when the structure has one for the sub directorate; `organization.apply` still fills the directorate from the structure. The location's `org_level` column stays (monitoring filters and the access scope use it) but is no longer asked or shown.
- **Address search**: `GET /api/ra/address-search?q=` (`ra.access`) returns `{items: [{label, lat, lng}]}` from Geoapify (Indonesia only) for the New building map. It costs one credit of the daily Geoapify budget (the emergency places' counter), is off without a key, and answers 503 `service_unavailable` with a plain message when off, used up or not answering. The key is never returned.
- **Signers**: a signer's designation and sub-directorate are copied from their profile when they are picked (`signers.fill`; `ra_signoffs.sub_directorate`), and the reports print them. There is no free-typed designation.
- **Migration** `07b9468e1ab3` (additive, idempotent): `ra_formula_versions.how_ra_works_en`, `ra_signoffs.sub_directorate`.

### RA configuration

Administration > RA configuration (`/admin/ra-config`, `app/services/ra/admin_config.py`) works like the SCCA configuration. Each kind (RA and RA Branch) has **versions** of its configuration: one `active`, at most one `draft`, the rest `retired` (`ra_formula_versions.status`). A draft starts as a full copy of the active version of its kind; only the draft can be edited, and any edit withdraws a pending publish request. Publishing takes two people: one with `ra.config.manage` requests it, another with `ra.config.publish` approves it, and the previous active version retires. **Assessments keep the version they were created on** (`GET /api/ra/formula?version=<code>`); new ones use the active version.

| Tab | What | Versioned |
|---|---|---|
| Versions | Name and notes of the draft; who started, requested and published each version; how many assessments use it | — |
| Hazards and guides | Hazard groups (one name; the English label is no longer edited or shown: the API sends the name as `label`, accepts and ignores a sent `label`, and the column stays until a later contract migration drops it) and the Type of Hazard in each (short and full name), in order; the rating guides of ratings 1–5 per scale; the mitigation strategy examples. Hazard codes are kept (disasters and the guidebook refer to them); a new hazard or group gets the next free code of its kind | Yes |
| Sign-off steps | Like SCCA's: the steps in approval order (add, remove, reorder), each with its title, short name, code, Required, who picks the signer (Chosen, Default, Fixed, the LIC, the LICOM), the roles that may sign, its Excel report box (4 for RA, 3 for RA Branch) and when it signs (`condition`: Always, or only when the building is waiting for approval). The default and fixed signers are picked under the step and saved at once for every version of the kind | Yes (the signers: no) |
| Statements and notes | Building type description (Building Data Entry), hazards introduction, instructions, the sign-off statement and the CIM note of the Risk Summary, each in Indonesian and English, and the text of the building approver card (an RA whose building waits for approval). An empty text uses the default (`services/ra/texts.py`) | Yes |
| Divisions | The module's division list (below) | Yes |
| Reminders and escalation | The reminder rules (above) | No |
| Assessment windows | When each reason for assessment can be started, and the windows (below) | Yes |
| Team diagrams | Per kind, the **recovery team structure** and the **location call tree** charts (below) | Yes |
| Access scope, API settings | Live settings (API settings are one copy for RA, RA Branch and the Sites map) | No |
| Changes | What the version changes against the one it was copied from (`…/diff`) | — |

The risk matrix is not edited here. Every change is in the audit log (`ra.config_draft_started`, `ra.config_changed`, `ra.config_publish_requested`, `ra.config_publish_withdrawn`, `ra.config_published`, `ra.config_discarded`, `ra.signer_default_changed`, `ra.settings_updated`, `ra.window_exception_*`, `ra.window_transition`; a change of divisions, diagrams or windows is `ra.config_changed` with its `part`). Reminders and escalation, Access scope, Past disasters and Emergency places are live: saved at once, not part of a version.

### Sites configuration

Administration > Sites configuration (`/admin/sites-config`, `app/api/ra/sites_config.py`, `GET/PUT/POST /api/admin/sites-config/*`) holds the live settings of the Sites menu, apart from RA configuration since 18 Nov 2026 (`d5a9e3c7f1b4`). Nothing in it is versioned. Read with `sites.config.view`, changed with `sites.config.manage` (RA configuration's permissions don't open it).

**Sites configuration is closed (2 Dec 2026).** It keeps only Disaster or incident and Earthquakes: don't add routes, tabs or settings to it. New live settings go to RA configuration as a live tab, or to the page they belong to.

| Tab | What | API |
|---|---|---|
| Disaster or incident | Whether each hazard is a disaster or an incident (`ra_hazard_types`, see *Disasters and incidents*) | `PUT …/hazard-types` (read with `GET /api/ra/hazard-types`, whose `can_edit` is `sites.config.manage`) |
| Earthquakes | BMKG's earthquakes on the building map (see *Earthquakes from BMKG*) | `GET/PUT …/bmkg` |

Audited as before (`ra.hazard_types_updated`, `ra.bmkg_settings_updated`), in the RA and Sites configuration group of RA activity, which links them to the tab.

### API settings (RA configuration)

These two were Sites configuration's tabs. Since 2 Dec 2026 they are **live tabs of Administration > RA configuration** (after Access scope, before Changes; one copy for RA and RA Branch): `app/api/ra/live_sources.py`, `GET/PUT/POST /api/admin/ra-config/<source>` with `<source>` one of `dibi` (`/import`, `/read`, and the read-only `/records`, `/records/area`, `/records/filters`, `/records/export` of the records table), `outbreaks`, `air-quality`, `weather`, `waqi`, `gdelt`, `mediacloud` (`/collections`), `firms`, `gdacs` (each with `/read`) and `nearby-emergency` (34 routes; the four records routes have no deprecated alias). Read with `ra.config.view`, changed with `ra.config.manage` (Sites configuration's permissions no longer open them: the default roles that held `sites.config.*` hold `ra.config.*` too).

- **Old paths.** `/api/admin/sites-config/<source>` stays as a **deprecated alias** of the same handlers (the frontend and backend deploy separately, so an older frontend still works): it accepts `sites.config.*` or `ra.config.*`, answers with `Deprecation: true` and a `Link` to the new path, is marked `deprecated` in OpenAPI, and checks sign-in and CSRF like the new one. Remove the aliases (and `SITES_*` in `live_sources.py`) once no deployed frontend calls them.
- **Audit.** Event names are unchanged (`ra.dibi_settings_updated`, `ra.dibi_imported`, `ra.outbreak_settings_updated`, `ra.air_quality_settings_updated`, `ra.weather_settings_updated`, `ra.waqi_settings_updated`, `ra.gdelt_settings_updated`, `ra.mediacloud_settings_updated`, `ra.firms_settings_updated`, `ra.gdacs_settings_updated`, `ra.nearby_emergency_settings_updated`); all are in the RA and Sites configuration group of RA activity (`nearby_emergency` joined it on 2 Dec 2026), and the frontend links them to the RA configuration tab.

### Assessment period, on-site capacity, Hyspace floor and sign-off history export (2 Dec 2026)

- **On-site capacity starts at 0** (migration `c5f9d3b7e1a2`). `ra_locations.onsite_capacity` has the server default 0; a building saved without it, or with `null` (an older frontend), stores 0 (`locations._check_capacity`), and the migration turns every NULL into 0 (idempotent; the downgrade only drops the default and keeps the values). Nothing else treats an empty capacity specially: the Sites export (`sites_export.BUILDING_FIELDS`) sends the number.
- **Hyspace floor is stored as "Lantai 12"** (`locations.normalise_floor`). The API takes the floor ("12", "B1", "lantai12", "Lantai 12") and stores `Lantai <floor>` once, at most 32 characters in all (422 `hyspace_floor` otherwise); empty with a Hyspace is 422 "Enter the Hyspace floor."; without a Hyspace it is cleared. An update that doesn't send the floor leaves a floor saved before this change as it was. The workbook import doesn't read a Hyspace floor; a building it creates goes through the same service.
- **Approval card** (3 Dec 2026, `RaApprovalPanel.vue`, as SCCA's `SccaApprovalPanel`): the Sign-off tab of RA and RA Branch has one card with the status badge and *Download (Excel)*, the status line (waiting for a step and its signer, final since when, or the draft sentence), what still blocks Submit, the actions (*Submit for sign-off* with a confirmation; the waiting step's signer *Approve as <short name>* or *Return for changes* with one note, required to return; BCM *Approve on behalf*, *Change the signer*, *Return for changes*; *Reopen assessment*) and the history timeline from `signoff_history`, newest first, led by *Final: all steps approved*. Monitoring shows it without actions. Automatic reminders are not events: only the counters on `ra_signoffs` are stored.
- **Sign-off history as Excel**: `GET /api/ra/assessments/{id}/signoff-history.xlsx` (`services/ra/signoff_export.py`), for anyone who can open the assessment (`get_assessment`: the same check as `GET /api/ra/assessments/{id}`, RA and RA Branch alike). One sheet: title, header block (RA ref. no., building or branch with code, RA period, reason, status, "Exported on <date and time WIB> by <name>"), then one row per event, oldest first (Date and time (WIB), Action, Step, On behalf of, By, Comment, Attachment file name). Its action labels are the export's own. Cells go through `append_safe` (a comment starting with `=`, `+`, `-` or `@` stays text). `StyledSheet` (`xlsx_styled.py`) only adds a sheet to a template workbook, so the file is written with openpyxl as `monitoring.write_workbook` does.
- **PDF headings**: "GROSS RISK ASSESSMENT MATRIX" and "RESIDUAL RISK ASSESSMENT MATRIX" (`reports/pdf.py`). The Excel report and the guidebook never used the words.
- **Assessment period** (migration `d6a0e4c8f2b3`) was replaced on 3 Dec 2026 by assessment windows (below).

### Assessment windows (3 Dec 2026)

SCCA's assessment windows, for RA HO and RA Branch separately (`services/ra/windows.py`, `window_exceptions.py`, `window_notices.py`; the date rules are shared with SCCA in `services/assessment_windows.py`). They replace the assessment period. Details: `docs/ra/assessment-windows-2026-12-03/`.

- **Availability.** Each reason for assessment (New building, Annual review, Structural change) is *All year* or *Windows only*, stored per version (`ra_formula_versions.availability`). All year by default.
- **Windows** (`ra_assessment_windows`, in a version, saved with `PUT /api/admin/ra-config/versions/{code}/windows`): name, reasons, opens on, closes on (both included, WIB days), grace days (0 to 90), repeat every year and, for Annual review, the due-by cut-off (default: the end date) and reminder days (default 30, 14, 3). Windows of one reason can't overlap. Shown in Changes, checked before publish, copied into the next draft with the same `key`.
- **Starting an RA.** A Windows-only reason can be started only while one of the active version's windows is open, or under a window exception: otherwise 422 `window_closed` with the next window's dates. Checked by every way an RA is started: `POST /api/ra/assessments`, `/assessments/new-building` (before anything is saved), the Excel import (preview and run), a draft's reason change, and Generate annual review (single and bulk; a refused row is listed). An Annual review window covers buildings and branches whose renewal is due by its cut-off, overdue ones too. A Structural change is still refused for an overdue building unless a Structural change exception opens it (SCCA's System change rule). The RA migration (signed historical RAs) is not limited.
- **Editing after the window.** A draft started in a window can be changed and submitted until the end plus grace days (under an exception: until its end), then it is read-only (`window.message`; edit and submit answer 409) until a new window of its reason opens or an exception is granted. Sign-off (approve, return, on behalf) is never limited.
- **Window exceptions** (`ra.window.exception`, `ra_branch.window.exception`; Administrator and BCM Admin): one building or branch (or a new one by name), one reason, until a date, with a note. `GET/POST /api/ra/window-exceptions?kind=`, `PUT/DELETE …/{id}`; audited `ra.window_exception_granted`, `_changed`, `_revoked`. As SCCA's, `status=` also takes `expiring` (active, ends within 7 days), `used` (an RA was started under it) and `unused` (ended, not revoked, none started), and each item has its `state`, `days_left` and the `assessments` started under it. The Window exceptions tab of RA HO and RA Branch > BCM Control Center (the menus RA HO and RA Branch > Window exceptions are retired).
- **Emails**, Annual review windows only, in `flask ra run-reminders`: when a window opens, to each user who can create RAs of the module and whose access scope has buildings due by the cut-off (BCM excluded), with the list; on each reminder day, to those users for what isn't started, plus the assessor of drafts started in the window. Each goes once (`ra_window_notices`, by window key; a yearly window once a year).
- **BCM Control Center** (RA HO and RA Branch, one per module, as SCCA's; `ra.control_center.view` / `ra_branch.control_center.view`, Administrator and BCM Admin; `services/ra/control_center.py`). `GET /api/ra/control-center/overview?kind=` gives the Overview tab in one request, with Monitoring's filters (org fields, region, highest residual, reason): the key figures (`kpis`, from Monitoring's cards), the Annual review window campaign (buildings in scope, not started, draft, in approval, final, the window emails sent / scheduled / skipped), the BCM board per step and the 5 longest waiting (`ra.manage` / `ra_branch.manage`, else null), the window exceptions summary (the module's exception permission, else null), the renewal pipeline (overdue, due in 30, due in 31–90 days, with or without a draft), the configuration status (`ra.config.view`, else null), reminder and email health (`flask ra run-reminders` serves both modules and is recorded in `ra_job_runs`: running, late after 2 hours in the sending hours, failing or never; the module's emails of 7 days) and Needs attention (escalated steps, exceptions ending, drafts whose grace is closing, overdue renewals, buildings or branches waiting for approval longer than the reminder days, configuration waiting, scheduler and failed emails). Counts agree with Monitoring, the board and the exceptions for the same filters; configuration and health cover the whole module. The board and the exceptions are the Control Center's other tabs, on their own routes.
- **Today.** `GET /api/ra/windows/current?kind=` says per reason whether it can be started, its window and the next one. `GET /api/ra/assessment-period` stays for an older frontend, deprecated, answered from the windows.
- **Rollout.** `flask ra window-transition --until YYYY-MM-DD` gives the drafts of Windows-only reasons that have no last day one. Run it when a version that marks reasons Windows only is published.

### Building address, region list and zip code area

A building's Province, City, District and Zip code are picked from Indonesia's administrative regions, from emsifa's open **API Wilayah Indonesia** v2 ([emsifa.com/api-wilayah-indonesia](https://www.emsifa.com/api-wilayah-indonesia/)), static JSON without a key (`app/services/ra/wilayah.py`, 1 Dec 2026, migration `f9b3d5a7c1e4` after `e7b1d4a9c2f6`).

- **Through the backend only.** `GET /api/wilayah/provinces`, `/regencies/{province}`, `/districts/{regency}`, `/villages/{district}`, `/postal-codes/{code}` and `/paths/{region}` (location read permissions). Each answer is kept 30 days in `ra_wilayah_cache`, so it survives restarts. While the source is down an older copy still answers; with nothing cached the answer is 503 "The region list can't be reached right now." and the form falls back to typed text.
- **Filling it ahead of time.** `flask ra sync-wilayah [--force]` reads the provinces, every city and every district (about 550 small files; villages, postal codes and boundaries are read when first asked). It stops after five failures in a row.
- **Names** are saved as people write them: "DKI Jakarta", "DI Yogyakarta", "Kota Jakarta Selatan", "Kabupaten Kepulauan Seribu". The names stay in `ra_locations.province`, `city`, `district` and `zip_code` (reports, exports, imports and the DIBI past-disaster match read them); the Kemendagri codes picked are in `province_code`, `regency_code` and `district_code`, null for typed names. A name changed without its code clears the code.
- **Map.** The building's Map tab outlines the villages of its zip code (`/postal-codes/{code}`, then `/paths/{village}`) and zooms to them; without boundaries, to their coordinates.

### A head office building's Region and Group

As a branch, a head office building has a **Region Description** (free text, optional), a **Region** (a Sub Directorate of Master data > Organization structure) and a **Group** of it (`GET /api/ra/org-options?sub_directorate=`). They are saved in `region_description`, `sub_directorate` and `org_group`; the Directorate follows the Sub Directorate (the form offers a choice when several Directorates have it, and the API fills it in when only one does and none is sent). A head office building **needs** its Sub Directorate and Group (422 `sub_directorate`, `org_group`; since 3 Dec 2026): on a new building, a new building with its RA, the import's new building (Import from Excel asks for both under Building details; `location.sub_directorate`, `location.org_group`), and any update that sends either field. A Sub Directorate the structure gives no Group needs none. A building saved before then still takes an update that doesn't send them (a map pin), and the migration of signed historical workbooks isn't held to it. A branch's region and area still come from the region directory.

### Recovery team and call tree names

The Name (recovery team) and Contact (call tree) can be a BCM Tools user, picked with the user search and its filters, or typed text such as "(Sesuai Shift)". The text is always kept (reports and exports show it); a picked user is also kept as `user_id` (null once the user is deleted, and for imported rows).

### Nearby emergency places

A pinned building's Contacts tab starts its Hospital, Police and Fire brigade from the nearest places, as a draft the user checks and saves (`app/services/ra/nearby.py`). The data is **OpenStreetMap's**, from the **Geoapify Places API** (`geoapify.py`) or the public **Overpass API** (`overpass.py`). Geoapify since 1 Dec 2026 (migration `a7c1e9f3b5d2` after `f9b3d5a7c1e4`), because the public Overpass server is often too busy.

- **API.** `GET /api/ra/locations/{id}/nearby-emergency`, or `GET /api/ra/nearby-emergency?lat=&lng=` for a building not saved yet (location read permissions). Per kind: name, phone, address, coordinates, distance in km, the reference to keep (`osm_ref`: `osm:node/123`, else `geoapify:<place_id>`) and a link on openstreetmap.org when the OpenStreetMap element is known. `source` says who answered. A phone or address the source doesn't have stays empty; a place without a name is left out.
- **One entry per place.** OpenStreetMap often has a hospital twice (a point and its building). Records of one kind with the same name (case, punctuation and "RS" for "Rumah Sakit" aside) within 250 m are one place: the nearest stays, takes the phone or address it lacks from the others, and lists their references in `also_refs`. The place's name is dropped from the front of its address.
- **Getting a Geoapify key.** Sign in at [myprojects.geoapify.com](https://myprojects.geoapify.com), create a project and copy its API key into `GEOAPIFY_API_KEY` on the server. Without it, Overpass answers, so a developer machine needs none.
- **Free plan** ([pricing](https://www.geoapify.com/pricing/)): 3,000 credits a day and 5 requests a second; a Places request of up to 20 places costs 1 credit. A lookup is **three requests** (one per kind, 3 credits): in a real search around central Jakarta one combined request gave 7 hospitals, 2 police stations and no fire station. The [terms](https://www.geoapify.com/terms-and-conditions) allow commercial use of the free plan "with some limitations" in production and ask to be contacted, while the pricing page allows it: confirm with Geoapify before production.
- **Fallback.** Overpass answers when there is no key, or Geoapify fails with a network error, a timeout, 429, 5xx or an answer that can't be read. A refused key (401, 403) is logged once ("Geoapify refused the API key") and answers 503: no fallback, so a wrong key is noticed. When no provider answers: 503 "Nearby places can't be looked up right now.". Saving a building never depends on it. The key is never logged or put in a message.
- **Cache and limit.** Answers are kept 7 days per position (4 decimals), radius and places per kind in `ra_nearby_cache`. At most `NEARBY_DAILY_LIMIT` answered calls a day (`ra_nearby_usage`; failed calls don't count), then "Nearby places can't be looked up again today." with only the cache answering.
- **Attribution** (shown under the suggestions, the places list and the settings card). Geoapify: "Places from OpenStreetMap, via Geoapify", **Powered by [Geoapify](https://www.geoapify.com/)** as a followed link (required on the free plan) and **© [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)** (required always, data under the ODbL). Overpass: the OpenStreetMap credit. Geoapify's Places documentation says results may be cached and stored without limits. A contact taken from a place keeps its reference in `ra_location_contacts.osm_ref` (`node/123` for ones saved before).
- **Overpass.** One query for `amenity=hospital`, `police` and `fire_station`, sent by POST with `OVERPASS_USER_AGENT`. The public server is shared and meant for light use; for heavier use point `OVERPASS_URL` at your own instance.
- **Settings.** RA configuration > API settings: on or off, the radius (5 km, 1 to 25) and places per kind (3, 1 to 10), audited as `ra.nearby_emergency_settings_updated`. It shows the source in use, whether a key is set (never the key) and today's calls.

**Emergency places table (9 Dec 2026).** Every place a lookup or the night read finds is kept in `ra_emergency_places` (`app/services/ra/emergency_places.py`, migration `a7c9e1f3b5d7`), one row per `osm_ref` (`osm:node/123`, else `geoapify:<place_id>`), in the area of its city (`ra_emergency_place_areas`: the 514 regencies and cities of `regencies.csv`, and a building's city that matches none). Two sets of columns never mix. **Geoapify's columns** (`src_name`, `src_address`, `src_phone`, `src_website`, the position, `first_seen_at`, `last_seen_at`, `missing_since`) are written only by BCM Tools' fetch. **The admin's columns** (`name`, `address`, `phone`, `notes`, `status` null, `hidden` or `closed`, `verified_by_name`, `verified_at`, `admin_updated_at`, `admin_source` `bcmtools` or `sites`) are written by a BCM Administrator while reviewing an RA, or by the Sites admin; on each place the edit with the newer `admin_updated_at` wins, in both apps. The shown value is the admin's if set, else Geoapify's; a place is **complete** when its shown name, phone and address are all present.

- **Night read.** `flask ra sync-emergency-places [--all] [--city KEY] [--limit N] [--if-due]`; the scheduler loop (`compose.yaml` and `deploy/compose.server.yaml`) runs it with `--if-due` on every run, silent when nothing is due. Per city: Geoapify's boundary is asked once (`GET {GEOAPIFY_GEOCODE_URL}?text=<city>, <province>, Indonesia&type=city&filter=countrycode:id&format=json`: `place_id` and bbox, kept) and then every place inside it (`categories=healthcare.hospital,service.police,service.fire_station&filter=place:<place_id>&limit=500&offset=N` until a page has fewer than 500; a match that is no boundary is read by its bbox). Names, phones and the 250 m same-place merge are those of the live lookup. Places are upserted by `osm_ref`, writing Geoapify's columns only; a place missing from a full read of its city gets `missing_since` (cleared when seen again); nothing is ever deleted. Each city is saved as it finishes.
- **Order.** Never-read cities that have a building (any approval status, not deleted), then the other never-read ones, then those older than the refresh days (30) or marked due by "Read now", oldest first. A city that failed waits 6 hours (a city Geoapify has no boundary for, 7 days).
- **Credits.** One daily counter (`ra_geoapify_usage`, WIB) counts every Geoapify call, live lookups included: 1 per geocoding call, 1 per 20 places returned. Live lookups go first and are never held back by it. The night read (01:00 to 05:00 WIB, every day) spends at most the night credits (1,000); a never-read city that just got a building is read at the next scheduler run at any hour, from the urgent credits (300). Neither may push the day past `GEOAPIFY_DAILY_CREDITS` (2,700): a page can cost up to 25 credits, so none is asked with fewer left. A 429 stops the run and the next waits (`Retry-After`, else 15 minutes); a refused key (401, 403) stops it, is kept as the error and the next try waits an hour.
- **Settings and status** in RA configuration > API settings (no new tab): the night read on or off (off also stops the urgent reads), night credits, urgent credits, refresh days; cities read of the total, credits used today, last read, last error, and **Read now** (marks every city due, `POST /api/admin/ra-config/nearby-emergency/read-now`, audited as `ra.emergency_places_read_requested`).
- **Pickers.** `GET /api/ra/nearby-emergency` takes a pin (`lat`, `lng`) or, without one, `province` and `city` (and `regency_code` when the city came from the region list), so it works before the assessment or building is saved. With a pin: the places of the table within the radius, nearest first, complete ones first, `per_kind` of each, hidden and closed ones left out; a kind with none within the radius triggers one live lookup (above), kept in the table, and the table answers. Without a pin: the city's places by name, no distances; `area.read` false says its places aren't read yet. Picking a place copies its shown name, phone and address into the contact and keeps `osm_ref`; a contact never changes by itself. `GET /api/ra/emergency-places?osm_ref=...` gives what a contact's places show now, for the building form's "Update from place".
- **Review edits.** In the RA review (the approval page and panel), each contact picked from a place has "Edit place" for users with `ra.manage` or `ra_branch.manage` (the API checks the permission, not the role): `PATCH /api/ra/emergency-places/{id}` writes the admin's columns (name, address, phone, notes, hide, mark closed, restore) with `admin_updated_at` and `verified_at` now, `admin_source` `bcmtools` and `verified_by_name` the user, audited as `ra.emergency_place_updated` with before and after. It changes the place only, never the RA or the building's contacts.
- **For the Sites app.** `GET /api/integrations/sites/emergency-places?updated_since=ISO&cursor=` (`X-Sites-Sync-Key`, `SITES_SYNC_KEY`; 404 without a key, 401 for a wrong one, `Cache-Control: no-store`) returns both sets of columns of the places changed since, a page at a time (`next_cursor`). The Sites admin's values come back through `GET {SITES_URL}/api/integrations/bcmtools/emergency-places?updated_since=ISO` (`SITES_PULL_KEY`), read by `flask ra run-reminders` every 30 minutes and in full once a day (`app/services/ra/sites_places.py`): applied by BCM Tools' id only when its `admin_updated_at` is newer, keeping Sites' `admin_updated_at`, `admin_source` and `verified_by_name` as sent. Until the Sites app has the endpoint (404) the reason is only kept in the status.

### Team diagrams

The location page's Recovery team and Call tree tabs (and each affected place of a disaster) have a button that opens a chart of how the teams are organized: the **recovery team structure** and the **location call tree**. By default both kinds show the pictures of the HO workbook's LCP sheets ("LCP-Recovery Team Structure" and "LCP-Call Tree", kept in `app/services/ra/diagrams/`). In RA configuration > Team diagrams, `ra.config.manage` replaces a kind's chart with a PNG or JPEG (5 MB or less, at most 10,000 pixels a side; checked from the file's own header, so an SVG or a renamed file is refused) or goes back to the workbook's picture. Charts belong to the configuration version (`ra_version_diagrams`, `app/services/ra/diagrams.py`): uploaded or reset in the draft, shown from the active version on the building pages and from an assessment's own version on the assessment and its downloads: the HO workbook shows it in place of the sheet's picture (fitted into the same box with its own proportions, `XlsxPackage.replace_picture`), and the PDF shows the chart above the recovery team and call tree tables (for branches too).

### Divisions

The units working in a building are picked from the **division list of the module's active configuration version** (`ra_version_divisions`: name, MTD band `0-4 hours` … `> 48 hours`, critical rating — the SCCA categories Critical, Very Important, Important, Necessary, Other). A building's unit (`ra_location_occupants.division_ref`) takes the division's name and MTD; its critical rating is shown from the division. Divisions are added and changed in a draft (`/api/admin/ra-config/versions/{code}/divisions`); publishing it updates every building that lists them. A division keeps its number across versions. `POST /api/ra/divisions` and the writes of `/api/admin/ra-config/divisions` and `/diagrams` answer 409 "This setting is now changed in a draft version."; their GETs stay, deprecated. `ra_divisions` and `ra_diagrams` are kept, read only, until a later release. Units typed before the list existed keep their name until a division is picked.

### Location map and disasters

`/sites/map` in the frontend shows every head office building and branch that has a map pin (`GET /api/ra/map`), with its latest RA, and measures the straight-line distance between any two places. A pin is set on the location's Map tab.

**In service** (`RaLocation.in_service`, `in_service` in the API): a building is in service when it is active and approved as a building; a deactivation waiting for approval still counts. An inactive building, a new one waiting for approval and a rejected one are **not in service**: the Buildings register shows them as Inactive (`GET /api/ra/locations?in_service=false`; `true` for the Active filter), and no disaster or earthquake affects them or lists them as an alternate place. They still show on the building map, faded and marked (`is_active`, `in_service` and `approval` on each place). `active=` stays the building's own switch.

**Which buildings get an RA** (11 Nov 2026, migration `e4a8c2f6b9d1`). `RaLocation.assessable` (`assessable` in the API, `GET /api/ra/locations?assessable=true` for New assessment's picker) is active and not rejected. Creating an RA (`POST /api/ra/assessments`, also from an Excel import) for an inactive or rejected building is refused (422 on `location_id`: "This building is inactive, so no assessment can be made for it."). A draft of a building that became inactive or was rejected can't be submitted either (`signoff.location_problem`).

**A new building waiting for approval adds a signer.** Its RA can be made, rated and submitted; the version's sign-off steps with `condition: building_pending` then sign it too. These steps always sign **first**, before the steps that always sign (the API stores and returns them first, whatever order BCM sends). The default steps start with one, **Building approved by BCM Administrator** (`building_approval`, short name "Building Approver", signer mode Default, required, not on the Excel report); the migration added it to every stored step list. BCM sets it in RA configuration > Sign-off steps (its title, short name, signer mode, roles and the default or fixed signer), like any step, or removes it: without such a step, the RA of a building waiting for approval can't be submitted until the building is approved (as before). A draft follows the building as it is now; at Submit the RA keeps `ra_assessments.building_pending`, so the building approver still signs after the building is approved, until the RA is returned. The next signer is always the first step with a signer that hasn't approved yet, so an RA submitted while the building approver signed last still gets that signature. **The building approver's signature approves the building:** when a building_pending step is approved (by its signer, or on their behalf), a new building still waiting for approval becomes approved and active (`locations.approve_by_signoff`; audit `ra.building_approved` with `assessment_id`, the signer as decider, note "Approved by signing RA-…: Building approved by BCM Administrator."). Approving it on the building page still works too. The RA shows a card saying the building approver must sign it first; its text is `building_pending_note_en`, edited on RA configuration > Statements and notes (empty uses the default; migration `a6c1e8b4d2f7` adds the column). The assessment API returns `signoff_step_codes` (the steps that sign this RA), `building_pending`, `location_approved` and `location_problem`. Monitoring's step averages list the building approver only when it approved something in the period. A deactivation waiting for approval doesn't add the step (the building is still active).

**Hyspace** (23 Nov 2026, migration `c2d6f0a4b8e1` after `b1c5e9a3d7f2`). Building details asks **Hyspace Available?** (`ra_locations.hyspace_available`, false by default). With yes, **Hyspace Floor** (`hyspace_floor`, up to 32 characters) and **Hyspace Capacity** (`hyspace_capacity`, 1 to 100,000) are required (`422` on each field). With no, both are cleared (`locations._check_hyspace`, on create and update, also for a new building entered with its RA). All three are in the API's building answer.

**On-site Employees and Capacity.** `ra_locations.onsite_capacity` (optional, 0–100,000, on the building form) is how many people the building can hold; `onsite_employees` in the API adds up the occupants' employees (null without occupants). `ra_locations.evacuee_allowance` (migration `e2b4d6f8a0c3`; NOT NULL with a default of 0 since `f6b8d0e2a4c7`, which turned empty values into 0; *Evacuees it can receive* next to On-site capacity on the building form, RA HO and RA Branch) is how many evacuees from other buildings the building can receive during an event: 0 (it receives nobody) by default, never empty (the form starts at 0 and a cleared field saves as 0; the API takes null as 0), 0 or more, and never above the on-site capacity once that is above 0 (`locations._check_capacity`, 422 on `evacuee_allowance`). Who may edit it is who may edit the on-site capacity; changes are audited with the building's other fields. BCM Tools is its master: the Sites app shows it from the buildings snapshot (`sites_export.BUILDING_FIELDS`, always a number, `FORMAT` stays 1). The Buildings register shows the columns of the BCM Tools building list: Name, Type, Province, City, District, Address, Status Building, On-site Employees, On-site Capacity, Residual Risk, Status Risk Assessment, Last updated, Risk Assessments and Risk Assessment ID.

**Disasters and incidents.** Every hazard is a **disaster** or an **incident** (`ra_hazard_types`, `services/ra/crisis.py:hazard_types`): BCM sets it per hazard in Administration > Sites configuration > Disaster or incident (`PUT /api/admin/sites-config/hazard-types` with `{types: {code: type}}`, `sites.config.manage`), or one hazard at a time from RA configuration > Hazards and guides (`PUT /api/admin/ra-config/hazard-types/<code>` with `{type}`, `ra.config.manage`; also for a hazard new in a draft; each version lists the setting as `hazard_types`). Live, not part of a version, audited as `ra.hazard_types_updated` with what changed. A hazard without a row is a disaster when it is in the Natural disasters category (`DISASTER_CATEGORY = "NAT"`, H01–H09) and an incident otherwise, so nothing is seeded. An event is a disaster or an incident by its hazard (`type` in the API), so changing the setting moves the ones already declared with it. Each type has its own menu: **Monitoring** (`GET /api/ra/crises/monitoring?type=&year=`: counts by status for the year, open and pending now, the places affected now, per month and per hazard with every hazard of the type, the years with any, and the open and pending ones), **Manage** (`GET /api/ra/crises?type=`, Declare) and **Approval** (`?type=&status=pending`, and `?decided=1`: approved or rejected, last decided first). Declaring from a menu sends `type`, and the hazard must be of it (422 on `hazard_code`: "Choose one of the incident hazards."); an update keeps the type (the same message). Messages, approval emails, reminders and Task Management say *incident* for an incident, and its links go to `/incidents/{id}` (approvals `link`). The building map shows both and declares either. The permissions are the same for both. `GET /api/ra/hazard-types` lists every hazard with its `type` and `default_type`.

An **disaster** (`ra_crisis_events`) is one of the 33 hazards happening at a point — a location's pin, or coordinates — with an affected radius (50 m to 200 km) and a start time; its reference is `DS-<year>-NNNN` for a disaster and `IC-<year>-NNNN` for an incident, each type counting on its own (16 Nov 2026, migration `d9b2f5a7c3e1` renumbers the older `CR-<year>-NNNN` ones by their hazard's type, in their old order; the audit log keeps the numbers it recorded). It shows on the map for everyone until it is closed. Every pinned location in service inside the radius, and the disaster's own location, is affected. For each, `GET /api/ra/crises/{id}` gives the instructions:

1. The **guidebook** steps for the hazard (Disaster › Guidebook or Incident › Guidebook, by the hazard's type; in the code and API it is the *playbook*): what to do right away, within the first hours, and in recovery (`ra_playbooks`, `ra_playbook_steps`). The module ships starter steps (`migrations/data/ra_crisis_playbook_starter.json`, marked *not reviewed*); BCM replaces them per hazard (`ra.manage`).
2. The location's own **RA** for that hazard: the latest approved assessment, else the latest one — its residual level, existing mitigation and action plan.
3. Its **emergency contacts**, **call tree** and **recovery team**.
4. The **nearest alternate places** outside the affected area, measured from it (three, any kind).

Updating a disaster (`PUT /api/ra/crises/{id}`, the update permission of its type) needs the update itself (`note`: what is happening now, or why it changed; 422 on `note` without it) and records it after what changed (hazard, place, radius, start time, description) in `ra_crisis_updates`. An open disaster and one still waiting for approval can be updated (the approver approves it as it stands); a closed one is reopened first and a rejected one can't be. Anyone with `ra.access` can add a note (`POST …/notes`); closing and reopening are kept too. Distances are great-circle (haversine), not road distances; the frontend links to Google Maps for directions.

### Earthquakes from BMKG

BMKG's open earthquake data ([data.bmkg.go.id/gempabumi](https://data.bmkg.go.id/gempabumi/)) shows on the building map, and BCM is emailed when an earthquake may affect a building or branch (`app/services/ra/bmkg.py`, migration `b5e9c3a7d2f4`).

- **Polling.** `flask ra poll-bmkg` reads BMKG's three JSON feeds from the server, never from the browser: `autogempa` (the latest earthquake, where it was felt, its shakemap), `gempaterkini` (the last 15 of magnitude 5.0 or more, with the tsunami potential) and `gempadirasakan` (the last 15 felt by people). One run makes three requests (BMKG allows 60 a minute per IP); the `scheduler` service runs it every 2 minutes. The server needs HTTPS access to `data.bmkg.go.id` (`BMKG_BASE_URL`, `BMKG_TIMEOUT_SECONDS`). `--from DIR` reads saved feeds instead (tests, offline). A feed that fails is reported (`bmkg_poll_error`) and the others still count.
- **What is kept.** Every value BMKG sends is text (`"5.6"`, `"10 km"`, `"-6.59,106.81"`), so each record is parsed and checked; one that doesn't parse is skipped and logged. The same earthquake is in several feeds, matched by its UTC time and epicentre and merged into one row of `ra_earthquakes` with everything each feed adds (felt, tsunami, shakemap). Only the relevant ones are kept: **magnitude 5.0 or more** (`bmkg_min_magnitude`) **or felt by people** (listed in `gempadirasakan`, or with a *Dirasakan*).
- **The email to BCM.** When a kept earthquake from the last 24 hours has a building or branch in service with a pin within its **alert radius**, which follows its magnitude, e^(M / 1.01 - 0.13) km to one decimal (`bmkg.alert_radius_km`, 17,1 km at M3.0, 124 km at M5.0, 334 km at M6.0, 899 km at M7.0; migration `e8a2c6f0b4d9` dropped the fixed `bmkg_alert_radius_km`), BCM, who may update and close an event of the earthquake hazard's type (`sites.disaster.update` by default; `sites.incident.update` if BCM made earthquakes incidents), is emailed once: the magnitude, time (WIB), depth, epicentre, where it was felt, the tsunami potential, the places with their distance, and a link to the building map (`/sites/map?quake={id}`). Nothing is declared automatically; the email is recorded (`alerted_at`, `ra.earthquake_alert_sent`).
- **On the building map.** `GET /api/ra/earthquakes?days=7` lists the kept earthquakes of the last days (1 to 30), newest first, each with its alert radius (`alert_radius_km`) and the places within it, the shakemap link (`https://static.bmkg.go.id/{file}`) and the disasters declared from it, with the poll status (`stale` after 30 minutes without a good poll). A disaster declared from one sends `earthquake_id` (`POST /api/ra/crises`) and carries `earthquake`; the hazard is the workbook's earthquake (`hazard_code`, *Gempa Bumi*, H03). It still waits for someone else's approval.
- **Settings.** Sites configuration › Earthquakes (`GET/PUT /api/admin/sites-config/bmkg`): on or off and the minimum magnitude (3.0 to 9.0), logged as `ra.bmkg_settings_updated`.
- **Attribution.** BMKG's terms require BMKG (Badan Meteorologi, Klimatologi, dan Geofisika) to be credited as the source wherever the data is shown: the API returns `source` and `source_url`, and the map, the list and the email show them.

### Past disasters from BNPB's DIBI (Historical of occurrence)

BNPB's **DIBI** (Data Informasi Bencana Indonesia, `https://dibi.bnpb.go.id/superset/dashboard/2/`) lists Indonesia's past disasters per regency. The RA's hazard page uses it to suggest the **Historical of occurrence** rating (`services/ra/dibi.py`, 17 Nov 2026, migration `f3a9c5e7b1d2`, after `c5a8e1d3f7b2`).

- **Reading it.** DIBI is an Apache Superset dashboard open to anonymous visitors, without an official API. The backend reads it the way the dashboard does, never from the browser. It opens the dashboard page (session cookie), takes a CSRF token when one is handed out, reads the table chart's columns (`GET /api/v1/dashboard/2/charts`, chart 51 *Tabel dampak kejadian bencana*), then asks `POST /api/v1/chart/data` for one year at a time (the chart answers at most 50 000 rows). Each row read is kept in `ra_past_disasters` by DIBI's id (date, province, kabupaten and its BPS code, disaster type and category, `is_bencana`, events, deaths, missing, injured, displaced, damaged houses). A year read replaces that year's rows. When DIBI doesn't answer a whole year within `DIBI_TIMEOUT_SECONDS` ("timed out"), that year is read month by month, twelve small queries, each tried twice (`dibi.read_year`). A month that still fails fails the year, with the month in the error ("2019: May, timed out"), and the year keeps what was read before.
- **The schedule.** `flask ra run-reminders` (every 30 minutes, the `scheduler` service) also reads DIBI when it is due, every `dibi_every_days` days (7 by default). After a failure it tries again after 6 hours, and a failure never stops the reminders. A read takes the current and the previous year and every year of the window (`dibi_years`, the last 10 years) not read yet. When the first year fails the others aren't tried, so a DIBI that is down doesn't hold the run. `flask ra sync-dibi [--year 2026] [--from DIR]` reads it now (`--from` reads `<year>.json` files, for tests and offline use). `DIBI_SCHEDULED=false` stops the scheduled read (the tests set it). The server must be allowed to reach `DIBI_BASE_URL`.
- **The suggestion.** `GET /api/ra/locations/{id}/past-disasters` counts the building's disasters over the window per RA hazard and gives the rating of the workbook's scale (once in 10 years 1, 2 to 5 times 2, 6 to 9 times 3, 10 to 14 times 4, 15 or more 5). Only rows with `is_bencana` count. The building's city is matched to DIBI's kabupaten without the Kabupaten, Kab., Kota Adm. or Kota Administrasi prefix ("Jakarta Selatan" matches "Kota Adm. Jakarta Selatan", "Kabupaten Bogor" matches "Bogor", "Kota Bogor" stays the city, "Kabupaten Kepulauan Seribu" matches "Kab. Adm. Kepulauan Seribu"; `dibi.city_keys()` lists the candidates and `dibi.regency_of()` picks the held one, for the suggestion and the records table alike). A DIBI category counts for the hazard RA configuration > API settings maps it to. By default Banjir counts for H01, Tanah longsor for H02, Gempa bumi for H03, Tsunami for H04, Puting beliung for H05, Cuaca ekstrem for H06 and Erupsi gunung api for H08, and the others for none. It is a suggestion. The assessor still rates.
- **RA configuration > API settings** (`GET/PUT /api/admin/ra-config/dibi`, `ra.config.view` / `ra.config.manage`, audited as `ra.dibi_settings_updated`) switches the scheduled read on or off, sets every how many days and how many years, shows the last read, its error and the rows kept, and maps each DIBI category read to an RA hazard or none. `POST .../dibi/read` makes the scheduler's next run read it.
- **Every DIBI column is kept** (migration `30f7dfc5a8fc`, 15 Dec 2026). DIBI's table chart (dashboard 2, chart 51) answers 27 columns, and its Excel and CSV downloads use the same display names; `dibi.FIELDS` maps each column name and `dibi.LABELS` each display name to the same field of `ra_past_disasters`: `id`; `dt` "Tanggal / Waktu Kejadian" → `occurred_at`; `minggu` "Minggu" → `week`; `bulan` "Bulan" → `month`; `tahun` "Tahun" → `year`; `id_provinsi_sdi` "Kode Provinsi" → `province_code`; `provinsi` "Provinsi" → `province`; `id_kab_sdi` "Kode Kabupaten" → `regency_code` (an older chart called it `id_kab_bps`, still read; reads from the chart left it empty before); `kabupaten` "Kabupaten" → `regency`; `id_tipe_bencana` "Kode Jenis Kejadian" → `kind_code`; `jenis_bencana` "Nama Kejadian" → `kind`; `kategori_bencana` "Jenis Bencana" → `category`; `is_bencana` → `is_disaster`; `jumlah_kejadian` "Jumlah Kejadian" → `event_share` (as BNPB gives it, 0.5 for a split disaster; `events` stays at least 1); `meninggal` → `deaths`; `hilang` → `missing`; `luka_sakit` "Luka / Sakit" → `injured`; `menderita_mengungsi` → `displaced` (BNPB gives affected and displaced as one number); `rumah_rusak_berat`, `rumah_rusak_sedang`, `rumah_rusak_ringan` → `houses_heavy`, `houses_moderate`, `houses_light` (and `houses_damaged` stays, as their total, for the Historical card); `rumah_terendam` → `houses_flooded`; `pendidikan_rusak` "Satuan Pendidikan Rusak" → `schools_damaged`; `rumah_ibadat_rusak` → `worship_damaged`; `fasyankes_rusak` "Fasilitas Pelayanan Kesehatan Rusak" → `health_damaged`; `kantor_rusak` → `offices_damaged`; `jembatan_rusak` → `bridges_damaged`. Counts are integers, the share a decimal, codes text. The record as BNPB sent it is kept too, in `source_row` (JSON), so a column BNPB adds later isn't lost. The chart has no cause, description, chronology, farmland, roads or areas, so none are kept.
- **RA configuration > Hazards and guides > Data sources** (`services/ra/hazard_links.py`, `ra.config.view`, saved with `ra.config.manage`). Which records of each source count as each hazard: BNPB's categories and GDACS's event types (one hazard or none each), and BMKG's earthquakes and weather warnings, NASA FIRMS, WHO's outbreak news and OpenAQ's air quality (always one hazard). `GET /api/admin/ra-config/hazard-links` lists per source every value with its hazard, the records stored and the newest one's date; `PUT` saves every source at once (`ra.hazard_links_updated`). Live, not part of a version. Stored where each source reads it (`dibi_hazards`, `gdacs_hazards`, `weather_hazard`, `quake_hazard`, `firms_hazard`, `who_hazard`, `openaq_hazard`; `quake_hazard` empty means the hazard named for earthquakes). The source settings APIs still accept their mapping fields, and leave the mapping as it is when a field isn't sent. The former page Master data > Master hazard is switched off (migration `9b2e5d7a1c34`).
- **RA HO and RA Branch > Historical data** (`services/ra/historical.py`, `api/ra/historical.py`; `ra.access` or `ra_branch.access`, menus `ra.historical_data` and `ra_branch.historical_data`, migration `9b2e5d7a1c34`, which switches off the former Master data item). `?kind=ho|branch` names the module: the Building filter, the buildings nearby and their count show only that side's buildings the user may see (those of the RAs they take part in and their access scope, as Monitoring; BCM sees all). The records are the same for everyone; a NASA FIRMS day of a building the user may not see shows without the building. Every record BCM Tools keeps, one source per tab: `GET /api/ra/historical-data/<tab>` with `<tab>` one of `bnpb`, `earthquakes`, `weather`, `gdacs`, `fires` (one row per building and day: FIRMS points are kept 7 days), `sites`. Every tab takes `?q=&hazard=&province=&city=&building=&year_from=&year_to=`, BNPB also `&event_type=&hazard_type=&nearby=with|without`; `?sort=&order=` (a sortable column, newest first by default) and `?page=&page_size=` (25). The answer has the tab's `columns` (key, label, kind, group) and per row `year`, `month`, `month_name`, `values`, `nearby` and `source_url`. Times of BMKG, GDACS and Sites are shown in WIB. The hazard is an RA hazard matched through the tab's mapping; a place filter on BNPB uses its province and regency, on the point sources the buildings of that place nearby. Buildings nearby: BNPB the buildings in the record's regency or city, earthquakes within `bmkg.alert_radius_km(magnitude)`, GDACS within `gdacs_radius_km`, weather warnings over the building (`weather.covers`), Sites the buildings the event affected (`.../<tab>/<id>/buildings` lists them). `.../<tab>/export` downloads every matching row and every column as `<Tab name> - <date>.xlsx` (BNPB also its record number and codes; at most 100,000 rows), `.../filters` what the filters offer (the hazards of each tab whose type of event is Disaster). Weather levels follow the CAP severity: Moderate Waspada, Severe Siaga, Extreme Awas. The records table below is no longer used by the frontend; its routes stay until no deployed frontend calls them.
- **The records table** (until 15 Dec 2026 in RA configuration > API settings, now Master data > Historical data; copied from the SITES repos at BE-SITES `5728084`, 2 Dec 2026: `services/ra/dibi_records.py`, migration `b4e8c2a6d0f1` for the index `ix_ra_past_disasters_newest`). `GET /api/admin/ra-config/dibi/records` lists the stored records by area (DIBI's Kabupaten and province, as stored), with how many times each happened and how many buildings in service are affected (matched by city as the suggestion does). `?q=` searches the area, the Name of Hazard and the Type of Hazard; `?event_type=&hazard_type=&hazard=&year=&affected=` filter; `?sort=area|times|affected_buildings&order=`, `?page=&page_size=` (at most 100). `.../records/area?area_key=` gives what happened in one area (per type and name of hazard, year and month of `occurred_at`, the newest year and month first; the opened area sorts its columns in the browser, a sort by Year or Month keeping year then month, any other column with year and month as tiebreak) and its buildings (code, name, type and city; the page lists them in a dialog with a table when the Affected buildings number is clicked), `.../records/filters` what the filters offer, `.../records/export` the whole result as `dibi-records-<date WIB>.xlsx` (sheets Areas and Records, Records with Year and Month (the month's name) in the same order, at most 100,000 rows in Records, values written as text so a formula in BNPB's data stays text). All four need `ra.config.view`. The Type of Event of a record is the Disaster or incident setting of the hazard its category maps to.
- **The Historical card of the hazard rating form** (`services/ra/past_records.py`). `GET /api/ra/locations/{id}/past-disasters/records?code=H01&from=&to=` gives, per source that is switched on and linked to the hazard, `{key, name, read_at, error, total, columns, rows}` over the review years: BNPB DIBI, BCM Sites, GDACS, NASA FIRMS, BMKG weather warnings, WHO outbreak news, OpenAQ, Media Cloud and GDELT, in that order. Rows are one per month (BCM Sites: one per event), built only from what each source already stores through its own selection (the same regency, radius, city and hazard as its part of `GET .../past-disasters`): DIBI per `occurred_at` month, type of hazard and name of hazard (one record is one occurrence, as in the records table); GDACS alerts, highest level and nearest distance; FIRMS days with hotspots and hotspots; BMKG warnings and their types; WHO news items (WHO's items keep their title only, so there is no disease column); OpenAQ days above the threshold and the highest daily PM2.5; Media Cloud stories and GDELT articles with the latest headline kept for the month (both keep the latest 20 only, so older months have no headline). Every source has a **Year** then a **Month** column (types `year` and `month`: `year` a number, `month` 1–12): where a monthly source had its single month column, and first in BCM Sites (from the event's start), before *Started* with the exact date and time. Rows come newest year first, then newest month (BCM Sites: then the newest start). A link column's address is the row's `<key>_url`. `.../records/export` with the same query gives one Excel file named `<building code> <hazard code> past occurrences <from>-<to>.xlsx`: a sheet per source, the same columns (Year as a number, Month by name, e.g. "March") and every row in the same order, text cells, a bold header row in capitals. Both need the same access as `GET .../past-disasters`.
- **Importing a download.** When the server can't reach DIBI, BCM downloads the Tabular tab from dibi.bnpb.go.id and imports it in RA configuration > API settings (`POST /api/admin/ra-config/dibi/import`, Excel or CSV, logged as `ra.dibi_imported`), or runs `flask ra sync-dibi --file <download>`. A download labels the columns with DIBI's display names ("Tanggal / Waktu Kejadian", "Kabupaten", "Jenis Bencana"), which are read as its column names, also when the API sends them. A record already kept is replaced by id and nothing else is removed, since a download can be partial (DIBI's download stops at 50 000 rows, the newest first). A read whose records can't be read is an error, not an empty success. One row is one occurrence in its regency, also when BNPB splits a disaster over several regencies (Jumlah Kejadian 0.5, 0.25).

### Weather early warnings from BMKG (building map and history)

BMKG's weather early warnings (*peringatan dini cuaca*, the nowcast) show on the building map while active and are kept as history for the weather hazard, H06 *Cuaca ekstrem* by default (`services/ra/weather.py`, 18 Nov 2026, migration `c3f7a1d9e5b2`, after `b8e4f2a6c9d3`).

- **Reading them.** BMKG lists the active warnings as RSS (`BMKG_NOWCAST_URL`, its CAP feed registered with the WMO). The feed is read in English (since 23 Nov 2026, warnings read before stay in Indonesian). Each item links to a CAP 1.2 alert with the event (*Thunderstorm*, *Heavy Rain*), severity, urgency and certainty, `effective` and `expires` with their offset, the headline and description, the province and one or more polygons. `flask ra poll-bmkg` (every 2 minutes, the `scheduler` service) reads the feed every 10 minutes while it is on, and each alert not kept yet, parsed with lxml without entities or network. A failed feed or alert is reported and tried again at the next poll. `flask ra poll-weather [--from DIR]` reads now.
- **Keeping them.** `ra_weather_warnings` keeps each alert by its CAP identifier, times in UTC, with its polygons, their bounding box and the pinned places inside when read (ray casting). A warning over no place is dropped two years after it ended, those over a place are kept. BMKG sometimes publishes the same warning (same event, headline, start and end) under another identifier. That copy is merged into the warning already kept (its polygons added, the longer description kept, the places inside the whole area, its identifier in `aliases`) and isn't read again, so the warning shows and counts once (migration `b9e1d5a3c7f4` after `f7c3a9e5b2d8` adds `aliases` and merges the copies already kept). `flask ra poll-bmkg` says how many copies it merged.
- **The building map.** `GET /api/ra/weather-warnings` lists the active ones (`status=active`), the ones over a pinned place first, with the places inside now, or those over a place in the years `?from=&to=` (`status=history`, at most 200). The map draws their polygons.
- **The hazard page.** `GET /api/ra/locations/{id}/past-disasters` also answers `weather`, the warnings over the building in its review years (bounding box, then the polygons), how many days (WIB) had one and the latest five. Any building with a pin gets its history, also one pinned after the warnings were read.
- **RA configuration > API settings** (`GET/PUT /api/admin/ra-config/weather`, audited as `ra.weather_settings_updated`) switches it on or off and picks the hazard its history counts for. `POST .../weather/read` reads at the next poll. BMKG is credited as the source wherever it shows.

### Outbreak news from WHO and air quality from OpenAQ (H11 and H10)

Two more sources suggest a **Historical of occurrence** rating on the same scale, under the hazard's Probability (17 Nov 2026, migration `a7d2e9c4b6f1`, after `f3a9c5e7b1d2`). Both count over the same window as DIBI (`dibi_years`, the last 10 years).

- **WHO's Disease Outbreak News, for H11** (`services/ra/outbreaks.py`). WHO's open OData feed `GET https://www.who.int/api/news/diseaseoutbreaknews` is asked for the items carrying the country's id (`WHO_DON_COUNTRY_ID`, Indonesia's) or naming the country in their title, 100 a page. They are kept in `ra_outbreak_news` by their UrlName, each read replacing the last. WHO republished its older items in 2024, so an item's date comes from its name when that holds one ("2012_08_10b-en", "27-february-2019-...", "2004DON137" gives 2004) and from its publication date otherwise. `flask ra run-reminders` reads it once a day (`who_enabled`), and after a failure again after 6 hours. `flask ra sync-outbreaks` reads it now. The suggestion counts the country's items in the window, so it is the same for every building, and shows the latest five with links to who.int.
- **OpenAQ's PM2.5, for H10** (`services/ra/air_quality.py`). Needs a free API key in `OPENAQ_API_KEY` (sent as `X-API-Key`). For each active building with coordinates it finds the nearest station within 25 km with a PM2.5 sensor that reported in the past year (`GET /v3/locations?coordinates=lat,lon&radius=25000&parameters_id=2`), reads that sensor's daily averages over the window (`GET /v3/sensors/{id}/days`, leaving out days with less than 75 % of their hours) and keeps in `ra_air_quality` the days counted, those above the threshold (`openaq_threshold`, 55.4 µg/m³, where Indonesia's ISPU turns *Tidak sehat*), the worst and the latest day. Each unhealthy day counts as one occurrence. OpenAQ allows 60 requests a minute, so requests are a second apart and `flask ra run-reminders` reads up to 10 buildings a run, the ones never read, read more than `openaq_every_days` days ago (7) or read with another threshold first. A refused key or the rate limit stops the run, and the next run after an hour goes on. `flask ra sync-air-quality [--location-id ID]` reads now.
- **RA configuration > API settings** has a card for each. WHO (`GET/PUT /api/admin/ra-config/outbreaks`, audited as `ra.outbreak_settings_updated`) is switched on or off, counts for a chosen hazard, and `POST .../outbreaks/read` reads it right away. OpenAQ (`GET/PUT /api/admin/ra-config/air-quality`, audited as `ra.air_quality_settings_updated`) is switched on or off, counts for a chosen hazard, takes the threshold and the interval, shows whether a key is set and how many buildings are read, and `POST .../air-quality/read` has every building read again over the next runs.
- **The hazard page.** `GET /api/ra/locations/{id}/past-disasters` also answers `outbreaks` and `air`, shown under the Probability of their hazard with a **Use** button.
- **Review years per hazard** (17 Nov 2026, migration `b8e4f2a6c9d3`, after the merge `a9d3c7e5f2b4`). Each hazard's rating keeps the years its past occurrences were reviewed over, `review_from_year` and `review_to_year` (`PUT /api/ra/assessments/{id}/ratings`, both included, the to year not after this year nor before the from year). The hazard page asks `GET /api/ra/locations/{id}/past-disasters?from=&to=` with them, so DIBI, WHO and OpenAQ count over those years (without them the last `dibi_years` years, this one included). `held_from` says from which year DIBI and the station's days are kept. A Structural change copies the review years with the ratings. An **Annual review** copies nothing of the ratings and starts every hazard unrated.
- **OpenAQ's days.** Each station's daily averages are kept in `ra_air_daily` (sensor, day, value), read once per run for every building near it, so any review years can be counted and the building map can draw a station's trend (`GET /api/ra/air-quality/{location_id}/days?from=&to=`). The migration clears `read_at`, so every building is read again with its days.
- **The building map.** Under the map, the earthquake report has two more tabs. *Disease outbreaks (WHO)* (`GET /api/ra/outbreaks`) lists the country's latest 20 items, newest first, or every item of the years `?from=&to=` (at most 200), with links to who.int. *Air quality (OpenAQ)* (`GET /api/ra/air-quality`) lists each pinned place read so far with its station, the latest daily PM2.5 average and its ISPU band (Baik up to 15.5 µg/m³, Sedang up to 55.4, Tidak sehat up to 150.4, Sangat tidak sehat up to 250.4, Berbahaya above), the worst day and the days above the threshold, the worst first. Both credit their source.

### Air quality from WAQI (building map)

A second source of air quality, beside OpenAQ, from the World Air Quality Index project (19 Nov 2026, `services/ra/waqi.py`, migration `f7c3a9e5b2d8` after `e6b2f8a4c1d7`). Off until `WAQI_TOKEN` is set (`GET /api/ra/map-settings` answers `waqi_enabled`).

- **The stations of an area.** `GET /api/ra/waqi?area=` (`LOCATION_READ`) reads WAQI's station list live (`GET /v2/map/bounds?latlng=south,west,north,east&networks=all`) over one area, Jakarta by default. The areas are Jakarta, Jabodetabek, Java, Sumatra, Kalimantan, Sulawesi, Bali and Nusa Tenggara, Maluku and Papua, and All of Indonesia (`WAQI_BOUNDS`), each a box in `waqi.AREAS`. The answer names the area (`area`, with its box) and the areas to pick from (`areas`). A large area is read in parts of at most 6 by 8 degrees, six at a time (All of Indonesia is 18 parts), so it doesn't come back cut short, and each station is listed once. An unknown area is a 422. Every network is asked for, so stations WAQI's tiles left out come too. Each station comes with its AQI and US EPA band (none for a station showing `-`), when it was measured and the buildings in its area, the worst first. Stations come even when no building is pinned.
- **Affected buildings.** A station's area is a circle of `waqi_radius_km` (5.0). A building inside one or more areas goes with its nearest station that has a reading, and is affected when that station's AQI is `waqi_threshold` (101, Unhealthy for sensitive groups) or more. `places` lists each building in an area with its station, distance, AQI and whether it is affected.
- **One station.** `GET /api/ra/waqi/stations/{uid}` reads its feed (`feed/@uid`): each pollutant's AQI, the main pollutant, the station's page, `widget_city` for WAQI's widget and the sources to credit. Stations from other networks have a negative uid, and WAQI may have no feed for them. Then `station` is null with a message, not an error.
- **RA configuration > API settings.** `GET/PUT /api/admin/ra-config/waqi` (`radius_km` 0.5 to 50, `threshold` 1 to 500), audited as `ra.waqi_settings_updated`.
- **Nothing is kept.** WAQI's terms don't allow its data to be kept as cached or archived data, so no WAQI reading is stored and none counts towards the H10 suggestion (OpenAQ's days still do). WAQI answering an error or not at all is a 502 with the reason.

### News from GDELT (incident news on the building map, history)

The GDELT Project's free news monitoring, without a key (23 Nov 2026, `services/ra/gdelt.py`, migration `b1c5e9a3d7f2` after the merge `a4e7c2f9b6d1`). GDELT's GEO 2.0 API, which mapped free keywords, answers 404 since September 2026, so the map reads GDELT's older GKG GeoJSON API and the history its DOC 2.0 API.

- **Only news whose title names the hazard** (24 Nov 2026, migration `d3e7a1b5c9f2`). GDELT tags its themes from the whole article, so a flood mentioned in passing tags it too. A news place now shows only once its article's headline names the hazard (one of the hazard's keywords, `gdelt_keywords`, as whole words) **and the place itself** (the first part of GKG's name, "Bekasi, Jawa Barat, Indonesia" is "Bekasi", without Kota or Kabupaten; migration `e5b9c3d7f1a4` checks the places kept before again). GDELT puts a point on every place an article mentions, so "Banjir rendam Bekasi" keeps Bekasi and leaves out the Jakarta named only in its body. `check_titles` tries the article's address first (most Indonesian news sites put the headline in it, `/read/2026/11/23/banjir-rendam-bekasi.html`); otherwise it reads the page's `og:title`, `twitter:title` or `<title>` (300 KB at most, 8 seconds, 8 pages at a time, only public addresses, redirects included). `ra_gdelt_points.title_ok` is null until checked, then true (shown, `title` kept when the page was read) or false (left out). Up to `GDELT_TITLE_BATCH` pages (100) are read per poll, the newest first. The rest wait for the next poll-bmkg run (every 2 minutes, between the hourly reads). A page that can't be read is judged by its address alone. A hazard without keywords still needs the place in the headline. New keywords for a hazard check its places again. The status (`titles`) counts the articles kept, left out and waiting. `GET /api/ra/gdelt` articles carry `title`.
- **The building map.** `flask ra poll-bmkg` reads GKG GeoJSON every hour while GDELT is on (`gdelt_enabled`), one request per GDELT theme of each hazard (`gdelt_themes`, null for the defaults: H01 `NATURAL_DISASTER_FLOODS`, H02 `NATURAL_DISASTER_LANDSLIDES`, H03 `NATURAL_DISASTER_EARTHQUAKE`, H04 `NATURAL_DISASTER_TSUNAMI`, H05 `NATURAL_DISASTER_TORNADO` and `NATURAL_DISASTER_HURRICANE`, H08 `NATURAL_DISASTER_VOLCANO`, H09 `NATURAL_DISASTER_WILDFIRE`, H21 `TERROR`), with `geoname:Indonesia` (`GDELT_GKG_GEONAME`), over the time since the last read plus 30 minutes (24 hours at most, GKG's limit). Only city-level places (GKG `geores` 3) inside Indonesia's box are kept, so a country's or a province's centre never stands for where something happened. `ra_gdelt_points` keeps one row per article, hazard and place for 7 days. `GET /api/ra/gdelt?hazard=&days=` groups them per place with the hazards, the number of articles, the latest ten and the buildings within `gdelt_radius_km` (10 km), the places with a building first (at most 500). A theme that fails is reported and the others are read.
- **The hazard page.** `flask ra run-reminders` reads DOC 2.0 for each city of the buildings not deleted and each hazard with keywords (`gdelt_keywords`, null for the defaults, Indonesian and English words for H01 to H05, H08, H09, H14, H15, H19, H21 and H22): Indonesian sources only (`sourcecountry:ID`), the keywords OR'd with the city as news writes it ("Kota Adm. Jakarta Selatan" is "Jakarta Selatan", "Kabupaten Bogor" is "Bogor"). Each pair takes the daily article counts (`timelinevolraw`) and the latest ten articles (`artlist`). DOC searches the past year at most, so the counts are kept in `ra_gdelt_daily` (days with an article) from the first read, which takes the past year, and later reads replace the days since the last read (8 at least, for daily steps). `ra_gdelt_articles` keeps the latest 20 per pair, `ra_gdelt_reads` when each pair was read and the first day its counts cover (`held_from`). A run reads up to `GDELT_DOC_BATCH` pairs (10), never read first, then the oldest, each again after `gdelt_every_days` days (1), 5.5 seconds apart, counted from any request to GDELT (a map read just before counts too, as GDELT counts per address). An HTTP 429 is asked again once after 15 seconds. GDELT asking to slow down again (a second 429, or its "Please limit requests" text) stops the run, and a failed pair is tried again after 6 hours. `GET /api/ra/locations/{id}/past-disasters` answers `gdelt`, per hazard with keywords the articles, the days with one, the last day and the latest five in the review years. `flask ra sync-gdelt [--map-only] [--history-only] [--limit N]` reads now.
- **RA configuration > API settings** (`GET/PUT /api/admin/ra-config/gdelt`, audited as `ra.gdelt_settings_updated`): on or off, the radius (0.5 to 100 km), the interval (1 to 30 days), and the themes (GDELT theme names, capital letters, digits and `_`) and keywords (3 to 60 letters, digits or spaces) per hazard, at most 10 each. A hazard whose keywords change loses its counts, read again. One whose themes change loses its map points. Sending the defaults stores null. `POST .../gdelt/read` reads the map at the next poll and every pair again over the next runs.
- **Incident news only** (24 Nov 2026, migration `f6c0d4e8a2b5`). The map now reads and shows only the hazards set as **Incident** in Sites configuration > Disaster or incident (`map_themes`, following `crisis.hazard_types()`); disasters come from BMKG, GDACS and NASA FIRMS. Default themes and keywords for the incident hazards: H11 (`HEALTH_PANDEMIC`), H12 (`WATER_SECURITY`), H13 (`MANMADE_DISASTER`), H14 (`DISASTER_FIRE`, `MANMADE_DISASTER_HOUSE_FIRE`), H15 (`CRM_BOMBTHREAT`, `TAX_WEAPONS_BOMB`), H16 (`CRIME_COMMON_ROBBERY`), H17 (`KIDNAP`), H18 (`PROTEST`, `STRIKE`), H19 (`VIOLENT_UNREST`), H20 (`CURFEW`), H21 (`TERROR`), H22 (`MANMADE_DISASTER_POWER_OUTAGE`, `POWER_OUTAGE`), H23 (`WB_138_WATER_SUPPLY`), H27 and H28 (`CYBER_ATTACK`), all editable; the natural hazards keep their themes, read only if BCM sets one as an incident. The strict headline rule applies. Each place lists the buildings within `gdelt_incident_radius_km` (2 km, an incident is local); `gdelt_radius_km` is no longer used. From a place near a building BCM can open Declare incident, filled in from the news (the frontend). The hazard page's DOC history still covers every hazard with keywords.
- Tested with a fake GDELT only: neither the cloud workspace nor the PC's shell reaches api.gdeltproject.org.
- **The DOC history is scheduled** (every 30 minutes with `flask ra run-reminders`, `GDELT_DOC_BATCH` pairs a run), but GDELT answers HTTP 429 to every request since 23 Nov 2026, even one at a time: it is overloaded on its side. The run stops at the first refusal and tries again 30 minutes later, so the history fills in on its own once GDELT answers.

### SPAPM's Sites app (buildings and hazards sync)

SPAPM runs the Sites module (building map, disasters, incidents and their data sources) as its own app (`BE-SPAPM`, `FE-SPAPM`) with its own database and users (25 Nov 2026). BCM Tools stays the master of the buildings and the hazard list.

- `GET /api/integrations/sites/buildings` (`api/ra/integrations.py`, `services/ra/sites_export.py`) answers a snapshot to a caller sending `SITES_SYNC_KEY` as `X-Sites-Sync-Key` (no session; 404 while the key is empty, 401 for a wrong key, `Cache-Control: no-store`). It holds every building (deleted ones with `deleted_at`, so the Sites app hides them too), its contacts, occupants, recovery team and call tree, the latest RA's id, reference, year, status and highest residual level (the map), the current RA (latest approved, else latest) with each hazard's mitigation, action plan and stored levels (a disaster's instructions), the divisions, and the hazards of the active RA and RA Branch configurations by category. Who requested or approved a building is left out.
- `GET /api/integrations/sites/users?updated_since=ISO&cursor=&page_size=` (`api/ra/integrations.py`, `services/auth/sites_users.py`, the same key, 404 and 401, `Cache-Control: no-store`) gives the Sites app the user master's HR fields: `id`, `email`, `name`, `nip`, `phone`, `directorate`, `sub_directorate`, `org_group`, `division`, `department`, `job_name`, `org_level`, `city`, `province`, `supervisor_email`, `is_active` and `updated_at`, of the users changed since `updated_since` (every user without it), by id, 500 a page (`next_cursor`). Users are never deleted here; a deactivated one is sent with `is_active` false. Never roles, permissions, passwords, the auth provider, tokens or sign-in data: the Sites app keeps its own.
- The Sites app reads it every 30 minutes and keeps buildings and hazards read-only. The snapshot holds phone numbers, so it only travels over HTTPS.
- The ngrok policy (`deploy/ngrok-policy.template.yml`) lets `/api/integrations/` through without the Vercel edge key; the backend checks the sync key itself.

### Incident news history from Media Cloud (since 2016)

Media Cloud's open-source news archive (24 Nov 2026, `services/ra/mediacloud.py`, migrations `a8e2f6c0d4b7` and `b9f3a7d1e5c8`, which reads per hazard across Indonesia) replaces GDELT's DOC history, which GDELT refuses since 23 Nov 2026. Its search API needs a free key (`MEDIACLOUD_API_KEY`, sent as `Authorization: Token …`); without one Media Cloud is off and Sites configuration says so.

- **Strict rule.** Only the hazards set as **Incident** (Sites configuration > Disaster or incident) with keywords are searched (the same keywords as GDELT's map, one list per hazard), each searched across all of Indonesia (`article_title:(perampokan OR rampok) AND language:id`, `query`), and a story counts for a city only when its **headline** names both the hazard and that city, in Indonesian. Cities are written as news writes them ("Kota Bekasi" is "Bekasi"). Disasters come from DIBI, GDACS and FIRMS.
- **Since 2016, all of Indonesia.** One search per incident hazard, `article_title:(keywords) AND language:id`, with no city in it. Each headline is then matched to the regencies and cities it names (`app/services/ra/regencies.csv`, Indonesia's 514 from Kepmendagri 2022 via idn-area-data, MIT, plus the buildings' cities; the longest name wins, so *Bandung Barat* is not *Bandung*). A headline naming none is not counted. Names that are also everyday words (Batu, Batang, Buru, Medan, Metro, Palu, Padang, Malang and a few more) count only after *Kota*, *Kabupaten*, *di*, *ke* or *dari*, capitalised. The scheduler (`flask ra sync-mediacloud --if-due`, every 10 minutes) pages through `search/story-list` (1,000 a page) a quarter at a time from 1 Jan 2016, then from the last day read, `MEDIACLOUD_BATCH` requests a run (10, 6 seconds apart, under Media Cloud's 4,000 requests a week), the hazards never read first; a quarter is always finished and its days replaced, so nothing counts twice. `ra_mediacloud_hazard_reads` keeps `held_from`, `read_until`, the stories read and how many named a city; `ra_mediacloud_daily` the stories per city, hazard and day; `ra_mediacloud_stories` the latest 20 per city and hazard. Once its history is in, each hazard is read again after `mediacloud_every_days` days (1). A refused key stops the run; HTTP 429 stops it and no hazard is read for the next 15 minutes (or the Retry-After Media Cloud sends, `mediacloud_wait_until`); a failed hazard waits 6 hours; an HTTP error keeps Media Cloud's own reason. Collections (`mediacloud_collections`, kept as `{id, name}`, sent as `cs`) narrow the sources, picked by name as in Media Cloud's own search (`GET /api/admin/ra-config/mediacloud/collections?q=Indonesia` reads its directory, `sources/collections/?name=`, e.g. *Indonesia - National* and *Indonesia - State & Local*); at least one is required (Media Cloud refuses a search without one, HTTP 422, so nothing is requested until one is picked). New collections, or new keywords for a hazard (GDELT's card), read again from 2016.
- `past-disasters` answers `mediacloud`: per incident hazard, the stories, the days with one, the last day and the latest five in the review years.
- **RA configuration > API settings** (`GET/PUT /api/admin/ra-config/mediacloud`, audited `ra.mediacloud_settings_updated`, `POST .../read`). `flask ra sync-mediacloud [--limit N]` reads now. Env: `MEDIACLOUD_API_KEY`, `MEDIACLOUD_API_URL`, `MEDIACLOUD_SCHEDULED`, `MEDIACLOUD_TIMEOUT_SECONDS`, `MEDIACLOUD_BATCH`. The server must reach search.mediacloud.org.
- Tested with a fake Media Cloud only (neither shell reaches it).

### Fire hotspots from NASA FIRMS (building map and history)

NASA's Fire Information for Resource Management System (24 Nov 2026, `services/ra/firms.py`, migration `d3e7a1b5c9f2`): the active fires the VIIRS and MODIS satellites detect, within about three hours. Its area API needs a free MAP_KEY (`FIRMS_MAP_KEY`); without one FIRMS is off (`configured` false) and Sites configuration says so. The key is in the request path, so errors never repeat the URL.

- **The building map (live, 7 days).** `flask ra poll-bmkg` reads Indonesia's box every hour from each configured near-real-time source (`firms_sources`, null for VIIRS on S-NPP, NOAA-20 and NOAA-21; MODIS can be added), over the days since the day before the last read (the last 7 the first time), in requests of up to 5 days (the API's limit, `DATE` being the first day). Hotspots of `firms_confidence` or more (nominal by default; VIIRS's l/n/h, MODIS's percentage as below 30, 30 to 79, 80 and up) are kept in `ra_firms_hotspots` (one row per source, pixel and time) for 7 days. `GET /api/ra/firms?days=` answers the hotspots near a building first, then the newest (3,000 at most, `matching` counts them all), each with its time, confidence, fire radiative power (MW), satellite and whether a building is within `firms_radius_km` (5 km), and the buildings with one (count, nearest, latest, strongest). Buildings are matched through 0.1° grid cells, so thousands of hotspots stay quick. A source that fails is reported and the others are read.
- **The hazard page (history, `firms_hazard`, H09).** `flask ra run-reminders` reads the small box around each pinned building (`firms_radius_km` plus 5 %), the past year the first time, then from its last day read up to yesterday every `firms_every_days` days (1), and keeps the hotspots within the radius per day in `ra_firms_daily` (count and strongest FRP), `ra_firms_reads` how far each building is read (`held_from`, `read_until`). One satellite counts, VIIRS on S-NPP: the standard archive (`VIIRS_SNPP_SP`) while it covers the day (FIRMS's data availability gives its last day), near real time (`VIIRS_SNPP_NRT`) after. A run makes up to `FIRMS_HISTORY_BATCH` requests (150), never read buildings first; a building's days are kept request by request, so a long first read goes on at the next run. A failed building is tried again after 6 hours. `GET /api/ra/locations/{id}/past-disasters` answers `firms`: the hotspots, the days with one, the last day, the strongest and the latest five days in the review years.
- **RA configuration > API settings** (`GET/PUT /api/admin/ra-config/firms`, audited as `ra.firms_settings_updated`): on or off, the radius (0.5 to 50 km), the hazard, the map's sources, the lowest confidence and the interval. A new radius or confidence drops the history (read again); new sources or confidence drop the map's hotspots (read at the next poll). `POST .../firms/read` reads the map at the next poll and tries failed buildings again. `flask ra sync-firms [--map-only] [--history-only] [--limit N]` reads now.
- Tested with a fake FIRMS only.

### Disaster alerts from GDACS (building map and history)

The Global Disaster Alert and Coordination System of the UN and the European Commission (24 Nov 2026, `services/ra/gdacs.py`, migration `d3e7a1b5c9f2`): alerts for earthquakes (EQ), tropical cyclones (TC), floods (FL), volcanoes (VO), droughts (DR) and forest fires (WF), each Green, Orange or Red by its expected humanitarian impact. No key. Its event search answers GeoJSON, 100 alerts a page, and leaves Green out unless asked (`alertlevel=green;orange;red`).

- **The building map (live, 7 days).** `flask ra poll-bmkg` reads the alerts of the last week every hour, every page, and keeps those inside Indonesia's box in `ra_gdacs_events` (one row per event, brought to its latest episode; an older episode never overwrites a newer one). `GET /api/ra/gdacs?days=` answers the alerts whose episode ran in the last days, Red first, then Orange and Green, within a level those with a building within `gdacs_radius_km` (100 km) first, each with its type, the RA hazard it counts for, severity, dates, GDACS's report and the buildings near it.
- **The hazard page (history).** Every alert is kept for good. `flask ra run-reminders` reads the past year once, a month at a time going back from the earliest day kept (`gdacs_held_from`), up to `GDACS_HISTORY_BATCH` requests (40) a run; a window cut short by the budget is read again next time. Each event type counts for one RA hazard (`gdacs_hazards`, null for the defaults: EQ H03, TC H05, FL H01, VO H08, WF H09, DR none). `past-disasters` answers `gdacs`: per hazard, the alerts within the radius in the review years, the highest level, the last one and the latest five.
- **RA configuration > API settings** (`GET/PUT /api/admin/ra-config/gdacs`, audited as `ra.gdacs_settings_updated`): on or off, the radius (5 to 500 km), **the event types shown** (`gdacs_types`, null for all, migration `e5b9c3d7f1a4`; every type is still read and kept, only those picked show on the map, its tab and the hazard page) and the hazard per event type (none leaves it off the hazard page). `POST .../gdacs/read` reads the week at the next poll. `flask ra sync-gdacs [--map-only] [--limit N]` reads now.
- Tested with a fake GDACS only.

### Disasters and incidents from the Sites app (historical review)

The disasters and incidents declared in SPAPM's Sites app (BE-SITES) show on the RA hazard page, under Probability, for each building they affected (4 Dec 2026, `services/ra/sites_events.py`, migration `c3e5a7b9d1f2`). The Sites app keeps BCM Tools' building ids (it pulls them from `/api/integrations/sites/buildings`), so its events name the same buildings.

- **Reading.** `GET {SITES_URL}/api/integrations/bcmtools/events` with `SITES_PULL_KEY` (default `SITES_SYNC_KEY`, the shared secret; the Sites app's `BCMTOOLS_SYNC_KEY`) as `X-Sites-Sync-Key`, 500 events a page. `flask ra run-reminders` reads when due (`sites_events_every_minutes`, 30 by default): what changed since the last good read (`updated_since`, 5 minutes of overlap), and everything once a day, which also removes what the Sites app no longer lists. `flask ra sync-sites-events [--full]` reads now. Each page is read with `services/ra/fetch.py` (an overall limit of `SITES_TIMEOUT_SECONDS`, an 8 MB cap) and the whole read stops after 2 minutes. Only `SITES_URL` is called: the answer's `next` must be the next page number, never an address. A failure is kept as the last error (never the key) and never blocks a page.
- **Storing.** `ra_sites_events` (one row per reference: type, hazard, status, start and close, point, radius, description up to 500 characters, magnitude, `url` only as an http(s) address, `updated_at`, `read_at`) and `ra_sites_event_locations` (the buildings each affected with the distance, replaced at each read). A building id this app doesn't have is skipped and counted (`sites_events_skipped`). Pending and rejected events never come from the Sites app; a deleted one is removed.
- **BCM Tools' own disasters and incidents** (`/api/ra/crises`, the Sites menu here) still exist. The hazard page counts them too, unless the Sites app has the same reference: an event is never counted twice.
- **The hazard page.** `past-disasters` answers `sites`: per hazard of the module's active version, in the review years, the events that affected the building (reference, source, type, status, start, close, distance, `radius_km` (the radius to 0.1 km), `description` (as stored, 500 characters at most, null when there is none; for BCM Tools' own events too), magnitude, `url` to the Sites app or `event_id` for BCM Tools' own), the suggested Historical of occurrence on DIBI's scale (`historical_rating`), and how many disasters and incidents of the hazard were declared within 25 km of the building (haversine from the event point) as context. Empty while the source is off or never read; `failed` says the last read failed.
- **RA configuration > API settings** (`GET/PUT /api/admin/ra-config/sites-events`, `ra.config.view` / `ra.config.manage`, audited as `ra.sites_events_settings_updated`): on or off, every how many minutes (30 to 1,440), the last read, the last full read, the last error, the unknown building ids skipped and how many events are stored. `POST .../sites-events/read` reads everything at the next run.
- Tested with a fake Sites app only.

### Reports (Excel and PDF)

`GET /api/ra/assessments/{id}/report.xlsx` and `report.pdf` (`ra.access`; only once the assessment is approved, 409 before) are built by `app/services/ra/reports/` from one `ReportData` (`context.py`), so both always agree:

| Module | Role |
|---|---|
| `excel.py` | The official workbook filled in: `templates/ra_head_office_2025_r4.xlsx` (*HO Risk Assessment Location 2025 r4*) or `templates/ra_branch_2025_r4.xlsx` (*Cabang rev4*), with the cell map of each (`LAYOUTS`). LRP (front): building or branch, region, LIC/LICOM, the sign-off statement and boxes (name, designation, date, and "Approved in BCM Tools …" with any comment), five floor-warden slots (more go to "Floor Warden 6 dst"), hospitals, police and fire brigade (several are numbered in one slot), other contacts under the note. LRP(rating): the inputs, mitigation and action plan of every hazard, matched to the template's rows by number, and the risk summary (High / Medium / Low). HO only: RA Report (rebuilt from RA Summary), and the LCP sheets — occupants (Section C), continuity strategy (Section F), recovery team and call tree — whose tables grow or shrink with the location's rows, totals and print area following; a chart uploaded in RA configuration > Team diagrams replaces the picture on the recovery team and call tree sheets. The branch workbook has no LCP sheets |
| `pdf.py` | ReportLab, in the workbook's order: Sections A and B with the sign-off boxes, Section D (gross and residual levels coloured), the risk summary and heat maps (residual only for branches), the location continuity plan (for branches too, with the recovery team structure and call tree charts of RA configuration > Team diagrams) and the sign-off history. A header marks an assessment that is not approved yet |
| `app/services/reports/xlsx_editor.py` | XML-level edits openpyxl can't make without losing drawings and drop-down extensions: write cells, rebuild a block of rows (styles, heights and merges copied from template rows), estimate row heights for wrapped text, drop parts, replace a sheet's picture |

Before filling, a copy of each template is cleaned of what belongs to the sample it was saved with: reviewers' comments and their authors, the RA Report pivot cache, the links to other files (their formulas now read this workbook's own sheets, e.g. `[1]Rating Code` → `Rating Code`) and the signature pasted into the sample's sign-off box; the document properties name BCM Tools. Every formula is then re-cached by the shared engine, which reproduces every value saved in both templates (`tests/ra/test_ra_reports.py`). Building a workbook takes about 2 seconds.

### Import from Excel

`app/services/ra/imports.py`, `POST /api/ra/imports/preview` and `POST /api/ra/imports` (`ra.edit` for the HO workbook, `ra_branch.edit` for the Cabang one). **Template** (`GET /api/ra/imports/template?kind=`): the empty workbook to fill in, built like the export of an RA with nothing in it (`reports/excel.py:build_template`, `context.blank_report_data`), so it has the official sheets, formulas and layout, the hazards and sign-off boxes of the active configuration, and none of the HO sample's building, people or ratings (the HO master in `templates/` is the filled Griya sample). Named `RA_Import-template_HO_<version>.xlsx` or `RAB_Import-template_Cabang_<version>.xlsx`. The import reads it back as empty. It reads the official workbook as BCM fills it by hand, or as BCM Tools exports it, in two steps: the **preview** reads it and saves nothing; the **import** sends the same file with the import dialog's choices (`options`, `ImportOptions`) and saves through the same services as the pages, so every check applies (a new building waits for approval, one RA per building per period, the access scope, the LIC is the person who imports). Everything is checked before anything is saved. Audited as `ra.workbook_imported` (Buildings group of RA activity).

| Workbook | Read into |
|---|---|
| LRP (front) F10, M10, F11 (branch) | Name, address, region |
| LIC and LICOM cells ("Bp. Legiran HP: 0813…") | Name and phone split; the name matched to BCM Tools users (suggested on the import dialog) |
| Sign-off boxes | Names, designations and dates shown on the import dialog; the earliest date suggests the assessment date |
| Floor Warden 1–5, Floor Warden 6 dst (BCM Tools' own numbered list), Rumah Sakit, Polisi, Damkar | Emergency contacts (several numbered names, phones and addresses in one slot become several contacts) |
| LRP(rating), by the "No." column | Every hazard's inputs (N/A or 1–5), existing mitigation and action plan, matched to the active configuration's hazards by number. HO after-mitigation probability is read from Q (P where Q is blank) |
| LCP-Profil Pengguna Gedung + Strategi Keberlanjutan Bisnis (HO) | Occupants: Section C and F rows matched by order or unit name; a unit named like a division in the division list is linked to it (its MTD then follows the list) |
| LCP-Recovery Team Structure (HO) | Recovery team: rows before the first level 2 heading are the Location Recovery Team, then DAT, ERT and Core Support Team; a role written once applies to the rows under it; floor wardens by floor become "Floor Warden (lantai B1)" |
| LCP-Call Tree (HO) | Call tree per level; a caller in a merged cell or over two rows ("Albert Suhandinata" / "/ Crispina Arumardi (Alt.)") applies to its whole block; lines in one cell are joined with " · " |

**What the import needs.** The file: an `.xlsx` (not `.xls`) of 10 MB or less, made from the HO 2025 r4 or Cabang rev4 template (or downloaded from BCM Tools), with its **LRP (front)** and **LRP(rating)** sheets named and laid out as in the template (the import reads fixed cells: no rows or columns inserted above or left of them) and the hazard numbers 1–33 in the "No." column.

**Strict checks, as SCCA's import.** Each note has a `level`. An `error` is a required input that is missing or can't be read: the building name (F10), the address (M10), the branch region (Cabang F11), the LIC name and the LICOM name and phone (the LIC and LICOM cells), a rating that isn't N/A or 1 to 5, a sign-off box date that isn't a date, an emergency contact without its phone, group, floor or address, and an occupant count that isn't a number (or more disabled or pregnant employees than employees). The preview returns `errors` (the count) and `can_import` (no error), the dialog lists the errors with their sheet and cell and keeps Import off, and `POST /api/ra/imports` refuses the workbook (`422` on `file`: "Fix the workbook and upload it again: [LRP (front) F10] Building name: required. …", the first eight). A `warning` is imported, or left for the form: a hazard not rated yet or without its row, a hazard number not in the configuration, the workbook's LIC not being the importer, a recovery team or call tree row kept with "-", a numbered contact without its name, a unit only in Section F, a division's MTD replacing the workbook's. The migration keeps listing every note as a problem.

What else the workbook may lack:

| Data | Where | If it is missing |
|---|---|---|
| Building or branch name, address | LRP (front) F10, M10 | Required (an error) |
| Ratings, existing mitigation, action plan | LRP(rating), each hazard's row | The hazard starts unrated (a warning) |
| LIC and LICOM ("Name HP: 0812…") | LRP (front) LIC and LICOM cells | Required (an error); the LICOM is still picked as a user and the phones confirmed on the import dialog |
| Branch region ("Nama Region Cabang") | Cabang LRP (front) F11 | Required (an error). Kept as the **Region Description**; the region and area are picked from the directory unless the text names one of its regions |
| Sign-off dates | The sign-off boxes | The assessment date is today, editable |
| Emergency contacts | Section B slots | Not imported. A slot with some values but without its phone, group, floor or address is an error |
| Occupants, recovery team, call tree | HO LCP sheets | Not imported (branches never have them) |

**Upload Excel on a draft** (23 Nov 2026, as SCCA's). `POST /api/ra/assessments/{id}/import/preview` and `POST /api/ra/assessments/{id}/import` (the draft's assessor or LICOM, while it is open, `get_editable`) replace the draft's hazard ratings, existing mitigation and action plans with the workbook's (`imports.apply_to_draft`). A hazard without a row in the workbook is emptied. The building, reason, dates, LIC, LICOM, signers and review years stay. `replace_profile=true` replaces the building's contacts (and LCP sheets, HO) too. The workbook must be of the draft's kind ("This is the Cabang workbook. This RA takes the HO one."), errors refuse it as for the import, and a workbook naming another building is a warning. A draft on an older configuration version whose hazards the workbook's don't match is told to move to the active version first. Audited as `ra.draft_replaced_from_workbook` (Assessments group of RA activity, where `ra.gdelt_%` also joins the Configuration group).

**One workbook per import, the reason first.** The dialog opens from **Import from Excel** in the page actions of RA HO › New assessment for the HO workbook and of RA Branch › New assessment for the Cabang one, as SCCA's Upload Excel (Manage has no import button since 23 Nov 2026; `?import=1` on Manage opens New assessment with the dialog) (Master building has no import since 18 Nov 2026). It asks the reason for assessment before the file. A New building sends the building's details (`location`), or the registered building of that name when it has no RA yet (`location_id`). An Annual review or a Structural change sends the registered building picked (`location_id`). The preview's `existing` is the registered building matched by name, with `has_final` and `open_assessment` (id, ref. no., period, status and revision state), so the dialog can preselect it or say why it can't be a new building. A registered building with an RA in progress (draft or in approval) gets no new RA. The API refuses it anyway (the reason rule above). Several workbooks at once go through the migration.

Always asked on the import dialog: first the reason for assessment, then for a new building, the province, city and district (the postal code is filled in from the end of the address when it ends in five digits) and, for a branch once the directory has regions, its region and area, or for an Annual review or a Structural change, the registered building; for the RA, the assessment date, the LICOM as a user and the two mobile numbers (each filled in when the workbook gives it).

**Every value is sanitised before use** (`app/services/sanitize.py`, `clean_text`, in the import's `_text`): what was written is kept, notes and text that starts like a formula included, but Unicode is normalised (NFC), control characters and invisible ones (zero-width spaces and joiners, byte-order marks, soft hyphens, bidirectional overrides that make text read differently from what it holds) are dropped, a tab or a look-alike space becomes a plain space, line breaks become one kind and lines are trimmed (spacing inside a line stays as written). The uploaded file's name is reduced to its last path part, cleaned and capped at 255 characters before it is shown or logged (`clean_filename`). On the way out, the RA and SCCA Monitoring Excel exports write any text that starts like a formula (`=`, `+`, `-`, `@`, tab, carriage return) as a text cell (`append_safe`), so a typed or imported value never runs as a formula in Excel (OWASP formula injection); the RA workbook download already writes text as text. The template's prompts (`[Isikan …]`, `Contoh: …`) count as empty. N/A, `-` and TBA count as empty for phones and counts. A recovery team or call tree row keeps what the workbook writes, notes included ("Sesuai Tab LRP (front)", "(Sesuai Shift)", "Sesuai dokumen BCP masing-masing" as a phone, "(Jika ada)"); a blank division or home phone stays blank. A row that lacks its role, name, caller or mobile is kept with "-" and a warning (as the test sample does), so no named person is lost. A contact without its phone, group, floor or address is an error. Every note names its sheet and cell.

**What the workbook doesn't have** (asked for on the import dialog or filled in afterwards): province, city, district and postal code (one address cell); organization fields and the map pin; the period and the reason for assessment; the LICOM and the signers as BCM Tools users (the workbook holds names); the Cabang workbook has no LCP sheets, so a branch's occupants, recovery team and call tree are added on its profile. **What BCM Tools doesn't import:** the risk summary text (computed), the sign-off approvals (the RA starts as a draft), the RA Report pivot, the "Floor Warden 6 dst" attachment the workbook refers to, and contacts written only in the note.

Tests: `tests/ra/test_ra_import.py` reads the Griya CIMB Niaga 2 workbook (`tests/data/ra_ho_griya_niaga_2.xlsx`), whose 33 hazards must match the sample taken from it, imports it as a new building and into an existing one, and reads back workbooks BCM Tools exported for both kinds.

### RA migration

**RA migration** (Administration > RA migration, `/admin/ra-migration`, `ra.migrate`, `services/ra/migration.py`, `api/admin/ra_migration.py`) brings signed RA and RA Branch workbooks in with the same mechanics as *SCCA migration*. A run takes the HO and Cabang workbooks mixed (.xlsx, or .zip files of them, up to 200 a run and 10 MB each) and an optional **manifest** (`GET /api/admin/ra-migration/manifest`), one row per workbook with what it doesn't say.

| The workbook lacks | Where it comes from |
| --- | --- |
| The building | The manifest's Building ID (HO-0001 or BR-0001, of the workbook's kind), else the building of the workbook's name, else a **new building**. A new one needs its province, city and district in the manifest (the zip code comes from the end of the address unless given), and a new branch its region and area from the directory. It is created approved and active with the workbook's profile |
| Assessment date | The manifest, else the earliest date in the sign-off boxes. Without either the row is blocked |
| Approval | The manifest's Approved on, else the latest date in the sign-off boxes when every named box has one. Each step whose box has a name reads *Approved outside BCM Tools* on the box's date (else the approved-on day). A step nobody signed has no signer |
| Reason | The manifest, else New building for the building's first RA and Annual review after (an Annual review renews the building's latest earlier final RA). A Structural change needs its renewal date |
| LIC, LICOM and signers as users | The user whose name or email is exactly that (the manifest's LICOM email wins), else the name is kept as text. A draft is made by its LIC when the name is one user, else by the administrator |
| Status | Final (Approved) when every hazard is rated and there is an approved-on day, else draft with the reasons listed. The manifest's Status, or *Import as draft instead* on the page, makes it a draft |

`POST .../preview` says what a run would do with each workbook and saves nothing (`state` is ready, blocked, skipped or unreadable). A workbook of a building and year that is already in BCM Tools, or a second one in the run, is skipped. A draft of a building with an RA in progress is blocked. A run saves the ready ones oldest first, each on its own, so a later RA renews an earlier one. `POST .../runs` does it in one call. The page sends it in parts because a proxy limits a request's size (`POST .../runs/start`, `POST .../runs/{id}/files` per workbook, `POST .../runs/{id}/finish`).

A migrated RA has `migrated_at`, `migration_run_id` and `approved_outside_on` (migration `e6b2f8a4c1d7`), keeps the workbook as an attachment (`purpose = migration_source`, downloaded from its page), and a final one keeps the profile the workbook holds as its `profile_snapshot`. An existing building's profile is left as it is. `GET /api/ra/assessments/{id}` returns `migrated` (when, approved-outside day, the workbook) and the lists' summary `migrated`. Unlike the forms, old assessment dates are allowed, the reason and access scope rules aren't applied, a value that can't be read is left out and listed, and no emails are sent. Logged as `ra.migrated` per RA, `ra.migration_run` and `ra.migration_undone`.

`POST .../runs/{id}/undo` deletes the run's RAs, their attachments and the buildings it created, for 7 days, while none of its RAs was changed or renewed by an RA outside the run and none of its new buildings got another RA. The migration grants `ra.migrate` to every role holding `scca.migrate`. On a new database BCM Admin holds it too.

### Formula versions

These are the RA configuration versions above. Hazard categories, the 33 hazards, the rating guides (Lampiran Tables 1–3), the risk matrix and the suggested mitigation strategies (Table 4) are stored in `ra_formula_versions` and its child tables. The migration `2026_10_19_0350-5b7e3d2c9a41_seed_ra_formula_2025_r4` loads `migrations/data/ra_formula_v2025_4.json`, extracted from the workbook. Hazards have stable codes (`H01`–`H33`), so "copy from the previous assessment" also works across versions. RA Branch has its own version, `branch-2025-r4`, seeded by `2026_10_20_0310-3fa9b6e0c172_seed_ra_branch_formula_2025_r4` from `migrations/data/ra_formula_branch_v2025_4.json` (the HO hazards and Lampiran tables, which are identical in both workbooks, with the branch short names, instructions, sign-off statement, CIM note and matrix). Each kind has one active version. Hazard groups and hazards are named in English (the migration `b2f7c4e9a1d3` translates the workbooks' Indonesian names, `migrations/data/ra_hazards_en.json`; a name BCM changed is kept). The rating guides and the mitigation examples are in English too (`a4c9e2f7b1d5`, `migrations/data/ra_guides_en.json`, also in the seed files; a text BCM changed is kept). A hazard's existing mitigation measures and action plan take up to 3,000 characters each. Codes are numbered per kind, `V.04`, `V.05`, … (RA and RA Branch can both have V.04; the migration `c5e2b8d4f1a6` renamed `2025-r4` / `branch-2025-r4` to `V.04`); a new draft takes the next number, and its code is edited on Administration > RA configuration > Versions. The admin API takes `?kind=` with a code.

**Moving a draft to the active version (as SCCA's).** An RA keeps the version it was created on, so a hazard description or guide changed in a newer version doesn't show on an older RA. A **draft** on an older version can move to the active one of its kind (`POST /api/ra/assessments/{id}/move-version`, edit rights on its side; the RA's `latest_version` and `can_move_version` say when): it takes that version's hazards and descriptions, rating guides, risk matrix, statements and sign-off steps. Ratings of a hazard the new version still has (same code) stay; ratings of a hazard it dropped are cleared; sign-off steps it no longer has are dropped and a signer who may no longer sign a step is cleared; the RA is recalculated. The response's `cleared` lists what to redo, and the move is logged (`ra.version_moved`). An RA in approval or final stays on its version.

### Tables

| Table | Contents |
|---|---|
| `ra_formula_versions` | Code, kind, name, status (draft / active / retired) and active flag, notes, copied from, started / requested / published by and when; instructions, sign-off statement and CIM note (Indonesian and English), hazards introduction, building type description, sign-off role labels and titles (JSON) |
| `ra_version_divisions` / `ra_version_diagrams` | A configuration version's division list (number `ref`, name, MTD band, critical rating, active) and its uploaded team charts (`ra_divisions` and `ra_diagrams` are the old, read-only tables) |
| `ra_assessment_windows` / `ra_window_exceptions` / `ra_window_notices` | A version's assessment windows, the window exceptions, and the window emails sent |
| `ra_job_runs` | Each run of `flask ra run-reminders` (started, finished, skipped, error, result counts), kept 90 days, for the BCM Control Centers' health panel |
| `ra_settings` | The reminder rules (one row): on/off, first reminder, repeat, escalation, extra addresses, renewal notice days, overdue repeat, sending window |
| `ra_notices` | Each renewal or overdue notice sent for an approved assessment |
| `ra_access_rules` | RA configuration > Access scope: who (levels or named users, with validity) may pick, see and generate for which locations (own or picked directorates, kinds, reasons, renewal statuses, highest residual), and the LICOM levels of a generated annual review |
| `ra_locations` | Kind, building ID (`code`: `HO-0001…` head office, `BR-0001…` branches; numbered per kind from `ra_location_counters`, so an ID is never reused), name (unique per kind), address, province, city, district, zip code, region description (a branch's own words for its region, free text), organization (directorate, sub directorate, group `org_group`, organization level `org_level`, division, department), region and area (branches, from the region directory), map pin (`latitude`, `longitude`, WGS 84, six decimals, both or neither), active flag |
| `ra_assessments` | Location, period, `RA-<period>-NNNN` / `RAB-<period>-NNNN` reference, reason for assessment (`annual_review`, `new_building`, `structural_change`), dates, LIC/LICOM, result snapshot (rated count, highest gross and residual level, completed at), sign-off status, current role, submitted / approved / returned (with comment), the profile kept at the final approval (`profile_snapshot`) |
| `ra_ratings` | One row per hazard: the eleven ratings (0 = N/A, `NULL` = empty), mitigation, action plan (`cim_ref_no` stays in the table but is no longer asked for, returned or printed), computed gross and residual ratings and levels |
| `ra_signoffs` | One row per role — HO: prepared by (LIC), acknowledged by (unit), reviewed by (Alt. LICOM), acknowledged by (BCM); branch: prepared by (BOSM), approved by (BM), reviewed by (NRSOH) — with the assigned signer (`users`), designation, the approval (time, date, who pressed it, comment) and the reminder clock (reminders sent, last reminded, escalated) |
| `ra_comments` | Review comments on an RA's tabs while it is in approval: tab, text, author and the step they wrote it as (`author_role`, `admin` for BCM); kept after a rejection |
| `ra_signoff_events` | Sign-off history: submitted, approved (per role; on the signer's behalf with `for_user_id` and the evidence), returned, signer changed (`reassigned`, from `for_user_id` to `to_user_id`), with user, comment and time |
| `ra_attachments` | Files kept with an RA: the evidence of an approval on the signer's behalf (checked by content, at most 10 MB) |
| `ra_location_contacts` | Section B: floor wardens, hospital, police, fire brigade, other |
| `ra_location_occupants` | Section C (division from the list, floor, directorate, unit name, company, employees, disabled, pregnant and due dates, shift work) and Section F (MTD, BCP yes/no, alternate work location yes/no, remarks) for the same unit |
| `ra_location_recovery_team` | Team (Location Recovery Team = level 1; Damage Assessment, Emergency Response and Core Support teams = level 2), role, name, mobile, home phone. A role with several people is repeated on each of their rows (in order); the workbook and the PDF write it once |
| `ra_location_call_tree` | Level 1–3, caller, contact, division, mobile, home phone. A caller who calls several contacts is repeated on each of their rows (in order); the workbook and the PDF write it once |
| `ra_wilayah_cache` | The region list's answers by path, kept 30 days |
| `ra_nearby_cache` / `ra_nearby_usage` | The nearby emergency places per position, radius and places per kind with their source, kept 7 days / the day's answered calls |
| `ra_emergency_place_areas` / `ra_emergency_places` / `ra_geoapify_usage` | The cities the emergency places are read for / the places, with Geoapify's columns and the admin's / the Geoapify credits spent on a day |
| `ra_crisis_events` | `DS-<year>-NNNN` (disaster) or `IC-<year>-NNNN` (incident), hazard code, location (optional), point, radius in metres, description, start, open/closed, closed by/at with a note, declared by |
| `ra_hazard_types` | Whether a hazard (by code) is a disaster or an incident; a hazard without a row follows its category (Natural disasters are disasters) |
| `ra_crisis_updates` | Disaster history: declared, updated (what changed), note, closed, reopened — user, note, time |
| `ra_outbreak_news` | WHO Disease Outbreak News items about the country (by UrlName): title, DON id, the date it is about and its publication date. Counted for the epidemic hazard's suggestion |
| `ra_air_daily` | One OpenAQ sensor's PM2.5 daily average per local day, shared by the buildings near it. Counted over a hazard's review years and drawn as the building map's trend |
| `ra_air_quality` | Per building, PM2.5 at the nearest OpenAQ station: the station and its distance, the threshold, the days counted and those above it, the worst and the latest day, when it was read and why not. Counted for the air quality hazard's suggestion |
| `ra_weather_warnings` | BMKG's weather early warnings (CAP alerts, by identifier): event, headline, province, severity, effective and expiry times, polygons and their bounding box, and the pinned places inside when read. `aliases`, the other identifiers of the same warning merged into it. On the building map while active, and counted over a building for the weather hazard's history |
| `ra_past_disasters` | BNPB's DIBI records (by DIBI's id): date, province, kabupaten (and its BPS code and matching key), disaster type and category, whether it is a disaster, events, victims and damaged houses. Counted per regency for the Historical of occurrence suggestion |
| `ra_earthquakes` | BMKG earthquakes kept (magnitude 5.0 or more, or felt): UTC time and epicentre (`source_key`, unique), magnitude, depth, region, tsunami potential, where felt, shakemap, the feeds that listed it and BMKG's records, when BCM was emailed and about which places; `ra_crisis_events.earthquake_id` links a disaster declared from one |
| `ra_playbooks` / `ra_playbook_steps` | Per hazard code: reviewed flag, who saved it; steps by phase (immediate, stabilise, recover) in order |

### Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/ra/formula` | Active version of a kind (`?kind=branch`; default `head_office`), or `?version=<code>` (the one an assessment was created on): its inputs, sign-off steps (`signoff_steps`), categories, hazards, rating guides, matrix, mitigation examples and texts |
| `GET` | `/api/ra/org-options?sub_directorate=` | A head office building's Region and Group: the Sub Directorates, and one's Directorates and Groups |
| `GET` | `/api/wilayah/{provinces\|regencies/{id}\|districts/{id}\|villages/{id}\|postal-codes/{code}\|paths/{id}}` | The region list behind a building's address (cached; location read permissions) |
| `GET` | `/api/ra/nearby-emergency?lat=&lng=` (or `province=&city=&regency_code=` without a pin), `/api/ra/locations/{id}/nearby-emergency` | The hospitals, police and fire stations from the emergency places table |
| `GET` | `/api/ra/emergency-places?osm_ref=...` | What the places of some contacts show now (location read permissions) |
| `GET/PATCH` | `/api/ra/emergency-places/{id}` | An emergency place, and a BCM Administrator's correction of it (`ra.manage` or `ra_branch.manage`) |
| `GET` | `/api/integrations/sites/emergency-places` | The emergency places for the Sites app (`X-Sites-Sync-Key`) |
| `GET` | `/api/integrations/sites/users` | The users' HR fields for the Sites app (`X-Sites-Sync-Key`) |
| `GET` | `/api/ra/building-types` | Head office building and branch, with the description RA configuration gives each |
| `GET` | `/api/ra/divisions?kind=` | The active divisions of the module's active version |
| `GET` | `/api/ra/windows/current?kind=` | What can be started today (see *Assessment windows*) |
| `GET` / `POST` / `PUT` / `DELETE` | `/api/ra/window-exceptions?kind=` (`/{id}`) | The window exceptions (`ra.window.exception` / `ra_branch.window.exception`) |
| `GET` | `/api/ra/control-center/overview?kind=` | The BCM Control Center's Overview (`ra.control_center.view` / `ra_branch.control_center.view`; see *BCM Control Center*) |
| `POST` | `/api/ra/calculate` | Preview hazard results, issues and warnings without saving (`?kind=`) |
| `GET` | `/api/ra/map-settings` | Tile server URL, attribution and max zoom for the location maps, and whether WAQI's air quality stations can be shown (`waqi_enabled`) |
| `GET` | `/api/ra/diagrams/{recovery_team\|call_tree}?kind=` | The team chart as an image (uploaded, else the workbook's) of the active version, or `?version=<code>`, with an `ETag` |
| `GET` | `/api/ra/imports/template?kind=head_office\|branch` | The empty official workbook to fill in and import, on the active configuration (`ra.edit` or `ra_branch.edit` for that kind) |
| `POST` | `/api/ra/imports/preview` | Read an HO or Cabang workbook (multipart `file`): what it holds, lacks and leaves out; saves nothing |
| `POST` | `/api/ra/imports` | The same file with `options`: create or reuse the building, save its profile, create the draft RA with the ratings |
| `GET` / `POST` | `/api/ra/locations` | List (`kind` — `head_office` by default, `branch`, or `all` for both; `q`, `region`, `active` (the building's own switch), `in_service` (active and approved, or not), `approval`, `province`; `page`/`per_page` to page it, otherwise every match) / create (`kind`, `region` for branches) |
| `GET` / `PUT` / `DELETE` | `/api/ra/locations/{id}` | Detail with its profile and assessments / update / delete (creator or `ra.manage`; `409` while it has assessments — deactivate it instead) |
| `GET` | `/api/ra/locations/provinces` | The provinces of the buildings (`kind=all`, `head_office` or `branch`), for the Buildings filter; `GET /api/ra/locations?province=` filters by one |
| `POST` | `/api/ra/locations/{id}/approve`, `/reject` | Approve (optional `note`) or reject (`note` required) a new building or its deactivation that someone else asked for (`sites.approve`). A new building is `pending` until then; making one inactive (`PUT` with `is_active: false`) only asks |
| `POST` | `/api/ra/locations/{id}/withdraw`, `/resubmit` | Withdraw a deactivation request (who asked, or an approver) / submit a rejected new building again (`ra.edit`) |
| `PUT` | `/api/ra/locations/{id}/contacts` | Replace the emergency contacts (every field required: name, phone, and a floor warden's group and floor or another contact's address) |
| `PUT` | `/api/ra/locations/{id}/occupants` | Replace the occupants and their continuity strategy (Sections C and F); disabled and pregnant counts can't exceed employees |
| `PUT` | `/api/ra/locations/{id}/recovery-team` | Replace the recovery team (role, name and mobile required, any text; home phone optional) |
| `PUT` | `/api/ra/locations/{id}/call-tree` | Replace the call tree (caller, contact and mobile required, any text; division and home phone optional) |
| `GET` | `/api/ra/assessments` | Paginated list of a kind; filters `q` (location or reference), `location_id`, `year`, `level` (highest residual), `status`, `awaiting=me`, `mine=1` (created by me) |
| `POST` | `/api/ra/assessments/new-building` | Create an RA with the reason New building together with its new building: `location` (as `POST /api/ra/locations`, map pin included), `contacts`, `occupants`, `recovery_team`, `call_tree` and the assessment's fields (no `location_id` or `copy_from_id`). All saved, or nothing; errors keyed `location.<field>`, `contacts.<n>.<field>`, …; the approvers are emailed after it is saved |
| `POST` | `/api/ra/assessments` | Create, on the formula of the location's kind; one per location and period (a Structural change may follow once that period's RA is final, `f8b2d6e4a9c3` dropped the unique key); LIC/LICOM required unless `copy_from_id` copies them, with the ratings, mitigation, action plans and review years for a Structural change (an Annual review starts unrated) |
| `GET` / `PUT` / `DELETE` | `/api/ra/assessments/{id}` | Full assessment with summary and heat maps / header, LIC/LICOM and signers (draft only) / delete (creator while a draft, or `ra.manage`) |
| `PUT` | `/api/ra/assessments/{id}/ratings` | Save hazard ratings (only the fields sent), then recompute. Draft only |
| `POST` | `/api/ra/assessments/{id}/submit` | Submit a complete draft with every signer assigned |
| `POST` | `/api/ra/assessments/{id}/approve` | Approve the current step (its signer or `ra.manage`) |
| `POST` | `/api/ra/assessments/{id}/return` | Back to draft with a comment (current signer or `ra.manage`) |
| `POST` | `/api/ra/assessments/{id}/nudge` | Email the waiting signer a reminder now (`ra.manage`, BCM board) |
| `POST` | `/api/ra/assessments/{id}/change-signer` | Give the waiting step to another signer, with a reason (`ra.manage`, BCM board) |
| `POST` | `/api/ra/assessments/{id}/approve-on-behalf` | Approve the waiting step for its signer, with a reason and the evidence (multipart; `ra.manage`) |
| `GET` | `/api/ra/assessments/{id}/attachments/{attachment_id}` | Download the evidence of an approval on the signer's behalf |
| `GET` | `/api/ra/monitoring/overview` | Monitoring cards and charts (`kind`, `q`, `region`, `level`, `state`); the cards include SCCA's groups: `waiting_submission`, `escalated`, `overdue`, `due_30`, `due_90`, and BIA's split of `due_90` into `due_31_60` and `due_61_90` (also in Renewals' `counts`, `bucket=` and each row's `renewal_band`). `state` is grouped as SCCA's: `draft` (every draft), `waiting_submission`, `need_revision`, `in_revision`, `in_signoff`, `escalated`, `approved`, `none` |
| `GET` | `/api/ra/monitoring/renewals`, `/register` | Locations with their current RA, renewal date and open RA (same filters, paginated; renewals with `counts` per bucket) |
| `GET` | `/api/ra/monitoring/bottlenecks` | RAs in sign-off by working days waiting (`kind`, `q`, `step`, paginated) |
| `GET` | `/api/ra/monitoring/regions` | The branch regions, for the filter |
| `GET` | `/api/ra/monitoring/org-values` · `/location-ras` (`.xlsx`) | The org filters; List > RA(s) of one location |
| `POST` · `GET` | `/api/ra/monitoring/renewals/generate` · `/renewals/contributors` | Generate annual review for one or many last final RAs, and its LICOM picker (`ra.edit` / `ra_branch.edit`) |
| `GET` | `/api/ra/org-values` · `/api/ra/locations/scope` | A building's organization values; the locations the access scope opens for a reason |
| `GET`, `POST`, `PUT`, `DELETE` | `/api/admin/ra-config/access-rules` (`/{id}`, `/check`) | RA access scope rules (`ra.config.view`; changes `ra.config.manage`) |
| `GET` | `/api/ra/regions` | The region directory (regions with their heads and areas), for a branch's Region and Area |
| `GET` | `/api/ra/approvals/inbox`, `/upcoming`, `/history` | My steps waiting; the ones coming to me (with `my_step` and `steps_before_mine`, nearest first); my own actions and those BCM took for me (`decision`: approved, rejected, approved_on_behalf, reassigned, submitted; `step`, `level`, `reason`, `from`, `to`, `q`; rows with `decision`, `by`, `note`). `kind`, paginated |
| `GET` | `/api/ra/approvals/board` | Every RA in sign-off (`ra.manage`; `kind`, `step`, `reason`, `wait`, `level`, `approver_id`, `date_from`, `date_to`, `q`, paginated) |
| `POST` | `/api/ra/approvals/nudge` | BCM board: remind the signers of the selected RAs (`ra.manage`; `{sent, skipped, failed}`) |
| `GET` | `/api/ra/approvals/{inbox,history,board}.xlsx` | Excel of an Approval tab, with its filters and in the table's order (`sort`, `dir`) |
| `GET` | `/api/ra/assessments/export.xlsx` | Excel of Manage (its filters) |
| `GET` | `/api/ra/assessments/{id}/report.xlsx`, `report.pdf` | The filled official workbook or the PDF report (see *Reports*) |
| `GET` | `/api/ra/map` | Every pinned building and branch with its latest RA, `is_active`, `in_service` and where its approval stands (`approval`: `{status, action}`; inactive, waiting and rejected places are listed too), the open disasters (only places in service are affected), and how many places in service have no pin |
| `GET` | `/api/ra/earthquakes?days=7` | BMKG's recent earthquakes kept (magnitude 5.0 or more, or felt), with the places within the alert radius, the disasters declared from them, the poll status and the source (BMKG) |
| `GET` / `POST` | `/api/admin/ra-migration/manifest`, `/preview`, `/runs`, `/runs/start`, `/runs/{id}/files`, `/runs/{id}/finish`, `/runs/{id}/undo` | RA migration, the manifest, the review, the runs in parts and their undo (`ra.migrate`) |
| `POST` | `/api/admin/ra-config/nearby-emergency/read-now` | Mark every city's emergency places due (`ra.config.manage`) |
| `GET/PUT` | `/api/admin/ra-config/nearby-emergency` | Nearby emergency places: on or off, radius, places per kind, the night read's settings and status (`ra.config.view` / `ra.config.manage`; the old `/api/admin/sites-config/nearby-emergency` is a deprecated alias) |
| `GET/PUT` | `/api/admin/sites-config/bmkg` | Earthquakes from BMKG: on or off, minimum magnitude, last poll (the alert radius follows each earthquake's magnitude) (`sites.config.view` / `sites.config.manage`) |
| `GET` / `POST` | `/api/ra/crises` | Disasters and incidents (`type`: disaster, incident; `status`: pending, open, closed, rejected; `decided=1`; `q`, paginated) / declare one (`sites.disaster.declare` or `sites.incident.declare`, by its type; optional `type`); it is `pending` until someone else approves it |
| `GET` | `/api/ra/crises/monitoring?type=&year=` | Disaster (or Incident) > Monitoring: counts by status, month and hazard, places affected now, the open and pending ones |
| `GET` | `/api/ra/assessment-period?kind=` | Deprecated: the assessment windows in the former period's shape |
| `GET` | `/api/ra/assessments/{id}/signoff-history.xlsx` | The sign-off history as Excel, with the review comments, for anyone who can open the RA |
| `POST` | `/api/ra/assessments/{id}/comments` | A review comment on one tab while the RA is in approval (who may comment where: *Review comments* above) |
| `GET/PUT` | `/api/admin/ra-config/step-comments` | The live *Comments on every tab* per sign-off step (`ra.config.view` / `ra.config.manage`) |
| `GET` | `/api/ra/hazard-types` | Whether each hazard is a disaster or an incident, with its default (`PUT /api/admin/sites-config/hazard-types` changes it, `sites.config.manage`) |
| `PUT` | `/api/admin/ra-config/hazard-types/<code>` | One hazard's disaster or incident, from RA configuration (live, audited, `ra.config.manage`) |
| `POST` | `/api/ra/crises/{id}/approve`, `/reject` | Approve (it opens) or reject with a reason a disaster someone else declared (`sites.approve`) |
| `GET` / `PUT` / `DELETE` | `/api/ra/crises/{id}` | The disaster with instructions per affected place / update an open one / delete one declared by mistake (`ra.manage`) |
| `POST` | `/api/ra/crises/{id}/notes`, `/close`, `/reopen` | Add an update (`ra.access`) / close / reopen (the update permission of its type) |
| `GET` | `/api/ra/playbook` | The guidebooks: every hazard with its type (disaster or incident) and its steps |
| `PUT` | `/api/ra/playbook/{code}` | Replace one hazard's steps (`ra.manage`) |
| `GET` / `POST` | `/api/admin/ra-config/versions` | RA configuration versions of both kinds (`ra.config.view`) / start the draft of a kind (`ra.config.manage`) |
| `GET` / `PATCH` / `DELETE` | `/api/admin/ra-config/versions/{code}` | One version (`?kind=` when both kinds have the code) with what blocks its publish and what the user can do / change the draft's code (e.g. `V.05`), name and notes / discard it |
| `PUT` | `/api/admin/ra-config/versions/{code}/hazards`, `/guides`, `/mitigation-examples`, `/steps`, `/texts` | Edit the draft (`ra.config.manage`) |
| `GET` / `PUT` | `/api/admin/ra-config/signers?kind=`, `/signers/{step_code}?kind=` | The default and fixed steps of the kind's active and draft versions with their live signer (`ra.config.view`) / pick or clear one (`ra.config.manage`; logged as `ra.signer_default_changed`) |
| `GET` | `/api/admin/ra-config/versions/{code}/diff` | Changes against the version it was copied from (`?against=`) |
| `POST` | `/api/admin/ra-config/versions/{code}/request-publish`, `/withdraw-request`, `/publish` | The four-eyes publish (`ra.config.manage`, then `ra.config.publish` by someone else) |
| `PUT` | `/api/admin/ra-config/versions/{code}/windows` | The draft's assessment windows and reason availability |
| `GET` / `POST` / `PATCH` / `DELETE` | `/api/admin/ra-config/versions/{code}/divisions` (`/{id}`) | A version's divisions; changed in the draft |
| `GET` / `PUT` / `DELETE` | `/api/admin/ra-config/versions/{code}/diagrams` (`/{diagram}`) | A version's team charts; replaced or reset in the draft |
| `GET` | `/api/admin/ra-config/divisions`, `/diagrams?kind=` | Deprecated: RA HO's divisions, a module's charts, of the active version (writes answer 409) |
| `GET` / `PUT` | `/api/admin/ra-config/settings` | The reminder rules |

## BIA, BCP and Organization structure

Three modules that work together: the **Organization structure** names the units, a **BIA**
(namespace `bianca`) rates each Group's business functions, and a Group whose final BIA has a
business critical function needs a **BCP**. The step-by-step guides, diagrams and known gaps of
each module are in the shared `docs/dev-plan/modul/` folder of the BCM Tools workspace (Indonesian, written
from this code; not in this repository).

| Module | Code | Statuses | Permissions |
| --- | --- | --- | --- |
| Organization structure | `app/api/admin/organization.py`, `organization_imports.py` (`/api/masterdata/organization*`); `app/services/bianca/organization.py`, `org_changes.py`, `org_imports.py` | Unit active or closed; import `preview` → `confirmed` or `discarded` | `masterdata.access`, `masterdata.organization.manage` |
| BIA | `app/api/bianca/` (assessments and approval, imports, monitoring, config, settings, Master MTD, BCM roles); `app/services/bianca/` | `draft` → `in_approval` → `final` (a returned BIA is a draft with `in_revision`) | `bianca.*`, `masterdata.mtd.*`, `masterdata.bcm_roles.*` |
| BCP | `app/api/bcp/` (plans, approval, monitoring, config, settings, scenario master); `app/services/bcp/` | `draft` → `in_approval` → `final`; `invalid` when the organization changes; `cancelled` and `superseded` are reserved and not set yet | `bcp.*`, `masterdata.bcp_scenario.*` |

- **Configuration.** BIA and BCP each have versioned configurations (one active, at most one
  draft, publication approved by a second person). A BIA or BCP keeps the version it was made
  with. The BCP baseline V1 is Template BCP Unit Kerja ver.23 (`app/services/bcp/data/template_v23.json`).
  Reminders and escalation are live settings, not versioned.
- **Organization changes.** A recorded change calls `org_impact.structure_changed` in both
  modules: BCP marks the unit's draft and in-approval BCPs Invalid
  (`app/services/bcp/org_impact.py`); the BIA hook (`app/services/bianca/org_impact.py`) does nothing
  yet.
- **Approval.** One sign-off step after another, from the version's approval template; only the
  step's user decides; BCM can remind, reassign and approve on behalf with evidence. A BIA signer
  can also decide from the email (a signed single-use link, valid 7 days); BCP sends no turn
  emails yet, only reminders and escalation.
- **Commands.** `flask bianca seed-config`, `flask bcp seed-config` (idempotent baselines);
  `flask bianca run-reminders`, `flask bcp run-reminders` (run by the scheduler, see
  `compose.yaml`); demo data: `flask bianca seed-demo`, `flask bianca seed-org-demo [--file PATH]`,
  `flask bcp seed-demo --owner EMAIL`, `flask bcp seed-monitoring-demo --owner EMAIL`.
- **Tests:** `tests/bianca/`, `tests/bcp/`.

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

These credentials are the local Compose defaults. DEV and PROD on one PC each have their own MySQL:

| | DEV (`backend`) | PROD (`backend-prod`) |
|---|---|---|
| Host | `127.0.0.1` | `127.0.0.1` |
| Port | `3308` (`MYSQL_HOST_PORT`) | `3309` |
| Database | `bcm` | `DB_NAME` in `backend-prod/.env` |
| Username / Password | `bcm` / `bcm` | `DB_USER` / `DB_PASSWORD` in `backend-prod/.env` (root: `MYSQL_ROOT_PASSWORD`) |

Use `127.0.0.1`, not `localhost`: PROD's port is bound to 127.0.0.1 only. In DBeaver set PROD's *Connection type* to **Production**, so it is coloured and asks before changes.

### Create a migration

1. Add or change a model in `app/models/` (e.g. `app/models/plan.py`) and import that module in `app/models/__init__.py` so it is loaded at startup.
2. Generate the revision against your local database:

   ```powershell
   docker compose exec backend flask db migrate -m "add plans table"
   ```

3. **Review the generated file** in `migrations/versions/`. Autogenerate misses some changes (renames, server defaults, some index changes).
4. Apply it: `docker compose exec backend flask db upgrade` (or restart the container).
5. Commit the revision with the model change.

### How migrations run on DEV and PROD

On the servers, `scripts/server/deploy.sh` backs up the database and runs `python -m app.migrate` once, as a one-off container, before the new containers start (they run with `RUN_MIGRATIONS=false`). With `compose.yaml` (DEV, and PROD on one PC) the backend container runs it on startup when `RUN_MIGRATIONS=true`. It takes a MySQL advisory lock (`GET_LOCK('bcm_migrations')`), so when several instances start at once only one applies migrations while the others wait (up to 5 minutes).

Rules that follow from this:

- Migrations run **before** the new code serves traffic, while old instances may still be running. Keep them **backward compatible** (expand first, contract in a later release): add nullable columns or columns with defaults; drop or rename only after no deployed code uses the old shape.
- Avoid long-running data migrations at startup; they delay the container becoming healthy.

## Testing and linting

```powershell
.\.venv\Scripts\pytest -n auto                     # tests, on every CPU
.\.venv\Scripts\ruff check .                       # lint
.\.venv\Scripts\ruff format .                      # format (CI runs: ruff format --check .)
.\.venv\Scripts\python scripts\ci\typecheck.py     # mypy: no error beyond the baseline
```

CI runs the same tools at the versions in `requirements-dev.txt` (what the commands above use
after the install with `--require-hashes`); docs/ci-cd.md > *Backend quality gates* says what
each check runs. To add or update a dependency, change `requirements.in` (or
`requirements-dev.in`) and recompile both lock files with the commands at the top of
`requirements.in`.

The test suite needs no external services:

- Database: in-memory SQLite (`DATABASE_URL=sqlite://`).
- Sessions: in-memory cachelib instead of Redis.
- SMTP: the `outbox` fixture replaces `mail.transport` and collects the messages.

Test a signed-in request with `sign_in`, which creates the user with the given roles and puts them in the session (with the CSRF header):

```python
from tests.conftest import ALAN, sign_in


def test_viewers_cannot_create(app, client):
    sign_in(client, ALAN, roles=["viewer"])
    assert client.post("/api/scca/assessments", json={}).status_code == 403
```

## Docker images

`Dockerfile` has two targets, both based on `python:3.12-slim` and running as the non-root user `appuser` (UID 10001):

| Target | Command | Use |
|---|---|---|
| `dev` | `flask run --debug` on port 8000, with dev dependencies | Local development (`compose.yaml`), source bind-mounted |
| `prod` | `gunicorn -c gunicorn.conf.py wsgi:app` on port 8000 | CI, PROD on one PC (`compose.prod.yaml`), the DEV and PROD servers (`deploy/compose.server.yaml`, image from ghcr.io) |

Both use `docker-entrypoint.sh`, which runs migrations when `RUN_MIGRATIONS=true` and then `exec`s the command.

Build and run the production image locally against MySQL and Redis (CI goes further: it runs
`deploy/compose.server.yaml` through `scripts/server/deploy.sh`, `scripts/ci/deploy-rehearsal.sh`):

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

Pull requests, DEV and PROD deploys and rollbacks run in GitHub Actions; the backend goes to the on-premises DEV and PROD servers through a self-hosted runner on each, the frontend to Vercel. **Setup and day-to-day use: [docs/ci-cd.md](docs/ci-cd.md).** (The earlier Azure workflows were removed on 4 Nov 2026.)

| Workflow | When | What it does |
| --- | --- | --- |
| `ci.yml` | Pull requests into DEV-BCMTOOLS / PROD-BCMTOOLS; called by the deploys; Mondays | `lint` (ruff, lock, actionlint, shellcheck, hadolint), `typecheck` (mypy baseline), `test` (4 shards, coverage), `migrations` (empty MySQL 8.4, one head, `flask db check`), `image` (Trivy, rehearsed server deploy, redeploy and rollback), `security` (pip-audit), `secrets` (gitleaks) |
| `deploy-dev.yml` | Merge into DEV-BCMTOOLS, manual | CI, image `ghcr.io/<owner>/bcm-backend:<sha>` built once (SBOM, provenance), deployed to the DEV server, status `deploy-dev` |
| `deploy-prod.yml` | Merge into PROD-BCMTOOLS, manual | `scripts/ci/prod-gate.sh` (approver, release window, same files green on DEV), CI, the DEV image on the PROD server, tag `vYYYY.MM.DD` + release |
| `deploy-server.yml` | Called by the three above | `scripts/server/deploy.sh` on the server's runner (`bcm-dev` / `bcm-prod`) |
| `rollback.yml` | Manual | The previous (or given) image on DEV or PROD, no migration |
| `codeql.yml` | Pull requests, weekly | Code scanning |

`scripts/server/deploy.sh` backs up the database, migrates once, restarts `deploy/compose.server.yaml` on the new tag, waits for `/api/health` to report it and `/api/health/ready`, watches it for 15 minutes (`MONITOR_SECONDS`), and starts the previous tag again when any of that fails. `scripts/github/apply-settings.sh` sets the branch rules, variables and secrets of both repos.

## Compatibility with the frontend

The frontend and backend deploy independently, so at any moment production may run an older frontend with a newer backend, or the reverse.

- Only add to the API: new endpoints, new optional fields. Don't rename or remove fields the deployed frontend uses.
- Remove old fields/endpoints only after the frontend that stopped using them is in `prod`.
- Database migrations follow the same expand-then-contract rule (see [Database and migrations](#database-and-migrations)).

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Container exits immediately with `set: Illegal option -` | `docker-entrypoint.sh` has Windows (CRLF) line endings. `.gitattributes` keeps files LF in git; if your editor converted it, re-save it with LF line endings. |
| `ports are not available ... 8000` (`bind: An attempt was made to access a socket in a way forbidden by its access permissions`) | Windows reserved port 8000 (WinNAT/Hyper-V excluded range; check with `netsh interface ipv4 show excludedportrange protocol=tcp`) or another program uses it. Add `BACKEND_HOST_PORT=8001` (any free port) to `backend/.env` **and** `frontend/.env`, then `docker compose up -d` in both repos. Or, as Administrator, `net stop winnat; net start winnat`. |
| `ports are not available ... 3306` | A local MySQL already uses 3306. The stack defaults to host port 3307; override with `$env:MYSQL_HOST_PORT = "3308"`. |
| DBeaver: ``Access denied for user 'bcm'@'localhost'`` | A local MySQL/MariaDB is listening on the same port, so DBeaver reached it instead of the container. Set `MYSQL_HOST_PORT=3308` in `.env`, `docker compose up -d`, and connect on 3308. See [Connect with DBeaver](#connect-with-dbeaver-local). |
| DBeaver: `Public Key Retrieval is not allowed` | Set driver property `allowPublicKeyRetrieval=true` (and `useSSL=false`). |
| `RuntimeError: Missing required environment variable: X` | Set `X`. In `dev`/`test`/`prod` `SETTINGS_ENCRYPTION_KEY` is mandatory. |
| Lost the first administrator's temporary password | `docker compose exec backend flask users set-password alanalkalifa77@gmail.com` (prompts for a new temporary password). |
| `Invalid ID or password` for a user from the Entra ID era | They have no password yet. In **Administration > Users** use *Send invitation again*, or set a temporary password. |
| `Account locked` | 5 wrong passwords: wait 15 minutes, or an Administrator uses *Unlock*. |
| Every write returns `403 csrf_failed` | The page has an old session. Reload it; if it persists, check the proxy passes the `X-CSRF-Token` header. |
| Test email fails with `535 Username and Password not accepted` | Gmail needs an **app password** (Google Account > Security > 2-Step Verification > App passwords), not the account password. |
| Emails stay `failed` with `Email is off: no SMTP provider is active` | In **Administration > Email settings**, choose **Use this provider** on a provider, then *Send again* in the outbox. |
| Resend test fails with `535` or `Invalid API key` | The username must be `resend` and the password the API key (`re_…`) with Sending access. |
| Resend test fails with `450`/`550` about the domain or sender | The from address must be on a domain verified in Resend (e.g. `noreply@bemlanja.com`). |
| Test fails with `Name or service not known` or a timeout | The server can't reach the SMTP host: allow outbound `smtp.resend.com:465` (or `smtp.gmail.com:587`) through the firewall or proxy. |
| Times in the audit log or outbox are 7 hours off | The database connection isn't in UTC. It is set on connect; if you connect through a proxy that drops it, set the MySQL server's `time_zone` to `+00:00`. |
| `The stored secret cannot be decrypted with this key` | `SETTINGS_ENCRYPTION_KEY` changed. Run `flask settings rotate-key` with the old key, or enter the SMTP passwords and API keys again. |
| Sign-in doesn't stick on PROD (`APP_ENV=prod`) | The cookie is `Secure`: open PROD through its HTTPS Vercel URL, not `http://localhost:8002`. Also check Redis is reachable (sessions live there). |
| `/api/health/ready` returns 500 | MySQL unreachable, wrong `DB_*`, or TLS misconfigured (`DB_SSL_CA`). |
| DEV and PROD containers replace each other (`exited (137)`), one database for both | Both folders use the project name `bcm-backend`. Add `COMPOSE_PROJECT_NAME=bcm-prod` (and its own ports) to `backend-prod/.env` (Environments). |
| ngrok `ERR_NGROK_313` (custom subdomain needs a paid plan) | A free account can only use the one domain ngrok assigned to it: copy it from dashboard.ngrok.com > Domains. |
| ngrok `ERR_NGROK_334` (endpoint already online) | Another agent serves that domain (a manual `ngrok` window, or the other compose project). Stop it: `Get-Process ngrok \| Stop-Process`. |
| `Bind for 127.0.0.1:4040 failed` / `4041` | Two ngrok agents on one PC. DEV's compose ngrok uses 4040, PROD's (`compose.prod.yaml`) 4041; stop any manual `ngrok` first. |
| `curl https://<ngrok domain>/api/health` returns `Forbidden` | Correct: the traffic policy refuses calls without `x-bcm-edge-key`. Test through the Vercel URL. |
| The site through Vercel gets `Forbidden` from the API | `BACKEND_EDGE_KEY` in Vercel and in `policy.yaml` (or the server's `.env`) differ, or Vercel wasn't redeployed after changing it. |
| DBeaver ``Access denied`` on PROD (3309) | PROD uses the `.env` login, not `bcm`/`bcm`. After changing `DB_USER`/`DB_PASSWORD`, an existing volume keeps the old users: `docker compose down -v` in `backend-prod` (wipes PROD's database), then `up -d --build`. |
| A user sees only Home | They have no role. Give them one in **Administration > Users**; it applies on their next click. |
