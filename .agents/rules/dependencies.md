---
trigger: glob
globs: requirements*.in, requirements*.txt, pyproject.toml, .github/dependabot.yml
---

# Dependencies

- `requirements.in` (runtime) and `requirements-dev.in` (tools) hold the ranges.
  `requirements.txt` and `requirements-dev.txt` are **generated**: every version and hash
  pinned, for Linux and Windows. Never edit them by hand.
- To add, remove or update a package, follow `/add-dependency`: change the `.in` file, recompile
  both locks with the commands at the top of `requirements.in`, run the suite, commit all four
  files together.
- Prefer the standard library and what is already installed. A new runtime package needs a
  reason in the pull request (what it does that we can't), an active maintainer and a license
  that allows commercial use.
- `security` (pip-audit on `requirements.txt`) must stay clean. A vulnerability is fixed by
  updating the package, not by ignoring it.
- Python stays 3.12 everywhere: `pyproject.toml` (`requires-python`, ruff `target-version`,
  mypy `python_version`), the Dockerfile base image, the lock commands and CI.
- Dependabot opens one grouped pull request a week per ecosystem, a version only after it has
  been public 7 days (`cooldown`). A major version in the group (gunicorn 23 → 27 and redis
  6 → 8 arrived together on 30 Nov 2026) is reviewed like a code change even when CI is green:
  `/fix-dependabot-pr`. A package not ready for a major is capped in the `.in` file and ignored in
  `.github/dependabot.yml`, with the reason.
