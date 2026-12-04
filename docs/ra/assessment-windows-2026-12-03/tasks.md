# RA assessment windows — tasks (3 Dec 2026)

## Backend
- [x] Shared date rules `services/assessment_windows.py`, used by SCCA and RA
- [x] Models `RaAssessmentWindow`, `RaWindowException`, `RaWindowNotice`, `RaVersionDivision`, `RaVersionDiagram`; availability; assessment window columns
- [x] Migration `a5c7e9b1d3f6` (tables, columns, copies, period conversion, permissions, menus)
- [x] Divisions and team diagrams per version; old routes deprecated (writes 409)
- [x] `services/ra/windows.py`, `window_exceptions.py`, `window_notices.py`; every create path; edit and submit
- [x] Routes: version windows, divisions, diagrams; `GET /api/ra/windows/current`; window exceptions
- [x] Emails in `run-reminders`; CLI `ra window-transition`; demo seed and reset
- [x] Assessment period removed (deprecated GET kept)
- [x] OpenAPI, tests (`tests/ra/test_ra_windows.py`), README

## Frontend
- [x] RA configuration: version bar on every tab, live note, versioned Divisions and Team diagrams, Assessment windows tab
- [x] Shared window editor, banner and sentences with SCCA
- [x] New assessment, Details tab, Import from Excel, Manage, Monitoring > Renewals, record notes
- [x] RA HO and RA Branch > Window exceptions
- [x] Divisions and diagrams on building and RA pages follow the module and version
- [x] Assessment period tab and line removed
- [x] e2e `ra-windows.spec.ts`, fixtures and updated specs
