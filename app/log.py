import logging.config


def configure_logging(level: str) -> None:
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "default": {"format": "%(asctime)s %(levelname)s [%(name)s] %(message)s"}
            },
            "handlers": {
                "stdout": {
                    "class": "logging.StreamHandler",
                    "stream": "ext://sys.stdout",
                    "formatter": "default",
                }
            },
            "root": {"level": level, "handlers": ["stdout"]},
            # Keep noisy low-level loggers at WARNING regardless of LOG_LEVEL.
            "loggers": {
                # urllib3 connection-pool DEBUG lines (e.g. Sentry HTTP calls) are very chatty.
                "urllib3.connectionpool": {"level": "WARNING", "propagate": True},
                "urllib3": {"level": "WARNING", "propagate": True},
            },
        }
    )

