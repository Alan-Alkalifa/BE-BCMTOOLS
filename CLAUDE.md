# BE-BCMTOOLS: instructions for Claude Code

The rules, workflows and skills for every coding agent live in `.agents/` (see
`.agents/README.md`). Antigravity reads them there; this file brings the same rules into Claude
Code. Change a rule in `.agents/rules/`, never here.

## Rules

Always:
@.agents/rules/backend-standards.md

When the change touches `app/**/*.py`:
@.agents/rules/python-app-code.md

When it touches `tests/**/*.py`:
@.agents/rules/tests.md

When it touches `migrations/**`:
@.agents/rules/migrations.md

When it touches `.github/`, `scripts/`, `deploy/`, `Dockerfile`, `.dockerignore`, `.trivyignore`, `compose*.yaml`, `docker-entrypoint.sh` or `gunicorn.conf.py`:
@.agents/rules/ci-cd-docker.md

When it touches `requirements*.in`, `requirements*.txt`, `pyproject.toml` or `.github/dependabot.yml`:
@.agents/rules/dependencies.md

Sites configuration (Administration > Sites configuration) is closed: it keeps only Disaster or
incident and Earthquakes. Don't add tabs or settings to it. New live settings go to RA
configuration as a live tab, or to the page they belong to.

## Workflows (slash commands)

`/verify`, `/add-endpoint`, `/new-migration`, `/add-dependency`, `/sync-dev`, `/pre-pr-review`,
`/release-prod`, `/update-ci-pins`, `/fix-dependabot-pr`. Each runs the matching file in
`.agents/workflows/` (the commands in `.claude/commands/` come from
`python scripts/agents/sync_claude.py`). When a request matches one (for example "add an
endpoint for ..."), follow that workflow even if the command wasn't typed.

## Skills

`graphify`, `security-review` and `ci-cd-and-automation` are in `.claude/skills/` (copies of
`.agents/skills/`, kept by the `skills` CLI from `skills-lock.json`). When to use each is in the
standards above.

On every task: graphify before changing code (`graphify update .`, then query/explain/path);
security-review on the diff before every commit, fixing confirmed findings.

## Working on this machine

PowerShell from the repo root with `.venv` active. Never read, print or paste `.env` or
`.env.*` (only `.env.example.*`); refer to variables by name. Commit, push, open pull requests or
run workflows only when asked.
