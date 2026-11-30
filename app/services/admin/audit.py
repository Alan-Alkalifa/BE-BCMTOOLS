"""Write audit events: sign-in (`auth.*`), admin changes (`admin.*`) and SCCA activity
(`scca.*`, via services/scca/activity.py)."""

from flask import has_request_context, request

from ...extensions import db
from ...models import AuditEvent, User


def record(
    event: str,
    actor: User | None = None,
    *,
    username: str | None = None,
    target: object | None = None,
    detail: dict | None = None,
    client: tuple[str | None, str | None] | None = None,
) -> AuditEvent:
    row = AuditEvent(
        event=event,
        actor_id=actor.id if actor else None,
        username=username or (actor.username if actor else None),
        target_type=type(target).__tablename__ if target is not None else None,
        target_id=getattr(target, "id", None),
        detail=detail,
    )
    if client is not None:
        # Captured by the caller while the request was open (work deferred past the response).
        row.ip, row.user_agent = client
    elif has_request_context():
        row.ip = request.remote_addr
        row.user_agent = (request.user_agent.string or "")[:255] or None
    db.session.add(row)
    return row
