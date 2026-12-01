# Auth module security review, round 3 (FE + BE) — result

Date: 1 Dec 2026. Plan: `plan.md`. Steps: `tasks.md`. Earlier rounds:
`docs/security/Auth module security review — FE + BE (30 Nov 2026).md`.

**Summary.** No High findings. Three Medium items: two confirmed (passwords reaching Sentry, the
lockout bypassed by parallel guesses) and one that depends on the database collation (accented
spellings of an ID). Five Low items. All eight are fixed in the working trees (uncommitted), each
with a test that fails on the old code and passes on the new one.

## Findings

| ID | Severity | Side | Status | Finding |
|---|---|---|---|---|
| R3-01 | Medium | BE | Confirmed, fixed | With `SENTRY_DSN` set, an error during sign-in or password change sends the **plaintext password** to Sentry. |
| R3-02 | Medium | BE | Confirmed, fixed | Parallel wrong passwords overwrite each other's failure count, so the 5-failure lock can be avoided. |
| R3-03 | Medium | BE | Needs verification on MySQL, fixed | An accented spelling of an ID (`álan@…`) finds the account `alan@…`: separate rate limits per spelling, and an oracle for which IDs exist. |
| R3-04 | Low | BE | Confirmed, fixed | A non-ASCII `X-CSRF-Token` header crashes the CSRF check (500 and an error report instead of 403). |
| R3-05 | Low | BE | Confirmed, fixed | The ID is put into set-password and invitation email HTML without escaping. |
| R3-06 | Low | BE | Confirmed, fixed | Two requests carrying the same reset or invitation link at the same moment can both use it. |
| R3-07 | Low | BE | Confirmed, fixed | A user manager (not an Administrator) can unlock an Administrator's account. |
| R3-08 | Low | FE | Confirmed, fixed | PostHog's "Capture network payloads" setting, switched on in its dashboard, would record API bodies and headers (the CSRF token, people's details, sealed passwords). |

### R3-01 Medium — passwords reach Sentry (BE `app/__init__.py`)
- The backend pins **sentry-sdk 3.0.1**. In 3.x, `data_collection.stack_frame_variables` defaults to
  `True` and sends *every* local variable of every frame, with no key filtering (the 2.x
  `EventScrubber` is gone), and `http_bodies` defaults to every incoming request body.
- `auth_login` holds `data` (the unsealed `LoginIn`, whose repr shows the password) and
  `users.authenticate` holds `password`. Any unhandled error inside them (database or Redis down,
  a bug) is logged with `logger.exception`, which the `LoggingIntegration` turns into a Sentry
  event carrying those frames. The same goes for `auth_change_password` (current and new password)
  and the admin password endpoints.
- Reproduced: a sign-in with the audit write failing produced an event whose frames
  `auth_login.data` and `authenticate.password` contained the typed password.
- Impact: plaintext passwords (often the user's real one, sometimes typed in the wrong field) at a
  third party, which defeats the sealing layer. Only when `SENTRY_DSN` is set.
- **Fix:** `data_collection={"stack_frame_variables": False, "http_bodies": []}` in `_init_sentry`.
  Errors are still reported with their stack trace and source lines.

### R3-02 Medium — lockout bypassed by parallel guesses (BE `services/auth/users.py`)
- `user.failed_login_count += 1` makes the ORM write back the value it read *before* the Argon2
  check (`UPDATE users SET failed_login_count=1`). Wrong guesses that overlap (3 gunicorn workers)
  each write the same number, so the count never reaches 5.
- Reproduced: two overlapping failures left the count at 1. Sending the 10 guesses a minute allowed
  per ID in overlapping batches keeps the account unlocked: about 14,000 guesses a day per ID
  instead of 5 per 15 minutes.
- **Fix:**
  - `_count_failure`: `UPDATE … SET failed_login_count = failed_login_count + 1`, then read the count
    back. The row stays locked until commit, so each request sees its own count.
  - `_lock`: sets the lock and resets the count in the same way.
  - `_locked_meanwhile`: a right password that arrives while another request locked the account is
    refused, using a locking read (`SELECT … FOR UPDATE`) rather than the transaction's first
    snapshot.

### R3-03 Medium (needs verification) — accented spellings of an ID (BE `services/auth/users.py`)
- `users.username` has no explicit collation, so on MySQL 8 it uses the database default,
  normally `utf8mb4_0900_ai_ci`, which ignores accents (and treats `ß` as `ss`). Python lowercases
  the ID but keeps accents, and the rate limits and the unknown-ID lock are keyed on that text.
- Consequences when the collation is accent-insensitive:
  - each spelling (`álan`, `alán`, `àlan`…) gets its own 10-per-minute sign-in limit and 3-per-hour
    reset limit on the same account (more guesses, and reset-email flooding);
  - an oracle: after five failures on the real ID, a variant answers "locked" if the account exists
    (it shares the real lock) and "invalid" if it doesn't (it has its own ghost counter), which
    undoes the R2-01 fix.
- **Check on each database:** `SHOW FULL COLUMNS FROM users LIKE 'username';`
- **Fix:** `find_account()` accepts the database match only when the stored ID equals the
  normalised text exactly; sign-in and reset requests use it. Any other spelling behaves like an
  unknown ID. The uniqueness check on create and edit still uses the database's comparison.

### R3-04 Low — non-ASCII CSRF header gives a 500 (BE `app/auth.py`)
- `secrets.compare_digest` raises `TypeError` on a non-ASCII `str`, so any write with such a header
  failed with a 500 and an error report (with R3-01, a Sentry event).
- **Fix:** compare UTF-8 bytes. The answer is now `403 csrf_failed`.

### R3-05 Low — unescaped ID in set-password emails (BE `services/auth/users.py`)
- `mail.layout()` takes `body_html` as trusted markup. The ID came from `UserCreate.email` or the
  HR file, whose pattern (`^[^@\s]+@[^@\s]+\.[^@\s]+$`) allows `<`, `>`, `"` and `'`. A user manager
  could create an ID that injects a link or text into the email the user receives.
- **Fix:** `escape(user.username)`.

### R3-06 Low — a set-password link used twice at once (BE `services/auth/users.py`)
- `reset_with_token` checked `used_at IS NULL` on a plain read and set it later: two requests with the
  same link at the same moment both passed and both set a password (the second one wins).
- **Fix:** the link is claimed with `UPDATE … SET used_at = now WHERE id = … AND used_at IS NULL`
  before the password is set; a claim that changes no row is refused. A password that fails the
  policy rolls the claim back, so the link can be retried.

### R3-07 Low — unlock skipped the "can manage this user" rule (BE `services/auth/users.py`)
- AUTH-04 limited email, status and password changes to users whose permissions the actor holds.
  `unlock` was left out, so a user manager could keep clearing an Administrator's lock.
- **Fix:** `unlock` calls `_check_manage` (422 with the same message as the other actions).

### R3-08 Low — PostHog network payload capture (FE `plugins/posthog.client.ts`, `utils/redact.ts`)
- posthog-js turns network payload capture on when the project's remote config says so, unless the
  page sets `session_recording.recordHeaders` / `recordBody` to `false` (checked in
  posthog-js 1.455.2: `!1 !== recordBody && (recordBody || remote.recordBody)`).
  `maskCapturedNetworkRequestFn` only redacted the URL.
- Anyone who can change the PostHog project settings could start recording `/api/me` (with
  `csrf_token`), user lists with phone numbers, profile data and the `X-CSRF-Token` header.
- **Fix:** `recordHeaders: false`, `recordBody: false`, and `redactNetworkRequest()` drops
  `requestHeaders`, `requestBody`, `responseHeaders` and `responseBody` from every entry as a
  second guard.

## Info (no change)
- **I-1** `.env.example.production` (backend) has a personal email address as
  `BOOTSTRAP_ADMIN_EMAIL`. Example files are committed: consider a placeholder.
- **I-2** `GET /api/users` (pickers) returns `mobile_phone` for every active user to anyone with
  any module's access permission. A data-minimisation question for the business owner.
- **I-3** `identifyUser` sends the user's email and name to PostHog. The ID alone would do for
  analytics.
- **I-4** Password policy: 12+ characters, letters and digits, last 5 not reused. No check against
  known-breached passwords (NIST SP 800-63B recommends one).
- **I-5** Failed outbox emails keep the set-password link until they expire (30 min, invitations
  72 h); only sent emails are redacted. Database access is needed to use them.
- **I-6** The full CSP is still report-only (`script-src 'unsafe-inline' https:`). Enforce it after
  the `bcm.csp` warnings stay quiet, as planned in round 2.

## Checked and clean
- **Session:** regenerated at sign-in; HMAC stamp ends other sessions on a new password or ID;
  1 h idle and 12 h absolute limits; HttpOnly, Secure, SameSite=Lax cookie.
- **CSRF:** every write, compared in constant time; public endpoints accept JSON only.
- **Sealing:** RSA-OAEP-256 and AES-256-GCM, single-use nonce bound to the purpose, only the
  expected fields, plain passwords refused when deployed.
- **Proxy chain:** ngrok's policy refuses `/api` without the edge key (except `/api/integrations/`,
  which checks its own key), so clients can't reach gunicorn directly to forge `X-Forwarded-For`.
  `forwarded_allow_ips="*"` only affects the scheme. nginx overwrites the client IP correctly for
  `TRUSTED_PROXY_HOPS=1`.
- **Reset links:** 32 random bytes, stored as SHA-256, 30 min or 72 h, voided by any new password;
  the token travels in the fragment and leaves the address bar on open.
- **Authorization:** `/me*` and every admin route guarded; grants limited to the actor's own
  permissions; at least one Administrator kept.
- **Frontend:** `?redirect=` limited to in-app paths; no `v-html` with API text (one static SVG
  map); the CSRF token held in memory only; drafts and tabs cleared on sign-out; `window.open`
  only with internal tab URLs and `noopener`.

## Verification
Run in a Linux copy of both repos (the shell on the PC was not responding).
- **Backend:**
  - `pytest tests/auth tests/admin tests/test_docs.py tests/test_errors.py`: **89 passed** (80
    before, plus the 9 new tests in `tests/auth/test_auth_round3.py`).
  - All 9 new tests **fail on the old code** (checked by stashing the fixes) and pass with them.
  - `ruff check` and `ruff format --check`: clean.
  - `mypy`: 688 errors before and after (the existing baseline), none new in the changed files.
  - The full suite (1,014 tests) was not run here: run `pytest` on the PC before committing.
- **Frontend:**
  - `eslint` exit 0 and `nuxt typecheck` exit 0.
  - The Playwright UI project in Chrome against the generated build: 386 of 388 passed with 4
    workers. The 2 others (profile skeleton timing, an SCCA import) passed when run again on their
    own.
  - `e2e/ui/auth.spec.ts`: 15/15.
  - Details are in the frontend repo, `docs/modern-web/2026-12-01/result.md`.

## Deploy notes
- **R3-03:** run `SHOW FULL COLUMNS FROM users LIKE 'username';` on DEV, TEST and PROD. The code fix
  works whatever the collation. Making the column `utf8mb4_bin` would also do it, in a migration
  after checking for duplicates.
- **R3-01:** if Sentry already has events from sign-in or password errors, delete them, or scrub them
  with Sentry's data scrubbing rules.
- **R3-08:** in PostHog, check Project settings → Session replay → "Capture network payloads"; leave
  it off. The page now refuses it anyway.
- No migration, no new environment variable.
