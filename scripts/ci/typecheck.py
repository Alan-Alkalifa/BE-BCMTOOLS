"""Type check with mypy, failing only on errors that are not in the baseline.

The code base started with several hundred mypy errors (mostly Flask-SQLAlchemy's `db.Model` and
Pydantic's constrained types), so the gate is a ratchet: every error already in
scripts/ci/mypy-baseline.txt is allowed, any new one fails the build. Fixing errors is welcome;
afterwards run `python scripts/ci/typecheck.py --update` so the baseline only ever shrinks.

Errors are compared without line numbers (file, message, code), counted, so moving code around
does not break the build but a second copy of an existing error does.
"""

import argparse
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "scripts" / "ci" / "mypy-baseline.txt"
LINE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+): error: (?P<rest>.*)$")


def run_mypy() -> list[tuple[str, str]]:
    cmd = [sys.executable, "-m", "mypy", "--no-error-summary", "--no-pretty", "--show-error-codes"]
    proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)  # noqa: S603
    if proc.returncode not in (0, 1):  # 2 = mypy itself failed (bad config, crash)
        sys.stderr.write(proc.stdout + proc.stderr)
        raise SystemExit(proc.returncode)
    errors = []
    for raw in proc.stdout.splitlines():
        match = LINE.match(raw)
        if match:
            key = f"{match['file'].replace(chr(92), '/')}: {match['rest'].strip()}"
            errors.append((key, raw))
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--update", action="store_true", help="rewrite the baseline")
    args = parser.parse_args()

    errors = run_mypy()
    found = Counter(key for key, _ in errors)
    if args.update:
        BASELINE.write_text("".join(f"{k}\n" for k in sorted(found.elements())), encoding="utf-8")
        print(f"Baseline written: {sum(found.values())} errors.")
        return 0

    lines = BASELINE.read_text(encoding="utf-8").splitlines() if BASELINE.exists() else []
    allowed = Counter(line for line in lines if line.strip())
    new = found - allowed
    fixed = allowed - found
    if new:
        print(f"::error::{sum(new.values())} new mypy error(s), not in the baseline:")
        for key, raw in errors:
            if key in new:  # with a repeated message every copy is listed; one of them is new
                print(f"  {raw}")
        print("Fix them, or where mypy is wrong add `# type: ignore[<code>]  # <why>`.")
        return 1
    print(f"mypy: no new errors ({sum(found.values())} known, baseline {sum(allowed.values())}).")
    if fixed:
        print(
            f"::notice::{sum(fixed.values())} baseline error(s) are fixed. "
            "Run `python scripts/ci/typecheck.py --update` and commit the smaller baseline."
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
