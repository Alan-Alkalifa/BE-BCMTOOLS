# Past disasters and Emergency places in RA configuration (2 Dec 2026)

Two tabs moved from Administration > Sites configuration to Administration > RA configuration.
Sites configuration is closed to new tabs, and three skills became a standing step of every task.

| | |
|---|---|
| Where they are now | RA configuration, live tabs after Access scope and before Changes: **Past disasters** (`?tab=past-disasters`) and **Emergency places** (`?tab=emergency-places`). One copy for RA and RA Branch. Since 3 Dec 2026 every tab shows the module picker and the version bar; live tabs say they are not part of a version |
| API | `GET/PUT/POST /api/admin/ra-config/<source>` (30 routes, `app/api/ra/live_sources.py`): `dibi` (`/import`, `/read`), `outbreaks`, `air-quality`, `weather`, `waqi`, `gdelt`, `mediacloud` (`/collections`), `firms`, `gdacs` (each with `/read`), `nearby-emergency` (`/read-now`: every city's places due again, see docs/ra-emergency-places.md) |
| Permissions | Read with `ra.config.view`, change with `ra.config.manage`. The default roles that held `sites.config.*` (BCM Admin, BCM Management, Administrator) hold `ra.config.*` too. A custom role that holds `sites.config.*` but not `ra.config.*` loses the two tabs: list them before the release |
| Old paths | `/api/admin/sites-config/<source>` are deprecated aliases of the same handlers (either permission set, `Deprecation` header, OpenAPI `deprecated`). Remove them once no deployed frontend calls them. Old tab links (`/admin/sites-config?tab=past-disasters`, `?tab=emergency-places`) open RA configuration with the rest of the query |
| Audit | Event names unchanged; `ra.nearby_emergency_*` joined the RA and Sites configuration group; the activity links point at the RA configuration tab |

## Rules

- **Sites configuration is closed.** It keeps only Disaster or incident and Earthquakes
  (`bmkg`, `hazard-types`). Don't add tabs, routes or settings to it: a new live setting is a
  live tab of RA configuration, or belongs on the page it affects. A backend test and a
  frontend e2e test fail on a new route or tab.
- **Three skills on every task**, not only before a pull request: `graphify` before changing
  code (`graphify update .`, then query, explain, path), `modern-web-guidance` before HTML, CSS
  or client-side changes (frontend only), and `security-review` on the diff before every commit,
  fixing confirmed findings.

## DIBI records table (2 Dec 2026)

RA configuration > Past disasters also shows the stored BNPB records by area, under the DIBI
settings: how many times each area had a disaster, the buildings in service it affects (matched
by city, as the hazard page's past-disaster suggestion does), search, filters, sort, paging,
opening an area to its records, and a download. It was copied from the SITES repos (BE-SITES
`5728084`, FE-SITES `c29bb58`) and adapted: `ra.config.view` instead of `sites.config.view`,
the `/api/admin/ra-config/dibi/records*` routes (4 read-only routes, no deprecated alias),
"Disaster or incident" instead of "Master Event", building links to Master building for users
with `sites.master`. The one new migration, `b4e8c2a6d0f1`, adds the index
`ix_ra_past_disasters_newest`. City matching moved into `dibi.city_keys()` and
`dibi.regency_of()`, which keep BCM Tools' extra candidates ("adm", "administrasi", so
"Kabupaten Kepulauan Seribu" matches DIBI's "Kab. Adm. Kepulauan Seribu").

