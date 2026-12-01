# SCCA module security review (FE + BE) — result

Date: 1 Dec 2026. Plan: `plan.md`. Steps: `tasks.md`. The same files are in both repos.

**Summary.** Six findings were confirmed and all six are fixed with regression tests (two High, one
Medium, three Low). The most serious: an assessor could put themselves on all nine sign-off steps and
approve their own SCCA through to final, and a ~100 KB workbook upload could take a worker's memory
to more than 1 GB. Each new test fails on the old code and passes on the new.

| ID | Severity | Side | Finding | Status |
|---|---|---|---|---|
| SCCA-01 | High | BE (+FE) | The assessor or contributor can sign their own SCCA | Fixed |
| SCCA-02 | High | BE | A small workbook upload unzips to GBs in memory (DoS) | Fixed |
| SCCA-03 | Medium | BE | Two decisions on one step at the same time both go through | Fixed |
| SCCA-04 | Low | FE | Migration dry-run CSV runs formulas from workbooks | Fixed |
| SCCA-05 | Low | BE | Manage > Export stops at 100 rows | Fixed |
| SCCA-06 | Low | FE | A sign-off error shows under the wrong step | Fixed |

## Findings

### SCCA-01 High — the assessor or contributor can sign their own SCCA
- **Where:** `services/scca/assessments.py` `_set_signoffs`, `set_contributor`;
  `services/scca/signers.py` `prefill`; `services/scca/approval.py` `submit_problems`, `_current_step`,
  `approve_on_behalf`.
- **What:** `_set_signoffs` checked only that a signer has SCCA access (and the step's role, which
  V4.2 leaves empty). Nothing stopped the assessor from naming themselves for every chosen step.
  At Submit, `is_pending_approver` then let them approve each step in turn.
- **Proof:** a scratch test signed in as the assessor, saved themselves on all nine steps, submitted
  and approved nine times. Result: **final**, with no other person involved. The same holds for the
  contributor, and for a signer who is made the contributor after being picked. A default or fixed
  signer who is also the assessor (a BCM user assessing) does the same through prefill and Submit.
- **Impact:** the application's criticality category, RTO and RPO become final and are written to
  the application master (`applications.apply_final`) without the segregation of duties the
  process requires. The code already meant to prevent this: `reassign` refuses an editor
  ("cannot approve their own SCCA"), and `renew` drops the new editors' old steps. The rule was
  just missing on the main path.
- **Fix:**
  - `access.editor_ids` and `access.own_signoffs` (read from the relationships, so a new SCCA that
    isn't flushed yet answers correctly).
  - Saving a sign-off refuses the assessor or contributor (422 on `signoffs.N.user_id`).
  - Making someone contributor is refused while they hold a step (422 names the step).
  - A default signer who is an editor isn't prefilled.
  - Submit refuses `own_signoffs` (chosen/default steps) and `own_fixed_signers` (a fixed signer who
    is an editor), with what to do next.
  - Approve and reject refuse an editor even if old data gives them the step (403).
  - `permissions.can_decide` is false for an editor.
  - Approve on behalf refuses a step whose approver is an editor (409: reassign first).
  - FE: the Result tab's pre-submit checklist lists "Someone other than the assessor or contributor
    to sign: …".
- **Tests:** `tests/scca/test_scca_security.py`: `test_the_assessor_cannot_pick_themselves_for_a_sign_off_step`,
  `test_the_contributor_cannot_sign_either`, `test_a_signer_cannot_become_the_contributor`,
  `test_submit_refuses_an_own_sign_off_already_on_record`, `test_an_editor_never_approves_a_step_they_hold`,
  `test_bcm_cannot_approve_on_behalf_of_an_editor`, `test_a_default_signer_who_assesses_is_not_prefilled`,
  `test_a_fixed_signer_who_assesses_stops_submit`. FE e2e: `a contributor on a sign-off step is listed before submit`.
- **Owner decision:** in V4.2 the contributor is the application's IT support. That person can no
  longer also sign "Assessment by IT Support PIC"; another IT person must. This follows the rule
  the code already states in `reassign` and `renew`. If BCM wants that one step exempt, it should be
  a configuration flag per step, not a removal of the check.
- **Existing data:** SCCAs already in approval with an editor on a pending step now wait for BCM to
  reassign that step. To find them:
  `SELECT a.ref_no, s.role, s.status FROM scca_signoffs s JOIN scca_assessments a ON a.id = s.assessment_id WHERE s.user_id IN (a.created_by_id, a.contributor_id) AND a.status <> 'final';`

### SCCA-02 High — a small workbook upload unzips to GBs in memory
- **Where:** `services/scca/imports.py` `open_book`, used by Upload Excel (new and into a draft,
  preview and import), SCCA migration, and the BIANCA importer. Routes: `api/scca/imports.py`.
- **What:** the 10 MB limit was on the compressed upload. openpyxl then loads every cell into memory.
  Sheet XML compresses very well.
- **Proof:** a 97 KB .xlsx with 3 million tiny cells (45 MB of XML) took **1.2 GB of RAM and 15 s** of
  CPU to open. A 10 MB upload of the same kind is ~100× that, enough to kill a gunicorn worker (3 per
  container). Any user with `scca.create`, or the editor of a draft, can send it.
- **Fix:**
  - Before openpyxl runs, the zip directory's sizes are summed: more than **64 MB unzipped**, or more
    than **12 MB of XML**, is refused (422 with what to do). The template is 1.2 MB unzipped with
    0.6 MB of XML; the largest template in the app (BIA) has 1.2 MB of XML. Python's zipfile stops
    at the stated size and fails the CRC on more, so the directory can't lie about a member. Worst
    case now: ~330 MB for 12 MB of XML.
  - SCCA upload routes set `request.max_content_length` (workbook + 1 MB; evidence file + 1 MB on
    approve-on-behalf). A larger body gets 413 before Werkzeug spools it.
- **Tests:** `test_a_workbook_that_unzips_too_large_is_refused_before_reading` (asserts openpyxl
  is never called), `test_an_upload_body_over_the_limit_is_refused_unread`.
- **Still open (not SCCA-only):** the app-wide `MAX_CONTENT_LENGTH` from the 30 Nov backend review.
  SCCA migration accepts 400 MB per request by design, so a global cap needs a per-route exception.

### SCCA-03 Medium — two decisions on one step at the same time both go through
- **Where:** `services/scca/approval.py` `approve`, `reject`, `reassign`, `approve_on_behalf`,
  `submit`.
- **What:** each action read the step in memory, checked it, then wrote it back. With several
  workers, two requests on the same pending step (an approval while BCM reassigns, or a double click
  on Approve/Reject) both passed the check. The second one overwrote the first.
- **Proof:** a scratch test let a reassignment commit after the approval request had loaded the
  step. The approval still returned 200 and recorded **"approved"** on a step that now belonged to
  the stand-in, who had approved nothing. The reverse order reopens an approved step as "pending"
  under a new person while the SCCA moves on. A double Submit sends the first approver two emails
  and logs "submitted" twice.
- **Fix:** each decision first claims the step with one conditional UPDATE: `status = 'pending'` and
  the signer this request saw. Submit claims the SCCA with `status = 'draft'`. Only one request can
  match. The other gets 409 "Someone else acted on this step at the same time. Reload the SCCA and
  try again." The claim runs after all validation, so a refused input never holds the step. (Same
  pattern as the round-3 auth fixes; MySQL's dialect reports matched rows, so `rowcount` is
  reliable.)
- **Tests:** `test_an_approval_racing_a_reassignment_is_refused`,
  `test_a_second_decision_on_the_same_step_is_refused`,
  `test_a_reassignment_racing_an_approval_is_refused`,
  `test_a_second_submit_at_the_same_time_is_refused`. The "other worker" commits on its own
  connection, so the request under test keeps its stale view, as in production.

### SCCA-04 Low — migration dry-run CSV runs formulas from workbooks
- **Where:** FE `pages/admin/scca-migration.vue` `downloadReport`.
- **What:** the CSV is built in the browser from file names, application codes and names, and
  messages taken from many people's workbooks. Quoting doesn't stop Excel from running
  `=HYPERLINK(…)`, `@SUM(…)` or `-2+3`.
- **Fix:** new `utils/csv.ts` (`csvCell`, `csvText`). A cell starting with `= + - @`, tab or CR gets
  a leading apostrophe, the same rule as the API's Excel exports (`sanitize.excel_text_cell`).
- **Test:** e2e `the dry run report opens formulas from a workbook as text`, which reads the
  downloaded CSV.
- **Same pattern outside scope:** `pages/admin/ra-migration.vue` line 176. One line with `csvText`
  fixes it.

### SCCA-05 Low — Manage > Export stops at 100 rows
- **Where:** `api/scca/assessments.py` `scca_export_assessments` → `assessments.list_assessments`.
- **What:** the export asked for 10,000 rows, but `db.paginate(max_per_page=100)` capped it. A user
  with more than 100 SCCAs got a partial export, and the audit event's `rows` showed 100.
- **Fix:** `list_assessments(max_per_page=…)`. The export passes `EXPORT_MAX_ROWS = 10_000`; the list
  pages keep 100.
- **Test:** `test_the_manage_export_has_every_row_not_only_the_first_page` (105 rows).

### SCCA-06 Low — a sign-off error shows under the wrong step
- **Where:** FE `components/scca/SccaResultForm.vue`.
- **What:** fixed steps aren't sent, so the API's `signoffs.N` counts only the sent rows. The form put
  the error on the N-th row on screen. With a fixed step before others, every message (including the
  new SCCA-01 one) landed one step too early, under the wrong person.
- **Fix:** `renumberSignoffErrors` (in `useScca.ts`) maps sent rows back to screen rows.
  `apiErrorText` takes the renumbered list.
- **Test:** e2e `a sign-off error shows under its own step when a fixed step is not sent`.

## Checked and clean
- **Object access:** every `/api/scca/assessments/{id}…` route loads through `_get` (view) or
  `_get_editable` (editor + draft). Attachments must belong to that SCCA. Lists, exports, monitoring
  and renewals go through `visible_to` / `_scope`. Approval board and nudge/reassign/on-behalf need
  `scca.approval.manage`. SCCA activity is in the admin audit view (`admin.audit.view`).
- **Mass assignment:** schemas forbid extra fields. `LOCKED_FIELDS` keeps `ref_no`, assessor,
  contributor and application off the generic setter. Scores, status, category and approval fields
  aren't in any input schema.
- **Access scope:** reason and scope rules apply on create, on application change and on import.
  The BCM bypass needs `scca.view_all` or `scca.approval.manage`. Generated annual reviews are
  read-only to directorate viewers.
- **Configuration:** four-eyes publish (the requester can't publish; any edit withdraws the request).
  Signers and step comments need `scca.settings.manage` / `scca.config.manage`. Access rules need
  `scca.settings.manage`.
- **Uploads:** macros (.xlsm), old/password-protected files and non-zip files are refused. Migration
  zip members are capped by size and read by base name only (no path use). Evidence files are
  sniffed by content and served `as_attachment` with `nosniff`.
- **Exports:** the Excel report is written by `xlsx_template` (inline strings, no formulas from user
  text). Monitoring/approval exports use `append_safe`. File names are built from safe characters.
  The PDF and emails escape user text.
- **Demo data:** `scca seed-demo` / `reset-demo` are refused in production. `--wipe-all` only on
  local/dev and asks first.
- **Frontend:** no `v-html` in SCCA code. Links are app routes. Page `permission` meta is only for
  the UI; the API enforces every check. PostHog events carry no SCCA content.

## Info (no change)
- I-1 `GET /api/scca/applications` without an Annual/System change reason lists every active
  application with its latest SCCA's header to any `scca.access` user. The interdependency picker
  needs every application, so this is by design. The header holds no ratings.
- I-2 BCM can nudge the approver of an SCCA they assess. It only sends a reminder.
- I-3 The approval inbox still lists an old SCCA whose current step an editor holds. They see no
  Approve button; BCM reassigns.

## Verification
- Backend: `pytest` 310 passed (tests/auth, tests/admin, tests/scca, test_docs, test_errors; 206 →
  221 SCCA tests), plus 43 passed in `tests/bianca/test_import.py`, `test_template.py` and
  `tests/test_sanitize.py` (BIANCA reads workbooks through the same `open_book`). `ruff check` and `ruff format --check` clean. `mypy app`: no new errors in the
  changed files (110 SCCA errors before and after; the repo's baseline has 688).
- Frontend: `eslint`, `nuxt typecheck` and `nuxt generate` pass. SCCA e2e specs pass, including the
  three new tests, which fail on the old code.

## Files changed
- Backend: `app/services/scca/{access,approval,assessments,signers,imports}.py`,
  `app/api/scca/{assessments,imports,workflow}.py`, new `tests/scca/test_scca_security.py`.
- Frontend: `app/utils/csv.ts` (new), `app/utils/scca-checks.ts`, `app/composables/useScca.ts`,
  `app/components/scca/SccaResultForm.vue`, `app/pages/admin/scca-migration.vue`,
  `e2e/ui/scca-approval.spec.ts`, `e2e/ui/scca-import.spec.ts`.
