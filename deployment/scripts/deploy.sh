#!/usr/bin/env bash
# Deploys one DataCore version on the DataCore host (14d, D-108). Run by the Jenkins deploy
# job after approval, from the deployment folder the job copied; can also be run by hand.
#   deployment/scripts/deploy.sh <version> <backend-digest> <frontend-digest> <backup-digest>
# Needs DATACORE_IMAGE_PREFIX (e.g. ghcr.io/<owner>/datacore-). Optional: DATACORE_COMPOSE_EXTRA
# (e.g. compose.prod.monitoring.yaml), DATACORE_DEPLOY_FIRST=1 on the very first install
# (no database to back up yet). DATACORE_VARS and DATACORE_RELEASE_DIR move production.vars and
# the release.vars files elsewhere (the smoke test uses this).
#
# Steps: back up the running version (the deploy stops if that fails); pull the new images and
# check each against the digest CI pushed; write release.vars.next; `up --wait` (migrate runs
# first). On success release.vars becomes the new version and the old one release.vars.previous.
# On failure: when the schema revision did not change, the previous version is started again;
# when it did, nothing is rolled back automatically (migrations are forward-only) and the
# output points to docs/RUNBOOKS.md §3 and the backup just taken.
set -euo pipefail
DEP="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DEP"
VERSION="${1:?usage: deploy.sh <version> <backend-digest> <frontend-digest> <backup-digest>}"
declare -A WANT=([backend]="${2:?}" [frontend]="${3:?}" [backup]="${4:?}")
PREFIX="${DATACORE_IMAGE_PREFIX:?set DATACORE_IMAGE_PREFIX}"
[[ "$VERSION" =~ ^[A-Za-z0-9_.-]{1,128}$ ]] || { echo "bad version: $VERSION" >&2; exit 2; }
[[ "$PREFIX" =~ ^[a-z0-9.:/_-]+$ ]] || { echo "bad image prefix" >&2; exit 2; }
# Compose prefers the environment to --env-file: drop these so release.vars (running version)
# and release.vars.next (new version) decide which images each step uses.
unset DATACORE_IMAGE_PREFIX DATACORE_VERSION
for d in "${WANT[@]}"; do [[ "$d" =~ ^sha256:[0-9a-f]{64}$ ]] || { echo "bad digest: $d" >&2; exit 2; }; done
VARS="${DATACORE_VARS:-$DEP/production.vars}"
REL="${DATACORE_RELEASE_DIR:-$DEP}"
[[ -f "$VARS" ]] || { echo "$VARS missing" >&2; exit 2; }
CUR="$REL/release.vars" NEXT="$REL/release.vars.next" PREV="$REL/release.vars.previous"

FILES=(-f compose.prod.yaml)
[[ -n "${DATACORE_COMPOSE_EXTRA:-}" ]] && FILES+=(-f "$DATACORE_COMPOSE_EXTRA")
dc() { local rel="$1"; shift; local ev=(--env-file "$VARS"); [[ -f "$rel" ]] && ev+=(--env-file "$rel")
       docker compose "${ev[@]}" "${FILES[@]}" "$@"; }
# Revision ids look like 0016_sql_write; `alembic current` prints "<id> (head)".
revision() { dc "$1" run --rm --no-deps -T migrate alembic current 2>/dev/null | awk '$1 ~ /^[A-Za-z0-9_]+$/ && $1 != "INFO" {print $1; exit}' || true; }
say() { printf '\n== %s\n' "$*"; }

cat >"$NEXT" <<EOF
# Written by scripts/deploy.sh: the version this host runs. Read after production.vars.
DATACORE_IMAGE_PREFIX=$PREFIX
DATACORE_VERSION=$VERSION
EOF

say "Pull $VERSION and check digests"
dc "$NEXT" pull --quiet
dc "$NEXT" --profile ops pull --quiet backup
for name in backend frontend backup; do
  got="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "${PREFIX}${name}:$VERSION" | sed -n 's/.*@//p')"
  grep -qx "${WANT[$name]}" <<<"$got" || { echo "digest mismatch for ${PREFIX}${name}:$VERSION" >&2; exit 4; }
  echo "  ok ${name} ${WANT[$name]}"
done

before=""
if [[ "${DATACORE_DEPLOY_FIRST:-0}" == 1 ]]; then
  say "First install: no backup"
else
  say "Back up the running version"
  DATACORE_RELEASE_VARS="$CUR" "$DEP/scripts/backup.sh" "$VARS"
  before="$(revision "$CUR")"
  echo "  schema revision before: ${before:-unknown}"
fi

say "Start $VERSION"
if dc "$NEXT" up -d --wait --wait-timeout 600 --remove-orphans; then
  if [[ -f "$CUR" ]]; then mv "$CUR" "$PREV"; fi
  mv "$NEXT" "$CUR"
  dc "$CUR" ps --format 'table {{.Service}}\t{{.Status}}'
  say "Deployed $VERSION"
  exit 0
fi

echo "deploy of $VERSION failed" >&2
dc "$NEXT" ps --format 'table {{.Service}}\t{{.Status}}' >&2 || true
dc "$NEXT" logs --tail 40 migrate api >&2 || true
after="$(revision "$NEXT")"
if [[ -n "$before" && "$before" == "$after" && -f "$CUR" ]]; then
  say "Schema unchanged ($after): starting the previous version again"
  dc "$CUR" up -d --wait --wait-timeout 600 --remove-orphans && echo "previous version running" >&2
  exit 3
fi
cat >&2 <<EOF
The schema revision changed (${before:-unknown} -> ${after:-unknown}) or could not be read, so
nothing was rolled back automatically. Follow docs/RUNBOOKS.md §3 (restore the backup taken
above into a new database, then run the previous version from release.vars).
EOF
exit 5
