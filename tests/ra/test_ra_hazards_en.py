"""The English hazard names (migration b2f7c4e9a1d3) cover every workbook name."""

import json
from pathlib import Path

from tests.ra.ra_seed import SEEDS

DATA = json.loads(
    (Path(__file__).resolve().parents[2] / "migrations/data/ra_hazards_en.json").read_text(
        encoding="utf-8"
    )
)


def test_every_hazard_and_group_has_its_english_name():
    for kind, seed in SEEDS.items():
        for category in seed["categories"]:
            before, after = DATA["categories"][category["code"]]
            assert before == category["name"] and after.isascii() and after
        for hazard in seed["hazards"]:
            names = DATA["hazards"][hazard["code"]]
            assert names["name"][0] == hazard["name"]
            assert names["short_name"][kind][0] == hazard["short_name"]
            assert names["name"][1] and names["short_name"][kind][1]
    assert len(DATA["hazards"]) == 33
