# Database migrations with several branches

Every migration points at one parent. When two branches each add a migration from the same
parent, Alembic sees two **heads** and `flask db upgrade` stops ("Multiple head revisions").
That is normal when people work in parallel. The fix is a small merge migration, not a rewrite.

## Before you push

1. Bring your branch up to date: `git merge DEV-BCMTOOLS` (or rebase).
2. Check the heads: `python scripts/check_heads.py` (no database needed) or `flask db heads`.
3. If there is more than one head, join them and commit the new file:

   ```
   flask db merge heads -m "merge <what the two branches did>"
   ```

   The merge migration has an empty `upgrade()`. It only names both parents.
4. Run `flask db upgrade` once to check that it applies.

CI runs `flask db heads` and fails the pull request when there is more than one head.

To check automatically before every push, once per clone:

```
git config core.hooksPath scripts/hooks
```

## Rules

- **Never change a migration that has already run anywhere**, not even on your own computer.
  In particular, do not change its `down_revision`. Alembic trusts the database: a migration
  recorded as applied counts as applied, and so does everything it depends on. If you add a
  new parent afterwards, the databases that already ran it silently skip the new parent's
  migrations, which shows up later as "Unknown column" or "table doesn't exist". If the order
  needs to change, add a new merge migration instead.
- **The second branch to merge makes the merge migration.** Do not both add one, or you get
  a merge of a merge.
- **Make every migration safe to run again.** Check that a table, column or index exists before
  creating it (see `a9d3c7e5f2b4_scca_dr_decision.py`). MySQL commits DDL immediately, so a
  half-finished run cannot roll back.
- **One migration per feature**, not one per commit.
- Merge `DEV-BCMTOOLS` into your branch often. Long-lived branches overlap more.

## If your local database skipped a migration

Symptom: `Unknown column ...` or `Table ... doesn't exist` although `flask db upgrade` says
there is nothing to do. Stamp the database back to a revision before the skipped ones and
upgrade again (safe only because the migrations are idempotent):

```
flask db stamp --purge <revision before the skipped ones>
flask db upgrade
flask db current
```

Or, for a throwaway dev database: `docker compose down -v` and `docker compose up --build`.
