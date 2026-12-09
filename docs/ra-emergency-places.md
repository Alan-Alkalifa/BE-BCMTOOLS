# RA: the emergency places of every city (9 Dec 2026)

| | |
|---|---|
| What | BCM Tools reads the hospitals, police stations and fire stations of every city from Geoapify and keeps them in one table (`ra_emergency_places`). The Sites app pulls them and its admin fills in what is missing; a BCM Administrator can also correct a place while reviewing an RA. Both edits sync between the two apps, and the RA HO pickers use the result. |
| Two sets of columns | Geoapify's (`src_*`, the position, the times seen, `missing_since`) are written only by BCM Tools' fetch. The admin's (`name`, `address`, `phone`, `notes`, `status`, `verified_by_name`, `verified_at`, `admin_updated_at`, `admin_source`) are written in BCM Tools or in the Sites app; on each place the edit with the newer `admin_updated_at` wins, in both apps. The shown value is the admin's if set, else Geoapify's; a place is complete when its shown name, phone and address are all present. |
| Reading | `flask ra sync-emergency-places [--all] [--city KEY] [--limit N] [--if-due]`, run with `--if-due` by the scheduler loop of `compose.yaml` and `deploy/compose.server.yaml` (change both). The 514 regencies and cities of `regencies.csv`, and a building's city that matches none, are read city by city: never-read cities with a building, then the other never-read ones, then those older than the refresh days. Code: `app/services/ra/emergency_places.py`; migration `a7c9e1f3b5d7`. |
| Credits | One daily counter (WIB) for every Geoapify call, live lookups included (1 per geocoding call, 1 per 20 places). The night read (01:00 to 05:00 WIB) spends at most the night credits (1,000); a never-read city that just got a building is read at the next scheduler run at any hour from the urgent credits (300). Neither passes `GEOAPIFY_DAILY_CREDITS` (2,700). Live lookups go first. A 429 stops the run and the next waits; a refused key stops it and is kept as the error. |
| Settings | Administration > RA configuration > Emergency places: night read on or off, night credits, urgent credits, refresh days; cities read of the total, credits today, last read, last error; Read now. Audited as `ra.nearby_emergency_settings_updated` and `ra.emergency_places_read_requested`. |
| Review | In the RA review each contact picked from a place has "Edit place" for users with `ra.manage` or `ra_branch.manage`: name, address, phone, notes, hide, mark closed, restore. `PATCH /api/ra/emergency-places/{id}`, audited as `ra.emergency_place_updated`. It changes the place only. |
| Sites app | Pulls `GET /api/integrations/sites/emergency-places` (`SITES_SYNC_KEY`). BCM Tools pulls its admin's values from `GET {SITES_URL}/api/integrations/bcmtools/emergency-places?updated_since=` (`SITES_PULL_KEY`) every 30 minutes and in full once a day (`app/services/ra/sites_places.py`, `SITES_EMERGENCY_PLACES_SCHEDULED`). Until the Sites app has the endpoint the 404 is only kept in the status. |
| Pickers | `GET /api/ra/nearby-emergency` takes a pin, or `province` and `city`, so it works before "Create assessment". With a pin: the table's places within the radius, nearest first, complete ones first; a kind with none triggers one live lookup. Without: the city's places by name. A contact never changes by itself; the building form offers "Update from place" when its place shows other values. |

## Open

- The Sites app needs `GET /api/integrations/bcmtools/emergency-places` (`updated_since`, `page`, `page_size`,
  answering `{items, next}` of `id`, `name`, `address`, `phone`, `notes`, `status`,
  `verified_by_name`, `verified_at`, `admin_updated_at`, `admin_source`), and to pull
  `/api/integrations/sites/emergency-places`.
- The first night read of all 514 cities costs about 1 credit per 20 places plus 1 per city: with
  1,000 night credits it takes a few nights.
