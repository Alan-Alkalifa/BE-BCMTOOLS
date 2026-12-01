---
description: Create a safe database migration (additive, idempotent, one head, models in sync)
---

# /new-migration

1. Merge the latest `DEV-BCMTOOLS` first (`/sync-dev`) so the new revision sits on the current
   head.
2. Change the models in `app/models/<module>/`.
3. With the dev database up (`docker compose up -d mysql`):
   `flask db migrate -m "<what changes, in words>"`.
4. Edit the generated file in `migrations/versions/`:
   - additive only: new tables, nullable columns or with a server default, indexes; no rename
     or drop in this release;
   - idempotent: inspect before create/drop (pattern:
     `2026_11_17_1500-a9d3c7e5f2b4_scca_dr_decision.py`);
   - data to seed comes from a JSON file in `migrations/data/`;
   - a real `downgrade()`, or a comment saying why there is none.
5. `flask db upgrade`, run it a second time (nothing must fail), then `flask db check`
   (no differences).
6. `python scripts/check_heads.py`: one head. Two heads: `flask db merge heads -m "merge <a>
   and <b>"` and commit it.
7. Tests for the new columns' behaviour; then `/verify`.
8. In the pull request template tick *Migrations: added, backward compatible*.

Never edit a migration that has already run anywhere; add a new one.
