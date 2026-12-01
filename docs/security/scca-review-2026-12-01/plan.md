# SCCA module security review (FE + BE) — plan

Date: 1 Dec 2026. Repos: `BCMTOOLS/backend` and `BCMTOOLS/frontend`, working trees as found on DEV/ALAN
(the auth review rounds 1–3 and their fixes included). Companion files: `tasks.md` (what was done, step
by step) and `result.md` (findings, fixes, verification). The same three files are in both repos.

## Why this review

The auth rounds checked who can sign in. The SCCA module decides what a signed-in user can do to an
application's criticality rating: who sees an SCCA, who edits it, who approves each of its nine sign-off
steps, and what a workbook upload can do to the server. A wrong answer here changes a bank system's
criticality category (and its RTO/RPO) without the review the process requires, so this round looks at
**business logic and segregation of duties** as much as at classic injection.

## Scope

Backend (48 files):
- routes: `app/api/scca/{assessments,workflow,imports,config,access}.py`, `app/api/admin/scca_migration.py`,
  and the SCCA parts of `app/api/admin/{audit,applications,users}.py`, `app/api/auth/users.py` (pickers);
- services: `app/services/scca/*` — authorization (`access`, `scope`, `access_rules`, `signers`, `roles`),
  workflow (`approval`, `approvals`, `assessments`, `renewals`), spreadsheets (`imports`, `migration`,
  `reports/{context,excel,pdf}`), `admin_config`, `config`, `dr`, `monitoring`, `notifications`,
  `reminders`, `demo`, `activity`, `recovery`, `gaps`, `calculator`, `formula`, `workdays`, `settings`;
- `app/models/scca/*`, `app/schemas/scca/*`, `app/services/sanitize.py`, `app/cli.py` (SCCA commands);
- tests: `tests/scca/*` (206 tests).

Frontend:
- `app/composables/useScca*.ts`, `app/utils/scca*.ts`;
- `app/components/scca/*` (27), `app/components/admin/scca-config/*` (11);
- pages `app/pages/scca/**`, `app/pages/admin/{scca-config,scca-migration}.vue`,
  `app/pages/admin/settings/scca.vue`;
- e2e `e2e/ui/scca*.spec.ts`, `e2e/fixtures/scca*.ts`.

Not repeated: VULN-001 (secrets in git history) and the global request-size limit
(`MAX_CONTENT_LENGTH`), both in the backend security review of 30 Nov. The SCCA workbook reader's own
decompression limit is in scope, because only this module's code can fix it.

## Checklist

| # | Area | Questions |
|---|---|---|
| 1 | Object access (IDOR) | Does every `/api/scca/assessments/{id}/…` route load through `_get` / `_get_editable`? Attachments tied to their assessment? Lists, exports and monitoring limited by `visible_to` / scope? |
| 2 | Segregation of duties | Can the assessor or contributor sign a step of their own SCCA (picked, default or fixed signer, or by becoming contributor later)? Can BCM approve on behalf of, or reassign to, an editor? |
| 3 | Workflow state machine | Submit / approve / reject / reassign / on-behalf only from the right status and step; what two requests at the same time do (double click, approve vs reassign). |
| 4 | Mass assignment | Which body fields reach the model (`_apply_fields`, `LOCKED_FIELDS`); can an editor set `ref_no`, `status`, the assessor, scores? |
| 5 | Access scope rules | Directorate scope for Annual review / System change, generated drafts, renewals generate; BCM bypass only with the BCM permissions. |
| 6 | Workbook uploads | Size limits before reading, macros, password-protected files, zip bombs (compressed vs uncompressed), zip members in migration, what the reader trusts. |
| 7 | Exports | Excel report and monitoring exports (formula injection), PDF (HTML injection), Content-Disposition file names, CSV built in the browser. |
| 8 | Evidence files | Approve-on-behalf upload: type sniffing, size, download headers. |
| 9 | Configuration | Versions, four-eyes publish, signers and access rules behind the right permissions. |
| 10 | Emails and reminders | User text escaped in email HTML; the reminder CLI. |
| 11 | Demo data | `scca seed-demo` / `reset-demo` refused in production. |
| 12 | Frontend | `v-html`, links, route guards (UX only), error mapping, analytics events, client-side files. |
| 13 | Tests | A failing-then-passing test for every fix. |

## Method

1. Read every route and the services it calls; follow each candidate to the data it touches.
2. Rate each item **confirmed** (reproduced with a scratch test or provable from the code), **needs
   verification** (depends on deployment), or info.
3. Fix what is confirmed, with a regression test that fails on the old code; keep the behaviour users
   rely on, and make every new refusal say what to do instead.
4. Verify: backend `pytest tests/scca` plus the full suite, `ruff check`, `ruff format --check`,
   `mypy`; frontend `eslint`, `nuxt typecheck`, `nuxt generate`, the SCCA e2e specs.

## Then

The modern-web-guidance pass on the SCCA frontend (`frontend/docs/modern-web/scca-2026-12-01/`).
