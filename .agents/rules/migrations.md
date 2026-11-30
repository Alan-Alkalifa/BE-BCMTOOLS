---
trigger: glob
globs: migrations/**
---

# Migrations (`migrations/`)

Full guide: `docs/migrations.md`. The rules:

1. Create with `flask db migrate -m "<what changes>"` (file name
   `YYYY_MM_DD_HHMM-<rev>_<slug>.py`), then read and fix the generated code.
2. **Additive only in one release**: new tables, nullable columns or columns with a default,
   indexes. A rename or drop waits for a later release, once no deployed version uses the old
   shape. Migrations run before the new code serves traffic and a rollback starts the previous
   image on the new schema.
3. **Idempotent**: check that a table, column or index exists before creating or dropping it
   (example: `a9d3c7e5f2b4_scca_dr_decision.py`). MySQL commits DDL immediately, so a
   half-finished run cannot roll back.
4. **Never edit a migration that has run anywhere** (your machine included), and never change a
   `down_revision`. To change the order, add a merge migration.
5. **One head**: `python scripts/check_heads.py`. With two heads after merging `DEV-BCMTOOLS`,
   the second branch to merge adds `flask db merge heads -m "merge <a> and <b>"` (empty
   `upgrade()`). Enable the hook once per clone: `git config core.hooksPath scripts/hooks`.
6. **Models and migrations agree**: `flask db check` reports nothing (CI runs it on MySQL 8.4).
7. Data migrations load from `migrations/data/` (JSON), are safe to run again, and stay short:
   long data work at startup delays the container becoming healthy.
8. One migration per feature, not one per commit. Write a real `downgrade()` where it is safe;
   otherwise say in it why it is not.
