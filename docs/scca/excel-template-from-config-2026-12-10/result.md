# SCCA Excel template and export from SCCA configuration: result (10 Dec 2026)

PRD: https://claude.ai/artifact/W2B58mv26ahNn5LXiR6oPH (decisions D1–D8 confirmed as proposed, 10 Dec 2026).
Base: DEV/ALAN fast-forwarded to origin/DEV-BCMTOOLS 3e3cf0e. Not committed.

## What changed
- `app/services/scca/reports/workbook_builder.py` (new): makes the official V4.2 form follow a
  configuration version. Questions, components and guides (SCC_Rating); weights, CIA mix,
  thresholds, matrix (Formula); the C, I, A and PoLoss score formulas (Computation C20:D22, D37),
  written from the version's weight sets, so any `D:<code>=5` trigger set counts; level bands and
  sign-off box titles (SCC_Result); CIMBN texts; every drop-down from the very hidden **Lists**
  sheet; the CIMBN block on SCC_Result looks up the final category's standard there. Read-only
  **Configuration** sheet; very hidden **`_meta`** (version, status, configuration hash, kind,
  cell map). Sheet protection without a password (only input cells editable; cells the official
  form left unlocked are locked), workbook structure locked. Draft: red tabs, DRAFT print header,
  DRAFT band on SCCA details and Configuration.
- `app/services/scca/reports/layout.py` (new): positions (fixed in every version: question codes
  and the eight boxes are fixed), input cells, `_meta` rows and reader.
- `app/services/reports/xlsx_finish.py` (new): validations, protection, sheet states, workbook
  protection, draft marking, at the XML level (charts and tick boxes kept).
- `xlsx_template.fill`: `formulas=`, `data_sheets=` (numbers stay numbers, evaluated with the
  form) and `finish=`. `xlsx_styled`: unlocked `fill_in` style, `draft` style, list from a range.
- `excel.render_excel(data, version, kind)`: export uses the SCCA's version, template the active one.
- `imports.version_template` (cached for published versions, `SCCA_TEMPLATE_CACHE`, default
  `instance/scca_templates`; key = version, config hash, builder hash, day; drafts never cached),
  `version_template_filename`. `/api/scca/imports/template` without `application_id` uses the cache.
- Upload (`_check_template`): `_meta` required (D2), draft refused (D1), other version refused
  naming both. SCCA migration still reads workbooks without `_meta`.
- New `GET /api/admin/scca-config/versions/{code}/template.xlsx` (`scca.config.view`), audit
  `scca.config_template_downloaded`. OpenAPI and README updated.
- `tests/conftest.py`: `SCCA_TEMPLATE_CACHE=""` in tests.

## Deviations from the PRD text
- Rating notes are on the Configuration sheet only, not as Excel cell notes (adding comment parts
  to the form at XML level was left out).
- The score formulas read the very hidden Lists sheet, not the Configuration sheet (the engine and
  Excel need numbers; the Configuration sheet shows the same values as text). The V4.2 Formula
  sheet tables are filled too where the version's sets fit its columns.
- DRAFT is shown by red tabs, a print header and bands on SCCA details and Configuration, not a
  band on every sheet (the official sheets have no free row).
- The reader checks `_meta` version and status but reads the fixed positions, not the map from the
  uploaded file.

## Checks
- Backend (Python 3.12 venv on the session VM): all 331 `tests/scca` tests pass (8 new in
  `test_scca_workbook_builder.py`), RA and BIA report/template tests and `test_docs` pass (47).
  ruff check and format clean; mypy shows no new errors in the changed files.
- Formula parity: engine vs calculator, 150 random sets for V4.2 and for a draft with changed
  weights, a new I2 trigger set, a threshold and a matrix cell. LibreOffice recalculation of 24
  filled templates (12 per version): 0 mismatches (scores, levels, category, CIMBN lookup).
- Security review of the diff: no high-confidence findings. Config text is written as inline
  strings (never formulas); formulas contain only fixed references; the cache file name keeps
  `[A-Za-z0-9.]` of the version code; the endpoint needs `scca.config.view`. Note: `_meta` in an
  uploaded file can be forged, which only skips the version/draft guard; every value is still
  checked against the SCCA's own version.

## To run on the PC
1. Restart the backend (no migration).
2. Optional: set `SCCA_TEMPLATE_CACHE` to a writable folder in PROD (default instance/scca_templates).
3. Templates downloaded before this change are refused on upload: users download the template again.
