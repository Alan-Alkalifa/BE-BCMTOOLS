#!/usr/bin/env bash
# Deploys (or rolls back) the backend on this server. Run by the self-hosted runner from
# .github/workflows/deploy-server.yml; by hand only to recover:
#   scripts/server/deploy.sh deploy <tag>     pull, back up, migrate, restart, check, keep or undo
#   scripts/server/deploy.sh rollback [tag]   start <tag> (default: the previous one), no migration
# Needs: BACKEND_IMAGE (ghcr.io/<owner>/bcm-backend), BCM_DIR (default /opt/bcm) holding .env;
# docker with the compose plugin 2.20+, logged in to the registry (docker login ghcr.io).
set -euo pipefail

ACTION="${1:?deploy or rollback}"
TAG="${2:-}"
BCM_DIR="${BCM_DIR:-/opt/bcm}"
REPO_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
HEALTH_WAIT_SECONDS="${HEALTH_WAIT_SECONDS:-300}"
BACKUP_KEEP_DAYS="${BACKUP_KEEP_DAYS:-14}"
: "${BACKEND_IMAGE:?BACKEND_IMAGE is required}"

log() { echo "[deploy $(date -u +%H:%M:%S)] $*"; }
fail() { echo "::error::$*"; exit 1; }

[ -f "${BCM_DIR}/.env" ] || fail "${BCM_DIR}/.env is missing (docs/ci-cd.md, Server setup)."
env_value() { sed -n "s/^$1=//p" "${BCM_DIR}/.env" | tail -1 | sed -e 's/^"//' -e 's/"$//'; }
PORT="$(env_value BACKEND_HOST_PORT)"; PORT="${PORT:-8000}"
BASE="http://127.0.0.1:${PORT}"

compose() {
  TAG="${TAG}" BACKEND_IMAGE="${BACKEND_IMAGE}" docker compose --project-name bcm \
    --project-directory "${BCM_DIR}" --env-file "${BCM_DIR}/.env" \
    -f "${BCM_DIR}/compose.server.yaml" "$@"
}

install_files() {
  install -m 644 "${REPO_DIR}/deploy/compose.server.yaml" "${BCM_DIR}/compose.server.yaml"
  local key template
  key="$(env_value BACKEND_EDGE_KEY)"
  [ -n "${key}" ] || fail "BACKEND_EDGE_KEY is missing in ${BCM_DIR}/.env."
  template="$(<"${REPO_DIR}/deploy/ngrok-policy.template.yml")"
  umask 077
  printf '%s\n' "${template//__BACKEND_EDGE_KEY__/${key}}" > "${BCM_DIR}/ngrok-policy.yml"
  chmod 644 "${BCM_DIR}/ngrok-policy.yml"  # read by the ngrok container's own user
  mkdir -p "${BCM_DIR}/backups"
}

wait_healthy() {
  local want="$1" deadline=$((SECONDS + HEALTH_WAIT_SECONDS)) version=""
  while [ "${SECONDS}" -lt "${deadline}" ]; do
    version="$(curl -fsS --max-time 5 "${BASE}/api/health" 2>/dev/null | sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' || true)"
    if [ "${version}" = "${want}" ] && curl -fsS --max-time 5 "${BASE}/api/health/ready" >/dev/null 2>&1; then
      log "healthy on ${want}"
      return 0
    fi
    sleep 5
  done
  log "not healthy after ${HEALTH_WAIT_SECONDS}s (version seen: ${version:-none})"
  return 1
}

smoke() {
  curl -fsS --max-time 10 "${BASE}/api/health/ready" >/dev/null &&
    curl -fsS --max-time 10 "${BASE}/api/auth/seal-key" >/dev/null
}

start() {
  compose pull --quiet backend scheduler
  compose up -d --remove-orphans
}

backup() {
  local file
  file="bcm-$(date -u +%Y%m%dT%H%M%SZ)-before-${TAG:0:12}.sql.gz"
  log "backing up the database to backups/${file}"
  compose --profile tools run --rm -T -e BACKUP_FILE="${file}" backup ||
    fail "The database backup failed; nothing was deployed."
  gzip -t "${BCM_DIR}/backups/${file}" || fail "The backup ${file} is not a valid gzip file."
  [ "$(gzip -dc "${BCM_DIR}/backups/${file}" | head -c 4096 | wc -c)" -gt 0 ] ||
    fail "The backup ${file} is empty."
  find "${BCM_DIR}/backups" -name 'bcm-*.sql.gz' -mtime +"${BACKUP_KEEP_DAYS}" -delete
}

current="$(cat "${BCM_DIR}/current.tag" 2>/dev/null || true)"
previous="$(cat "${BCM_DIR}/previous.tag" 2>/dev/null || true)"
install_files

case "${ACTION}" in
  deploy)
    [ -n "${TAG}" ] || fail "deploy needs the image tag."
    log "deploying ${BACKEND_IMAGE}:${TAG} (running now: ${current:-none})"
    TAG="${TAG}" compose pull --quiet backend
    if [ -n "${current}" ]; then
      backup
    else
      log "first deploy on this server: no backup"
    fi
    log "running migrations"
    services="redis"
    case ",$(env_value COMPOSE_PROFILES)," in *,db,*) services="redis mysql" ;; esac
    # shellcheck disable=SC2086 # two service names
    compose up -d --wait ${services}
    compose run --rm -T --no-deps backend python -m app.migrate
    start
    if wait_healthy "${TAG}" && smoke; then
      [ -n "${current}" ] && [ "${current}" != "${TAG}" ] && echo "${current}" > "${BCM_DIR}/previous.tag"
      echo "${TAG}" > "${BCM_DIR}/current.tag"
      log "deployed ${TAG}"
    else
      compose logs --tail=200 backend scheduler || true
      failed="${TAG}"
      if [ -n "${current}" ]; then
        log "rolling back to ${current}"
        TAG="${current}"
        start
        wait_healthy "${current}" || log "the previous tag ${current} is not healthy either"
      fi
      fail "${failed} failed its health check; ${current:-nothing} is running again."
    fi
    ;;
  rollback)
    TAG="${TAG:-${previous}}"
    [ -n "${TAG}" ] || fail "No previous tag is recorded; give the tag to roll back to."
    log "rolling back from ${current:-none} to ${TAG} (no migration)"
    start
    wait_healthy "${TAG}" || fail "${TAG} is not healthy after the rollback."
    [ -n "${current}" ] && [ "${current}" != "${TAG}" ] && echo "${current}" > "${BCM_DIR}/previous.tag"
    echo "${TAG}" > "${BCM_DIR}/current.tag"
    log "running ${TAG}"
    ;;
  *)
    fail "Unknown action ${ACTION}: use deploy or rollback."
    ;;
esac
