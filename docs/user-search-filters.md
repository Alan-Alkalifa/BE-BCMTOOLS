# User search filters (1 Dec 2026)

The user search narrows by Directorate, Sub-directorate, Group, Province, City and District.

| | |
|---|---|
| API | `GET /api/users` takes the six filters and answers `total`; `GET /api/users/filter-options` lists their values (README > User search) |
| Frontend | `UserFilters`, `UserPicker filters` and `useUserFilters` (FE-BCMTOOLS `docs/design-system.md` > User search with filters) |
| Migration | `e7b1d4a9c2f6` adds `users.district` (nullable). Ship the backend before the frontend |
| HR file | Optional `District` or `Kecamatan` column. Without it, districts stay as they are |

## Open

- No user has a district until HR sends the column (or an administrator types it). Until then
  the District filter is disabled: *No districts yet*. The demo seeds give their users all
  six values (`flask scca seed-demo`, `flask ra seed-demo`, the organization and BCP demos):
  Jakarta / Kebayoran Baru for head office users, Bandung and Bogor for the RA branch network's
  region head, branch manager and BOSM.
- No index was added: with 20,000 users on MySQL 8.0 each query took well under 100 ms
  (all six lists together at most 170 ms).
