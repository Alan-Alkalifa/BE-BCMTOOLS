#!/usr/bin/env bash
# CI's staging rehearsal: runs the production compose file (deploy/compose.server.yaml) through
# scripts/server/deploy.sh exactly as a DEV or PROD server does, with the two images the image
# job just built (bcm-backend:ci-a and bcm-backend:ci-b) and throwaway secrets:
#   1. first deploy of ci-a: migrations from an empty database, health, smoke test, watch
#   2. deploy of ci-b over it: database backup, migrations, health, smoke test, watch
#   3. rollback to ci-a, without migrating
# and then checks the containers' hardening (non-root, read-only code, no capabilities).
# Needs: docker with the compose plugin, BCM_DIR (an empty folder), the two images.
set -euo pipefail
: "${BCM_DIR:?BCM_DIR is required}"
export BACKEND_IMAGE="${BACKEND_IMAGE:-bcm-backend}" BCM_DIR SKIP_PULL=1
export MONITOR_SECONDS="${MONITOR_SECONDS:-30}" MONITOR_INTERVAL="${MONITOR_INTERVAL:-5}"
REPO_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
DEPLOY="${REPO_DIR}/scripts/server/deploy.sh"

fail() { echo "::error::$*"; exit 1; }
# deploy.sh passes TAG to compose inline (compose.server.yaml requires it), so do the same here
# with whatever tag deploy.sh says is running.
dc() {
  TAG="$(running_tag)" docker compose --project-name bcm --project-directory "${BCM_DIR}" \
    --env-file "${BCM_DIR}/.env" -f "${BCM_DIR}/compose.server.yaml" "$@"
}
running_tag() { cat "${BCM_DIR}/current.tag"; }
secret() { openssl rand -hex 24; }

mkdir -p "${BCM_DIR}"
umask 077
cat > "${BCM_DIR}/.env" <<ENV
APP_ENV=prod
SECRET_KEY=$(secret)
SETTINGS_ENCRYPTION_KEY=$(secret)
PUBLIC_BASE_URL=https://bcm-tools.ci.invalid
COMPOSE_PROFILES=db
DB_HOST=mysql
DB_PORT=3306
DB_NAME=bcm
DB_USER=bcm
DB_PASSWORD=$(secret)
MYSQL_ROOT_PASSWORD=$(secret)
REDIS_URL=redis://redis:6379/0
BACKEND_HOST_PORT=8000
BACKEND_EDGE_KEY=$(secret)
NGROK_AUTHTOKEN=ci-not-used
NGROK_URL=bcm-tools.ci.invalid
ENV
umask 022

echo "::group::1. First deploy (ci-a)"
bash "${DEPLOY}" deploy ci-a
[ "$(running_tag)" = ci-a ] || fail "current.tag is $(running_tag) after deploying ci-a"
echo "::endgroup::"

echo "::group::2. Deploy ci-b over ci-a (backup, migrate, watch)"
bash "${DEPLOY}" deploy ci-b
[ "$(running_tag)" = ci-b ] || fail "current.tag is $(running_tag) after deploying ci-b"
ls "${BCM_DIR}"/backups/bcm-*-before-ci-b.sql.gz >/dev/null || fail "No database backup before ci-b"
echo "::endgroup::"

echo "::group::3. Roll back to ci-a"
bash "${DEPLOY}" rollback
[ "$(running_tag)" = ci-a ] || fail "current.tag is $(running_tag) after the rollback"
echo "::endgroup::"

echo "::group::Hardening"
[ "$(dc exec -T backend id -u)" = 10001 ] || fail "The backend does not run as uid 10001"
if dc exec -T backend sh -c 'touch /app/wsgi.py' 2>/dev/null; then
  fail "The app user can change the code in /app"
fi
bounding="$(dc exec -T backend sh -c "sed -n 's/^CapBnd:[[:space:]]*//p' /proc/1/status")"
[ "${bounding}" = 0000000000000000 ] || fail "The backend keeps Linux capabilities (CapBnd ${bounding})"
scheduler="$(dc ps -q scheduler)"
[ -n "${scheduler}" ] || fail "No scheduler container was found"
[ "$(docker inspect -f '{{.State.Running}}' "${scheduler}")" = true ] ||
  fail "The scheduler is not running"
echo "uid 10001, code read-only, no capabilities, scheduler running"
echo "::endgroup::"
