#!/usr/bin/env bash
# Daily DataCore backup (Phase 14c). Run from cron on the DataCore host, then upload the
# folder with rclone (docs/RUNBOOKS.md). Writes datacore-<UTC stamp>.dump.age (encrypted to
# DATACORE_BACKUP_AGE_RECIPIENT) plus .sha256 and .json manifest into DATACORE_BACKUP_DIR,
# and removes local copies older than DATACORE_BACKUP_KEEP_DAYS. Exits non-zero on failure.
#   deployment/scripts/backup.sh [path/to/production.vars]
# Optional: DATACORE_COMPOSE_EXTRA=<another compose file> (used by the smoke test), the
# standard COMPOSE_PROJECT_NAME, and DATACORE_RELEASE_VARS (default deployment/release.vars,
# the version scripts/deploy.sh wrote; read after production.vars when present).
set -euo pipefail
DEP="$(cd "$(dirname "$0")/.." && pwd)"
VARS="${1:-$DEP/production.vars}"
RELEASE="${DATACORE_RELEASE_VARS:-$DEP/release.vars}"
ENVS=(--env-file "$VARS")
[[ -f "$RELEASE" ]] && ENVS+=(--env-file "$RELEASE")
FILES=(-f "$DEP/compose.prod.yaml")
[[ -n "${DATACORE_COMPOSE_EXTRA:-}" ]] && FILES+=(-f "$DATACORE_COMPOSE_EXTRA")
exec docker compose "${ENVS[@]}" "${FILES[@]}" --profile ops run --rm --no-deps -T backup
