---
description: Review a branch before opening a pull request (scope, standards, security, tests)
---

# /pre-pr-review

1. `git diff origin/DEV-BCMTOOLS...HEAD --stat`: one concern; split unrelated changes.
2. Read the whole diff against the rules in `.agents/rules/` (backend standards, app code,
   tests, migrations, CI/Docker, dependencies). List each departure with file and line.
3. If the diff touches auth, permissions, sessions, uploads, imports, exports, SQL, secrets,
   external calls or CI: run the `security-review` skill on the diff and fix what it confirms.
4. If it touches `.github/`, `scripts/`, `deploy/`, `Dockerfile` or compose files: check it
   against the `ci-cd-and-automation` skill.
5. Tests: every behaviour change and bug fix has a test; no test was skipped or weakened.
6. API: only additions; `app/docs/openapi.yaml` updated.
7. Run `/verify`.
8. Write the pull request with `.github/pull_request_template.md`: what changes for users,
   migrations, variables, dependencies, tests, rollback.
