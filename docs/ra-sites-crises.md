# RA: disasters and incidents from the Sites app in the historical review (4 Dec 2026)

| | |
|---|---|
| What | The RA hazard page (RA HO and RA Branch, under Probability) lists the disasters and incidents declared in SPAPM's Sites app that affected the building, per hazard, in the review years, with the suggested Historical of occurrence and how many were declared within 25 km. BCM Tools' own crises (its Sites menu) count too, never twice for one reference. |
| How | `flask ra run-reminders` reads `GET {SITES_URL}/api/integrations/bcmtools/crises` when due (every 30 minutes by default: the changes since the last good read, everything once a day). `flask ra sync-sites-crises [--full]` reads now. Code: `app/services/ra/sites_crises.py`; migration `c3e5a7b9d1f2`. |
| BCM Tools server | `SITES_URL` (the Sites backend, https), `SITES_PULL_KEY` (optional: defaults to `SITES_SYNC_KEY`), optionally `SITES_TIMEOUT_SECONDS` (20) and `SITES_CRISES_SCHEDULED` (true). |
| Sites server | `BCMTOOLS_SYNC_KEY` (the same shared secret; without it the endpoint answers 404) and `SITES_PUBLIC_URL` (its frontend, for the links; empty: no links). |
| Settings | Administration > RA configuration > Past disasters > Disasters and incidents from Sites: on or off, every how many minutes, the last read and error, the crises kept, Read at the next run (`ra.config.view` / `ra.config.manage`, audited as `ra.sites_crises_settings_updated`). Live: saved at once. |
| Data | What leaves Sites: reference, type, hazard, status (open or closed), dates, point, radius, description (500 characters, phone numbers removed), magnitude, the affected BCM Tools building ids with their distance, and the crisis page's address. Never who declared, approved or closed it, the updates or phone numbers. |
