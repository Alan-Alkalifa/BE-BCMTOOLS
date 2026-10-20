# BCM Tools — Backend

Flask API for BCM Tools. Users sign in with an ID (their email address) and a password; roles, permissions and the menu live in the database; email goes out over SMTP; application data is in MySQL. The sign-in check is ready to move to LDAP later.

The companion frontend lives in a separate repository (`bcm-frontend`). In every environment the browser talks only to the frontend; the frontend's nginx forwards `/api/*` to this service, so the session cookie is always first-party and the backend is never exposed directly.

---

## Contents

- [Tech stack](#tech-stack)
- [Architecture](#architecture)
- [Project structure](#project-structure)
- [Getting started](#getting-started)
- [Configuration](#configuration)
- [Authentication](#authentication)
- [Roles, permissions and menus](#roles-permissions-and-menus)
- [Email (SMTP)](#email-smtp)
- [API reference](#api-reference)
- [SCCA module](#scca-module)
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
| Auth | ID and password, Argon2id hashes (`argon2-cffi`); a provider switch for LDAP later; CSRF token per session |
| Sessions | Flask-Session 0.8, server-side in Redis |
| ORM / migrations | SQLAlchemy 2, Flask-SQLAlchemy, Flask-Migrate (Alembic) |
| Database | MySQL 8.4 (Azure Database for MySQL Flexible Server in Azure) |
| Email | `smtplib` (STARTTLS or SSL); several SMTP providers (Gmail, Resend, ...) in the database, one active; passwords and API keys encrypted with Fernet (`cryptography`) |
| Tests / lint | pytest, ruff |

## Architecture

```mermaid
flowchart LR
    Browser --> FE["Frontend (nginx)"]
    FE -->|"/api"| API["Flask (gunicorn)"]
    API --> Redis[("Redis: sessions, rate limits")]
    API --> MySQL[("MySQL: users, roles, menus, settings, SCCA")]
    API --> SMTP["SMTP provider (Gmail or Resend now, bank relay later)"]
```

Key design decisions:

- **Server-side sessions.** The browser only holds an `HttpOnly` session cookie (`bcm_session`); the session (user id, CSRF token, permission codes) is in Redis. Writes need the session's CSRF token.
- **Access in the database.** Roles, permissions and menus are rows, managed in Administration; the API checks a permission on every endpoint, the menu only hides what the API already refuses.
- **Secrets in the database are encrypted** (SMTP passwords and API keys) with `SETTINGS_ENCRYPTION_KEY` from the environment.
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
│   ├── auth.py            # Session guard: login_required, require_permission, CSRF, current_user()
│   ├── cli.py             # flask rbac / users / mail / settings commands
│   ├── api/               # /api blueprint. Each layer below has one sub-folder per module:
│   │   ├── __init__.py    #   api_bp; imports the route modules
│   │   ├── auth/          #   users.py: /api/auth/*, /api/me*, /api/users · health.py: /api/health*
│   │   ├── admin/         #   users, roles, menus, mail (SMTP providers), audit; common.py helpers
│   │   └── scca/          #   assessments.py: /api/scca/assessments, formula, calculate, config
│   │                      #   workflow.py: monitoring, approvals, BCM board, settings
│   │                      #   config.py: /api/admin/scca-config/*, signers
│   ├── docs/              # Swagger UI at /api/docs; openapi.yaml is the API spec
│   ├── models/            # SQLAlchemy models (__init__.py imports them all, for Alembic)
│   │   ├── auth/          #   user.py, passwords.py (history, reset links)
│   │   ├── admin/         #   rbac.py (roles, permissions, menus), mail.py (SMTP, outbox), audit.py
│   │   └── scca/          #   constants.py, config.py (versions and their parts), assessment.py
│   ├── schemas/           # Pydantic request bodies (invalid input → 422)
│   │   ├── common.py      #   Schema base and text types
│   │   ├── auth/          #   account.py (sign-in, passwords)
│   │   ├── admin/         #   users, roles, menus, mail
│   │   └── scca/          #   assessment.py, config.py
│   ├── services/          # Business logic, independent of Flask request/session
│   │   ├── auth/          #   users.py (sign-in, lockout, reset links, admin changes), passwords.py, ratelimit.py
│   │   ├── admin/         #   rbac.py (permission catalogue, default roles and menus, sync()),
│   │   │                  #   mail.py (SMTP, outbox, layout), audit.py, secrets.py (settings encryption)
│   │   └── scca/
│   │       ├── assessments.py   # Create/update, recompute, validation
│   │       ├── calculator.py    # Pure scoring (no Flask, no database)
│   │       ├── formula.py       # Loads a formula version (active, draft, by code) from the database
│   │       ├── config.py        # A version's choice lists, sign-off steps and rating notes
│   │       ├── admin_config.py  # Versions, the draft's edits, four-eyes publish, impact, diff
│   │       ├── signers.py       # Who may sign; live default and fixed signers
│   │       ├── recovery.py      # Allowed recovery values and gap checks
│   │       └── reports/         # Excel and PDF exports (see "Reports" below)
│   └── migrate.py         # Runs migrations under a MySQL lock (used at startup)
├── migrations/            # Alembic environment; revisions in migrations/versions/,
│   │                      # named YYYY_MM_DD_HHMM-<revision>_<slug>.py so they sort by date
│   └── data/              # Seed data loaded by data migrations (SCCA formula and configuration V4.2)
├── tests/                 # pytest suite (no MySQL/Redis/SMTP needed)
│   ├── conftest.py        # app, client, make_user(), sign_in(), signed_in and outbox fixtures
│   ├── test_config.py, test_docs.py, test_errors.py  # app-wide
│   ├── auth/              # test_auth.py
│   ├── admin/             # test_admin.py
│   └── scca/              # scca_seed.py (V4.2 seed loader, the workbook's sample), test_scca_<area>.py
├── .github/workflows/     # ci.yml, deploy.yml, deploy-env.yml
├── compose.yaml           # Local dev stack: MySQL, Redis, backend (hot reload)
├── compose.ci.yaml        # Override: run the prod image instead of dev
├── Dockerfile             # Targets: dev, prod
├── docker-entrypoint.sh   # Optional migrations, then exec the command
├── gunicorn.conf.py
├── wsgi.py                # WSGI entry point (wsgi:app)
├── requirements.txt       # Runtime dependencies
├── requirements-dev.txt   # + pytest, ruff
└── pyproject.toml         # ruff and pytest configuration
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

Everything (database, Redis, secret keys, the first administrator `alanalkalifa77@gmail.com`) is preset for local use in `compose.yaml`. To override anything, `Copy-Item .env.example .env` and edit it; `.env` is git-ignored — never commit it.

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

## Configuration

All configuration comes from environment variables, read once in `app/config.py`.

`APP_ENV` controls strictness:

- `local` (default): `SETTINGS_ENCRYPTION_KEY` falls back to `SECRET_KEY`; the session cookie is not `Secure` so it works over plain HTTP.
- `dev`, `test`, `prod`: `SETTINGS_ENCRYPTION_KEY` is required (startup fails if missing) and the session cookie is `Secure`.

| Variable | Required | Example | Description |
|---|---|---|---|
| `APP_ENV` | No | `prod` | `local`, `dev`, `test` or `prod`. Default `local`. |
| `SECRET_KEY` | Yes | (random 64 chars) | Signs the session cookie. Unique per environment. |
| `PUBLIC_BASE_URL` | Yes | `https://bcm.example.co.id` | Public URL of the **frontend**. Used for links in emails (SCCA, invitations, password resets). No trailing slash. |
| `DB_HOST` | Yes¹ | `bcm-mysql-prod.mysql.database.azure.com` | MySQL host. |
| `DB_PORT` | No | `3306` | Default `3306`. |
| `DB_NAME` | Yes¹ | `bcm` | Database name. |
| `DB_USER` | Yes¹ | `bcm_app` | Database user. |
| `DB_PASSWORD` | Yes¹ | | Database password. |
| `DB_SSL_CA` | Azure | `/etc/ssl/certs/ca-certificates.crt` | Enables TLS to MySQL using this CA bundle. Required for Azure MySQL (the image's system bundle includes the needed root). |
| `DATABASE_URL` | No | `sqlite://` | Overrides all `DB_*` settings with a full SQLAlchemy URL. Used by tests. |
| `REDIS_URL` | Yes | `rediss://:<key>@bcm-redis.redis.cache.windows.net:6380/0` | Session store. Use `rediss://` (TLS) in Azure. |
| `SETTINGS_ENCRYPTION_KEY` | Yes² | (random 64 chars) | Encrypts secrets stored in the database (SMTP passwords and API keys). Keep it stable; after changing it run `flask settings rotate-key`. |
| `BOOTSTRAP_ADMIN_EMAIL` | No | `alanalkalifa77@gmail.com` | Made an active Administrator when migrations run; a new account's temporary password is printed once. |
| `BOOTSTRAP_ADMIN_NAME` | No | `Alan Alkalifa` | Display name for a new bootstrap account. |
| `RUN_MIGRATIONS` | No | `true` | Run `alembic upgrade head` before starting the server. |
| `WEB_CONCURRENCY` | No | `3` | Number of gunicorn workers. Default `3`. |
| `API_DOCS_ENABLED` | No | `true` | Serve Swagger UI at `/api/docs/`. Default `true`, except `false` when `APP_ENV=prod`. |
| `LOG_LEVEL` | No | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR`. Applies to the app and gunicorn. Default `INFO`. |
| `APP_VERSION` | No | | Set at image build time to the git commit; returned by `/api/health`. |

¹ Unless `DATABASE_URL` is set. ² In `dev`, `test` and `prod`.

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
    B->>F: POST /api/auth/login {username, password}
    F->>A: proxy
    A->>A: rate limit, lockout check, password check (users.auth_provider)
    A->>R: new session: user id, CSRF token, permission codes
    A-->>B: 200 user + csrf_token, Set-Cookie bcm_session
    B->>F: POST /api/... with X-CSRF-Token
    F->>A: proxy; each request reloads the user and their permissions
```

| Route | Behaviour |
|---|---|
| `POST /api/auth/login` | Signs in. Wrong ID, wrong password and inactive accounts all answer `401 invalid_credentials`. 5 wrong passwords lock the account for 15 minutes (`401 locked`). At most 10 attempts a minute per ID and 20 per IP (`429`). Regenerates the session ID (prevents session fixation). |
| `POST /api/auth/logout` | Clears the session. |
| `POST /api/auth/password` | Changes the user's own password. |
| `POST /api/auth/forgot` | Emails a single-use reset link valid for 30 minutes. Always `202`, so it doesn't reveal which IDs exist. Local users only. |
| `POST /api/auth/reset` | Sets a new password with a reset or invitation token. |
| `GET /api/me`, `GET /api/me/menu` | The user with roles, permission codes and `csrf_token`; the menu tree they may see. |

**Password policy (local users):** at least 12 characters with letters and digits, not one of the last 5 (`password_history`), hashed with Argon2id. LDAP users never have a local password: once the LDAP API integration exists, LDAP checks the password and applies its own policy (length, expiry, MFA).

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
| BCM Admin | `scca.access`, `scca.create`, `scca.view_all`, `scca.report.download`, `scca.monitor`, `scca.approval.manage`, `scca.settings.manage`, `scca.config.view`, `scca.config.manage`, `scca.config.publish` |
| BCM Management (read-only) | `scca.access`, `scca.view_all`, `scca.report.download`, `scca.monitor`, `scca.config.view` |
| BCM User | `scca.access`, `scca.create`, `scca.report.download` |
| Viewer | `scca.access` (sign-off users who only approve) |

**Menus** (`menus`): code, label, icon, route, parent (one level), order, active flag and permission. `GET /api/me/menu` returns the active items the user's permissions allow; a group without a route shows only when one of its children does. Built-in items can be renamed, reordered and hidden but not deleted. Hiding an item never grants or removes access: the API checks the permission.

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

Each row keeps the reference number and application name of the time. A save that changes nothing writes nothing. `GET /api/admin/audit/events?kind=scca` (permission `admin.audit.view`) filters by `q` (user, ref. no. or application), `assessment_id` and `event`; without `kind=scca` the endpoint returns sign-in and admin events only. The migration `f1a7c3d9e5b2` copied the history kept before this log existed (creations, approval steps and comments, marked `backfilled`); earlier edits were never recorded.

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

## API reference

| Method | Path | Auth | Response |
|---|---|---|---|
| `GET` | `/api/health` | None | `{"status": "ok", "version": "<git sha>"}` — liveness; used by the deploy pipeline to detect the new version |
| `GET` | `/api/health/ready` | None | `{"status": "ready"}` — runs `SELECT 1` against MySQL; `500` if the database is unreachable |
| `POST` | `/api/auth/login`, `/logout`, `/password`, `/forgot`, `/reset` | See [Authentication](#authentication) | Sign-in and passwords |
| `GET` | `/api/me` | Signed in | Current user (`id`, `username`, `name`, `email`, `roles`, `permissions`, `must_change_password`, `csrf_token`); `401` if not signed in |
| `GET` | `/api/me/menu` | Signed in | The menu tree the user's permissions allow |
| `GET` | `/api/me/profile` | Signed in | The user's record, roles and permissions |
| `GET` `PUT` `DELETE` | `/api/me/photo` | Signed in | The user's photo (`ETag`, `304` when unchanged; `404` without one); upload PNG/JPEG/WebP up to 2 MB as multipart `photo` |
| `GET` | `/api/users` | Signed in | Active users for pickers (`q`; `permission=scca.access` for SCCA participants) |
| | `/api/admin/*` | `admin.*` permissions | Users, roles, permissions, menus, email settings, audit log |
| | `/api/scca/*` | `scca.*` permissions | SCCA assessments; see [SCCA module](#scca-module) |

Every error response is JSON of the form `{"error": "<code>"}`, often with a `message` to show: `unauthenticated` (401), `forbidden`, `csrf_failed` or `password_change_required` (403), `too_many_requests` (429), `not_found` (404), `method_not_allowed` (405), and so on, with `internal_server_error` (500) for unhandled exceptions (the traceback is logged, never returned). Invalid request bodies return `422` with `{"error": "validation_failed", "details": {"<field>": "<message>"}}`. All responses carry `X-Content-Type-Options: nosniff` and `Cache-Control: no-store`.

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

The System Criticality Categorisation Assessment reproduces the workbook *SCCA Tools V4.2 for CIMB Niaga*. Each assessment has the application header, 18 rated questions with justifications (`SCC_Rating`), upstream and downstream systems (`A3 Interdependency`), and the result with an optional upgrade/downgrade, application details, five recovery-value blocks and the sign-off steps (`SCC_Result`), followed by a sequential approval flow.

The SCCA menu has three items, each for one job:

| Menu | Route | Needs | Backend |
|---|---|---|---|
| Monitoring | `/scca/monitoring` | `scca.access` (every SCCA with `scca.monitor`, otherwise the user's own) | `services/scca/monitoring.py`, `GET /api/scca/monitoring/*` |
| Manage | `/scca/manage` | `scca.access` | `GET /api/scca/assessments?mine=1`, `POST …/{id}/renew` |
| Approval | `/scca/approval` | `scca.access` (BCM board: `scca.approval.manage`) | `services/scca/approvals.py`, `GET /api/scca/approvals/*` and the BCM actions |

### Monitoring

Counts **applications**, each by its latest SCCA (same application = same code, or the same name without a code). With `scca.monitor` (BCM, management) over every SCCA; everyone else sees the SCCAs they assess, contribute to or sign (`Filters.scope`, from `access.visible_to`). Filters (all views): assessment-date period, category, status (the application's state: has a final SCCA, or an open draft / approval), the application owner's department, search. Each overview card is the total of the view it opens.

- **Overview**: applications assessed, in approval, drafts, overdue renewals, due in 90 days, stuck approvals (waiting ≥ the escalation threshold); applications by final category; SCCAs finalised per month (last 12 months by default).
- **Renewals**: applications whose latest final SCCA is due within 90 days or overdue, with the renewal's status.
- **Register**: one row per application with its latest final SCCA, renewal date, open SCCA and history.
- **Bottlenecks**: every SCCA in approval by working days waiting, plus the average working days per sign-off step.
- **Export**: `GET /api/scca/monitoring/{register|renewals|bottlenecks}.xlsx` with the same filters, all rows.

The application owner's department comes from `scca_assessments.application_owner_user_id`, set when the owner's name (or email) matches exactly one active user.

### Manage and Start renewal

Manage is for **drafts**: the frontend lists `GET /api/scca/assessments?mine=1&status=draft` (the SCCAs the user assesses or contributes to, including rejected ones), with `my_role` and a `next_step` ("Rate all 18 questions", …). Once submitted, an SCCA is followed in Approval and Monitoring. `needs_action=1` (still accepted) keeps drafts and final SCCAs whose renewal is due within 90 days with none started.

**Start renewal** (on the SCCA in Monitoring; `POST /api/scca/assessments/{id}/renew`, `scca.create`, assessor or contributor of a final SCCA, from 90 days before its renewal date) copies the application tab, the 18 ratings and justifications, interdependencies, recovery values, contributor and sign-off users into a new draft linked by `renewal_of_id` (reason Annual review, assessment date today). Not copied: decisions, comments, the override. Refused with `409` and `open_id` while the application has an open SCCA.

### Approval: inbox, history, BCM board

Every list endpoint is **server-paginated**: `page` (default 1) and `per_page` (default 25, at most 100; Coming up 10), and the response has `items`, `page`, `per_page`, `total` and `pages`.

- **My inbox** (`/api/scca/approvals/inbox`): steps waiting for me, longest first, with working days waiting. **Coming up**: SCCAs where I sign a later step. **My history**: my approvals, rejections, steps approved on my behalf or reassigned away, and my comments.
- **BCM board** (`scca.approval.manage`): every SCCA in approval. **Nudge** emails the approver now (counts as a reminder, once per day). **Reassign** moves the step to another active user with `scca.access` (reason required) and restarts its clock. **Approve on behalf** needs a reason and an evidence file (PDF, PNG, JPG, Outlook .msg or .eml, checked by content, ≤ 10 MB, stored in `scca_attachments`); the step shows "on behalf, by …; evidence attached" in the PDF and Excel reports. Nobody acts on an SCCA they assess or contribute to (`403` with the reason).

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
- **Submit** needs all 18 ratings and a user on all 9 steps. It locks editing (`409` on any change) and emails the first approver.
- **Approve** (optional note) moves to the next step and emails its user; the last approval makes the assessment `final` and emails the assessor and contributor. **Reject** needs a reason, returns it to `draft` and emails the assessor and contributor. There is **no recall**: once submitted, only an approver's rejection returns it to draft (old histories may still show `recalled`). Resubmitting restarts at step 1. Every action is stored in `scca_approval_events`.
- **Comments** (`scca_comments`) can be added only while in approval, and **not by the assessor or contributor** (they read them; `403`). **Result and sign-off** is open to every other user who can open the assessment. **Application, Rating, Interdependencies and Recovery** are for the **BCM reviewer** only, at the BCM reviewer step (`OPEN_COMMENT_TABS` in `models/scca/constants.py`). Someone picked for the BCM reviewer and another step comments as that other step while it is their turn there.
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
| Recovery standards | `scca_recovery_standards` | Text for the forms and reports, and numbers (`mtd_to_h`, `rto_to_h`, `uptime_min_pct`) for the gap checks |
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
| `scca_interdependencies` | Upstream and downstream systems |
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
| `GET` | `/api/scca/applications` | Applications assessed before (`q` = name or code), one per code with the header of its latest SCCA, to prefill a new assessment |
| `GET` | `/api/scca/assessments` | Paginated list of what the user may open; filters `q`, `category`, `status`, `waiting=1` (my turn), `mine=1` (Manage), `needs_action=1` |
| `POST` | `/api/scca/assessments` | Create; answers and interdependencies are optional |
| `GET` | `/api/scca/assessments/{id}` | Full assessment and result |
| `PUT` | `/api/scca/assessments/{id}` | Update header, details, override, recovery values, sign-offs (only fields sent) |
| `PUT` | `/api/scca/assessments/{id}/answers` | Save ratings and justifications, then recompute |
| `PUT` | `/api/scca/assessments/{id}/interdependencies` | Replace upstream and downstream systems |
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
| `GET` | `/api/scca/assessments/{id}/attachments/{aid}` | Download evidence (anyone who can open the SCCA) |
| `GET` | `/api/scca/monitoring/overview` · `/renewals` · `/register` · `/bottlenecks` · `/departments` | Monitoring (`scca.access`, scoped; all with `scca.monitor`) |
| `GET` | `/api/scca/monitoring/{view}.xlsx` | Excel export of a Monitoring view |
| `GET`, `PUT` | `/api/admin/settings/scca` | Reminder rules, the Reminders and escalation tab (`scca.settings.manage`) |
| `GET` · `PUT {step}` | `/api/admin/settings/scca/signers` | Default and fixed signers, on the Sign-off steps tab (`scca.settings.manage` or `scca.config.manage`) |
| `GET`, `POST` | `/api/admin/scca-config/versions` | Versions; start the draft (`scca.config.manage`) |
| `GET`, `PATCH`, `DELETE` | `/api/admin/scca-config/versions/{code}` | One version with `problems` and `can`; rename, notes, renewal months; discard the draft |
| `PUT` | `.../{code}/lists/{name}` · `/questions` · `/steps` · `/formula` · `/notes` | Edit the draft |
| `POST`, `GET` | `.../{code}/calculate` · `/impact` · `/diff` | Calculator, impact on the active version's SCCAs, changes against the version it was copied from |
| `POST` | `.../{code}/request-publish` · `/withdraw-request` · `/publish` | Four-eyes publish (`publish` needs `scca.config.publish` and another user) |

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

The template is the official workbook, `app/services/scca/reports/templates/scca_tools_v4_2.xlsx`. Every input cell is overwritten (blank when the assessment has no value), so its sample data never leaks into a report. To move to a newer workbook, replace the file and check the cell map in `excel.py`; `tests/scca/test_scca_reports.py` checks that the engine reproduces every cached value in the template and that the workbook's Computation sheet agrees with `calculator.py` for 150 random rating sets.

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
| Key Vault | Holds `SECRET_KEY`, `SETTINGS_ENCRYPTION_KEY`, `DB_PASSWORD`, Redis key. |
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
| `SECRET_KEY`, `SETTINGS_ENCRYPTION_KEY`, `DB_PASSWORD`, `REDIS_URL` | Key Vault references: `@Microsoft.KeyVault(SecretUri=https://<vault>.vault.azure.net/secrets/<name>/)` |
| `BOOTSTRAP_ADMIN_EMAIL` | The first Administrator, for a new environment |

Also:

- Give the App Service a **managed identity** with *Key Vault Secrets User* on the vault and *AcrPull* on the registry, and enable "use managed identity for ACR pull" (`acrUseManagedIdentityCreds`).
- Set the App Service **health check path** to `/api/health`.
- Run at least 2 instances in `prod`.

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
| Every API call returns 401 after sign-in in Azure | The cookie is `Secure`; the site must be served over HTTPS. Also check Redis is reachable (sessions live there). |
| `/api/health/ready` returns 500 in Azure | MySQL unreachable or TLS misconfigured. Check `DB_SSL_CA`, the private DNS zone, and the firewall/VNet rules. |
| A user sees only Home | They have no role. Give them one in **Administration > Users**; it applies on their next click. |
