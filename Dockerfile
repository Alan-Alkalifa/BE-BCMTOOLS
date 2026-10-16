# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
RUN useradd --create-home --uid 10001 appuser
COPY requirements.txt .
RUN pip install -r requirements.txt

FROM base AS dev
COPY requirements-dev.txt .
RUN pip install -r requirements-dev.txt
COPY . .
USER appuser
EXPOSE 8000
ENV FLASK_APP=wsgi.py
ENTRYPOINT ["sh", "./docker-entrypoint.sh"]
CMD ["flask", "run", "--host=0.0.0.0", "--port=8000", "--debug"]

FROM base AS prod
ARG APP_VERSION=dev
ENV APP_VERSION=${APP_VERSION}
COPY --chown=appuser:appuser . .
USER appuser
EXPOSE 8000
ENTRYPOINT ["sh", "./docker-entrypoint.sh"]
CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]
