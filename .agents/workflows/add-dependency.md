---
description: Add, update or remove a Python package and recompile the hashed lock files
---

# /add-dependency

1. Check that the standard library or an installed package can't do it. For a new runtime
   package note the reason, the maintainer activity and the license for the pull request.
2. Edit the range in `requirements.in` (runtime) or `requirements-dev.in` (tests and tools),
   e.g. `openpyxl>=3.1,<4`.
3. Recompile both locks (uv is in `requirements-dev.txt`):
   ```
   uv pip compile requirements.in --universal --python-version 3.12 --generate-hashes -o requirements.txt
   uv pip compile requirements-dev.in --universal --python-version 3.12 --generate-hashes -o requirements-dev.txt
   ```
   To upgrade one package to its newest allowed version add `--upgrade-package <name>` to both.
4. `git diff requirements*.txt`: only the intended packages (and their dependencies) changed.
5. Install exactly: `python -m pip install --require-hashes --no-deps -r requirements-dev.txt`.
6. `pip-audit -r requirements.txt --require-hashes --disable-pip --strict`: no known
   vulnerability.
7. `/verify`, then commit the `.in` and `.txt` files together; tick *Dependencies* in the pull
   request template.
