# RA assessment windows and versioned divisions and diagrams — result (3 Dec 2026)

Both parts are built in the backend and the frontend. Divisions and team diagrams look the same
to users after the upgrade. Reasons are open all year unless the module had an assessment period
switched on: that module's period becomes windows (below).

## What changed

**RA configuration (Administration > RA configuration)**
- Divisions, Team diagrams and the new **Assessment windows** tab are part of a version: edited
  in the draft, read only on the active and retired versions, published by two people, listed in
  Changes and in the activity log.
- Reminders and escalation, Access scope, Past disasters and Emergency places stay live.
- The module picker and the version bar (version picker, Start draft, Request publish, Approve,
  Discard) show on every tab. Live tabs say: "These settings are live: they apply at once and are
  not part of a version."
- The **Assessment period** tab is gone.

**Assessment windows, RA HO and RA Branch separately**
- Availability per reason (All year, Windows only) and windows with SCCA's settings, validation,
  quarters and yearly repeat.
- A Windows-only reason starts only in an open window or under a window exception (422
  `window_closed`, with the next window's dates).
- A draft changes and submits until end plus grace days (or the exception's end); after that it
  is read only with the reason, and edit and submit answer 409. Sign-off is never limited.
- Annual review: only buildings and branches due by the window's cut-off, overdue ones too.
- **Window exceptions** pages under RA and RA Branch (`ra.window.exception`,
  `ra_branch.window.exception`; Administrator and BCM Admin), audited as
  `ra.window_exception_granted/changed/revoked`.
- RA has SCCA's System change rule (a Structural change on an overdue building is refused), so a
  Structural change exception lifts it.
- Emails for Annual review windows in `flask ra run-reminders`, once each
  (`ra_window_notices`).
- CLI `flask ra window-transition --until`; the demo seed and reset cover cases W1 to W4.

## Every way of starting an RA checks the windows

| Path | Where |
| --- | --- |
| New assessment (existing building) | `assessments.create` |
| New assessment with a new building | `assessments.create_with_building` (before anything is saved), then `create` |
| Import from Excel | `imports.run_import` (before the building is created); the preview saves nothing and the dialog shows the reason's window |
| A draft's changed reason | `assessments.update` |
| Monitoring > Generate annual review, single and bulk | `renewals.generate` through `create`; a refused row is listed |

RA has no separate Start renewal button: Generate annual review is that action. The RA migration
of signed historical workbooks is not limited.

Editing and submitting go through `signoff.ensure_draft` (details, ratings, signers, import into
a draft, move to the active version, submit).

## Shared with SCCA

- Backend: the date rules (`services/assessment_windows.py`: occurrences, yearly runs, overlap
  and window validation, grace end, closed message) and the window schema (`WindowsIn`).
- Frontend: `AssessmentWindowsEditor.vue`, `AssessmentWindowBanner.vue`,
  `utils/assessment-windows.ts`.
- Mirrored for RA: models, `windows.py`, `window_exceptions.py`, `window_notices.py`, the API,
  the exception pages and form, the tests.

## Migration `a5c7e9b1d3f6` (after `f7b9d1c3e5a8`)

- New tables `ra_version_divisions`, `ra_version_diagrams`, `ra_assessment_windows`,
  `ra_window_exceptions`, `ra_window_notices`; availability on versions; window columns on
  assessments; permissions, menus and `permissions_version`.
- Copies today's divisions into the active version and the open draft of both modules (a
  division keeps its number), and the team diagrams into every version of each module, so RAs on
  retired versions keep an uploaded chart. `ra_divisions` and `ra_diagrams` stay, read only.
- Converts a switched-on Assessment period into windows in the module's active version and open
  draft, for New building and Annual review, and marks both Windows only: dates become one window
  per range (repeat every year as it was set; ranges that touch are merged), quarters one yearly
  window per ticked quarter; grace 0, reminders 30, 14, 3. The Annual review cut-off is a year
  after the window's end, because the old period limited when, never which buildings. A period
  that was off, or covered the whole year, gives nothing.
- Checked up, down and up on local MySQL; `flask db check` reports no difference; one head.

## Compatibility

- Old `GET` routes of divisions and diagrams answer from the active version; their writes (and
  `POST /api/ra/divisions`) answer 409 "This setting is now changed in a draft version."
- `GET /api/ra/assessment-period` answers from the windows. All of these are deprecated in
  OpenAPI.
- Adding a division from a building's occupants dialog is gone: BCM adds divisions in a draft.

## Security review

No high-confidence vulnerabilities found. Checked: the exception routes (permission per module,
an exception of the other module answers 404), starting, editing and submitting on every path,
draft versions of diagrams and texts hidden from users without RA configuration, draft-only
writes that withdraw a pending publish request, four-eyes publish, email recipients (BCM
excluded, each user's access scope) and escaping.

## Checks

- Backend: ruff clean; one migration head; `test_docs` passes. Suite: core 196 passed; BIA and
  BCP 463 passed, 1 skipped; RA 725 passed; SCCA 244 passed. mypy and pytest-xdist are not
  installed on this machine, so `typecheck` was not run.
- Frontend: see `docs/ra/assessment-windows-2026-12-03/` in FE-BCMTOOLS.

## Before production

1. `flask db upgrade`, then `flask rbac sync` (the two new permissions and menus).
2. If a module's Assessment period was on, check the converted windows (and their cut-off) in RA
   configuration: they are live at once and their emails start with the next reminders run.
3. Start a draft per module: set Availability, add or adjust windows, publish (four eyes).
4. Run `flask ra window-transition --until <date>` after publishing a version that marks reasons
   Windows only, and after the upgrade for a converted period.
5. Users with an open session see the new menus after the `permissions_version` bump.

## Demo data

`flask ra seed-demo` marks reasons Windows only in the active versions and adds demo windows and
exceptions (W1 to W4: open, closed with grace days, next, a read-only draft); `--no-windows`
leaves the configuration alone, and `flask ra reset-demo` removes them.
