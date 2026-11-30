---
trigger: glob
globs: tests/**/*.py
---

# Tests (`tests/`)

- The suite needs nothing outside: in-memory SQLite, cachelib sessions, the `outbox` fixture for
  email. Use the fixtures in `tests/conftest.py`: `app`, `client`, `signed_in`,
  `sign_in(client, PERSON, roles=(...))`, `make_user(...)`, `outbox`; seeds in
  `tests/scca/scca_seed.py` and `tests/ra/ra_seed.py`.
- **No network**: pass a fake reader or monkeypatch `urlopen` as the existing BMKG, DIBI, GDELT,
  WAQI tests do. A test that can reach the internet is a bug.
- **No real clock with fixed dates**: when test data has a date, fix the code's clock to it
  (`monkeypatch.setattr(module, "now", lambda: AT)` or pass `at=AT`). Four GDELT tests broke on
  30 Nov 2026 because their data was dated a week earlier and the code read the real clock.
- **Parallel-safe**: CI runs pytest-xdist (`-n auto`) in four shards. No shared files, ports or
  module state between tests; reset what you change (`ratelimit.reset()`, `sealing.reset()`).
- A new test folder or a test file outside `tests/admin|auth|bianca|ra|scca` must be added to a
  shard in `scripts/ci/run-tests.sh` (the `test` check fails otherwise).
- Name a test by the behaviour it proves, as a sentence:
  `test_a_place_shows_only_when_the_headline_names_it_too`.
- Test through the API for permissions (403 without the code, 200 with it), validation (422 and
  the `details` keys) and audit events; test services and calculators directly for rules.
- Each bug fix comes with the test that would have caught it. Never delete or skip a failing
  test to get green; fix the code or the test's wrong assumption, and say which in the commit.
- Credentials in tests are obvious fakes (`PASSWORD = "Sample-password-2026"`); ruff's S105/S106
  are allowed in tests only for that.
