"""SCCA activity in the audit log: copy the history recorded before it existed

From now on every SCCA action is an `audit_events` row (`scca.*`). This copies what was
already recorded, so Audit log > SCCA activity starts complete:

- each assessment's creation (`scca.created`, by its creator, at its `created_at`);
- every approval step from `scca_approval_events` (`scca.submitted`, `approved`, `rejected`,
  `recalled`, `finalised`, with the role and note);
- every review comment from `scca_comments` (`scca.comment_added`).

Edits before today were not recorded anywhere and cannot be recovered. An assessment's
`created_at` was filled by the database clock before sessions were pinned to UTC, so on a
server whose time zone is not UTC (e.g. WIB) it is converted to UTC here; the approval events
and comments were already written in UTC by the app. Copied rows carry
`"backfilled": true` in their detail; the downgrade removes exactly those.

Revision ID: f1a7c3d9e5b2
Revises: e8f4b2c6a1d7
Create Date: 2026-10-20 11:30:00.000000

"""

import json
from datetime import timedelta

import sqlalchemy as sa
from alembic import op

revision = "f1a7c3d9e5b2"
down_revision = "e8f4b2c6a1d7"
branch_labels = None
depends_on = None

NOTE_LIMIT = 300

audit_events = sa.table(
    "audit_events",
    sa.column("event", sa.String),
    sa.column("actor_id", sa.Integer),
    sa.column("username", sa.String),
    sa.column("target_type", sa.String),
    sa.column("target_id", sa.Integer),
    sa.column("detail", sa.JSON),
    sa.column("created_at", sa.DateTime),
)


def _short(text):
    if not text:
        return None
    return text if len(text) <= NOTE_LIMIT else text[: NOTE_LIMIT - 1] + "…"


def _row(event, actor_id, username, assessment, created_at, **extra):
    detail = {"ref_no": assessment["ref_no"], "application": assessment["name"]}
    detail.update({key: value for key, value in extra.items() if value not in (None, "")})
    detail["backfilled"] = True
    return {
        "event": event,
        "actor_id": actor_id,
        "username": username,
        "target_type": "scca_assessments",
        "target_id": assessment["id"],
        "detail": detail,
        "created_at": created_at,
    }


def _server_offset(conn) -> timedelta:
    """How far the MySQL server's own time zone is ahead of UTC (WIB: 7 hours)."""
    if conn.dialect.name != "mysql":
        return timedelta(0)
    minutes = conn.execute(
        sa.text(
            "SELECT TIMESTAMPDIFF(MINUTE, UTC_TIMESTAMP(),"
            " CONVERT_TZ(UTC_TIMESTAMP(), '+00:00', @@global.time_zone))"
        )
    ).scalar()
    return timedelta(minutes=minutes or 0)


def upgrade():
    conn = op.get_bind()
    offset = _server_offset(conn)
    usernames = dict(conn.execute(sa.text("SELECT id, username FROM users")).all())
    assessments = {
        row.id: {"id": row.id, "ref_no": row.ref_no, "name": row.application_name, **row._asdict()}
        for row in conn.execute(
            sa.text(
                "SELECT id, ref_no, application_name, assessment_reason, created_by_id,"
                " created_at FROM scca_assessments"
            )
        )
    }
    rows = [
        _row(
            "scca.created",
            a["created_by_id"],
            usernames.get(a["created_by_id"]),
            a,
            a["created_at"] - offset if a["created_at"] else None,
            reason=a["assessment_reason"],
        )
        for a in assessments.values()
    ]
    for event in conn.execute(
        sa.text(
            "SELECT assessment_id, action, role, actor_id, note, created_at"
            " FROM scca_approval_events"
        )
    ):
        assessment = assessments.get(event.assessment_id)
        if assessment is not None:
            rows.append(
                _row(
                    f"scca.{event.action}",
                    event.actor_id,
                    usernames.get(event.actor_id),
                    assessment,
                    event.created_at,
                    role=event.role,
                    note=_short(event.note),
                )
            )
    for comment in conn.execute(
        sa.text(
            "SELECT assessment_id, tab, body, author_id, author_role, created_at FROM scca_comments"
        )
    ):
        assessment = assessments.get(comment.assessment_id)
        if assessment is not None:
            rows.append(
                _row(
                    "scca.comment_added",
                    comment.author_id,
                    usernames.get(comment.author_id),
                    assessment,
                    comment.created_at,
                    tab=comment.tab,
                    role=comment.author_role,
                    note=_short(comment.body),
                )
            )
    rows.sort(key=lambda row: (row["created_at"] is None, row["created_at"]))
    if rows:
        op.bulk_insert(audit_events, rows)


def downgrade():
    conn = op.get_bind()
    copied = [
        row_id
        for row_id, detail in conn.execute(
            sa.text("SELECT id, detail FROM audit_events WHERE event LIKE 'scca.%'")
        )
        if (json.loads(detail) if isinstance(detail, str) else detail or {}).get("backfilled")
    ]
    for start in range(0, len(copied), 500):
        conn.execute(
            sa.text("DELETE FROM audit_events WHERE id IN :ids").bindparams(
                sa.bindparam("ids", expanding=True)
            ),
            {"ids": copied[start : start + 500]},
        )
