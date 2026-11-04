"""Administration > Email settings: SMTP providers."""

from __future__ import annotations

from flask import abort, jsonify

from ...auth import current_user, require_permission
from ...extensions import db
from ...models import (
    SmtpProvider,
)
from ...schemas.admin.mail import MailTestIn, SmtpProviderIn
from ...services.admin import audit, mail
from .. import api_bp
from .common import _body

# --- email settings: SMTP providers ------------------------------------------------------


def _providers_payload():
    rows = mail.providers()
    active = next((row.id for row in rows if row.is_active), None)
    return jsonify(items=[mail.provider_view(row) for row in rows], active_id=active)


def _provider_audit(event: str, row: SmtpProvider, **extra):
    detail = {field: getattr(row, field) for field in mail.PROVIDER_FIELDS}
    audit.record(event, current_user(), target=row, detail={**detail, **extra})


@api_bp.get("/admin/settings/mail/providers")
@require_permission("admin.settings.mail")
def admin_mail_providers():
    return _providers_payload()


@api_bp.post("/admin/settings/mail/providers")
@require_permission("admin.settings.mail")
def admin_create_mail_provider():
    data = _body(SmtpProviderIn, sealed="smtp_password")
    row = mail.save_provider(
        None, data.model_dump(exclude={"password"}), current_user(), data.password
    )
    _provider_audit("admin.mail_provider_created", row, password_set=bool(data.password))
    db.session.commit()
    return jsonify(mail.provider_view(row)), 201


@api_bp.put("/admin/settings/mail/providers/<int:provider_id>")
@require_permission("admin.settings.mail")
def admin_update_mail_provider(provider_id: int):
    row = db.get_or_404(SmtpProvider, provider_id)
    data = _body(SmtpProviderIn, sealed="smtp_password")
    mail.save_provider(row, data.model_dump(exclude={"password"}), current_user(), data.password)
    _provider_audit("admin.mail_provider_updated", row, password_changed=data.password is not None)
    db.session.commit()
    return jsonify(mail.provider_view(row))


@api_bp.delete("/admin/settings/mail/providers/<int:provider_id>")
@require_permission("admin.settings.mail")
def admin_delete_mail_provider(provider_id: int):
    row = db.get_or_404(SmtpProvider, provider_id)
    _provider_audit("admin.mail_provider_deleted", row)
    mail.delete_provider(row)
    db.session.commit()
    return "", 204


@api_bp.post("/admin/settings/mail/providers/<int:provider_id>/activate")
@require_permission("admin.settings.mail")
def admin_activate_mail_provider(provider_id: int):
    row = db.get_or_404(SmtpProvider, provider_id)
    previous = mail.active_provider()
    mail.activate(row, current_user())
    _provider_audit(
        "admin.mail_provider_activated",
        row,
        previous=previous.name if previous and previous.id != row.id else None,
    )
    db.session.commit()
    return _providers_payload()


@api_bp.post("/admin/settings/mail/providers/<int:provider_id>/deactivate")
@require_permission("admin.settings.mail")
def admin_deactivate_mail_provider(provider_id: int):
    row = db.get_or_404(SmtpProvider, provider_id)
    mail.deactivate(row, current_user())
    _provider_audit("admin.mail_provider_deactivated", row)
    db.session.commit()
    return _providers_payload()


@api_bp.post("/admin/settings/mail/providers/<int:provider_id>/test")
@require_permission("admin.settings.mail")
def admin_test_mail_provider(provider_id: int):
    row = db.get_or_404(SmtpProvider, provider_id)
    data = _body(MailTestIn)
    to = data.to or current_user().email or current_user().username
    sent = mail.send_test(to, row)
    if sent is None:
        abort(500)
    return jsonify(to=to, provider=row.name, sent=sent.status == "sent", error=sent.last_error)
