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
    }
