# RA buildings: lookups, zip code map, team users and risk assessment matrix (1 Dec 2026)

| | |
|---|---|
| Head office building | Region Description, Region (Sub Directorate) and Group; the Directorate follows the region (`GET /api/ra/org-options`) |
| Address | Province, City, District and Zip code from emsifa's API Wilayah Indonesia v2, through `GET /api/wilayah/*`, kept 30 days. `flask ra sync-wilayah` fills the cache |
| Map | The Map tab outlines the zip code's villages and zooms to them |
| Recovery team, call tree | The name can be a BCM Tools user (`user_id`) or typed text |
| Emergency contacts | Hospital, Police and Fire brigade start from nearby places (OpenStreetMap data): the Geoapify Places API, with the public Overpass server as the fallback (`app/services/ra/nearby.py`); Sites configuration > Emergency places |
| Risk Summary | Hazard search; one Risk Assessment Matrix table comparing gross and residual risk |
| Migration | `f9b3d5a7c1e4` (after `e7b1d4a9c2f6`), then `a7c1e9f3b5d2`. Ship the backend before the frontend |

Details: README > *Building address, region list and zip code area*, *Nearby emergency
places*.

## Open

- Set `GEOAPIFY_API_KEY` on each server (free at myprojects.geoapify.com) and
  `OVERPASS_USER_AGENT` to the app's name and a team mailbox. Allow the servers to reach
  `www.emsifa.com`, `api.geoapify.com` and `overpass-api.de`, then run `flask ra sync-wilayah`
  once.
- Confirm with Geoapify that the free plan covers BCM Tools in production: its terms allow
  commercial use there only "with some limitations", its pricing page without that caveat.
- Same-named places within 250 m are shown once ("RS AGUNG" and "RS Agung"). Two records of
  one hospital under different names ("RS MMC", "RS MCC") still show as two.
- The Overpass fallback has never answered from the development machine, which can't reach it.
- A head office building's Directorate, Sub Directorate and Group can no longer be typed on the
  form once the organization structure has Sub Directorates: they follow the region.
