#!/usr/bin/env bash
# Creates or completes deployment/.env with random local-dev-only secrets.
# Existing values are kept; only missing keys are added. Never commit the result.
# Outside dev, secrets come from Infisical (SEC §4).
set -euo pipefail
cd "$(dirname "$0")/.."
umask 077
touch .env
gen() { head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c "${1:-32}"; }
added=0
for key in POSTGRES_PASSWORD REDIS_PASSWORD DATACORE_SECRET_KEY DATACORE_DATA_KEY DATACORE_APP_DB_PASSWORD; do
  if ! grep -q "^${key}=" .env; then
    len=32; [[ $key == DATACORE_* ]] && len=48
    echo "${key}=$(gen "$len")" >> .env
    added=$((added + 1))
  fi
done
chmod 600 .env
echo "deployment/.env ready (${added} key(s) added, values not shown)."
