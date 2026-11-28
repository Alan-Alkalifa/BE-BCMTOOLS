"""The baseline taken from Template BCP Unit Kerja ver.23_2026 (docs/). Kept as JSON so the
migration can freeze the same snapshot (migrations/data/bcp_config_v1.json)."""

import json
from pathlib import Path

_BASELINE = Path(__file__).parent / "data" / "template_v23.json"


def default_payload() -> dict:
    return json.loads(_BASELINE.read_text(encoding="utf-8"))
