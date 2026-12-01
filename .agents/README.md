# Agent rules, workflows and skills

Shared instructions for coding agents (Antigravity, Claude Code, Cursor and others that read
`.agents/`) working on BE-BCMTOOLS. People can read them as the team's standards too.

## Rules (`rules/`)

| File | Applies | Covers |
| --- | --- | --- |
| `backend-standards.md` | always | Layout, non-negotiables, commands, style, skills |
| `python-app-code.md` | `app/**/*.py` | Routes, permissions, errors, audit, Decimal, time, input/output safety, types |
| `tests.md` | `tests/**/*.py` | Fixtures, no network, fixed clocks, parallel-safe, shards |
| `migrations.md` | `migrations/**` | Additive, idempotent, one head, `flask db check` |
| `ci-cd-docker.md` | `.github/`, `scripts/`, `deploy/`, Dockerfile, compose | Required checks, SHA pins, no script injection, image and server hardening |
| `dependencies.md` | `requirements*`, `pyproject.toml` | The hashed lock files |

## Workflows (`workflows/`, run as `/<name>`)

| Workflow | When |
| --- | --- |
| `/verify` | Before every push: all local quality gates |
| `/add-endpoint` | A new or changed API endpoint |
| `/new-migration` | A schema or data change |
| `/add-dependency` | Add, update or remove a package |
| `/sync-dev` | Merge DEV-BCMTOOLS into your branch, resolve conflicts |
| `/pre-pr-review` | Before opening a pull request |
| `/release-prod` | DEV-BCMTOOLS → PROD-BCMTOOLS |
| `/update-ci-pins` | Update a pinned action, CI tool or image |
| `/fix-dependabot-pr` | A Dependabot pull request fails CI, or brings a major version |

## Skills (`skills/`, versions in `../skills-lock.json`)

`ci-cd-and-automation` (addyosmani/agent-skills), `security-review` (getsentry/skills),
`graphify` (Graphify-Labs/graphify). Update with `npx skills update`; the lock records the
commit each came from.

## Claude Code

Claude Code doesn't read `.agents/` by itself:

- `CLAUDE.md` imports every rule from `rules/`.
- `.claude/commands/` has one slash command per workflow, each only pointing at its file here.
  Run `python scripts/agents/sync_claude.py` after adding or renaming a workflow. The same
  script writes `.claude/settings.json` (a Stop hook running `graphify update .`) when missing.
- `.claude/skills/` holds copies of the skills, written by the `skills` CLI with the lock:
  `npx -y skills experimental_install -a antigravity claude-code`.

The rules restate what CI enforces (docs/ci-cd.md > Backend quality gates). When a rule and CI
disagree, CI is right: fix the rule in the same pull request.
