# Auth module security review — FE + BE (30 Nov 2026)

Plan: `claude/BCM_Auth_Security_Review_Plan_2026-11-30.md`. Review: manual reading of the code. **Fixes for all 11 findings applied the same day: see "Fixes applied (30 Nov 2026)" at the end.**
- Backend: `NEW\BCMTOOLS\backend`. The checked-out branch was **`dependabot/pip/DEV-BCMTOOLS/python-9bc018f391`**, not DEV/ALAN. The auth files are identical on both branches (checked on a copy of `.git`).
- Frontend: `NEW\BCMTOOLS\frontend`, branch DEV/ALAN.
- Not repeated here: VULN-001 (secrets in git history) and the upload-size DoS. Both are in `BCM_Backend_Security_Review_2026-11-30.md`.

## Findings (most severe first)

### AUTH-01 High: reset and invite tokens are sent to PostHog (FE)
- `posthog.init` runs with defaults (`app/plugins/posthog.client.ts`). The pageview and autocapture events carry `$current_url`, which is the full `/reset-password?token=…`.
- An invite link stays valid for 72 h (a reset link for 30 min). Anyone with access to the PostHog project can open an unused invite and set the new user's password, which is an account takeover.

### AUTH-02 Medium: a password change or reset doesn't end the user's other sessions (BE)
- A session ends only on deactivation. A stolen session survives the victim's password change, password reset or new email.

### AUTH-03 Medium: user enumeration (BE)
- An unknown ID skips Argon2, so it answers faster than a real one.
- `/auth/forgot` sends over SMTP inside the request, so it's slow only for real accounts.
- "locked" is returned only for real accounts.

### AUTH-04 Medium (only if delegated): `admin.users.manage` can become Administrator (BE)
- Someone with this permission can:
  - grant any role, Administrator included;
  - set a temporary password on an Administrator;
  - change an Administrator's email, by edit or by HR import, then use "forgot password".

### AUTH-05 Medium (needs verification): rate limits may count the proxy's IP (BE + deploy)
- `ProxyFix(x_for=1)`. On the Vercel → ngrok path the last `X-Forwarded-For` entry is probably Vercel's IP, so every user shares the per-IP limits and the audit IP.

### AUTH-06 Low: no absolute session limit
- The 1 h idle timer is refreshed on every request, and the Sites map polls, so an open tab never expires.

### AUTH-07 Low: forgot-password flooding and targeted lockout
- `/auth/forgot` is limited per IP only.

### AUTH-08 Low: no attempt limit on the current-password check
- With a stolen session, the password can be guessed at Argon2 speed.

### AUTH-09 Low: reset links stored in plain text in `email_outbox.html_body`

### AUTH-10 Low: no CSP; no HSTS on the nginx image

### AUTH-11 Low: BIANCA drafts stay in localStorage after sign-out

## Checked and clean
- **Session:** server-side Redis session; regenerated at login (no fixation); cookie HttpOnly, SameSite=Lax and Secure; logout deletes the session; deactivation and role changes apply on the next request.
- **CSRF:** the header is compared with `compare_digest` on every write. The public endpoints take JSON only, so with SameSite=Lax and no CORS they can't be posted cross-site.
- **Passwords:**
  - Argon2id hashes, 12 to 256 characters, and the last 5 can't be reused.
  - Temporary passwords come from `secrets`.
  - The `must_change_password` gate is enforced on the server.
- **Reset tokens:** 32 random bytes, stored as SHA-256, single use, expiring. The link is built from `PUBLIC_BASE_URL`.
- **Sealing:**
  - RSA-OAEP-256 with AES-256-GCM.
  - The key is encrypted at rest and rotated every 12 h.
  - The nonce is single use and bound to the purpose, and only the expected fields are accepted.
- **Authorization:** every `/me*` and admin route is guarded; nobody can deactivate themselves; at least one Administrator is always kept.
- **Photo:** limited to PNG, JPEG or WebP and 2 MB, served with `nosniff`.
- **FE:**
  - No secrets in storage; the CSRF token is held in memory.
  - `?redirect=` stays inside the app.
  - `middleware.ts` always sets the edge key itself.
  - X-Frame-Options, nosniff and Referrer-Policy are set.

## Fixes applied (30 Nov 2026)
Uncommitted in the working trees. Backend: 11 files changed plus 1 new test file. Frontend: 6 files changed plus 1 new file.

| ID | Fix | Files |
|---|---|---|
| AUTH-01 | <ul><li>New `utils/redact.ts`: a `before_send` hook that redacts `token=` in every string of every event (properties, `$set`, nested values).</li><li>Session recording: inputs masked, network request URLs redacted.</li><li>`reset-password.vue` keeps the token in memory and removes it from the address bar on open (`navigateTo(..., { replace: true })`).</li><li>The e2e spec checks that the URL is clean.</li></ul> | FE `app/utils/redact.ts`, `plugins/posthog.client.ts`, `pages/reset-password.vue`, `e2e/ui/auth.spec.ts` |
| AUTH-02 | <ul><li>The session holds `auth` = HMAC(SECRET_KEY, id + username + password_hash). `_load_user` signs out on a mismatch.</li><li>A new password (own change, reset link, admin) or a new email ends every other session.</li><li>Changing your own password calls `start_session`, which gives a new session ID and a new CSRF token; the new token is returned in the response.</li><li>An admin changing their own account calls `keep_signed_in`, which updates the stamp but keeps the CSRF token.</li><li>`set_password` voids all unused reset and invitation links.</li></ul> | BE `app/auth.py`, `api/auth/users.py`, `api/admin/users.py`, `services/auth/users.py`, `tests/conftest.py` |
| AUTH-03 | <ul><li>Unknown or inactive IDs, and locked accounts, run Argon2 against a dummy hash.</li><li>Unknown IDs answer "locked" after 5 failures, like real accounts (a Redis counter `ghost-fail:<id>` with a 15-min window).</li><li>`/auth/forgot` looks up the ID and sends the email in `response.call_on_close`, after the answer has gone out.</li></ul> | BE `services/auth/users.py`, `api/auth/users.py` |
| AUTH-04 | <ul><li>Without `admin.roles.manage`, an actor can only give or remove roles whose permissions they all hold.</li><li>They can't change the email, status or password of a user who holds permissions they lack.</li><li>HR import skips such email changes and gives a remark on the row.</li></ul> | BE `services/auth/users.py` (`can_manage`, `_check_grant`), `services/auth/hr_import.py` |
| AUTH-05 | New env `TRUSTED_PROXY_HOPS` (default 1, so nothing changes until it's set). **Set it to 2 on the Vercel → ngrok PROD after the `audit_events.ip` check.** | BE `app/config.py`, `app/__init__.py`, README |
| AUTH-06 | `login_at` is stored in the session, and the session ends after `SESSION_MAX_HOURS` (default 12) however active it is. | BE `app/auth.py`, `app/config.py` |
| AUTH-07 | Forgot-password: at most 3 per ID per hour, on top of the 5/min per-IP limit. | BE `api/auth/users.py` |
| AUTH-08 | Change password: at most 5 attempts per user per 15 min (then 429). | BE `api/auth/users.py` |
| AUTH-09 | After a successful send, `token=` in `html_body` becomes `token=[redacted]`. | BE `services/admin/mail.py` |
| AUTH-10 | <ul><li>Enforced CSP: `frame-ancestors 'none'; base-uri 'self'; object-src 'none'; form-action 'self'`.</li><li>The full policy as `Content-Security-Policy-Report-Only`; enforce it once the browser console shows no violations.</li><li>nginx also gets HSTS and Permissions-Policy.</li></ul> | FE `vercel.json`, `nginx/default.conf.template` |
| AUTH-11 | `logout()` removes that user's `bianca:unsaved:<id>:*` drafts. Drafts survive an expired session, so they can still be recovered. | FE `composables/useAuth.ts` |

### Verified (in the session's Linux VM)
- Backend:
  - **1,007 tests passed, 0 failed**, including the 13 new tests in `tests/auth/test_auth_hardening.py`.
  - ruff check and format are clean.
  - `scripts/ci/typecheck.py`: no new mypy errors (696 = baseline).
- Frontend, on a Linux copy with its own `npm install`: `eslint .` exit 0, `nuxt typecheck` exit 0. The redaction function was run in Node against sample events, nested values included.
- Not run: Playwright e2e (the browser download is blocked by the network allowlist). Run `npm run test:e2e` on the PC.

### Deploy notes
- Every session open at deploy time ends once (old sessions have no `auth` stamp).
- PROD: check `audit_events.ip`, then set `TRUSTED_PROXY_HOPS=2` in backend-prod `.env`.
- PostHog:
  - delete or purge events whose URL contains `reset-password?token=`;
  - resend any invitations still unused;
  - a new invite or reset voids the older ones once a password is set.
- Watch the browser console for CSP report-only violations before enforcing the full CSP.