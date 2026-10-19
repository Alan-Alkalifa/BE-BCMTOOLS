"""seed ra formula 2025-r4

Revision ID: 5b7e3d2c9a41
Revises: 406812a696b7
Create Date: 2026-10-19 03:50:00.000000

"""
import json
from pathlib import Path

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = '5b7e3d2c9a41'
down_revision = '406812a696b7'
branch_labels = None
depends_on = None

DATA_FILE = Path(__file__).resolve().parents[1] / "data" / "ra_formula_v2025_4.json"

versions = sa.table(
    "ra_formula_versions",
    sa.column("id", sa.Integer), sa.column("code", sa.String), sa.column("name", sa.String),
    sa.column("is_active", sa.Boolean), sa.column("instructions", sa.Text),
    sa.column("signoff_statement", sa.Text), sa.column("risk_summary_note", sa.Text),
)
categories = sa.table(
    "ra_hazard_categories",
    sa.column("id", sa.Integer), sa.column("formula_version_id", sa.Integer),
    sa.column("code", sa.String), sa.column("name", sa.String), sa.column("label", sa.String),
    sa.column("sort_order", sa.Integer),
)
hazards = sa.table(
    "ra_hazards",
    sa.column("formula_version_id", sa.Integer), sa.column("category_id", sa.Integer),
    sa.column("code", sa.String), sa.column("no", sa.Integer),
    sa.column("short_name", sa.String), sa.column("name", sa.Text),
)
guides = sa.table(
    "ra_rating_guides",
    sa.column("formula_version_id", sa.Integer), sa.column("scale", sa.String),
    sa.column("rating", sa.SmallInteger), sa.column("label", sa.String),
    sa.column("guidance", sa.Text),
)
matrix = sa.table(
    "ra_risk_matrix",
    sa.column("formula_version_id", sa.Integer), sa.column("probability", sa.SmallInteger),
    sa.column("impact", sa.SmallInteger), sa.column("level", sa.String),
)
examples = sa.table(
    "ra_mitigation_examples",
    sa.column("formula_version_id", sa.Integer), sa.column("sort_order", sa.Integer),
    sa.column("area", sa.String), sa.column("example", sa.Text),
)


def upgrade():
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    conn = op.get_bind()

    conn.execute(
        versions.insert().values(
            is_active=True,
            instructions="\n".join(data["instructions"]),
            signoff_statement=data["signoff_statement"],
            risk_summary_note=data["risk_summary_note"],
            **data["version"],
        )
    )
    version_id = conn.execute(
        sa.select(versions.c.id).where(versions.c.code == data["version"]["code"])
    ).scalar_one()

    category_ids = {}
    for c in data["categories"]:
        conn.execute(categories.insert().values(formula_version_id=version_id, **c))
        category_ids[c["code"]] = conn.execute(
            sa.select(categories.c.id).where(
                categories.c.formula_version_id == version_id, categories.c.code == c["code"]
            )
        ).scalar_one()

    op.bulk_insert(hazards, [
        {
            "formula_version_id": version_id,
            "category_id": category_ids[h["category"]],
            **{k: h[k] for k in ("code", "no", "short_name", "name")},
        }
        for h in data["hazards"]
    ])
    op.bulk_insert(guides, [{"formula_version_id": version_id, **g} for g in data["guides"]])
    op.bulk_insert(matrix, [{"formula_version_id": version_id, **m} for m in data["matrix"]])
    op.bulk_insert(examples, [{"formula_version_id": version_id, **e} for e in data["mitigation_examples"]])


def downgrade():
    conn = op.get_bind()
    version_id = conn.execute(
        sa.select(versions.c.id).where(versions.c.code == "2025-r4")
    ).scalar_one_or_none()
    if version_id is None:
        return
    for table in (hazards, guides, matrix, examples, categories):
        conn.execute(table.delete().where(table.c.formula_version_id == version_id))
    conn.execute(versions.delete().where(versions.c.id == version_id))
