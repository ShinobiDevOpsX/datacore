#!/usr/bin/env bash
# Release checks (Phase 14e): the production smoke test, then security checks, a k6 load test
# and OWASP ZAP scans against the same disposable stack (deployment/release/checks.sh).
# Takes about 15 minutes; not part of every CI run. Reports: deployment/release/reports/.
#   deployment/scripts/release-check.sh
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
SMOKE_EXTRA="$ROOT/deployment/release/checks.sh" exec "$ROOT/deployment/scripts/prod-smoke.sh" "$@"
