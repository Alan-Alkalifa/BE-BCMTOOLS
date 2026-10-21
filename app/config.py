import os
from datetime import timedelta

import redis
from sqlalchemy import URL

DEPLOYED_ENVS = {"dev", "test", "prod"}

GRAPH_SCOPES = ["User.Read", "Mail.Send"]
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
    entra = _required if deployed else lambda name: os.getenv(name, "")

    connect_args = {}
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
        "SECRET_KEY": _required("SECRET_KEY"),
        "PUBLIC_BASE_URL": _required("PUBLIC_BASE_URL").rstrip("/"),
        "SQLALCHEMY_DATABASE_URI": _database_uri(),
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
        "ENTRA_TENANT_ID": entra("ENTRA_TENANT_ID"),
        "ENTRA_CLIENT_ID": entra("ENTRA_CLIENT_ID"),
        "ENTRA_CLIENT_SECRET": entra("ENTRA_CLIENT_SECRET"),
        "GRAPH_SCOPES": GRAPH_SCOPES,
        # RA location maps: a raster tile server ({z}/{x}/{y} URL) and its required attribution.
        # OpenStreetMap's own tiles suit light internal use; production can point at a
        # company-approved provider without rebuilding the frontend.
        "MAP_TILE_URL": os.getenv("MAP_TILE_URL", OSM_TILES),
        "MAP_TILE_ATTRIBUTION": os.getenv("MAP_TILE_ATTRIBUTION", OSM_ATTRIBUTION),
        "MAP_MAX_ZOOM": int(os.getenv("MAP_MAX_ZOOM", "19")),
    }
