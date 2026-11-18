"""Administration > Menus."""

from __future__ import annotations

from flask import jsonify
from werkzeug.exceptions import Conflict

from ...auth import current_user, require_permission
from ...errors import ValidationFailed
from ...extensions import db
from ...models import (
    Menu,
    Permission,
)
from ...schemas.admin.menus import MenuIn, MenuOrderIn
from ...services.admin import audit, rbac
from .. import api_bp
from .common import _body, _slug

# --- menus -------------------------------------------------------------------------------

# A group can hold pages and other groups: group > group > group > page at most.
MAX_DEPTH = 4


def _check_tree(
    menus: dict[int, Menu], parents: dict[int, int | None], routes: dict[int, str | None]
):
    """Errors in the tree `parents` (menu id -> parent id) would make: a menu under itself or
    its own child, a parent that is a page, or nesting deeper than group > group > group > page."""
    for menu_id, parent_id in parents.items():
        if parent_id is None:
            continue
        if parent_id not in parents:
            return f"Unknown parent {parent_id}."
        if routes.get(parent_id):
            name = menus[parent_id].label if parent_id in menus else parent_id
            return f"{name} is a page. Pick a group (a menu without a route) as the parent."
        seen, depth, current = {menu_id}, 1, parent_id
        while current is not None:
            if current in seen:
                return "A menu can't be moved under itself or one of its own items."
            seen.add(current)
            depth += 1
            current = parents.get(current)
        if depth > MAX_DEPTH:
            return "Menus nest at most three groups deep (group > group > group > page)."
    return None


def _free_code(label: str, parent_id: int | None) -> str:
    """The code of a new menu, made from its label. The same label is natural in different
    groups (Monitoring, Manage, Approval), so a taken code gets the parent's code in front of
    it, then a number, instead of refusing the menu."""
    base = _slug(label).replace("_", ".")
    parent = db.session.get(Menu, parent_id) if parent_id is not None else None
    taken = set(db.session.scalars(db.select(Menu.code)))
    candidates = [base] + ([f"{parent.code}.{base}"] if parent else [])
    for code in candidates:
        if code[:64] not in taken:
            return code[:64]
    stem = candidates[-1]
    number = 2
    while True:
        suffix = f".{number}"
        code = stem[: 64 - len(suffix)] + suffix
        if code not in taken:
            return code
        number += 1


def _menu(menu: Menu) -> dict:
    return {
        "id": menu.id,
        "code": menu.code,
        "label": menu.label,
        "icon": menu.icon,
        "route": menu.route,
        "parent_id": menu.parent_id,
        "sort_order": menu.sort_order,
        "permission": menu.permission.code if menu.permission else None,
        "is_active": menu.is_active,
    }


def _apply_menu(menu: Menu, data: MenuIn) -> None:
    if data.parent_id is not None:
        parent = db.session.get(Menu, data.parent_id)
        if parent is None or parent.id == menu.id:
            raise ValidationFailed({"parent_id": "Choose another parent."})
    menus = {row.id: row for row in db.session.scalars(db.select(Menu))}
    parents = {row.id: row.parent_id for row in menus.values()}
    routes = {row.id: row.route for row in menus.values()}
    key = menu.id or 0  # a new menu
    parents[key], routes[key] = data.parent_id, data.route or None
    problem = _check_tree(menus, parents, routes)
    if problem:
        raise ValidationFailed({"parent_id": problem})
    perm = None
    if data.permission:
        perm = db.session.scalars(db.select(Permission).filter_by(code=data.permission)).first()
        if perm is None:
            raise ValidationFailed({"permission": "Unknown permission."})
    menu.label, menu.icon, menu.route = data.label, data.icon or None, data.route or None
    menu.parent_id, menu.sort_order, menu.is_active = (
        data.parent_id,
        data.sort_order,
        data.is_active,
    )
    menu.permission = perm


@api_bp.get("/admin/menus")
@require_permission("admin.menus.manage")
def admin_list_menus():
    rows = db.session.scalars(db.select(Menu).order_by(Menu.sort_order, Menu.id))
    return jsonify(items=[_menu(menu) for menu in rows])


@api_bp.post("/admin/menus")
@require_permission("admin.menus.manage")
def admin_create_menu():
    data = _body(MenuIn)
    code = data.code or _free_code(data.label, data.parent_id)
    if db.session.scalars(db.select(Menu).filter_by(code=code)).first():
        raise ValidationFailed({"code": "A menu with this code already exists."})
    menu = Menu(code=code)
    _apply_menu(menu, data)
    db.session.add(menu)
    db.session.flush()
    audit.record("admin.menu_created", current_user(), target=menu, detail=_menu(menu))
    db.session.commit()
    return jsonify(_menu(menu)), 201


@api_bp.put("/admin/menus/order")
@require_permission("admin.menus.manage")
def admin_order_menus():
    data = _body(MenuOrderIn)
    rows = {menu.id: menu for menu in db.session.scalars(db.select(Menu))}
    parents = {menu.id: menu.parent_id for menu in rows.values()}
    for item in data.items:
        if item.id not in rows:
            raise ValidationFailed({"items": f"Unknown menu {item.id}."})
        if item.parent_id is not None and item.parent_id not in rows:
            raise ValidationFailed({"items": f"Unknown parent {item.parent_id}."})
        parents[item.id] = item.parent_id
    problem = _check_tree(rows, parents, {menu.id: menu.route for menu in rows.values()})
    if problem:
        raise ValidationFailed({"items": problem})
    for item in data.items:
        rows[item.id].parent_id, rows[item.id].sort_order = item.parent_id, item.sort_order
    audit.record("admin.menus_reordered", current_user(), detail={"items": len(data.items)})
    db.session.commit()
    return jsonify(
        items=[_menu(m) for m in sorted(rows.values(), key=lambda m: (m.sort_order, m.id))]
    )


@api_bp.put("/admin/menus/<int:menu_id>")
@require_permission("admin.menus.manage")
def admin_update_menu(menu_id: int):
    menu = db.get_or_404(Menu, menu_id)
    data = _body(MenuIn)
    before = _menu(menu)
    _apply_menu(menu, data)
    audit.record(
        "admin.menu_updated",
        current_user(),
        target=menu,
        detail={"before": before, "after": _menu(menu)},
    )
    db.session.commit()
    return jsonify(_menu(menu))


@api_bp.delete("/admin/menus/<int:menu_id>")
@require_permission("admin.menus.manage")
def admin_delete_menu(menu_id: int):
    menu = db.get_or_404(Menu, menu_id)
    if menu.code in {code for code, *_ in rbac.DEFAULT_MENUS}:
        raise Conflict("A built-in menu can't be deleted. Hide it instead.")
    audit.record("admin.menu_deleted", current_user(), target=menu, detail=_menu(menu))
    db.session.delete(menu)
    db.session.commit()
    return "", 204
