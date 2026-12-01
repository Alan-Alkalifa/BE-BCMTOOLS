# syntax=docker/dockerfile:1
# One image, two targets: `dev` (hot reload, compose.yaml) and `prod` (gunicorn, every server).
# The base is pinned to a patch release; Dependabot proposes the next one every week.
FROM python:3.12.16-slim-trixie AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore
WORKDIR /app
# Debian security fixes published after the base image was built (CI's Trivy scan fails on a
# HIGH or CRITICAL one that has a fix). Upgrades only what the image already has, installs nothing.
# CI passes today's date, so this layer is rebuilt once a day instead of coming from an old cache.
ARG SECURITY_UPDATES=none
RUN echo "Debian security updates: ${SECURITY_UPDATES}" \
    && apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*
# The app's user; USER takes its numeric ids (10001), which every runtime can check as non-root.
RUN useradd --create-home --uid 10001 --user-group appuser
# Exactly the versions and hashes in the lock file: nothing is resolved at build time, so the
# same commit always builds the same dependencies (requirements.in says how to update them).
COPY requirements.txt .
RUN pip install --require-hashes --no-deps -r requirements.txt

FROM base AS dev
COPY requirements-dev.txt .
RUN pip install --require-hashes --no-deps -r requirements-dev.txt
COPY . .
USER 10001:10001
EXPOSE 8000
ENV FLASK_APP=wsgi.py
ENTRYPOINT ["sh", "./docker-entrypoint.sh"]
CMD ["flask", "run", "--host=0.0.0.0", "--port=8000", "--debug"]

FROM base AS prod
ARG APP_VERSION=dev
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="bcm-backend" \
      org.opencontainers.image.description="BCM Tools backend API (Flask, gunicorn)" \
      org.opencontainers.image.vendor="CIMB Niaga BCM" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}"
ENV APP_VERSION=${APP_VERSION} \
    FLASK_APP=wsgi.py
# The code belongs to root and the app runs as appuser, so a compromised process cannot change
# it. Bytecode is compiled here, once, because the running app may not write to /app.
COPY . .
RUN python -m compileall -q app migrations wsgi.py gunicorn.conf.py
USER 10001:10001
EXPOSE 8000
# No HEALTHCHECK here: the same image runs the API and the scheduler, so each compose file
# declares the check that fits the service (deploy/compose.server.yaml).
ENTRYPOINT ["sh", "./docker-entrypoint.sh"]
CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]
