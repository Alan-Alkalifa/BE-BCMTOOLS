# SCCA BCM Control Center: result (10 Dec 2026)

PRD: "PRD: SCCA BCM Control Center" (Claude Doc, https://claude.ai/artifact/B3SsaWsWdkK2NZ7mRe86EQ).
UI layout: iteration A "Panel grid" (https://claude.ai/artifact/EsPXPmLe5TZ2UnxUKf6Srv).

## What changed

- **Permission** `scca.control_center.view` (BCM Admin, Administrator) and the menu
  SCCA > BCM Control Center (`/scca/control-center`, icon `i-lucide-layout-dashboard`).
  SCCA > Window exceptions is a retired menu (`RETIRED_MENUS`); the permission
  `scca.window.exception` stays, for the Control Center's tab.
- **`GET /api/scca/control-center/overview`** (`services/scca/control_center.py`): KPIs, window
  campaign (Annual review progress of the applications due by the cut-off, window emails),
  BCM board summary, window exceptions summary, renewal pipeline, configuration status,
  reminder and email health, Needs attention. Org, category and reason filters as in
  Monitoring; `board`, `exceptions` and `config` are null without their permission; `config`
  and `health` cover the whole bank.
- **Window exceptions**: statuses `expiring`, `used`, `unused` on the list; each item has
  `state`, `days_left` and `sccas` (started under it). `DELETE` takes an optional `{note}`,
  logged as `revoke_note`. Extend uses the existing `PUT` (new end date).
- **`scca_job_runs`**: `flask scca run-reminders` records every run (skipped and failed ones
  too; 90 days kept), read by the health panel (running, late after 2 h in sending hours,
  failing, never).
- **Migration** `b1d3f5a7c9e2` (after `d8f0b2c4e6a1`): table, permission, grants, menu; removes
  the Window exceptions menu. Idempotent, with a downgrade.

## Decisions taken while building

- Email health counts emails linked to an SCCA record (`email_outbox.related_type` starting
  `scca`). Window open/reminder emails carry no record link, so they are not counted.
- "Failed" = failed after the last retry (3 attempts); queued or failed with retries left =
  "Retrying".

## Checks

- `tests/scca/test_scca_control_center.py` (14 tests). Whole `tests/scca`: 315 passed;
  `tests/admin`, `tests/auth`, `tests/test_*.py`: 197 passed. Ruff and format clean on the
  changed files; mypy no new errors (680 baseline).
- Not run here: `flask db upgrade` / `flask db check` on MySQL 8.4.

## To do on the PC

1. `flask db upgrade` (migration `b1d3f5a7c9e2`), then `flask db check`.
2. Restart the backend and the `scheduler` service.
