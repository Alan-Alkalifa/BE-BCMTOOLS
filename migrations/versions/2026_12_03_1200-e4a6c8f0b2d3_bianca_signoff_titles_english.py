"""BIANCA: the sign-off steps of the approval template in English

The steps' titles carried the workbook's Indonesian role words: "Dibuat oleh", "Mengetahui",
"Disetujui oleh" and "Diterima oleh". The web is in English (MoM 3 Dec): they read "Prepared by",
"Acknowledged by", "Approved by" and "Received by" in every saved configuration version (draft,
active and retired), as in a new database (migrations/data/bianca_config_v1.json). A title an
administrator wrote without those words stays as it is. The Excel export keeps the workbook's own
wording (its layout doesn't change).

Revision ID: e4a6c8f0b2d3
Revises: d2f4a6c8e0b1
Create Date: 2026-12-03 12:00:00
"""

import json

import sqlalchemy as sa
from alembic import op

revision = "e4a6c8f0b2d3"
down_revision = "d2f4a6c8e0b1"
branch_labels = None
depends_on = None

WORDS = (
    ("Dibuat oleh", "Prepared by"),
    ("Mengetahui", "Acknowledged by"),
    ("Disetujui oleh", "Approved by"),
    ("Diterima oleh", "Received by"),
)


def _retitle(pairs) -> None:
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT id, payload FROM bianca_config_versions")).all()
    for row_id, payload in rows:
        data = json.loads(payload) if isinstance(payload, str) else payload
        steps = (data or {}).get("signoff_steps") or []
        changed = False
        for step in steps:
            title = step.get("title") or ""
            new = title
            for old, replacement in pairs:
                new = new.replace(f"({old})", f"({replacement})")
            if new != title:
                step["title"] = new
                changed = True
        if changed:
            conn.execute(
                sa.text("UPDATE bianca_config_versions SET payload = :payload WHERE id = :id"),
                {"payload": json.dumps(data), "id": row_id},
            )


def upgrade():
    _retitle(WORDS)


def downgrade():
    _retitle(tuple((english, indonesian) for indonesian, english in WORDS))
