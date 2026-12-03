# RA: assessment period, capacity 0, Hyspace floor, sign-off history export (2 Dec 2026)

> The assessment period was replaced on 3 Dec 2026 by assessment windows:
> see `docs/ra/assessment-windows-2026-12-03/`. The rest of this note still applies.

| | |
|---|---|
| Assessment period | RA configuration > Assessment period (live, per module, off by default): when New building and Annual review RAs can be started. A Structural change and RAs already started are never blocked |
| Dates | 1 to 12 periods (`periods`, added 3 Dec 2026); a saved or sent `start_date`/`end_date` is one period |
| Enforced on the server | `assessment_period.ensure_open` in `assessments.create`, `create_with_building`, `update` (a changed reason), `renewals.generate` (single and bulk) and `imports.run_import`; 409 with the next opening date |
| Settings API | `GET/PUT /api/admin/ra-config/assessment-period?kind=`, `POST …/preview`, `GET /api/ra/assessment-period?kind=`; audit `ra.assessment_period_updated` |
| Migrations | `c5f9d3b7e1a2` (capacity 0), `d6a0e4c8f2b3` (`ra_settings.assessment_period`) |
| On-site capacity | 0 by default, never empty; NULL became 0 |
| Hyspace floor | Stored as "Lantai 12"; the API also takes "12" |
| Sign-off history | `GET /api/ra/assessments/{id}/signoff-history.xlsx` |
| Sites configuration | Still closed to new settings: the period is an RA configuration tab |

## Open

- The period is checked on the day (WIB); an RA started on the last open day can be submitted
  and signed off later.
- The RA migration tool (`ra.migrate`) brings in signed historical RAs and is not limited.
