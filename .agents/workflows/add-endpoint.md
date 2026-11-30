---
description: Add or change an API endpoint the standard way (schema, service, route, permission, audit, OpenAPI, tests)
---

# /add-endpoint

1. **Find the module and the neighbours**: `app/api/<module>/`, `app/services/<module>/`. Read
   one existing endpoint that does something similar and follow it.
2. **Compatibility**: adding only. If the change would rename or remove a field or endpoint the
   frontend uses, stop and propose an additive version instead.
3. **Permission**: reuse an existing `<module>.<action>` code if it fits; otherwise add it to
   `app/services/admin/rbac.py > PERMISSIONS` with a plain description (and to the default
   roles that should hold it). `flask rbac sync` adds it to existing databases.
4. **Schema**: a Pydantic `...In` model in `app/schemas/<module>/` for the body; optional fields
   default to "unchanged" on updates.
5. **Service**: the rule, the query, the `audit.record("<module>.<event>", current_user(), ...)`
   and the commit in `app/services/<module>/`. Sanitize incoming text
   (`sanitize.clean_text`); refuse with `ValidationFailed({...})`, `abort(403, "why")`,
   `abort(409, "...")`.
6. **Route**: `@api_bp.<method>(path)`, `@require_permission(CODE)`, `body(Schema)`, one
   service call, `jsonify`.
7. **OpenAPI**: document the path, method, body and responses in `app/docs/openapi.yaml`
   (`tests/test_docs.py` fails for an undocumented route).
8. **Tests** in `tests/<module>/`: 403 without the permission, 422 with the `details` keys for
   bad input, the happy path's response and database state, the audit event.
9. A new table or column: run `/new-migration`. A new setting: environment variable in
   `app/config.py`, `.env.example.*` and docs.
10. Run `/verify`.
