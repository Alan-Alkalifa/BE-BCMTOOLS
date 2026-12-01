# SCCA module security review — tasks

Date: 1 Dec 2026. Plan: `plan.md`. Result: `result.md`. ✅ done · ⏳ left for the owner.

## Setup
- ✅ Read the earlier reviews (backend 30 Nov, auth rounds 1–3) so nothing already reported is
  repeated. The global request-size limit stays with the backend review.
- ✅ Worked on copies in a Linux workspace (the PC's shell did not respond), with the PC's
  `tests/scca/*` staged. Before writing back, each original was checked to be unchanged since it
  was copied.
- ✅ Baseline: `pytest tests/scca` 206 passed.

## Review (checklist in `plan.md`)
- ✅ 1 Object access: every `{id}` route, attachments, lists, exports, monitoring, renewals.
- ✅ 2 Segregation of duties → SCCA-01 (reproduced: assessor alone took an SCCA to final).
- ✅ 3 Workflow under concurrency → SCCA-03 (reproduced: approval recorded on a reassigned step).
- ✅ 4 Mass assignment (clean).
- ✅ 5 Access scope rules (clean).
- ✅ 6 Workbook uploads → SCCA-02 (measured: 97 KB upload → 1.2 GB RAM, 15 s).
- ✅ 7 Exports: Excel report, monitoring exports, PDF (clean); browser CSV → SCCA-04.
- ✅ 8 Evidence files (clean).
- ✅ 9 Configuration and four-eyes publish (clean).
- ✅ 10 Emails and reminders (clean).
- ✅ 11 Demo data commands (clean).
- ✅ 12 Frontend: no `v-html`; sign-off error placement → SCCA-06.
- ✅ Found on the way: Manage export truncated at 100 rows → SCCA-05.

## Fixes
| ID | Change | Files | Tests |
|---|---|---|---|
| SCCA-01 | Editors can't hold or decide a sign-off step; submit, prefill, contributor change and approve-on-behalf enforce it; FE checklist line | BE `services/scca/{access,assessments,signers,approval}.py`; FE `utils/scca-checks.ts` | 8 in `tests/scca/test_scca_security.py`; e2e `a contributor on a sign-off step is listed before submit` |
| SCCA-02 | Unzipped-size limits before openpyxl (64 MB total, 12 MB XML); per-route body cap (413) | BE `services/scca/imports.py`, `api/scca/{imports,workflow}.py` | `test_a_workbook_that_unzips_too_large_is_refused_before_reading`, `test_an_upload_body_over_the_limit_is_refused_unread` |
| SCCA-03 | Conditional-UPDATE claim on the step (approve, reject, reassign, on behalf) and on the SCCA (submit); 409 for the loser | BE `services/scca/approval.py` | 4 race tests in `test_scca_security.py` |
| SCCA-04 | `csvCell` / `csvText`: formula-like cells prefixed with an apostrophe | FE `utils/csv.ts` (new), `pages/admin/scca-migration.vue` | e2e `the dry run report opens formulas from a workbook as text` |
| SCCA-05 | `list_assessments(max_per_page=…)`, export asks for up to 10,000 | BE `services/scca/assessments.py`, `api/scca/assessments.py` | `test_the_manage_export_has_every_row_not_only_the_first_page` |
| SCCA-06 | `renumberSignoffErrors`; `apiErrorText(error, errors)` | FE `composables/useScca.ts`, `components/scca/SccaResultForm.vue` | e2e `a sign-off error shows under its own step when a fixed step is not sent` |

- ✅ Every new test was run on the old code (8 backend files and 3 frontend files put back
  temporarily): all 15 backend tests and the 3 new e2e tests fail there. They pass on the new code.
- ✅ The existing e2e `submitting locks the assessment` used the contributor as a signer; it now uses
  a separate contributor (the API would refuse the old data).

## Verification
- ✅ Backend `pytest`: 310 passed; plus `tests/bianca/test_import.py`, `test_template.py`,
  `tests/test_sanitize.py`: 43 passed.
- ✅ `ruff check`, `ruff format --check` clean. `mypy`: no new errors in changed files.
- ✅ Frontend `eslint`, `nuxt typecheck`, `nuxt generate` pass. SCCA e2e (5 specs) pass.

## Left for the owner
- ⏳ Confirm the rule in SCCA-01 for the IT Support PIC step: the contributor (IT support) can no
  longer sign it.
- ⏳ Run the SQL in `result.md` (SCCA-01) on PROD to find SCCAs where an editor already holds a step;
  BCM reassigns those that are in approval.
- ⏳ Run the full backend suite on the PC (`tests/bcp`, `tests/ra`, the rest of `tests/bianca` were not
  in the workspace) and CI on MySQL.
- ⏳ Apply `csvText` to `pages/admin/ra-migration.vue` (same pattern, outside SCCA scope).
- ⏳ The app-wide `MAX_CONTENT_LENGTH` (backend review, 30 Nov) with an exception for SCCA/RA migration.
