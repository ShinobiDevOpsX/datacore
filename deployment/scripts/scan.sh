#!/usr/bin/env bash
# Security scans (SEC §12): secrets (gitleaks), vulnerabilities (Trivy), SBOM (Syft).
# Scanners run as pinned containers; nothing is installed on the host.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
OUT="$ROOT/sbom"
mkdir -p "$OUT"

GITLEAKS=zricethezav/gitleaks:v8.30.0
TRIVY=aquasec/trivy:0.69.3
SYFT=anchore/syft:v1.42.3
IMAGES=(datacore-backend:dev datacore-frontend:dev)
# The backup image (14c) is built by prod-smoke.sh; scan it when present.
docker image inspect datacore-backup:smoke >/dev/null 2>&1 && IMAGES+=(datacore-backup:smoke)
SOCK=(-v /var/run/docker.sock:/var/run/docker.sock:ro)  # read-only, scanner containers only

echo "== gitleaks (working tree)"
docker run --rm -v "$ROOT":/repo:ro "$GITLEAKS" dir /repo --no-banner --redact \
  --config /repo/.gitleaks.toml

echo "== trivy (filesystem: dependencies, misconfig, secrets)"
# Hidden top-level folders are local tool state, never tracked (stale worktree copies there
# would be scanned as if they were the code); if one is ever tracked, scan it explicitly.
docker run --rm -v "$ROOT":/repo:ro -v trivy-cache:/root/.cache "$TRIVY" fs --quiet \
  --scanners vuln,misconfig,secret --severity HIGH,CRITICAL --exit-code 1 \
  --ignorefile /repo/.trivyignore.yaml --skip-dirs /repo/frontend/node_modules --skip-dirs '/repo/.*' /repo

for img in "${IMAGES[@]}"; do
  echo "== trivy image $img"
  docker run --rm "${SOCK[@]}" -v trivy-cache:/root/.cache "$TRIVY" image --quiet \
    --severity HIGH,CRITICAL --ignore-unfixed --exit-code 1 "$img"
  echo "== syft SBOM $img"
  docker run --rm "${SOCK[@]}" "$SYFT" "$img" -q -o spdx-json > "$OUT/${img//[:\/]/_}.spdx.json"
done
echo "Scans passed. SBOMs in sbom/ (gitignored)."
