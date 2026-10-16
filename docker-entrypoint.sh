#!/bin/sh
set -e

if [ "$RUN_MIGRATIONS" = "true" ]; then
  python -m app.migrate
fi

exec "$@"
