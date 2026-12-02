# Past disasters and Emergency places in RA configuration (2 Dec 2026)

Two tabs moved from Administration > Sites configuration to Administration > RA configuration.
Sites configuration is closed to new tabs, and three skills became a standing step of every task.

| | |
|---|---|
| Where they are now | RA configuration, live tabs after Access scope and before Changes: **Past disasters** (`?tab=past-disasters`) and **Emergency places** (`?tab=emergency-places`). The same for RA and RA Branch, so no module or version picker |
| API | `GET/PUT/POST /api/admin/ra-config/<source>` (30 routes, `app/api/ra/live_sources.py`): `dibi` (`/import`, `/read`), `outbreaks`, `air-quality`, `weather`, `waqi`, `gdelt`, `mediacloud` (`/collections`), `firms`, `gdacs` (each with `/read`), `nearby-emergency` |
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
