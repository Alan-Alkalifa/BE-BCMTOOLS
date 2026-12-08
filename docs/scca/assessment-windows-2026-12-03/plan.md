# SCCA assessment windows — plan (3 Dec 2026)

> **8 Dec 2026:** the planned go-live date described here was removed (field, submit check and column). See `docs/scca/manage-monitoring-refresh-2026-12-08/`.

Source: PRD "SCCA assessment windows" (claude.ai doc and project note
`claude/SCCA_Assessment_Windows_PRD_2026-12-03.md`). Goal: reduce reviewer workload by limiting
when Annual review and New application SCCAs can be **started**, while System change stays open
all year. Everything is configured in SCCA configuration and published with four-eyes.

## Decisions carried from the PRD

- Each reason of *Reason for assessment* has **Availability**: All year or Windows only
  (`attrs.availability`). A missing rule means All year, so nothing changes at deploy.
- **Assessment windows** belong to the configuration version: name, reasons, start and end
  (inclusive), grace days (default 0), reminder days (default 30, 14, 3), and for an Annual
  review window a due-by cut-off (default: the end date). Windows of the same reason can't
  overlap. One period for everyone.
- Outside a window only a **window exception** (BCM Admin, `scca.window.exception`): one
  application, one reason, an end date with no maximum, a note. Annual review exceptions ignore
  the cut-off; System change exceptions lift the overdue block. A New application exception can
  name an application not in the list by code and name. BCM has no other bypass.
- Drafts started in a window can be changed and submitted until end + grace days, then are
  read-only until a new window opens or an exception is granted. Approval is never limited.
- Annual review covers only applications due by the cut-off (overdue included).
- Users start drafts themselves; Generate (Renewals) only while the window is open.
- New application: a planned go-live date is required to submit and can't be in the past.
- Emails only for Annual review windows: when the window opens (users whose access scope has
  applications due by the cut-off; not BCM) and on reminder days (those users for what is not
  started, plus editors of drafts started in the window). Sent once each.
- SCCA migration and the demo seed are exempt. Rollout: a CLI sets the last edit day of drafts
  that were open before the windows.

## Backend

1. Models + migration `d2e4f6a8b0c3`: `scca_assessment_windows` (with a stable `key` kept across
   versions), `scca_window_exceptions`, `scca_window_notices`; SCCA columns `window_id`,
   `exception_id`, `edit_until`, `planned_go_live`; permission, grants and menu.
2. `services/scca/windows.py`: availability, open/next window, `check_start`/`stamp` on create,
   reason change and renewal, `ensure_editable` on edit and submit, record state, `current()`.
3. Configuration: `availability` list rule, `PUT …/versions/<code>/windows`, copy on new draft,
   publish checks, diff section "Assessment windows".
4. APIs: `GET /api/scca/windows/current`, window exceptions CRUD (audited), Renewals
   `can_generate`/`window_problem`/`window`.
5. Emails in the reminder job (`window_notices.py`), CLI `flask scca window-transition`.
6. OpenAPI, tests (`tests/scca/test_scca_windows.py`), full suite, ruff, mypy (no new errors).

## Frontend

1. SCCA configuration: Availability column on Lists > Reason for assessment; new
   **Assessment windows** tab.
2. New assessment / Application tab: each reason shows its window state; a notice when the
   picked reason is Windows only; Planned go-live date for New application (also in the
   submit check list).
3. SCCA record: grace/exception notice; read-only message once the window closed.
4. Monitoring > Renewals: window bar; Generate disabled with the reason per row.
5. New page **SCCA > Window exceptions** (grant, change end date or note, revoke, filters).
6. e2e spec `e2e/ui/scca-windows.spec.ts`; eslint, typecheck, generate, SCCA/admin e2e.
