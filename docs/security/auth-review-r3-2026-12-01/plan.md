# Auth module security review, round 3 (FE + BE) — plan

Date: 1 Dec 2026. Repos: `BCMTOOLS/backend` and `BCMTOOLS/frontend`, working trees as found on DEV/ALAN
(rounds 1 and 2 and their fixes included). Companion files: `tasks.md` (what was done, step by step)
and `result.md` (findings, fixes, verification).

## Why a third round

Rounds 1 and 2 (`docs/security/Auth module security review — FE + BE (30 Nov 2026).md`) fixed 11
findings and 10 follow-ups. This round looks for what a line-by-line reading of each fix can miss:

- **concurrency**: read-modify-write on counters and single-use rows under several gunicorn workers;
- **the database**: how MySQL compares IDs (collation) versus how Python normalises them, since rate
  limits and the unknown-ID lock are keyed on the Python string;
- **third parties**: what reaches Sentry (backend) and PostHog (frontend) when they are switched on,
  including settings that can be flipped in their dashboards without a deploy;
- **edges of each control**: bytes the CSRF check can't compare, HTML in emails, the admin endpoints
  that skip the "can manage this user" check.

## Scope

Backend: `app/auth.py`, `app/__init__.py` (Sentry, ProxyFix, headers), `app/config.py`, `app/errors.py`,
`app/api/auth/*`, `app/api/admin/users.py`, `app/services/auth/*`, `app/services/admin/{mail,audit}.py`,
`app/models/auth/*`, `app/schemas/{auth,admin/users}.py`, `gunicorn.conf.py`, `deploy/ngrok-policy.template.yml`,
migrations that create `users`.

Frontend: `middleware.ts`, `vercel.json`, `nginx/default.conf.template`, `nuxt.config.ts`,
`app/middleware/auth.global.ts`, `app/plugins/{api,posthog}.client.ts`, `app/composables/useAuth.ts`,
`app/utils/{seal,redact}.ts`, pages `login`, `forgot-password`, `reset-password`, `account/password`,
`forbidden`, `profile`, components `AuthShell`, `ChangePasswordForm`, `PasswordRules`, `UserMenu`,
`admin/AdminPasswordDialog`.

Not repeated: VULN-001 (secrets in git history) and the upload-size DoS (backend security review).

## Checklist

| # | Area | Questions |
|---|---|---|
| 1 | Lockout and rate limits under concurrency | Is `failed_login_count` incremented atomically? Can parallel guesses skip the lock? Can a reset or invite token be used twice? |
| 2 | ID normalisation vs the database | Does the `users.username` collation treat `álan@…` as `alan@…`? Do rate-limit and ghost-lock keys follow the same identity as the lookup? Can that tell real IDs from unknown ones? |
| 3 | Third parties | With `SENTRY_DSN` set, do frame locals (the request body model, unsealed dicts) carry passwords? With PostHog network capture switched on in its dashboard, do API bodies, the CSRF token or headers leave the browser? |
| 4 | CSRF and session | Any header value that crashes the comparison (500 instead of 403)? Fixation, idle and absolute limits still hold after round 2? |
| 5 | Email content | Is every value put into email HTML escaped (the ID in reset and invite emails)? |
| 6 | Admin paths | Which `/admin/users/*` actions skip `can_manage` (unlock)? Self-service paths? |
| 7 | Proxy chain | `forwarded_allow_ips="*"`, `ProxyFix`, `TRUSTED_PROXY_HOPS=2` and the ngrok edge-key policy: can a client forge its IP? |
| 8 | Frontend flows | Redirect handling, token in URL, storage after sign-out, error text, headers and CSP. |
| 9 | Tests | A test for each fix. |

## Method

1. Read every file in scope; trace each candidate to its input and to the framework behaviour
   (SQLAlchemy UPDATE, MySQL collation, sentry-sdk scrubber, posthog-js network options) by reading the
   installed library code, not from memory.
2. Rate each item: **confirmed** (reproduced or provable from code), **needs verification** (depends on
   a deployment value we can't see), or info.
3. Fix what is confirmed and cheap to fix safely, with a test; leave deployment checks as notes.
4. Verify: backend `pytest tests/auth tests/admin`, ruff; frontend `eslint`, `nuxt typecheck`.

## Output

`result.md` next to this file (findings, fixes, checked-and-clean, verification, deploy notes), the same
three files in both repos, and a summary in the claude.ai project.
