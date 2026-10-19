"""seed scca formula v4.2

Revision ID: 7c2f5a1d9b30
Revises: 1e93141dab7a
Create Date: 2026-10-17 12:40:00.000000

"""
import json
from decimal import Decimal
from pathlib import Path

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision = '7c2f5a1d9b30'
down_revision = '1e93141dab7a'
branch_labels = None
depends_on = None

DATA_FILE = Path(__file__).resolve().parents[1] / "data" / "scca_formula_v4_2.json"

versions = sa.table(
    "scca_formula_versions",
    sa.column("id", sa.Integer), sa.column("code", sa.String), sa.column("name", sa.String),
    sa.column("is_active", sa.Boolean),
)
questions = sa.table(
    "scca_questions",
    sa.column("id", sa.Integer), sa.column("formula_version_id", sa.Integer),
    sa.column("dimension", sa.String), sa.column("code", sa.String),
    sa.column("sort_order", sa.Integer), sa.column("component", sa.String),
    sa.column("label", sa.String), sa.column("question", sa.Text),
)
options = sa.table(
    "scca_question_options",
    sa.column("question_id", sa.Integer), sa.column("rating", sa.SmallInteger),
    sa.column("label", sa.String), sa.column("guidance", sa.Text),
)
weights = sa.table(
    "scca_weights",
    sa.column("formula_version_id", sa.Integer), sa.column("scope", sa.String),
    sa.column("key", sa.String), sa.column("weight", sa.Numeric(6, 4)),
)
thresholds = sa.table(
    "scca_level_thresholds",
    sa.column("formula_version_id", sa.Integer), sa.column("kind", sa.String),
    sa.column("level", sa.SmallInteger), sa.column("min_score", sa.Numeric(6, 4)),
)
matrix = sa.table(
    "scca_category_matrix",
    sa.column("formula_version_id", sa.Integer), sa.column("cia_level", sa.SmallInteger),
    sa.column("poloss_level", sa.SmallInteger), sa.column("category", sa.String),
)
standards = sa.table(
    "scca_recovery_standards",
    sa.column("formula_version_id", sa.Integer), sa.column("category", sa.String),
    sa.column("sort_order", sa.Integer), sa.column("mtd", sa.String),
    sa.column("rto", sa.String), sa.column("uptime", sa.String),
)


def upgrade():
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    conn = op.get_bind()

    conn.execute(versions.insert().values(is_active=True, **data["version"]))
    version_id = conn.execute(
        sa.select(versions.c.id).where(versions.c.code == data["version"]["code"])
    ).scalar_one()

    for q in data["questions"]:
        conn.execute(
            questions.insert().values(
                formula_version_id=version_id,
                **{k: q[k] for k in ("dimension", "code", "sort_order", "component", "label", "question")},
            )
        )
        question_id = conn.execute(
            sa.select(questions.c.id).where(
                questions.c.formula_version_id == version_id, questions.c.code == q["code"]
            )
        ).scalar_one()
        op.bulk_insert(options, [{"question_id": question_id, **o} for o in q["options"]])

    op.bulk_insert(weights, [
        {"formula_version_id": version_id, "scope": w["scope"], "key": w["key"], "weight": Decimal(w["weight"])}
        for w in data["weights"]
    ])
    op.bulk_insert(thresholds, [
        {"formula_version_id": version_id, "kind": t["kind"], "level": t["level"], "min_score": Decimal(t["min_score"])}
        for t in data["thresholds"]
    ])
    op.bulk_insert(matrix, [{"formula_version_id": version_id, **m} for m in data["matrix"]])
    op.bulk_insert(standards, [{"formula_version_id": version_id, **s} for s in data["recovery_standards"]])


def downgrade():
    conn = op.get_bind()
    version_id = conn.execute(
        sa.select(versions.c.id).where(versions.c.code == "V4.2")
    ).scalar_one_or_none()
    if version_id is None:
        return
    question_ids = sa.select(questions.c.id).where(questions.c.formula_version_id == version_id)
    conn.execute(options.delete().where(options.c.question_id.in_(question_ids)))
    for table in (questions, weights, thresholds, matrix, standards):
        conn.execute(table.delete().where(table.c.formula_version_id == version_id))
    conn.execute(versions.delete().where(versions.c.id == version_id))
