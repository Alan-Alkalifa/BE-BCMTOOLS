"""Administration > BCP configuration: versions, one part per tab, four-eyes publication."""

from flask import jsonify, request

from ...auth import current_user, require_permission
from ...schemas.bcp.config import MetaUpdate, PartUpdate, RevisionIn
from ...services.bcp import config
from .. import api_bp

BASE = "/admin/bcp-config/versions"


def _body() -> dict:
    return request.get_json(silent=True) or {}


@api_bp.get(BASE)
@require_permission("bcp.config.view")
def bcp_config_versions():
    return jsonify(config.versions_view(current_user()))


@api_bp.post(BASE)
@require_permission("bcp.config.manage")
def bcp_config_start():
    actor = current_user()
    return jsonify(config.view(config.start(actor), actor)), 201


@api_bp.get(BASE + "/<code>")
@require_permission("bcp.config.view")
def bcp_config_get(code):
    return jsonify(config.view(config.get(code), current_user()))


@api_bp.patch(BASE + "/<code>")
@require_permission("bcp.config.manage")
def bcp_config_update_meta(code):
    actor = current_user()
    row = config.update_meta(code, MetaUpdate.model_validate(_body()), actor)
    return jsonify(config.view(row, actor))


@api_bp.put(BASE + "/<code>/parts/<part>")
@require_permission("bcp.config.manage")
def bcp_config_update_part(code, part):
    actor = current_user()
    row = config.update_part(code, part, PartUpdate.model_validate(_body()), actor)
    return jsonify(config.view(row, actor))


@api_bp.post(BASE + "/<code>/request-publish")
@require_permission("bcp.config.manage")
def bcp_config_request(code):
    return _action(code, "request")


@api_bp.post(BASE + "/<code>/withdraw-request")
@require_permission("bcp.config.manage")
def bcp_config_withdraw(code):
    return _action(code, "withdraw")


@api_bp.post(BASE + "/<code>/publish")
@require_permission("bcp.config.publish")
def bcp_config_publish(code):
    return _action(code, "publish")


@api_bp.delete(BASE + "/<code>")
@require_permission("bcp.config.manage")
def bcp_config_discard(code):
    return _action(code, "discard")


def _action(code, operation):
    data = RevisionIn.model_validate(_body())
    actor = current_user()
    row = config.action(code, data.revision, operation, actor)
    return (jsonify(config.view(row, actor)), 200) if row else ("", 204)
