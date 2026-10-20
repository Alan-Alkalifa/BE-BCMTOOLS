from app.config import load_config


def test_mysql_sessions_use_utc(monkeypatch):
    """Database-filled timestamps must be UTC like the ones Python writes, whatever the server's
    own time zone (WIB would put them 7 hours ahead)."""
    monkeypatch.delenv("DATABASE_URL", raising=False)
    for name, value in {
        "DB_HOST": "db",
        "DB_NAME": "bcm",
        "DB_USER": "bcm",
        "DB_PASSWORD": "bcm",
    }.items():
        monkeypatch.setenv(name, value)
    config = load_config()
    assert config["SQLALCHEMY_DATABASE_URI"].startswith("mysql+pymysql://")
    connect_args = config["SQLALCHEMY_ENGINE_OPTIONS"]["connect_args"]
    assert connect_args["init_command"] == "SET time_zone = '+00:00'"


def test_sqlite_gets_no_mysql_options(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    assert "init_command" not in load_config()["SQLALCHEMY_ENGINE_OPTIONS"]["connect_args"]
