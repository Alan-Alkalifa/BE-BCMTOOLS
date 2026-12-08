# SCCA Manage and Monitoring refresh — result (8 Dec 2026)

Built and tested. Not committed: the files are written to the working tree.

## Checks
- `pytest tests/scca tests/admin tests/test_docs*.py`: 268 passed.
- ruff check: clean for the changed files. One existing error elsewhere:
  `app/services/scca/admin_config.py` imports `window_errors` without using it (from the shared
  assessment windows change); left as it is.
- ruff format: clean. `scripts/ci/typecheck.py`: no new mypy errors.
- Migration `a1c3e5f7b9d2` is idempotent (drops `planned_go_live` only if it exists). Not run on
  MySQL here; `flask db upgrade` / CI `flask db check` will.

## Fixed along the way
- The old Need revision check filtered the audit log on target type `scca_assessment`, but
  events are stored as `scca_assessments`, so it fell back to the sign-off date. The helper uses
  the table name.
- The DR "no DR" gap read `final.dr_type`, a field the Final row does not have, so it showed on
  every proposed DR. It now reads the Final DR capacity (empty, NA or 0 = no DR).

## Deviation from the PRD
- The PRD says "Final DR type"; the Final row has no DR type, so the gap sits under Final DR
  capacity.

## Follow-ups (8 Dec 2026)
- CI lint: removed the unused `window_errors` import from `app/services/scca/admin_config.py`.
- Review finding confirmed and fixed: a yearly window in year 9999 made `PUT .../windows` fail
  with a 500 (`_shift` went past 9999-12-31), and a late-9999 end date plus grace days would
  overflow `grace_end`. Window dates (start, end, due-by) are now limited to 2000-2100 (422 on
  the field). `_shift` and `grace_end` also stop at `date.max` for rows saved before the check,
  as the shared RA helper already did. Tests in `test_scca_windows.py`.

## Export check (8 Dec 2026)
New `tests/scca/test_scca_exports_match.py` (56 tests on the demo seed) reads every export back
and compares it, cell by cell and in order, with the list or record on screen:
Monitoring Register (14 filter/sort cases), Renewals (7, incl. each KPI card), Bottlenecks (3),
Register > SCCA(s) for all 18 applications, Manage (6 x 2 roles), Approval My inbox (3),
My history (6), BCM board (7), and the final SCCA report as Excel and PDF for every final SCCA.

Fixed (10 of these tests fail without the fix):
- Exports now follow the on-screen column sort (Register, Renewals, Bottlenecks, Inbox, Board).
- Renewals export keeps the KPI card filter (`bucket`) and names it in the Filters line.
- My history "Status now" reads Need revision / In revision for a rejected draft (API
  `revision_state` on history rows; screen badge and Excel).
