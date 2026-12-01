---
trigger: glob
globs: app/**/*.py
---

# Application code (`app/`)

## A route

```python
@api_bp.put(f"{BASE}/bmkg")
@require_permission(MANAGE)                      # "sites.config.manage"
def sites_config_set_bmkg():
    row = bmkg.set_settings(body(BmkgSettingsIn), current_user())
    return jsonify(bmkg.status_view(row))
```

- Thin: decorator → validated body (`body(Schema)` from `app/api/<module>/common.py`) → one
  service function → `jsonify`. Queries, rules and audit go in the service.
- Permission codes are `<module>.<action>`, declared once in
  `app/services/admin/rbac.py > PERMISSIONS` with a plain description; `flask rbac sync` adds
  them to the database. Never invent a code only in the route.
- Document the route in `app/docs/openapi.yaml` in the same change.
- Responses: JSON objects with stable field names; dates as ISO strings; never return a model's
  password hash, secret, token or internal key.

## Errors

- Invalid input: Pydantic schemas (422 automatically) or
  `raise ValidationFailed({"field": "Plain message for the user"})` from `app/errors.py`.
- Not allowed: `abort(403, "Why, in a sentence")`; missing: `abort(404)`; state conflict
  (already approved, stale version): `abort(409, "...")`.
- Never catch `Exception` to hide an error; unhandled errors are logged and become a 500.

## Data and rules

- Models use SQLAlchemy 2 style (`Mapped[...]`, `mapped_column`), `db.session` from
  `app.extensions`. Commit once per request, in the route or service that owns the change.
- Every change a user makes is audited: `audit.record("<module>.<event>", current_user(),
  target=row, detail={...})` (events `auth.*`, `admin.*`, `scca.*`, `ra.*`, `bianca.*`). No
  secrets or passwords in `detail`.
- Scores and thresholds use `Decimal`, like the SCCA and RA calculators, so they compare exactly
  with the workbooks. Keep calculators pure (no database, no request) and test them against the
  workbook's own cases.
- Times are stored as naive UTC (`datetime.now(UTC).replace(tzinfo=None)`); working days and
  dates people see are WIB through the helpers in `app/services/scca/workdays.py`
  (`local_today`). Put "now" behind a module-level `now()` or an `at=` parameter so tests can
  fix it.
- Four-eyes changes (configuration versions, buildings, disasters) stay four-eyes: one user
  requests, another approves.

## Input and output safety

- Text from outside (imported workbooks, uploads, external feeds) goes through
  `sanitize.clean_text`; file names through `sanitize.clean_filename`.
- Excel exports write values with `sanitize.append_safe` / `excel_text_cell` (formula
  injection). Workbook templates are edited at XML level (`app/services/reports/`), keeping the
  workbook's charts and validations.
- Uploads: check size and type before reading (see `app/api/admin/*_migration.py`), never trust
  the client's file name or content type.
- SQL only through SQLAlchemy expressions; no string-built SQL.
- External services (BMKG, DIBI, WHO, OpenAQ, WAQI, GDELT, Media Cloud, FIRMS, GDACS, SMTP):
  timeouts on every call, a `*_SCHEDULED` / key setting to turn them off, failures logged and
  survivable (a failed email never blocks the action that sent it), and their terms respected
  (e.g. WAQI data is not stored).

## Types

`python scripts/ci/typecheck.py` must report no new error. Annotate new functions fully. Use a
new variable name rather than reusing one with another type. `# type: ignore[<code>]` only with
a reason on the same line, when mypy is wrong. After fixing old errors run
`python scripts/ci/typecheck.py --update` and commit the smaller baseline.
