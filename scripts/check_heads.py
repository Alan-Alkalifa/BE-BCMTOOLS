"""Fail when the migrations have more than one head (no database or Flask needed).

Run it before you push:  python scripts/check_heads.py
It reads migrations/versions/*.py, so it is quick and works outside Docker. CI runs the real
`flask db heads` check; this one tells you the same thing earlier and names the files.
"""

import re
import sys
from pathlib import Path

VERSIONS = Path(__file__).resolve().parent.parent / "migrations" / "versions"
REVISION = re.compile(r"^revision(?:: str)?\s*=\s*['\"](\w+)['\"]", re.M)
DOWN = re.compile(r"^down_revision[^=\n]*=\s*(.+)$", re.M)


def main() -> int:
    revisions: dict[str, str] = {}
    parents: set[str] = set()
    for path in sorted(VERSIONS.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        revision, down = REVISION.search(text), DOWN.search(text)
        if not revision or not down:
            continue
        revisions[revision.group(1)] = path.name
        parents.update(re.findall(r"['\"](\w+)['\"]", down.group(1)))
    heads = sorted(name for rev, name in revisions.items() if rev not in parents)
    if len(heads) == 1:
        print(f"OK: one migration head ({heads[0]}).")
        return 0
    print(f"There are {len(heads)} migration heads:")
    for name in heads:
        print(f"  {name}")
    print("Add a merge migration:  flask db merge heads -m 'merge <what>'  (docs/migrations.md)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
