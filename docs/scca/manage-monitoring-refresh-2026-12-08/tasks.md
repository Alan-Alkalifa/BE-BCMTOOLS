# SCCA Manage and Monitoring refresh — tasks (8 Dec 2026)

- [x] `services/scca/revision.py` (`states`, `state`, `states_for`, `fields`, `status_text`)
- [x] Assessments API: `_summary` (batched for the list and export), `_ref`, `_detail`, application lookup
- [x] Monitoring: exclusive flags, `revision_state` on refs, renewal status, export status text
- [x] Status filter groups (`STATUS_FILTERS`), escalated and renewal buckets in the register
- [x] Overview cards for the four panels; `by_category` from the active configuration
- [x] `org-values` returns the configuration categories
- [x] Export labels: Directorate, Sub directorate, Department
- [x] DR gap wording with its cause, on the Final DR capacity; placeholder check at Submit
- [x] Planned go-live: model, schema, API, submit check, demo, tests; migration drops the column
- [x] PDF and Excel: SCCA REF. NO. and FINAL DATE columns
- [x] OpenAPI: status enum, cards, `by_category.label`, `categories`, revision fields
- [x] Tests: revision states (comment is not a change), panel counts = filter counts, export headers, DR wording and placeholders
- [x] ruff, format, CI typecheck (no new errors), tests/scca + tests/admin + docs tests
