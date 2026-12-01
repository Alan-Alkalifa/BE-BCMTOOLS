# Auth module security review, round 3 — tasks

Date: 1 Dec 2026. Plan: `plan.md`. Result: `result.md`. ✅ done · ⏳ left for the owner.

## Setup
- ✅ Read rounds 1 and 2 (`docs/security/Auth module security review — FE + BE (30 Nov 2026).md`) so
  nothing already fixed is reported again.
- ✅ Copied both working trees to a Linux workspace (the shell on the PC did not respond), with the
  backend's `requirements-dev.txt` and the frontend's `package-lock.json` installed.
- ✅ Baseline: backend `tests/auth tests/admin tests/test_docs.py tests/test_errors.py` 80 passed;
  frontend `eslint` and `nuxt typecheck` exit 0.

## Review (checklist in `plan.md`)
- ✅ 1 Concurrency: lockout counter (R3-02), set-password link claim (R3-06).
- ✅ 2 ID normalisation vs MySQL collation (R3-03).
- ✅ 3 Third parties: sentry-sdk 3.0.1 data collection read in the installed package (R3-01);
  posthog-js 1.455.2 network capture options read in the bundle (R3-08).
- ✅ 4 CSRF and session (R3-04; the rest clean).
- ✅ 5 Email content (R3-05).
- ✅ 6 Admin paths (R3-07).
- ✅ 7 Proxy chain: ngrok edge-key policy, gunicorn `forwarded_allow_ips`, ProxyFix, nginx (clean).
- ✅ 8 Frontend flows (clean apart from R3-08; info items I-3, I-6).
- ✅ Each confirmed item reproduced with a scratch test before fixing.

## Fixes
| ID | Change | Files | Test |
|---|---|---|---|
| R3-01 | `data_collection={"stack_frame_variables": False, "http_bodies": []}` | BE `app/__init__.py` | `test_a_failed_sign_in_reaches_sentry_without_the_password` |
| R3-02 | Atomic failure count, atomic lock, locking re-check before success | BE `app/services/auth/users.py` | `test_wrong_passwords_sent_at_the_same_time_all_count`, `test_a_lock_set_during_the_password_check_still_applies` |
| R3-03 | `find_account()`: the exact ID only, for sign-in and reset requests | BE `app/services/auth/users.py` | `test_an_accented_spelling_is_not_the_account`, `test_a_reset_for_an_accented_spelling_sends_nothing` |
| R3-04 | CSRF compared as bytes | BE `app/auth.py` | `test_a_non_ascii_csrf_header_is_refused` |
| R3-05 | `escape(user.username)` in the email | BE `app/services/auth/users.py` | `test_the_id_in_a_password_email_is_escaped` |
| R3-06 | Conditional `UPDATE … WHERE used_at IS NULL` claim | BE `app/services/auth/users.py` | `test_a_link_claimed_by_another_request_is_refused` |
| R3-07 | `unlock` checks `can_manage` | BE `app/services/auth/users.py` | `test_a_user_manager_cannot_unlock_an_administrator` |
| R3-08 | `recordHeaders`/`recordBody` false; `redactNetworkRequest()` drops headers and bodies | FE `app/plugins/posthog.client.ts`, `app/utils/redact.ts` | e2e auth suite (no unit runner in the frontend) |

New test file: BE `tests/auth/test_auth_round3.py`.

## Verification
- ✅ BE: 89 passed; the 9 new tests fail on the old code; ruff clean; mypy 688 = baseline.
- ✅ FE: `eslint` 0, `nuxt typecheck` 0, `e2e/ui/auth.spec.ts` 15/15 in Chrome against the generated
  build. The whole UI project: 386/388, and the 2 others pass on their own (timing under load).

## Left for the owner
- ⏳ Run the whole backend suite (`pytest`) and the frontend `/verify` on the PC, then commit
  (backend and frontend separately; nothing was committed or pushed).
- ⏳ R3-03: `SHOW FULL COLUMNS FROM users LIKE 'username';` on each database.
- ⏳ R3-01: purge any Sentry events from sign-in or password errors.
- ⏳ R3-08: keep PostHog "Capture network payloads" off.
- ⏳ Info items I-1 to I-6: decide.
