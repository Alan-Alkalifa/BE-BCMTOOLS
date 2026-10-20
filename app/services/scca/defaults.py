"""The V4.2 choice lists, sign-off steps, rating notes and numeric recovery bands, from
`migrations/data/scca_config_v4_2.json`. The migration seeds the database from the same file;
tests use `apply()` to give a seeded formula version its configuration."""

import json
from decimal import Decimal
from functools import cache
from pathlib import Path

from ...models import SccaFormulaVersion, SccaListItem, SccaRatingNote, SccaSignoffStep

DATA_FILE = Path(__file__).resolve().parents[3] / "migrations" / "data" / "scca_config_v4_2.json"


@cache
def data() -> dict:
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def apply(version: SccaFormulaVersion) -> SccaFormulaVersion:
    """Give `version` the V4.2 lists, steps, notes and recovery bands (replacing any)."""
    seed = data()
    version.renewal_months = seed["renewal_months"]
    version.list_items = [
        SccaListItem(
            list=name,
            code=item["code"],
            label=item["label"],
            report_text=item["report_text"],
            sort_order=index,
            active=True,
            attrs=item["attrs"],
        )
        for name, items in seed["lists"].items()
        for index, item in enumerate(items)
    ]
    version.steps = [
        SccaSignoffStep(
            code=step["code"],
            sort_order=index,
            title=step["title"],
            short=step["short"],
            mandatory=True,
            signer_mode="chosen",
            signer_roles=[],
            excel_box=step.get("excel_box"),
            comments_all_tabs=bool(step.get("comments_all_tabs")),
        )
        for index, step in enumerate(seed["steps"])
    ]
    version.rating_notes = [
        SccaRatingNote(kind=note["kind"], sort_order=index, params=note["params"])
        for index, note in enumerate(seed["notes"])
    ]
    bands = seed["recovery_standards"]
    for standard in version.recovery_standards:
        for key, value in bands.get(standard.category, {}).items():
            setattr(standard, key, None if value is None else Decimal(str(value)))
    return version
