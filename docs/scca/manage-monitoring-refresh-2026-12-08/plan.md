# SCCA Manage and Monitoring refresh — plan (8 Dec 2026)

PRD: "SCCA Manage and Monitoring refresh" (Claude doc, agreed 8 Dec 2026). Backend part.

1. **Need revision / In revision, one helper.** `services/scca/revision.py` decides the state of a
   rejected draft from the audit log: Need revision until a content change is saved after the
   latest rejection (`scca.updated`, `scca.ratings_saved`, `scca.interdependencies_saved`), then In
   revision. Comments, reassignments and opening the record are not changes. Every API reader
   (Manage list and export, record, refs, application lookup, Monitoring register, renewals,
   cards, exports) uses it; `revision_state`, `need_revision` and `in_revision` never overlap.
2. **Monitoring status filter**, grouped like the overview panels: `draft`, `waiting_submission`,
   `need_revision`, `in_revision`, `in_approval`, `escalated`, `overdue`, `due_30`, `due_90`, `final`.
3. **Overview cards** for four panels (Draft, In approval, Renewal, Final); the Draft parts add up
   to the Draft total. Earlier card names stay for API clients.
4. **Categories from the active configuration**: `by_category` order and labels, and
   `categories` in `/monitoring/org-values` for the filter.
5. **Labels without "owner"** in the Register and Renewals exports: Directorate, Sub directorate,
   Department.
6. **DR gap**: the message names why DR is proposed and what the Final row says; it reads the
   Final **DR capacity** (the Final row has no DR type field, so the old check always fired).
   "-" and other placeholders are refused at Submit as the acceptance justification and
   Accepted by (at least 3 letters or digits).
7. **Planned go-live removed**: column dropped (migration `a1c3e5f7b9d2`, down `e3a5c7e9b1d3`),
   schema, API field, submit check, demo W5 and tests.
8. **Exports**: PDF A3 table and the Excel SCCA details sheet show SCCA REF. NO. and FINAL DATE in
   separate columns.
