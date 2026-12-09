# SCCA assessment windows — result (3 Dec 2026)

> **8 Dec 2026:** the planned go-live date described here was removed (field, submit check and column). See `docs/scca/manage-monitoring-refresh-2026-12-08/`.

The PRD is built in the backend and the frontend. Nothing changes for users until a published
configuration version marks a reason **Windows only**: a reason without the rule stays open all
year.

## What changed

**Configuration (Administration > SCCA configuration)**
- Lists > Reason for assessment has an **Availability** column: All year or Windows only.
- New **Assessment windows** tab (after Lists): name, reasons, opens on, closes on (inclusive),
  grace days (0–90), and for Annual review the due-by cut-off (default: the end date) and the
  reminder days (default 30, 14, 3). Windows of one reason can't overlap; reasons must exist; an
  Annual review window needs a cut-off. Saved in the draft, shown in Changes, checked before
  publish, copied into the next draft with the same key.

**Starting an SCCA**
- A Windows-only reason can be started only while a window is open, or under a window
  exception. Otherwise the API answers 422 `window_closed` with the next window's dates.
- Annual review: only applications due by the window's cut-off (overdue ones too).
- The Application tab shows each reason's window state and a notice for the picked reason.
- New application needs a **Planned go-live date** to submit, not in the past.
- Renewals shows the Annual review window bar; Generate is off outside the window or past
  the cut-off, and the row menu says why.

**Editing after the window**
- A draft started in a window can be changed and submitted until end + grace days (under an
  exception: until its end). After that the record is read-only with the reason; edit and
  submit answer 409. A new window or an exception opens it again. Approval is never limited.

**Window exceptions (SCCA > Window exceptions, BCM Admin)**
- Grant (reason, application or new code + name, open until, note), change the end date or
  note, revoke. Filter by status, reason, text. Audited:
  `scca.window_exception_granted/changed/revoked`.
- System change exception: an overdue application can take a System change.

**Emails (Annual review windows only)**, in `flask scca run-reminders`:
- When the window opens: each user who can create SCCAs, whose access scope has applications
  due by the cut-off (BCM excluded), with the list.
- On each reminder day: those users for what is not started, plus the assessor and contributor
  of drafts started in the window. Each email goes once (`scca_window_notices`, by window key).

**Rollout**
- `flask scca window-transition --until 2027-01-31` gives drafts of Windows-only reasons that were
  open before the windows a last edit day. Run it when the version that marks the reasons
  Windows only is published.

Your BCP changes of 1 Dec in `cli.py`, `openapi.yaml` and `rbac.py` (bcp.reminders.manage,
seed-monitoring-demo --remind-to) were merged with these changes, not overwritten.

## Files

Backend (26 changed, 8 new): models `scca/window.py`, migration `d2e4f6a8b0c3`,
`services/scca/windows.py`, `window_exceptions.py`, `window_notices.py`, `api/scca/windows.py`,
`schemas/scca/window.py`, `tests/scca/test_scca_windows.py`; changes in assessments, approval,
scope, renewals, reminders, notifications, admin_config, config, demo, rbac, errors, cli,
openapi.

Frontend (12 changed, 4 new): `components/admin/scca-config/Windows.vue`,
`components/scca/SccaWindowExceptionForm.vue`, `pages/scca/window-exceptions.vue`,
`e2e/ui/scca-windows.spec.ts`; changes in Lists, scca-config page, SccaDetailsForm, SccaRecord,
monitoring page, composables, utils, e2e fixtures.

## Checks

- Backend: 370 tests, 369 pass; `test_migrations::test_one_head` fails only in the sandbox copy
  (it holds a subset of migration files). The new migration follows `d2f4a6c8e0b1`
  (BCP reminders permission, 1 Dec), the latest head on the PC. Migration run twice on SQLite (idempotent). ruff clean; mypy: no new error
  kinds in the new code (the repo has many existing ones).
- Frontend: eslint clean, `nuxt typecheck` clean, `nuxt generate` OK, e2e SCCA + admin: 103 pass
  (6 new).

## Before production

1. `flask db upgrade` (MySQL); check `scca_assessment_windows`, `scca_window_exceptions`,
   `scca_window_notices` and the four SCCA columns.
2. Start a draft version: set Availability, add windows, publish (four-eyes).
3. Run `flask scca window-transition --until <date>`.
4. Users with an open session see the new menu after the permissions_version bump.

## Demo data (added 3 Dec 2026)

`flask scca seed-demo` now covers the window cases. By default it makes Annual review and New
application Windows only in the active version and adds four windows named "… (demo)": Annual
review open now (applications due within 90 days), and New application earlier, last (closed 3
days ago, 7 grace days) and next.

- M1 (WALLET) is in its grace days; A3 (DMS) was submitted in the last window and is still in
  approval.
- W1 FAX: New application draft from the earlier window, read-only.
- W2 CC: Annual review started in the open window.
- W3 FX: early Annual review under a window exception (not due by the cut-off).
- W4 SAV: System change on an overdue application under an exception.
- W5 QRIS: New application not in the list yet, opened by code; its planned go-live has passed.
- Window exceptions: three active, one revoked, one ended.

`flask scca reset-demo` removes the demo windows, exceptions and their emails. A reason left
Windows only with no window goes back to All year. `--no-windows` seeds the old cases only and
leaves the configuration alone.

## Quarters and yearly windows (added 3 Dec 2026)

- **Period:** each window on the Assessment windows tab is a quarter (pick the year and Q1-Q4)
  or custom dates.
- **Repeat every year:** the window runs on the same days every year from its first year on,
  and the Annual review cut-off moves along with it. A yearly window must be shorter than a
  year.
- **Overlaps:** checked against every year a yearly window runs.
- **Names:** each run's name ends with its year ("Annual review Q1 2027").
- **Emails:** each year's run sends its own open email and reminders.
- **Migration** `e4a6c8e0f2b5` adds `scca_assessment_windows.repeat_yearly`. Run
  `flask db upgrade`.
