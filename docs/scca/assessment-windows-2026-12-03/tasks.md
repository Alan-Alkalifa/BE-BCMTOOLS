# SCCA assessment windows — tasks (3 Dec 2026)

> **8 Dec 2026:** the planned go-live date described here was removed (field, submit check and column). See `docs/scca/manage-monitoring-refresh-2026-12-08/`.

## Backend
- [x] Models `SccaAssessmentWindow` (stable `key`), `SccaWindowException`, `SccaWindowNotice`; SCCA columns
- [x] Migration `2026_12_03_0900-d2e4f6a8b0c3_scca_assessment_windows.py` (idempotent; permission, grants, menu, permissions_version)
- [x] RBAC: `scca.window.exception` (Administrator, BCM Admin); menu SCCA > Window exceptions
- [x] `services/scca/windows.py`: availability, windows, exceptions lookup, `check_start`, `stamp`, `ensure_editable`, `state`, `current`, `start_problem`, `transition`
- [x] Create / reason change / renewal stamp the window; demo seed and migration skip it
- [x] Edit and submit refuse a closed draft (409); record `permissions.can_edit/can_submit` false and `window` block
- [x] System change: overdue block lifted by a System change exception (picker and create)
- [x] Planned go-live: header field, required and not past at submit (New application)
- [x] `ValidationFailed.code` (`window_closed` for a closed window)
- [x] Config: `availability` rule + validation; `set_windows` + `WindowsIn`; copy on draft; problems; diff
- [x] Routes: `PUT /api/admin/scca-config/versions/<code>/windows`, `GET /api/scca/windows/current`, `GET/POST /api/scca/window-exceptions`, `PUT/DELETE /api/scca/window-exceptions/<id>`
- [x] Renewals: `can_generate` follows the window and cut-off; `window_problem`; `window`
- [x] Window emails in `run-reminders` (`window_notices.py`, `notifications.window_*`), deduplicated by window key
- [x] CLI `flask scca window-transition --until YYYY-MM-DD`
- [x] OpenAPI entries; tests (15 new); admin menu test updated
- [x] ruff, format, mypy (no new errors in new code), full suite

## Frontend
- [x] Types and API: `SccaConfigWindow`, `SccaWindow`, `SccaReasonWindow`, `SccaWindowState`, `SccaWindowException`; `useSccaWindows`, `sccaWindowExceptionApi`, `sccaConfigApi.setWindows`
- [x] Lists: Availability column (All year / Windows only)
- [x] Assessment windows tab (`components/admin/scca-config/Windows.vue`)
- [x] Application tab: reason window states, notice, Planned go-live date
- [x] Submit check list: planned go-live missing / passed
- [x] Record: window note (open, grace, exception) and read-only message (closed)
- [x] Renewals: window bar, row reason on Generate
- [x] Window exceptions page + grant/change dialog
- [x] e2e: `scca-windows.spec.ts`; fixtures (permission, windows mock, go-live)
- [x] eslint, typecheck, generate, e2e (SCCA + admin)

## Not done here
- [ ] Run `flask db upgrade` on MySQL (checked on SQLite only)
- [ ] Commit (left to you)
