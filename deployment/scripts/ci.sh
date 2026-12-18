#!/usr/bin/env bash
# CI entry point (14d, D-108). Runs inside the CI runner image (deployment/ci/Dockerfile).
#   ci.sh test             every check: deployment/scripts/test.sh, scans included
#   ci.sh images <tag>     build the release images <prefix>{backend,frontend,backup}:<tag>
# Ports and names default to values that fit the shared Jenkins host; override by env.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ID="${DATACORE_CI_ID:-ci$$}"
export DATACORE_RUN_ID="dc-$ID"
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-datacore-ci}"
export DATACORE_DEV_WEB_PORT="${DATACORE_DEV_WEB_PORT:-38080}"
export DATACORE_DEV_API_PORT="${DATACORE_DEV_API_PORT:-38000}"
export DATACORE_DEV_MAIL_PORT="${DATACORE_DEV_MAIL_PORT:-38025}"
export SMOKE_PROJECT="${SMOKE_PROJECT:-dcsmoke-ci}"
export SMOKE_HTTPS_PORT="${SMOKE_HTTPS_PORT:-38443}"
export SMOKE_HTTP_PORT="${SMOKE_HTTP_PORT:-38081}"
# mktemp folders must exist on the Docker host too: keep them next to the checkout (inside the
# Jenkins workspace) and outside the repository, which the secret scan reads.
export TMPDIR="${TMPDIR_CI:-$(dirname "$ROOT")/.datacore-ci-tmp-$ID}"
mkdir -p "$TMPDIR"
trap 'rm -rf "$TMPDIR" 2>/dev/null || true' EXIT

case "${1:-}" in
  test)
    "$ROOT/deployment/scripts/test.sh"
    ;;
  images)
    tag="${2:?usage: ci.sh images <tag>}"
    [[ "$tag" =~ ^[A-Za-z0-9_.-]{1,128}$ ]] || { echo "bad tag: $tag" >&2; exit 2; }
    prefix="${DATACORE_IMAGE_PREFIX:?set DATACORE_IMAGE_PREFIX, e.g. ghcr.io/<owner>/datacore-}"
    rev="$(git -C "$ROOT" rev-parse HEAD)"
    lbl=(--label "org.opencontainers.image.revision=$rev" --label "org.opencontainers.image.version=$tag")
    # Fresh base images and packages every release: a cached `apk upgrade` layer can carry
    # an OS package with a fixed CVE (D-139). The backup image builds on the local backend.
    docker build -q --pull --no-cache --target runtime "${lbl[@]}" -t "${prefix}backend:$tag" "$ROOT/backend"
    docker build -q --pull --no-cache "${lbl[@]}" -t "${prefix}frontend:$tag" "$ROOT/frontend"
    docker build -q --no-cache "${lbl[@]}" --build-arg "BASE=${prefix}backend:$tag" -t "${prefix}backup:$tag" "$ROOT/deployment/backup"
    ;;
  *) echo "usage: ci.sh test | images <tag>" >&2; exit 2 ;;
esac
