"""BCP > Manage: the drafts of the Groups a user coordinates, the Groups waiting to start, and
one BCP saved tab by tab."""

from io import BytesIO

from flask import abort, jsonify, request, send_file
from werkzeug.exceptions import Forbidden, NotFound

from ...auth import current_user, require_permission
from ...extensions import db
from ...models import BcpPlan
from ...schemas.bcp.plan import ConditionIn, CreateIn, SubmitIn, SummaryIn
from ...services.bcp import attachments, plans, sections, submit
from .. import api_bp
from ..admin.common import _body

BASE = "/bcp/plans"


def _plan(plan_id: int, *, lock: bool = False) -> BcpPlan:
    query = db.select(BcpPlan).where(BcpPlan.id == plan_id)
    if lock:
        # Saves hold the row so two saves on the same revision can't both pass the check.
        query = query.with_for_update().execution_options(populate_existing=True)
    plan = db.session.scalar(query)
    if plan is None:
        raise NotFound()
    if not plans.can_view(plan, current_user()):
        raise Forbidden("Only the Group's BCM coordinator and BCM can open this BCP.")
    return plan


@api_bp.get(BASE)
@require_permission("bcp.access")
def bcp_plans_list():
    page = plans.list_drafts(
        current_user(),
        q=(request.args.get("q") or "").strip() or None,
        directorate=request.args.get("directorate") or None,
        sub_directorate=request.args.get("sub_directorate") or None,
        page=request.args.get("page", 1, type=int),
        per_page=request.args.get("per_page", 20, type=int),
        sort=request.args.get("sort") or None,
        direction="asc" if request.args.get("dir") == "asc" else "desc",
    )
    return jsonify(
        items=[plans.summary(plan) for plan in page.items],
        total=page.total,
        page=page.page,
        per_page=page.per_page,
    )


@api_bp.get("/bcp/eligible")
@require_permission("bcp.access")
def bcp_eligible():
    return jsonify(items=plans.eligible(current_user()))


@api_bp.post(BASE)
@require_permission("bcp.create")
def bcp_plans_create():
    data = _body(CreateIn)
    actor = current_user()
    return jsonify(plans.view(plans.create(data.bia_id, actor), actor)), 201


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
    if refusal := plans.edit_refusal(plan, current_user()):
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
