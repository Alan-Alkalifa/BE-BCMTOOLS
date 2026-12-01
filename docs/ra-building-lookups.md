# RA buildings: lookups, zip code map, team users and risk matrix (1 Dec 2026)

| | |
|---|---|
| Head office building | Region Description, Region (Sub Directorate) and Group; the Directorate follows the region (`GET /api/ra/org-options`) |
| Address | Province, City, District and Zip code from emsifa's API Wilayah Indonesia v2, through `GET /api/wilayah/*`, kept 30 days. `flask ra sync-wilayah` fills the cache |
| Map | The Map tab outlines the zip code's villages and zooms to them |
| Recovery team, call tree | The name can be a BCM Tools user (`user_id`) or typed text |
| Emergency contacts | Hospital, Police and Fire brigade start from OpenStreetMap (`app/services/ra/nearby.py`); Sites configuration > Emergency places |
| Risk Summary | Hazard search; one Risk Matrix table comparing gross and residual risk |
| Migration | `f9b3d5a7c1e4` (after `e7b1d4a9c2f6`). Ship the backend before the frontend |

Details: README > *Building address, region list and zip code area*, *Nearby emergency places
from OpenStreetMap*.

## Open

- Set `OVERPASS_USER_AGENT` on each server to the app's name and a team mailbox. The default
  names the app only.
- The nearby lookup has not been tried against real OpenStreetMap data: on 1 Dec 2026 the public
  Overpass server answered "at capacity" (502) once and then could not be reached from the
  development machine. It also says it is meant for light, interactive use. Check a lookup on
  DEV; if lookups often fail, point `OVERPASS_URL` at another instance.
- Allow the servers to reach `www.emsifa.com` and `overpass-api.de`, then run
  `flask ra sync-wilayah` once.
- A head office building's Directorate, Sub Directorate and Group can no longer be typed on the
  form once the organization structure has Sub Directorates: they follow the region.
