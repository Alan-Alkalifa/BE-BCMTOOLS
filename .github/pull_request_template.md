## What changes for users

<!-- One or two lines. For a release pull request (DEV-BCMTOOLS → PROD-BCMTOOLS): the list of changes. -->

## Checklist

- [ ] Migrations: none / added, and **backward compatible** (only new tables, nullable columns, indexes; no rename or drop in the same release)
- [ ] New or changed environment variables: none / listed here, and added to `.env.example.production` and every server's `.env`
- [ ] Dependencies: none / changed in `requirements*.in`, and both lock files recompiled (`uv pip compile …`, see `requirements.in`)
- [ ] Tests added or updated
- [ ] Rollback plan: `Roll back backend` workflow is enough / other (explain)
