"""BIANCA activity in the audit log: copy earlier history into `audit_events`.

Copies existing BIA creation records and `bianca_approval_events` / `bianca_comments` so
Administration > Audit log > BIANCA activity and its Excel/PDF reports start with full
historical context (marked with `"backfilled": true`, cleanly removed by downgrade).

Revision ID: c3a9f1d2e8b4
Revises: 9b4e2d7c1a30
Create Date: 2026-11-27 14:15:00
"""

import json
from datetime import timedelta

import sqlalchemy as sa
from alembic import op

revision = "c3a9f1d2e8b4"
down_revision = "9b4e2d7c1a30"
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
    clean = text.strip()
    if not clean:
        return None
    return clean if len(clean) <= NOTE_LIMIT else clean[: NOTE_LIMIT - 1] + "…"


def _server_offset(conn) -> timedelta:
    """How far the MySQL server's own time zone is ahead of UTC (e.g. WIB: 7 hours)."""
    if conn.dialect.name != "mysql":
        return timedelta(0)
    minutes = conn.execute(
        sa.text(
            "SELECT TIMESTAMPDIFF(MINUTE, UTC_TIMESTAMP(),"
            " CONVERT_TZ(UTC_TIMESTAMP(), '+00:00', @@global.time_zone))"
        )
    ).scalar()
    return timedelta(minutes=minutes or 0)


def _row(event, actor_id, username, bia, created_at, **extra):
    detail = {
        "ref_no": bia["ref_no"],
        "org_group": bia["org_group"],
        "directorate": bia["directorate"],
    }
    detail.update({k: v for k, v in extra.items() if v not in (None, "")})
    detail["backfilled"] = True
    return {
        "event": event,
        "actor_id": actor_id,
        "username": username,
        "target_type": "bianca_assessments",
        "target_id": bia["id"],
        "detail": detail,
        "created_at": created_at,
    }


EVENT_MAP = {
    "saved": None,  # draft autosaves are omitted; real edits log bianca.updated going forward
    "commented": "comment_added",
}

LIVE_EQUIV = {
    "nudged": "bianca.approval_nudged",
    "escalated": "bianca.approval_escalated",
}


def upgrade():
    conn = op.get_bind()
    offset = _server_offset(conn)
    existing_live: dict[tuple[str, int], list] = {}
    for row in conn.execute(
        sa.text(
            "SELECT event, target_id, created_at FROM audit_events"
            " WHERE event IN ('bianca.approval_nudged', 'bianca.approval_escalated')"
        )
    ):
        if row.target_id is not None and row.created_at is not None:
            existing_live.setdefault((row.event, row.target_id), []).append(row.created_at)
    users = {
        row.id: (row.username, row.display_name)
        for row in conn.execute(sa.text("SELECT id, username, display_name FROM users"))
    }
    bias = {
        row.id: dict(row._asdict())
        for row in conn.execute(
            sa.text(
                "SELECT id, ref_no, org_group, directorate, input_method, created_by_id, created_at"
                " FROM bianca_assessments"
            )
        )
    }
    approval_events = list(
        conn.execute(
            sa.text(
                "SELECT assessment_id, action, role, actor_id, note, from_user_id,"
                " to_user_id, created_at FROM bianca_approval_events"
            )
        )
    )
    seen_created = {ev.assessment_id for ev in approval_events if ev.action == "created"}
    rows = []
    for bia in bias.values():
        if bia["id"] in seen_created:
            continue
        uid = bia["created_by_id"]
        username = users[uid][0] if uid in users else None
        rows.append(
            _row(
                "bianca.created",
                uid,
                username,
                bia,
                bia["created_at"] - offset if bia["created_at"] else None,
                input_method=bia["input_method"],
            )
        )
    for ev in approval_events:
        bia = bias.get(ev.assessment_id)
        if bia is None:
            continue
        mapped = EVENT_MAP.get(ev.action, ev.action)
        if mapped is None:
            continue
        live_event = LIVE_EQUIV.get(ev.action)
        if live_event and ev.created_at is not None:
            timestamps = existing_live.get((live_event, ev.assessment_id), ())
            if any(abs((ts - ev.created_at).total_seconds()) <= 60 for ts in timestamps):
                continue
        username = users[ev.actor_id][0] if ev.actor_id in users else None
        from_name = users[ev.from_user_id][1] if ev.from_user_id in users else None
        to_name = users[ev.to_user_id][1] if ev.to_user_id in users else None
        rows.append(
            _row(
                f"bianca.{mapped}",
                ev.actor_id,
                username,
                bia,
                ev.created_at,
                role=ev.role,
                from_name=from_name,
                to_name=to_name,
                note=_short(ev.note),
            )
        )
    rows.sort(key=lambda r: (r["created_at"] is None, r["created_at"]))
    for start in range(0, len(rows), 500):
        op.bulk_insert(audit_events, rows[start : start + 500])


def downgrade():
    conn = op.get_bind()
    copied = [
        row_id
        for row_id, detail in conn.execute(
            sa.text("SELECT id, detail FROM audit_events WHERE event LIKE 'bianca.%'")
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
