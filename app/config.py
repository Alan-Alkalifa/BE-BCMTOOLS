import os
from datetime import timedelta

import redis
from sqlalchemy import URL

DEPLOYED_ENVS = {"dev", "test", "prod"}
OSM_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
OSM_ATTRIBUTION = (
    '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
)


def _required(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def _sites_url(deployed: bool) -> str:
    """SITES_URL without a trailing slash; on a server it must be https."""
    url = os.getenv("SITES_URL", "").strip().rstrip("/")
    if url and deployed and not url.startswith("https://"):
        raise RuntimeError("SITES_URL must start with https://")
    return url


def _database_uri() -> str:
    if url := os.getenv("DATABASE_URL"):
        return url
    return URL.create(
        "mysql+pymysql",
        username=_required("DB_USER"),
        password=_required("DB_PASSWORD"),
        host=_required("DB_HOST"),
        port=int(os.getenv("DB_PORT", "3306")),
        database=_required("DB_NAME"),
        query={"charset": "utf8mb4"},
    ).render_as_string(hide_password=False)


def load_config() -> dict:
    app_env = os.getenv("APP_ENV", "local")
    deployed = app_env in DEPLOYED_ENVS
    secret_key = _required("SECRET_KEY")

    database_uri = _database_uri()
    connect_args = {}
    if database_uri.startswith("mysql"):
        # The app stores UTC (Python writes UTC; the API adds "Z"). Without this, columns the
        # database fills (server_default NOW()) follow the server's time zone: WIB is 7 h off.
        connect_args["init_command"] = "SET time_zone = '+00:00'"
    if ssl_ca := os.getenv("DB_SSL_CA"):
        connect_args["ssl"] = {"ca": ssl_ca}

    return {
        "APP_ENV": app_env,
        "APP_VERSION": os.getenv("APP_VERSION", "dev"),
        "LOG_LEVEL": os.getenv("LOG_LEVEL", "INFO").upper(),
        "API_DOCS_ENABLED": os.getenv(
            "API_DOCS_ENABLED", "false" if app_env == "prod" else "true"
        ).lower()
        == "true",
        "SECRET_KEY": secret_key,
        # Encrypts secrets kept in the database (SMTP password). Any long random string.
        "SETTINGS_ENCRYPTION_KEY": _required("SETTINGS_ENCRYPTION_KEY")
        if deployed
        else os.getenv("SETTINGS_ENCRYPTION_KEY", secret_key),
        # Made an Administrator when migrations run; a new account's first password is printed.
        "BOOTSTRAP_ADMIN_EMAIL": os.getenv("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower(),
        "BOOTSTRAP_ADMIN_NAME": os.getenv("BOOTSTRAP_ADMIN_NAME", "").strip() or None,
        "PUBLIC_BASE_URL": _required("PUBLIC_BASE_URL").rstrip("/"),
        # SPAPM's Sites app pulls the buildings and hazards with this key
        # (GET /api/integrations/sites/buildings, services/ra/sites_export.py). Empty: off.
        "SITES_SYNC_KEY": os.getenv("SITES_SYNC_KEY", ""),
        # The Sites app's disasters and incidents for the RA hazard page's historical review
        # (services/ra/sites_events.py): its backend's base URL (https; empty: off), the key
        # it calls BCMTOOLS_SYNC_KEY (default: SITES_SYNC_KEY, the same shared secret).
        "SITES_URL": _sites_url(deployed),
        "SITES_PULL_KEY": os.getenv("SITES_PULL_KEY") or os.getenv("SITES_SYNC_KEY", ""),
        "SITES_TIMEOUT_SECONDS": int(os.getenv("SITES_TIMEOUT_SECONDS", "20")),
        "SITES_EVENTS_SCHEDULED": os.getenv("SITES_EVENTS_SCHEDULED", "true").lower()
        in ("1", "true", "yes"),
        # The Sites admin's values of the emergency places, pulled back every 30 minutes
        # (services/ra/sites_places.py).
        "SITES_EMERGENCY_PLACES_SCHEDULED": os.getenv(
            "SITES_EMERGENCY_PLACES_SCHEDULED", "true"
        ).lower()
        in ("1", "true", "yes"),
        # Passwords arrive sealed (encrypted in the body, services/auth/sealing.py). `required`
        # refuses plain ones; `optional` (local default) also takes them, for tests and scripts.
        "SEAL_SECRETS": os.getenv("SEAL_SECRETS", "required" if deployed else "optional").lower(),
        "SQLALCHEMY_DATABASE_URI": database_uri,
        "SQLALCHEMY_ENGINE_OPTIONS": {
            "pool_pre_ping": True,
            "pool_recycle": 280,
            "connect_args": connect_args,
        },
        "SESSION_TYPE": "redis",
        "SESSION_REDIS": redis.from_url(_required("REDIS_URL")),
        "SESSION_KEY_PREFIX": "bcm:session:",
        "SESSION_PERMANENT": True,
        "PERMANENT_SESSION_LIFETIME": timedelta(hours=1),
        "SESSION_COOKIE_NAME": "bcm_session",
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": deployed,
        # A session ends this many hours after sign-in, however active it is (app/auth.py).
        "SESSION_MAX_HOURS": int(os.getenv("SESSION_MAX_HOURS", "12")),
        # Proxies in front of gunicorn that each append to X-Forwarded-For: nginx alone = 1,
        # Vercel → ngrok = 2. The client IP (rate limits, audit log) is read that many entries
        # from the right; a wrong number makes every user share one IP or lets clients forge it.
        "TRUSTED_PROXY_HOPS": int(os.getenv("TRUSTED_PROXY_HOPS", "1")),
        # RA location maps: a raster tile server ({z}/{x}/{y} URL) and its required attribution.
        # OpenStreetMap's own tiles suit light internal use; production can point at a
        # company-approved provider without rebuilding the frontend.
        "MAP_TILE_URL": os.getenv("MAP_TILE_URL", OSM_TILES),
        "MAP_TILE_ATTRIBUTION": os.getenv("MAP_TILE_ATTRIBUTION", OSM_ATTRIBUTION),
        "MAP_MAX_ZOOM": int(os.getenv("MAP_MAX_ZOOM", "19")),
        # BMKG's open earthquake data (flask ra poll-bmkg); attribution to BMKG is required.
        "BMKG_BASE_URL": os.getenv("BMKG_BASE_URL", "https://data.bmkg.go.id/DataMKG/TEWS").rstrip(
            "/"
        ),
        "BMKG_TIMEOUT_SECONDS": int(os.getenv("BMKG_TIMEOUT_SECONDS", "10")),
        # BNPB's DIBI, read for the RA's past disasters (flask ra sync-dibi).
        "DIBI_BASE_URL": os.getenv("DIBI_BASE_URL", "https://dibi.bnpb.go.id").rstrip("/"),
        "DIBI_TIMEOUT_SECONDS": int(os.getenv("DIBI_TIMEOUT_SECONDS", "180")),
        # `flask ra run-reminders` reads it when due (Sites configuration > Past disasters).
        "DIBI_SCHEDULED": os.getenv("DIBI_SCHEDULED", "true").lower() in ("1", "true", "yes"),
        # WHO's Disease Outbreak News, for the epidemic hazard (services/ra/outbreaks.py). The
        # country is WHO's id for it (Indonesia), items naming WHO_DON_COUNTRY count too.
        "WHO_DON_BASE_URL": os.getenv("WHO_DON_BASE_URL", "https://www.who.int").rstrip("/"),
        "WHO_DON_COUNTRY": os.getenv("WHO_DON_COUNTRY", "Indonesia"),
        "WHO_DON_COUNTRY_ID": os.getenv(
            "WHO_DON_COUNTRY_ID", "07b6ab29-8e22-4822-90ba-550907430f0d"
        ),
        "WHO_DON_SCHEDULED": os.getenv("WHO_DON_SCHEDULED", "true").lower() in ("1", "true", "yes"),
        # OpenAQ's air quality, for the air quality hazard (services/ra/air_quality.py). Needs a
        # free key (explore.openaq.org > Account). Without one nothing is read.
        "OPENAQ_BASE_URL": os.getenv("OPENAQ_BASE_URL", "https://api.openaq.org").rstrip("/"),
        "OPENAQ_API_KEY": os.getenv("OPENAQ_API_KEY", ""),
        "OPENAQ_SCHEDULED": os.getenv("OPENAQ_SCHEDULED", "true").lower() in ("1", "true", "yes"),
        # The World Air Quality Index project (services/ra/waqi.py): its stations over
        # Indonesia, read live. Needs a free token (aqicn.org/data-platform/token). Without one
        # WAQI is off.
        "WAQI_TOKEN": os.getenv("WAQI_TOKEN", ""),
        "WAQI_API_URL": os.getenv("WAQI_API_URL", "https://api.waqi.info").rstrip("/"),
        "WAQI_TIMEOUT_SECONDS": int(os.getenv("WAQI_TIMEOUT_SECONDS", "10")),
        # The area whose stations are read: south,west,north,east (Indonesia by default).
        "WAQI_BOUNDS": os.getenv("WAQI_BOUNDS", "-11.2,94.7,6.3,141.1"),
        # BMKG's weather early warnings (nowcast CAP feed), read with `flask ra poll-bmkg`.
        "BMKG_NOWCAST_URL": os.getenv(
            "BMKG_NOWCAST_URL", "https://cuaca.bmkg.go.id/data/public/cap/feed/en/rss.xml"
        ),
        "WEATHER_SCHEDULED": os.getenv("WEATHER_SCHEDULED", "true").lower() in ("1", "true", "yes"),
        # GDELT's disaster news (services/ra/gdelt.py): the map's places every hour with
        # `flask ra poll-bmkg`, each city's history with `flask ra run-reminders`. No key.
        "GDELT_SCHEDULED": os.getenv("GDELT_SCHEDULED", "true").lower() in ("1", "true", "yes"),
        "GDELT_GKG_URL": os.getenv(
            "GDELT_GKG_URL", "https://api.gdeltproject.org/api/v1/gkg_geojson"
        ),
        "GDELT_DOC_URL": os.getenv("GDELT_DOC_URL", "https://api.gdeltproject.org/api/v2/doc/doc"),
        # The map keeps places in this country (GKG's geoname filter); empty reads every country.
        "GDELT_GKG_GEONAME": os.getenv("GDELT_GKG_GEONAME", "Indonesia"),
        "GDELT_TIMEOUT_SECONDS": int(os.getenv("GDELT_TIMEOUT_SECONDS", "30")),
        # City and hazard pairs read per run of `flask ra run-reminders` (5 s between requests).
        "GDELT_DOC_BATCH": int(os.getenv("GDELT_DOC_BATCH", "10")),
        # News pages read per run to check that an article's headline names the hazard and place.
        "GDELT_TITLE_BATCH": int(os.getenv("GDELT_TITLE_BATCH", "100")),
        # Media Cloud's news archive (services/ra/mediacloud.py): the history of each incident
        # hazard since 2016, with `flask ra run-reminders`. Needs a free key
        # (search.mediacloud.org); without one Media Cloud is off.
        "MEDIACLOUD_API_KEY": os.getenv("MEDIACLOUD_API_KEY", ""),
        "MEDIACLOUD_API_URL": os.getenv("MEDIACLOUD_API_URL", "https://search.mediacloud.org/api/"),
        "MEDIACLOUD_SCHEDULED": os.getenv("MEDIACLOUD_SCHEDULED", "true").lower()
        in ("1", "true", "yes"),
        "MEDIACLOUD_TIMEOUT_SECONDS": int(os.getenv("MEDIACLOUD_TIMEOUT_SECONDS", "60")),
        # Requests per run (a page of up to 1,000 stories each). 48 runs a day stay under Media
        # Cloud's 4,000 requests a week.
        "MEDIACLOUD_BATCH": int(os.getenv("MEDIACLOUD_BATCH", "10")),
        # NASA FIRMS's fire hotspots (services/ra/firms.py): the map every hour with
        # `flask ra poll-bmkg`, each building's history with `flask ra run-reminders`. Needs a
        # free MAP_KEY (firms.modaps.eosdis.nasa.gov/api/map_key); without one FIRMS is off.
        "FIRMS_MAP_KEY": os.getenv("FIRMS_MAP_KEY", ""),
        "FIRMS_API_URL": os.getenv("FIRMS_API_URL", "https://firms.modaps.eosdis.nasa.gov/api"),
        "FIRMS_SCHEDULED": os.getenv("FIRMS_SCHEDULED", "true").lower() in ("1", "true", "yes"),
        "FIRMS_TIMEOUT_SECONDS": int(os.getenv("FIRMS_TIMEOUT_SECONDS", "60")),
        # Requests per run of `flask ra run-reminders` for the history (5 days each; FIRMS
        # allows 5,000 per 10 minutes).
        "FIRMS_HISTORY_BATCH": int(os.getenv("FIRMS_HISTORY_BATCH", "150")),
        # GDACS's disaster alerts (services/ra/gdacs.py): the map every hour, the past year once.
        # No key.
        "GDACS_SCHEDULED": os.getenv("GDACS_SCHEDULED", "true").lower() in ("1", "true", "yes"),
        "GDACS_API_URL": os.getenv(
            "GDACS_API_URL", "https://www.gdacs.org/gdacsapi/api/events/geteventlist/SEARCH"
        ),
        "GDACS_TIMEOUT_SECONDS": int(os.getenv("GDACS_TIMEOUT_SECONDS", "60")),
        "GDACS_HISTORY_BATCH": int(os.getenv("GDACS_HISTORY_BATCH", "40")),
        # Provinces, cities, districts, villages, postal codes and boundaries (emsifa's open
        # region list, services/ra/wilayah.py), read by the server and kept 30 days.
        "WILAYAH_BASE_URL": os.getenv(
            "WILAYAH_BASE_URL", "https://www.emsifa.com/api-wilayah-indonesia/v2"
        ).rstrip("/"),
        "WILAYAH_TIMEOUT_SECONDS": int(os.getenv("WILAYAH_TIMEOUT_SECONDS", "10")),
        # Nearby hospitals, police and fire stations (services/ra/nearby.py), switched on in
        # Sites configuration: the Geoapify Places API (OpenStreetMap data) when its key is set.
        # The key stays on the server and is never logged. Free plan: 3,000 credits a day, 5
        # requests a second (geoapify.com).
        "GEOAPIFY_API_KEY": os.getenv("GEOAPIFY_API_KEY", "").strip(),
        "GEOAPIFY_URL": os.getenv("GEOAPIFY_URL", "https://api.geoapify.com/v2/places"),
        "GEOAPIFY_TIMEOUT_SECONDS": int(os.getenv("GEOAPIFY_TIMEOUT_SECONDS", "15")),
        # The night read of every city's places (services/ra/emergency_places.py): Geoapify's
        # geocoding address, the credits all Geoapify calls of a day may not pass (the free plan
        # gives 3,000; 2,700 leaves a margin) and the switch of the scheduled read.
        "GEOAPIFY_GEOCODE_URL": os.getenv(
            "GEOAPIFY_GEOCODE_URL", "https://api.geoapify.com/v1/geocode/search"
        ),
        "GEOAPIFY_DAILY_CREDITS": int(os.getenv("GEOAPIFY_DAILY_CREDITS", "2700")),
        "EMERGENCY_PLACES_SCHEDULED": os.getenv("EMERGENCY_PLACES_SCHEDULED", "true").lower()
        in ("1", "true", "yes"),
        # Answered calls per day (WIB); afterwards only the cache answers. The older
        # OVERPASS_DAILY_LIMIT is still read when it is set and this one isn't.
        "NEARBY_DAILY_LIMIT": int(
            os.getenv("NEARBY_DAILY_LIMIT") or os.getenv("OVERPASS_DAILY_LIMIT") or "1000"
        ),
        # The fallback, without a key or when Geoapify fails: OpenStreetMap's Overpass API.
        # OpenStreetMap's usage policy asks for a User-Agent that names the app and a contact:
        # set one with an email address that may be shown to the Overpass operator.
        "OVERPASS_URL": os.getenv("OVERPASS_URL", "https://overpass-api.de/api/interpreter"),
        "OVERPASS_TIMEOUT_SECONDS": int(os.getenv("OVERPASS_TIMEOUT_SECONDS", "30")),
        "OVERPASS_USER_AGENT": os.getenv("OVERPASS_USER_AGENT", "").strip()
        or "BCM Tools (CIMB Niaga)",
        # Sentry error & performance monitoring. Leave empty to disable (default).
        # Set traces_sample_rate < 1.0 in prod to reduce volume (e.g. 0.2 = 20 %).
        "SENTRY_DSN": os.getenv("SENTRY_DSN", ""),
        "SENTRY_TRACES_SAMPLE_RATE": float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "1.0")),
        "SENTRY_PROFILES_SAMPLE_RATE": float(os.getenv("SENTRY_PROFILES_SAMPLE_RATE", "1.0")),
    }
