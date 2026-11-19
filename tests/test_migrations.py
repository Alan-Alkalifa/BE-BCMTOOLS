"""The migration chain itself: every revision ID is unique and there is one head, so
`flask db upgrade` (run when the backend starts) can't stop on a clash."""

import re
from collections import Counter
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

VERSIONS = Path(__file__).resolve().parent.parent / "migrations" / "versions"


def test_revision_ids_are_unique():
    ids = [
        match.group(1)
        for path in VERSIONS.glob("*.py")
        if (match := re.search(r"^revision\s*=\s*['\"]([^'\"]+)['\"]", path.read_text(), re.M))
    ]
    assert [rev for rev, count in Counter(ids).items() if count > 1] == []


def test_one_head():
    config = Config()
    config.set_main_option("script_location", str(VERSIONS.parent))
    assert len(ScriptDirectory.from_config(config).get_heads()) == 1
