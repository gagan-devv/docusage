#!/usr/bin/env bash
set -euo pipefail

# Zero-downtime backend deployment script for Docusage.
#
# Keeps the previous backend & celery containers running while:
#   1. Checking origin/main for new commits
#   2. Building the new backend image
#   3. Running idempotent database migrations (scripts/setup_db.sql + alembic if present)
#   4. Spinning up a staged canary container on the compose network and verifying /health
#   5. Cutting over backend & celery containers (with automatic rollback on failure)
#
# Usage:
#   ./scripts/deploy_backend.sh [--force] [--dry-run] [--watch [SECONDS]]
#
# Examples:
#   ./scripts/deploy_backend.sh              # One-shot check & deploy if origin/main changed
#   ./scripts/deploy_backend.sh --watch 30   # Poll origin/main every 30s and deploy on change
#   ./scripts/deploy_backend.sh --force      # Deploy current origin/main even if SHA matches

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEPLOY_DIR="${ROOT_DIR}/.deploy"
SHA_FILE="${DEPLOY_DIR}/last_deployed_sha"
LOCK_FILE="${DEPLOY_DIR}/deploy.lock"
COMPOSE_FILE="${ROOT_DIR}/docker-compose.yml"
BRANCH="${DEPLOY_BRANCH:-main}"
REMOTE="${DEPLOY_REMOTE:-origin}"
HEALTH_TIMEOUT_SECONDS="${HEALTH_TIMEOUT_SECONDS:-60}"

FORCE=0
DRY_RUN=0
WATCH_INTERVAL=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --force)
      FORCE=1
      shift
      ;;
    --dry-run)
      DRY_RUN=1
      shift
      ;;
    --watch)
      if [[ $# -gt 1 && "$2" =~ ^[0-9]+$ ]]; then
        WATCH_INTERVAL="$2"
        shift 2
      else
        WATCH_INTERVAL="30"
        shift
      fi
      ;;
    -h|--help)
      sed -n '4,19p' "$0"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

log() {
  printf '[%s] [deploy-backend] %s\n' "$(date -u '+%Y-%m-%dT%H:%M:%SZ')" "$*"
}

run_cmd() {
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] $*"
  else
    "$@"
  fi
}

cleanup_canary() {
  local canary_name="${1:-docusage-backend-canary}"
  if docker ps -a --format '{{.Names}}' 2>/dev/null | grep -qx "$canary_name"; then
    docker rm -f "$canary_name" >/dev/null 2>&1 || true
  fi
}

wait_for_container_health() {
  local container_name="$1"
  local timeout="$2"
  local elapsed=0

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] wait_for_container_health $container_name (timeout=${timeout}s)"
    return 0
  fi

  while (( elapsed < timeout )); do
    if docker exec "$container_name" python3 -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  return 1
}

wait_for_health() {
  local url="$1"
  local timeout="$2"
  local elapsed=0

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] wait_for_health $url (timeout=${timeout}s)"
    return 0
  fi

  while (( elapsed < timeout )); do
    if curl -fsS --max-time 3 "$url" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  return 1
}

rollback_backend() {
  local compose_project="$1"
  log "ERROR: Deployment failed; rolling back to docusage-backend:previous..."
  if docker image inspect docusage-backend:previous >/dev/null 2>&1; then
    run_cmd docker tag docusage-backend:previous docusage-backend:latest
    run_cmd docker compose -p "$compose_project" -f "$COMPOSE_FILE" up -d --no-deps --no-build --force-recreate backend celery
    log "Rollback complete."
  else
    log "WARNING: No docusage-backend:previous image found for rollback."
  fi
}

deploy_once() {
  mkdir -p "$DEPLOY_DIR"

  exec 9>"$LOCK_FILE"
  if ! flock -n 9; then
    log "Another deployment is already in progress; skipping."
    return 0
  fi

  cd "$ROOT_DIR"

  log "Fetching ${REMOTE}/${BRANCH}..."
  git fetch "$REMOTE" "$BRANCH" --quiet

  local target_sha
  target_sha="$(git rev-parse "${REMOTE}/${BRANCH}")"
  local last_sha=""
  if [[ -f "$SHA_FILE" ]]; then
    last_sha="$(cat "$SHA_FILE" || true)"
  fi

  if [[ "$FORCE" -eq 0 && "$target_sha" == "$last_sha" ]]; then
    log "No new changes on ${REMOTE}/${BRANCH} (at ${target_sha:0:8})."
    return 0
  fi

  log "New changes detected on ${REMOTE}/${BRANCH}: ${last_sha:-none} -> ${target_sha:0:8}"

  # Use an isolated worktree at target_sha so the previous version's working tree
  # and running containers are untouched while building & migrating.
  local build_wt="${DEPLOY_DIR}/src-${target_sha:0:12}"
  trap 'git -C "$ROOT_DIR" worktree remove --force "$build_wt" >/dev/null 2>&1 || true; cleanup_canary' EXIT

  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] Would create temporary worktree at $build_wt for $target_sha"
  else
    git worktree remove --force "$build_wt" >/dev/null 2>&1 || true
    git worktree add --detach "$build_wt" "$target_sha" >/dev/null
    # Copy runtime .env if present so docker compose / migrations use the host's config
    if [[ -f "${ROOT_DIR}/.env" ]]; then
      cp "${ROOT_DIR}/.env" "${build_wt}/.env"
    fi
  fi

  local compose_project
  compose_project="$(basename "$ROOT_DIR" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9_-]//g')"

  # Snapshot current image for instant rollback
  if [[ "$DRY_RUN" -eq 0 ]] && docker image inspect docusage-backend:latest >/dev/null 2>&1; then
    docker tag docusage-backend:latest docusage-backend:previous
    log "Tagged existing docusage-backend:latest -> docusage-backend:previous"
  fi

  # 1. Build new backend image while previous backend & celery keep serving traffic
  log "Building new docusage-backend:${target_sha:0:8} (previous containers still running)..."
  run_cmd docker build -t "docusage-backend:${target_sha:0:8}" -t "docusage-backend:latest" -f "${build_wt}/backend/Dockerfile" "${build_wt}/backend"

  # 2. Ensure postgres & redis are up, then run idempotent migrations while old backend stays live
  log "Ensuring postgres and redis are healthy..."
  run_cmd docker compose -p "$compose_project" -f "$COMPOSE_FILE" up -d postgres redis

  log "Running database migrations against postgres (previous backend still serving traffic)..."
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] Would apply ${build_wt}/scripts/setup_db.sql inside postgres container"
  else
    local pg_user="${POSTGRES_USER:-docusage}"
    local pg_db="${POSTGRES_DB:-docusage}"
    if [[ -f "${ROOT_DIR}/.env" ]]; then
      # shellcheck disable=SC1091
      set -a; source "${ROOT_DIR}/.env"; set +a
      pg_user="${POSTGRES_USER:-$pg_user}"
      pg_db="${POSTGRES_DB:-$pg_db}"
    fi
    docker compose -p "$compose_project" -f "$COMPOSE_FILE" exec -T postgres \
      psql -v ON_ERROR_STOP=1 -U "$pg_user" -d "$pg_db" < "${build_wt}/scripts/setup_db.sql"

    if [[ -f "${build_wt}/backend/alembic.ini" ]]; then
      log "Running Alembic migrations..."
      docker compose -p "$compose_project" -f "$COMPOSE_FILE" run --rm --no-deps backend alembic upgrade head
    fi
  fi

  # 3. Spin up staged canary container on the compose network (no host port binding) while old :8000 remains live
  local canary_name="docusage-backend-canary"
  local network_name="${compose_project}_default"
  cleanup_canary "$canary_name"

  log "Spinning up staged canary container ${canary_name} on network ${network_name} (no host port)..."
  if [[ "$DRY_RUN" -eq 1 ]]; then
    log "[dry-run] Would start ${canary_name} on network ${network_name} and verify internal http://localhost:8000/health"
  else
    local env_args=()
    if [[ -f "${ROOT_DIR}/.env" ]]; then
      env_args+=(--env-file "${ROOT_DIR}/.env")
    fi
    docker run -d \
      --name "$canary_name" \
      --network "$network_name" \
      "${env_args[@]}" \
      -v "${ROOT_DIR}/data:/app/data" \
      "docusage-backend:${target_sha:0:8}" >/dev/null

    if ! wait_for_container_health "$canary_name" "$HEALTH_TIMEOUT_SECONDS"; then
      log "ERROR: Canary container failed healthcheck; keeping previous backend running!"
      docker logs --tail 50 "$canary_name" || true
      cleanup_canary "$canary_name"
      if docker image inspect docusage-backend:previous >/dev/null 2>&1; then
        docker tag docusage-backend:previous docusage-backend:latest
      fi
      return 1
    fi
    log "Canary container passed /health check."
    cleanup_canary "$canary_name"
  fi

  # 4. Sync main checkout if currently on BRANCH with a clean tree, then cut over backend & celery
  if [[ "$DRY_RUN" -eq 0 ]]; then
    local current_branch
    current_branch="$(git rev-parse --abbrev-ref HEAD)"
    if [[ "$current_branch" == "$BRANCH" ]] && [[ -z "$(git status --porcelain)" ]]; then
      git merge --ff-only "$target_sha" >/dev/null
    fi
  fi

  log "Cutting over backend and celery containers to ${target_sha:0:8}..."
  if ! run_cmd docker compose -p "$compose_project" -f "$COMPOSE_FILE" up -d --no-deps --no-build --force-recreate backend celery; then
    rollback_backend "$compose_project"
    return 1
  fi

  if ! wait_for_health "http://127.0.0.1:8000/health" "$HEALTH_TIMEOUT_SECONDS"; then
    rollback_backend "$compose_project"
    return 1
  fi

  if [[ "$DRY_RUN" -eq 0 ]]; then
    echo "$target_sha" > "$SHA_FILE"
    git -C "$ROOT_DIR" worktree remove --force "$build_wt" >/dev/null 2>&1 || true
  fi
  trap - EXIT
  log "Backend deployed successfully at ${target_sha:0:8}."
}

if [[ -n "$WATCH_INTERVAL" ]]; then
  log "Watching ${REMOTE}/${BRANCH} every ${WATCH_INTERVAL}s..."
  while true; do
    deploy_once || log "Deploy attempt failed; will retry on next poll."
    sleep "$WATCH_INTERVAL"
  done
else
  deploy_once
fi
