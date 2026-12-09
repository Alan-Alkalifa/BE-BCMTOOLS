"""BCP > Manage: the drafts of the Groups a user coordinates, the Groups waiting to start, and
one BCP saved tab by tab."""

from io import BytesIO

from flask import abort, jsonify, request, send_file
from werkzeug.exceptions import Forbidden, NotFound

from ...auth import current_user, require_permission
from ...extensions import db
from ...models import BcpPlan, User
from ...schemas.bcp.plan import ConditionIn, CreateIn, MoveVersionIn, SubmitIn, SummaryIn, SyncIn
from ...services.bcp import (
    attachments,
    document,
    move_version,
    plans,
    renewal,
    sections,
    submit,
    sync,
    template,
)
from .. import api_bp
from ..admin.common import _body


def _actor() -> User:
    user = current_user()
    assert user is not None  # require_permission has signed the user in
    return user


BASE = "/bcp/plans"


def _plan(plan_id: int, *, lock: bool = False) -> BcpPlan:
    query = db.select(BcpPlan).where(BcpPlan.id == plan_id)
    if lock:
        # Saves hold the row so two saves on the same revision can't both pass the check.
        query = query.with_for_update().execution_options(populate_existing=True)
    plan = db.session.scalar(query)
    if plan is None:
        raise NotFound()
    if not plans.can_view(plan, _actor()):
        raise Forbidden("Only the Group's BCM coordinator and BCM can open this BCP.")
    return plan


def _list_filters() -> dict:
    return {
        "q": (request.args.get("q") or "").strip() or None,
        "directorate": request.args.get("directorate") or None,
        "sub_directorate": request.args.get("sub_directorate") or None,
        "sort": request.args.get("sort") or None,
        "direction": "asc" if request.args.get("dir") == "asc" else "desc",
        "sync_state": request.args.get("sync") or None,
    }


@api_bp.get(BASE)
@require_permission("bcp.access")
def bcp_plans_list():
    actor = _actor()
    page = plans.list_drafts(
        actor,
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", 20, type=int),
        **_list_filters(),
    )
    return jsonify(
        items=[plans.summary(plan, actor) for plan in page.items],
        total=page.total,
        page=page.page,
        per_page=page.per_page,
    )


@api_bp.get(BASE + "/export.xlsx")
@require_permission("bcp.access")
def bcp_plans_export():
    from ...services.admin import audit
    from ...services.bcp import export
    from ...services.scca.workdays import local_today

    actor = current_user()
    filters = _list_filters()
    rows = [plans.summary(plan) for plan in plans.all_drafts(actor, **filters)]
    shown = {
        "q": filters["q"],
        "directorate": filters["directorate"],
        "sub directorate": filters["sub_directorate"],
        "sync": "needs sync" if filters["sync_state"] == "needed" else None,
    }
    text = ", ".join(f"{key}: {value}" for key, value in shown.items() if value) or "none"
    content = export.workbook(rows, text)
    audit.record("bcp.exported", actor, detail={"view": "manage", "rows": len(rows)})
    db.session.commit()
    return send_file(
        BytesIO(content),
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        as_attachment=True,
        download_name=f"BCP-manage-{local_today():%Y%m%d}.xlsx",
        max_age=0,
    )


def _send_document(plan_id: int, extension: str):
    content, name = document.export(_plan(plan_id), extension, _actor())
    db.session.commit()
    response = send_file(
        BytesIO(content),
        mimetype=document.MIME_TYPES[extension],
        as_attachment=True,
        download_name=name,
        max_age=0,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@api_bp.get(BASE + "/<int:plan_id>/document.docx")
@require_permission("bcp.report.download")
def bcp_plans_document_docx(plan_id):
    return _send_document(plan_id, "docx")


@api_bp.get(BASE + "/<int:plan_id>/document.pdf")
@require_permission("bcp.report.download")
def bcp_plans_document_pdf(plan_id):
    return _send_document(plan_id, "pdf")


@api_bp.get("/bcp/eligible")
@require_permission("bcp.access")
def bcp_eligible():
    return jsonify(items=plans.eligible(current_user()))


@api_bp.post(BASE)
@require_permission("bcp.create", "bcp.manage_all")
def bcp_plans_create():
    data = _body(CreateIn)
    actor = current_user()
    return jsonify(plans.view(plans.create(data.bia_id, actor), actor)), 201


@api_bp.post(BASE + "/<int:plan_id>/renew")
@require_permission("bcp.create", "bcp.manage_all")
def bcp_plans_renew(plan_id):
    """Start the renewal of a final BCP: a new draft with the next document version."""
    actor = _actor()
    draft = renewal.start(_plan(plan_id, lock=True), _body(SubmitIn).revision, actor)
    return jsonify(plans.view(draft, actor)), 201


@api_bp.post(BASE + "/<int:plan_id>/discard")
@require_permission("bcp.access")
def bcp_plans_discard_renewal(plan_id):
    """Discard a renewal draft; the final BCP it renews stays in force."""
    actor = _actor()
    plan = renewal.discard(_plan(plan_id, lock=True), _body(SubmitIn).revision, actor)
    return jsonify(plans.view(plan, actor))


@api_bp.get(BASE + "/<int:plan_id>")
@require_permission("bcp.access")
def bcp_plans_get(plan_id):
    return jsonify(plans.view(_plan(plan_id), current_user()))


@api_bp.put(BASE + "/<int:plan_id>/summary")
@require_permission("bcp.access")
def bcp_plans_save_summary(plan_id):
    actor = current_user()
    plan = sections.save_summary(_plan(plan_id, lock=True), _body(SummaryIn), actor)
    return jsonify(plans.view(plan, actor))


@api_bp.put(BASE + "/<int:plan_id>/conditions/<code>")
@require_permission("bcp.access")
def bcp_plans_save_condition(plan_id, code):
    actor = current_user()
    plan = sections.save_condition(_plan(plan_id, lock=True), code, _body(ConditionIn), actor)
    return jsonify(plans.view(plan, actor))


def _editable(plan_id: int) -> BcpPlan:
    plan = _plan(plan_id, lock=True)
    if refusal := plans.edit_refusal(plan, _actor()):
        raise Forbidden(refusal)
    return plan


@api_bp.post(BASE + "/<int:plan_id>/attachment")
@require_permission("bcp.access")
def bcp_plans_upload_attachment(plan_id):
    # Refuse a body far over the limit (413) before reading it, and read the file before the
    # row is locked so a slow upload doesn't hold up saves and Submit on this BCP.
    request.max_content_length = attachments.MAX_BYTES + 1024 * 1024
    upload = request.files.get("file")
    data = upload.read(attachments.MAX_BYTES + 1) if upload else b""
    plan = _editable(plan_id)
    attachments.store(plan, upload.filename if upload else None, data, current_user())
    return jsonify(plans.view(plan, current_user()))


@api_bp.get(BASE + "/<int:plan_id>/attachment")
@require_permission("bcp.access")
def bcp_plans_download_attachment(plan_id):
    row = attachments.appendix(_plan(plan_id))
    if row is None:
        abort(404)
    response = send_file(
        BytesIO(row.data),
        mimetype=row.content_type,
        as_attachment=True,
        download_name=row.filename,
        max_age=0,
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@api_bp.delete(BASE + "/<int:plan_id>/attachment")
@require_permission("bcp.access")
def bcp_plans_remove_attachment(plan_id):
    plan = _editable(plan_id)
    attachments.remove(plan, current_user())
    return jsonify(plans.view(plan, current_user()))


@api_bp.post(BASE + "/<int:plan_id>/submit")
@require_permission("bcp.access")
def bcp_plans_submit(plan_id):
    actor = current_user()
    plan = submit.submit(_plan(plan_id, lock=True), _body(SubmitIn).revision, actor)
    return jsonify(plans.view(plan, actor))


@api_bp.get(BASE + "/<int:plan_id>/sync-preview")
@require_permission("bcp.access")
def bcp_plans_sync_preview(plan_id):
    return jsonify(sync.preview(_plan(plan_id), current_user()))


@api_bp.post(BASE + "/<int:plan_id>/sync")
@require_permission("bcp.access")
def bcp_plans_sync(plan_id):
    actor = current_user()
    data = _body(SyncIn)
    plan = sync.run(_plan(plan_id, lock=True), data.revision, data.bia_id, actor)
    return jsonify(plans.view(plan, actor))


@api_bp.delete(BASE + "/<int:plan_id>/functions/<int:function_id>")
@require_permission("bcp.access")
def bcp_plans_remove_function(plan_id, function_id):
    actor = current_user()
    revision = _body(SubmitIn).revision
    plan = sections.remove_function(_plan(plan_id, lock=True), function_id, revision, actor)
    return jsonify(plans.view(plan, actor))


@api_bp.get(BASE + "/<int:plan_id>/move-version-preview")
@require_permission("bcp.access")
def bcp_plans_move_version_preview(plan_id):
    return jsonify(move_version.preview(_plan(plan_id)))


@api_bp.post(BASE + "/<int:plan_id>/move-version")
@require_permission("bcp.access")
def bcp_plans_move_version(plan_id):
    actor = current_user()
    data = _body(MoveVersionIn)
    plan = move_version.run(_plan(plan_id, lock=True), data.revision, data.version_id, actor)
    return jsonify(plans.view(plan, actor))


@api_bp.get("/bcp/bcm-roles/<role>/candidates")
@require_permission("bcp.access", "bcp.config.view")
def bcp_bcm_role_candidates(role):
    """Users with an active assignment of a BCM role (Master data > Mapping BCM Roles), for the
    sign-off steps limited to it (D73). Unlike BIA's list, no BIANCA access is required."""
    from ...models import User
    from ...models.bianca.bcm_role import BCM_ROLES, BcmRoleAssignment
    from ...services.admin import rbac

    if role not in BCM_ROLES:
        raise NotFound()
    query = (
        db.select(User)
        .join(BcmRoleAssignment, BcmRoleAssignment.user_id == User.id)
        .where(
            BcmRoleAssignment.role == role,
            BcmRoleAssignment.is_active.is_(True),
            User.is_active.is_(True),
        )
    )
    if (request.args.get("permission") or "").strip() == "bcp.access":
        query = query.where(User.id.in_(rbac.users_with("bcp.access")))
    if term := (request.args.get("q") or "").strip():
        like = f"%{term}%"
        query = query.where(
            User.display_name.ilike(like) | User.email.ilike(like) | User.employee_id.ilike(like)
        )
    users = db.session.scalars(query.order_by(User.display_name, User.id).limit(20))
    return jsonify(
        items=[
            {
                "id": user.id,
                "display_name": user.display_name or user.email,
                "email": user.email,
                "job_title": user.job_title,
                "department": user.department,
            }
            for user in users
        ]
    )


@api_bp.post(BASE + "/<int:plan_id>/fill-template")
@require_permission("bcp.access")
def bcp_plans_fill_template(plan_id):
    actor = current_user()
    plan = template.fill(_plan(plan_id, lock=True), _body(SubmitIn).revision, actor)
    return jsonify(plans.view(plan, actor))


@api_bp.put(BASE + "/<int:plan_id>/sections/<section>")
@require_permission("bcp.access")
def bcp_plans_save_section(plan_id, section):
    from ...schemas.bcp.plan import SECTION_SCHEMAS

    if section not in SECTION_SCHEMAS:
        raise NotFound()
    actor = current_user()
    body = _body(SECTION_SCHEMAS[section])
    plan = template.save_section(_plan(plan_id, lock=True), section, body, actor)
    return jsonify(plans.view(plan, actor))


def _purpose(purpose: str) -> str:
    from ...services.bcp import images

    if purpose not in images.PURPOSES:
        raise NotFound()
    return purpose


@api_bp.post(BASE + "/<int:plan_id>/images/<purpose>")
@require_permission("bcp.access")
def bcp_plans_upload_image(plan_id, purpose):
    from ...services.bcp import images

    _purpose(purpose)
    # As the appendix: refuse a body far over the limit unread, read before locking the row.
    request.max_content_length = images.MAX_IMAGE_BYTES + 1024 * 1024
    upload = request.files.get("file")
    data = upload.read(images.MAX_IMAGE_BYTES + 1) if upload else b""
    plan = _editable(plan_id)
    images.store(plan, purpose, upload.filename if upload else None, data, current_user())
    return jsonify(plans.view(plan, current_user()))


@api_bp.get(BASE + "/<int:plan_id>/images/<purpose>")
@require_permission("bcp.access")
def bcp_plans_image(plan_id, purpose):
    from ...services.bcp import images

    row = images.image(_plan(plan_id), _purpose(purpose))
    if row is None:
        abort(404)
    response = send_file(BytesIO(row.data), mimetype=row.content_type, max_age=0)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@api_bp.delete(BASE + "/<int:plan_id>/images/<purpose>")
@require_permission("bcp.access")
def bcp_plans_remove_image(plan_id, purpose):
    from ...services.bcp import images

    _purpose(purpose)
    plan = _editable(plan_id)
    images.remove(plan, purpose, current_user())
    return jsonify(plans.view(plan, current_user()))
