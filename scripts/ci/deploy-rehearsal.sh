#!/usr/bin/env bash
# CI's staging rehearsal: runs the production compose file (deploy/compose.server.yaml) through
# scripts/server/deploy.sh exactly as a DEV or PROD server does, with the two images the image
# job just built (bcm-backend:ci-a and bcm-backend:ci-b) and throwaway secrets:
#   1. first deploy of ci-a: migrations from an empty database, health, smoke test, watch
#   2. deploy of ci-b over it: database backup, migrations, health, smoke test, watch
#   3. rollback to ci-a, without migrating
# and then checks the containers' hardening (non-root, read-only code, no capabilities).
# Needs: docker with the compose plugin, BCM_DIR (an empty folder), the two images.
#   scripts/ci/deploy-rehearsal.sh          the rehearsal
#   scripts/ci/deploy-rehearsal.sh logs     the containers' logs (after a failure)
#   scripts/ci/deploy-rehearsal.sh down     remove the containers and volumes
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
running_tag() { cat "${BCM_DIR}/current.tag" 2>/dev/null || echo ci-a; }
secret() { openssl rand -hex 24; }

case "${1:-}" in
  logs)
    if [ -f "${BCM_DIR}/compose.server.yaml" ]; then dc logs --no-color --tail=300 || true; fi
    exit 0 ;;
  down)
    if [ -f "${BCM_DIR}/compose.server.yaml" ]; then dc --profile db --profile tools down -v || true; fi
    exit 0 ;;
  "") ;;
  *) fail "Unknown command $1 (logs, down or nothing)" ;;
esac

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
# Each check needs the expected word back: a compose error prints nothing, so it fails the check
# instead of passing it.
uid="$(dc exec -T backend id -u)"
[ "${uid}" = 10001 ] || fail "The backend runs as uid '${uid}', not 10001"
code="$(dc exec -T backend sh -c 'if touch /app/wsgi.py 2>/dev/null; then echo writable; else echo read-only; fi')"
[ "${code}" = read-only ] || fail "The code in /app is '${code}' for the app user"
bounding="$(dc exec -T backend sh -c "sed -n 's/^CapBnd:[[:space:]]*//p' /proc/1/status")"
[ "${bounding}" = 0000000000000000 ] || fail "The backend keeps Linux capabilities (CapBnd ${bounding})"
scheduler="$(dc ps -q scheduler)"
[ -n "${scheduler}" ] || fail "No scheduler container was found"
[ "$(docker inspect -f '{{.State.Running}}' "${scheduler}")" = true ] ||
  fail "The scheduler is not running"
echo "uid 10001, code read-only, no capabilities, scheduler running"
echo "::endgroup::"
