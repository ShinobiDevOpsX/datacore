#!/usr/bin/env bash
# Starts the production compose (compose.prod.yaml) locally against disposable stand-ins and
# checks it (Phase 14a). Nothing touches real infrastructure:
#   - a stand-in Infisical (scripts/smoke/infisical_stub.py) serving random secrets,
#   - a disposable PostgreSQL 17 playing the shared metadata server,
#   - two throwaway Docker networks playing the host's database and Infisical networks.
# Checks: every service healthy; readiness through the web proxy; no secret in `docker
# inspect`; non-root, read-only containers; only workers hold the Infisical client secret;
# the API connects as the limited app role; Redis refuses unauthenticated clients; a client-
# sent X-Forwarded-For doesn't reach the audit trail; a missing secret stops startup cleanly.
# Usage: deployment/scripts/prod-smoke.sh [--keep-running]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
DEP="$ROOT/deployment"
KEEP=0
[[ "${1:-}" == "--keep-running" ]] && KEEP=1
# Overridable so the run fits a shared host (CI, 14d). The default subnets avoid 172.16/12,
# which Docker hands out to other networks.
P="${SMOKE_PROJECT:-dcsmoke}"
TMP="$(mktemp -d)"
TAG=smoke
REG="127.0.0.1:${SMOKE_REGISTRY_PORT:-35000}"
PORT="${SMOKE_HTTPS_PORT:-18443}"
HTTP_PORT="${SMOKE_HTTP_PORT:-18080}"
EDGE_SUBNET="${SMOKE_EDGE_SUBNET:-10.231.241.0/28}"
PROXY_SUBNET="${SMOKE_PROXY_SUBNET:-10.231.241.16/28}"
DOMAIN=datacore.smoke.test
URL="https://$DOMAIN:$PORT"
CURL=(curl -sk --resolve "$DOMAIN:$PORT:127.0.0.1")
COMPOSE=(docker compose -p "$P" --env-file "$TMP/smoke.vars" -f "$DEP/compose.prod.yaml" -f "$TMP/override.yaml")
fail=0
check() { if eval "$2"; then echo "  ok   $1"; else echo "  FAIL $1"; fail=1; fi; }
step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }
rnd() { local s; s="$(head -c 1024 /dev/urandom | LC_ALL=C tr -dc 'A-Za-z0-9')"; printf '%s' "${s:0:$1}"; }

cleanup() {
  if [[ $KEEP -eq 0 ]]; then
    "${COMPOSE[@]}" down -v --remove-orphans >/dev/null 2>&1 || true
    docker rm -f "$P-pg" "$P-infisical" "$P-registry" >/dev/null 2>&1 || true
    for n in backend frontend backup; do docker rmi "$REG/datacore-$n:smoke-v2" >/dev/null 2>&1 || true; done
    docker network rm "$P-db" "$P-infisical" >/dev/null 2>&1 || true
  fi
  # The client secret file was chowned to uid 10001; remove it the same way.
  docker run --rm -v "$TMP:/t" alpine:3 rm -rf /t/secrets /t/backups /t/age >/dev/null 2>&1 || true
  [[ $KEEP -eq 0 ]] && rm -rf "$TMP"
}
trap cleanup EXIT

step "1/4 Build production images"
docker build -q --target runtime -t "datacore-backend:$TAG" "$ROOT/backend" >/dev/null
docker build -q -t "datacore-frontend:$TAG" "$ROOT/frontend" >/dev/null
docker build -q --build-arg "BASE=datacore-backend:$TAG" -t "datacore-backup:$TAG" "$DEP/backup" >/dev/null
echo "  built datacore-backend:$TAG, datacore-frontend:$TAG, datacore-backup:$TAG"

step "2/4 Stand-ins: shared PostgreSQL 17, Infisical, host networks"
OWNER_PW="$(rnd 32)" APP_PW="$(rnd 32)" REDIS_PW="$(rnd 32)" CLIENT_SECRET="$(rnd 40)"
SECRET_KEY="$(rnd 48)" DATA_KEY="$(rnd 48)" METRICS_TOKEN="$(rnd 40)"
docker network create "$P-db" >/dev/null
docker network create "$P-infisical" >/dev/null
docker run -d --name "$P-pg" --network "$P-db" -e POSTGRES_DB=datacore -e POSTGRES_USER=datacore \
  -e POSTGRES_PASSWORD="$OWNER_PW" postgres:17-alpine >/dev/null
mkdir -p "$TMP/stub" "$TMP/secrets" "$TMP/backups" "$TMP/age"
# Backup folder and offline age key as production expects: owner 10001.
docker run --rm -v "$TMP:/t" alpine:3 sh -c 'chown 10001:10001 /t/backups /t/age && chmod 0700 /t/backups /t/age'
docker run --rm -u 10001:10001 -v "$TMP/age:/age" --entrypoint sh "datacore-backup:$TAG" -c \
  'age-keygen -o /age/key 2>/dev/null && age-keygen -o /age/wrong 2>/dev/null'
RECIPIENT="$(docker run --rm -u 10001:10001 -v "$TMP/age:/age:ro" --entrypoint age-keygen "datacore-backup:$TAG" -y /age/key)"
cp "$DEP/scripts/smoke/infisical_stub.py" "$TMP/stub/"
cat >"$TMP/stub/secrets.json" <<EOF
{"__client_secret__": "$CLIENT_SECRET",
 "DATACORE_SECRET_KEY": "$SECRET_KEY",
 "DATACORE_DATA_KEY": "$DATA_KEY",
 "DATACORE_DATABASE_URL": "postgresql+psycopg://datacore_app:$APP_PW@$P-pg:5432/datacore",
 "DATACORE_OWNER_DATABASE_URL": "postgresql+psycopg://datacore:$OWNER_PW@$P-pg:5432/datacore",
 "DATACORE_REDIS_URL": "redis://default:$REDIS_PW@redis:6379/0",
 "DATACORE_METRICS_TOKEN": "$METRICS_TOKEN"}
EOF
chmod 0644 "$TMP/stub/"*
docker run -d --name "$P-infisical" --network "$P-infisical" -u 10001:10001 \
  -v "$TMP/stub:/stub:ro" --entrypoint python "datacore-backend:$TAG" /stub/infisical_stub.py >/dev/null
# The client secret as production expects it: owner 10001, mode 0400.
printf '%s\n' "$CLIENT_SECRET" >"$TMP/secrets/infisical_client_secret"
docker run --rm -v "$TMP/secrets:/s" alpine:3 sh -c 'chown 10001:10001 /s/infisical_client_secret && chmod 0400 /s/infisical_client_secret'
cat >"$TMP/override.yaml" <<EOF
secrets:
  infisical_client_secret:
    file: $TMP/secrets/infisical_client_secret
EOF
sed "s|^set_real_ip_from .*|set_real_ip_from $PROXY_SUBNET;|" "$DEP/nginx/real-ip.conf" >"$TMP/real-ip.conf"
chmod 0644 "$TMP/real-ip.conf"
cat >"$TMP/smoke.vars" <<EOF
DATACORE_IMAGE_PREFIX=datacore-
DATACORE_VERSION=$TAG
DATACORE_INFISICAL_URL=http://$P-infisical:8080
DATACORE_INFISICAL_CLIENT_ID=smoke-client
DATACORE_BOOTSTRAP_PROJECT=datacore
DATACORE_BOOTSTRAP_ENVIRONMENT=prod
DATACORE_BOOTSTRAP_PATH=/datacore
DATACORE_DB_NETWORK=$P-db
DATACORE_INFISICAL_NETWORK=$P-infisical
DATACORE_EDGE_SUBNET=$EDGE_SUBNET
DATACORE_PROXY_SUBNET=$PROXY_SUBNET
DATACORE_REAL_IP_CONF=$TMP/real-ip.conf
DATACORE_PUBLIC_BASE_URL=https://datacore.smoke.test
DATACORE_WEBAUTHN_RP_ID=datacore.smoke.test
DATACORE_WEBAUTHN_ORIGINS=["https://datacore.smoke.test"]
DATACORE_BIND_ADDRESS=127.0.0.1
DATACORE_DOMAIN=$DOMAIN
DATACORE_HTTPS_PORT=$PORT
DATACORE_HTTP_PORT=$HTTP_PORT
# No Let's Encrypt locally: Traefik serves its own certificate for the smoke name.
DATACORE_TLS_RESOLVER=
DATACORE_TLS_SNI_STRICT=false
DATACORE_SMTP_HOST=smtp.smoke.test
DATACORE_MAIL_FROM=DataCore <no-reply@smoke.test>
DATACORE_ENDPOINT_ALLOWED_NETWORKS=[]
DATACORE_METRICS_ENABLED=true
DATACORE_BACKUP_AGE_RECIPIENT=$RECIPIENT
DATACORE_BACKUP_DIR=$TMP/backups
DATACORE_BACKUP_KEEP_DAYS=7
EOF
"${COMPOSE[@]}" config -q && echo "  compose config valid"

step "3/4 Start the production stack"
if ! "${COMPOSE[@]}" up -d --wait --wait-timeout 240; then
  "${COMPOSE[@]}" ps -a
  "${COMPOSE[@]}" logs --tail 40
  exit 1
fi
"${COMPOSE[@]}" ps --format '  {{.Service}}: {{.Status}}'

step "4/4 Checks"
psql_q() { docker exec -e PGPASSWORD="$OWNER_PW" "$P-pg" psql -U datacore -d datacore -tAc "$1"; }
check "migrate finished" "[[ \$(docker inspect -f '{{.State.ExitCode}}' $P-migrate-1) == 0 ]]"
check "readiness over HTTPS through Traefik" "\"\${CURL[@]}\" -f $URL/api/health/ready >/dev/null"
check "HTTP redirects to HTTPS" "curl -sI --resolve $DOMAIN:$HTTP_PORT:127.0.0.1 http://$DOMAIN:$HTTP_PORT/ | grep -qi '^location: https://$DOMAIN:$PORT/'"
check "HSTS and CSP headers" "\"\${CURL[@]}\" -I $URL/ | grep -qi '^strict-transport-security: max-age=31536000' && \"\${CURL[@]}\" -I $URL/ | grep -qi '^content-security-policy:'"
check "TLS 1.1 and older refused" "! \"\${CURL[@]}\" --tls-max 1.1 -o /dev/null $URL/"
check "only Traefik publishes ports" "[[ -z \$(docker port $P-api-1) && -z \$(docker port $P-frontend-1) && -n \$(docker port $P-traefik-1) ]]"
check "Traefik doesn't mount the Docker socket" "! docker inspect -f '{{range .Mounts}}{{.Source}} {{end}}' $P-traefik-1 | grep -q docker.sock"

leak=0
for c in $("${COMPOSE[@]}" ps -aq); do
  dump="$(docker inspect "$c")"
  for v in "$OWNER_PW" "$APP_PW" "$REDIS_PW" "$CLIENT_SECRET" "$SECRET_KEY" "$DATA_KEY" "$METRICS_TOKEN"; do
    grep -qF "$v" <<<"$dump" && { echo "  secret found in docker inspect of $c"; leak=1; }
  done
done
check "no secret in docker inspect" "[[ $leak -eq 0 ]]"
logs="$("${COMPOSE[@]}" logs 2>&1)"
leak=0
for v in "$OWNER_PW" "$APP_PW" "$REDIS_PW" "$CLIENT_SECRET" "$SECRET_KEY" "$DATA_KEY" "$METRICS_TOKEN"; do
  grep -qF "$v" <<<"$logs" && leak=1
done
check "no secret in container logs" "[[ $leak -eq 0 ]]"

hard=1
for c in $("${COMPOSE[@]}" ps -q); do
  read -r user ro priv <<<"$(docker inspect -f '{{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{.HostConfig.Privileged}}' "$c")"
  if [[ -z "$user" || "$user" == root || "$user" == 0* || "$ro" != true || "$priv" != false ]]; then
    echo "  $(docker inspect -f '{{.Name}}' "$c"): user=$user read_only=$ro privileged=$priv"; hard=0
  fi
done
check "all containers non-root, read-only, unprivileged" "[[ $hard -eq 1 ]]"

# The environment of each container's main process (after the bootstrap replaced itself),
# read the way the worker healthchecks do (--inherit).
proc_env_has() {  # container, variable → prints yes/no
  docker exec "$1" python -m app.core.bootstrap --inherit -- \
    python -c "import os,sys; print('yes' if sys.argv[1] in os.environ else 'no')" "$2"
}
check "API loaded its secrets" "[[ \$(proc_env_has $P-api-1 DATACORE_SECRET_KEY) == yes ]]"
check "API doesn't hold the Infisical client secret" "[[ \$(proc_env_has $P-api-1 DATACORE_INFISICAL_CLIENT_SECRET) == no ]]"
check "API doesn't hold the owner login" "[[ \$(proc_env_has $P-api-1 DATACORE_OWNER_DATABASE_URL) == no ]]"
check "worker holds the Infisical client secret (endpoint passwords)" "[[ \$(proc_env_has $P-worker-1 DATACORE_INFISICAL_CLIENT_SECRET) == yes ]]"
check "scheduler doesn't hold the Infisical client secret" "[[ \$(proc_env_has $P-scheduler-1 DATACORE_INFISICAL_CLIENT_SECRET) == no ]]"

check "app connects as datacore_app, not the owner" \
  "[[ \$(psql_q \"SELECT string_agg(DISTINCT usename, ',') FROM pg_stat_activity WHERE datname='datacore' AND backend_type='client backend' AND pid <> pg_backend_pid()\") == datacore_app ]]"
check "app role can't rewrite the audit trail" \
  "[[ \$(psql_q \"SELECT has_table_privilege('datacore_app','audit_event','UPDATE') OR has_table_privilege('datacore_app','audit_event','DELETE')\") == f ]]"
check "Redis refuses clients without the password" \
  "docker exec $P-redis-1 redis-cli ping 2>&1 | grep -q NOAUTH"
docker restart "$P-redis-1" >/dev/null
for _ in $(seq 30); do
  [[ "$(docker inspect -f '{{.State.Health.Status}}' "$P-redis-1")" == healthy ]] && break
  sleep 2
done
check "Redis restarts with its password config" \
  "[[ \$(docker inspect -f '{{.State.Health.Status}}' $P-redis-1) == healthy ]] && docker exec $P-redis-1 redis-cli ping 2>&1 | grep -q NOAUTH"
check "Redis config not on disk (memory-only volume)" \
  "! docker exec $P-redis-1 sh -c 'ls /data' | grep -q redis.conf"

"${CURL[@]}" -o /dev/null -X POST "$URL/api/auth/login" -H 'Content-Type: application/json' \
  -H 'X-Forwarded-For: 203.0.113.9' -d '{"email":"nobody@smoke.test","password":"wrong-password-123"}'
sleep 1
detail="$(psql_q "SELECT coalesce(detail::text,'') FROM audit_event WHERE action LIKE 'auth.login%' ORDER BY id DESC LIMIT 1")"
check "failed login audited" "[[ -n '$detail' ]]"
# The API must record the address Traefik saw (its access log), not the forged header and
# not Traefik's or nginx's own container address.
seen="$(docker logs "$P-traefik-1" 2>/dev/null | grep '/api/auth/login' | tail -1 | sed -n 's/.*"ClientHost":"\([^"]*\)".*/\1/p')"
check "client-sent X-Forwarded-For ignored" "! grep -q 203.0.113.9 <<<'$detail'"
check "real client address passed through Traefik and nginx" "[[ -n '$seen' ]] && grep -qF '\"$seen\"' <<<'$detail'"

check "metrics need the token" "[[ \$(docker exec $P-api-1 python -c \"import urllib.request as u
try: u.urlopen('http://127.0.0.1:8000/metrics', timeout=3); print(200)
except Exception as e: print(getattr(e,'code',0))\") == 401 ]]"

out="$(docker run --rm --network "$P-infisical" -u 10001:10001 \
  -v "$TMP/secrets/infisical_client_secret:/run/secrets/infisical_client_secret:ro" \
  -e DATACORE_BOOTSTRAP_SECRETS=infisical -e DATACORE_INFISICAL_URL="http://$P-infisical:8080" \
  -e DATACORE_INFISICAL_CLIENT_ID=smoke-client -e DATACORE_BOOTSTRAP_PROJECT=datacore \
  -e DATACORE_BOOTSTRAP_ENVIRONMENT=prod -e DATACORE_BOOTSTRAP_PATH=/datacore \
  -e DATACORE_BOOTSTRAP_KEYS=DATACORE_SECRET_KEY,DATACORE_NOT_THERE \
  --entrypoint python "datacore-backend:$TAG" -m app.core.bootstrap -- true 2>&1; echo "exit=$?")"
check "missing secret stops startup (exit 78, name only)" \
  "grep -q 'DATACORE_NOT_THERE was not found' <<<'$out' && grep -q exit=78 <<<'$out' && ! grep -qF '$SECRET_KEY' <<<'$out'"

step "Backup and restore (14c)"
OPS=("${COMPOSE[@]}" --profile ops run --rm --no-deps -T)
check "backup runs (scripts/backup.sh)" "COMPOSE_PROJECT_NAME=$P DATACORE_COMPOSE_EXTRA='$TMP/override.yaml' '$DEP/scripts/backup.sh' '$TMP/smoke.vars' >/dev/null 2>'$TMP/backup.err' || { cat '$TMP/backup.err'; false; }"
bk="$(docker run --rm -v "$TMP/backups:/b" alpine:3 sh -c 'ls /b | grep "dump.age$" | tail -1')"
check "backup wrote .dump.age, .sha256 and .json" "docker run --rm -v '$TMP/backups:/b:ro' alpine:3 sh -c 'test -s /b/$bk && test -s /b/$bk.sha256 && test -s /b/${bk%.dump.age}.json'"
check "backup is encrypted (no PostgreSQL dump header)" "docker run --rm -v '$TMP/backups:/b:ro' alpine:3 sh -c 'head -c 64 /b/$bk' | grep -q '^age-encryption.org/v1' && ! docker run --rm -v '$TMP/backups:/b:ro' alpine:3 grep -q PGDMP /b/$bk"
check "manifest records the audit head and row counts" "docker run --rm -v '$TMP/backups:/b:ro' alpine:3 cat /b/${bk%.dump.age}.json | grep -q '\"audit_head\": {'"
check "manifest holds no secret" "! docker run --rm -v '$TMP/backups:/b:ro' alpine:3 cat /b/${bk%.dump.age}.json | grep -qF -e '$APP_PW' -e '$OWNER_PW' -e '$SECRET_KEY'"
psql_q "CREATE DATABASE datacore_restore OWNER datacore" >/dev/null
restore() { "${OPS[@]}" -v "$TMP/age/$1:/run/age/key:ro" restore python -m app.ops.backup restore "/backups/$bk" --identity /run/age/key --target-db datacore_restore --confirm "${2:-datacore_restore}" 2>&1; }
check "restore refuses without the typed database name" "grep -q 'Type the target database name' <<<\"\$(restore key datacore || true)\""
check "restore refuses the wrong key" "grep -q 'Decryption failed' <<<\"\$(restore wrong || true)\""
out="$(restore key || true)"
check "restore into an empty database verifies (chain, counts, audit head)" "grep -q 'restore: verified' <<<'$out' && grep -q '\"problems\": \[\]' <<<'$out'"
check "restored database works for the app role" "[[ \$(docker exec -e PGPASSWORD='$APP_PW' $P-pg psql -h 127.0.0.1 -U datacore_app -d datacore_restore -tAc 'SELECT count(*) > 0 FROM audit_event') == t ]]"
check "restored audit trail is still append-only for the app role" "! docker exec -e PGPASSWORD='$APP_PW' $P-pg psql -h 127.0.0.1 -U datacore_app -d datacore_restore -c 'DELETE FROM audit_event' >/dev/null 2>&1"
check "restore refuses a database that isn't empty" "grep -q \"isn't empty\" <<<\"\$(restore key || true)\""
check "restore output holds no secret" "! grep -qF -e '$APP_PW' -e '$OWNER_PW' <<<'$out'"
docker run --rm -v "$TMP/backups:/b" alpine:3 sh -c "cp /b/$bk /b/tampered && printf x >> /b/$bk"
check "restore refuses a changed backup file (checksum)" "grep -q 'Checksum mismatch' <<<\"\$(restore key || true)\""

step "Deploy through a registry (14d, scripts/deploy.sh)"
# A throwaway local registry stands in for the image registry: deploy.sh pulls the new version from it
# and checks each image against the digest the push returned.
docker run -d --rm --name "$P-registry" -p "$REG:5000" \
  registry:3@sha256:41d26afe8fcc6a4207477775043700b6a3af939268b9d5b44b8af9bd6aeef2c0 >/dev/null
timeout 30 sh -c "until curl -fsS http://$REG/v2/ >/dev/null 2>&1; do sleep 1; done"
declare -A DIG
for n in backend frontend backup; do
  docker tag "datacore-$n:$TAG" "$REG/datacore-$n:smoke-v2"
  docker push -q "$REG/datacore-$n:smoke-v2" >/dev/null
  DIG[$n]="$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$REG/datacore-$n:smoke-v2" | grep "^$REG/" | sed 's/.*@//')"
  docker rmi "$REG/datacore-$n:smoke-v2" >/dev/null
done
mkdir -p "$TMP/release"
deploy() { COMPOSE_PROJECT_NAME="$P" DATACORE_COMPOSE_EXTRA="$TMP/override.yaml" DATACORE_VARS="$TMP/smoke.vars" \
  DATACORE_RELEASE_DIR="$TMP/release" DATACORE_IMAGE_PREFIX="$REG/datacore-" "$DEP/scripts/deploy.sh" smoke-v2 "$@" 2>&1; }
nb() { docker run --rm -v "$TMP/backups:/b:ro" alpine:3 sh -c 'ls /b | grep -c "dump.age$"'; }
out="$(deploy "${DIG[backend]}" "${DIG[backend]}" "${DIG[backup]}"; echo "exit=$?")"
printf '%s\n' "$out" >"$TMP/deploy1.out"
check "deploy refuses an image whose digest doesn't match" "grep -q 'digest mismatch for $REG/datacore-frontend' <<<'$out' && grep -q exit=4 <<<'$out' && [[ ! -f '$TMP/release/release.vars' ]]"
check "stack still runs the old version after the refusal" "docker inspect -f '{{.Config.Image}}' $P-api-1 | grep -qx 'datacore-backend:$TAG'"
b0="$(nb)"
out="$(deploy "${DIG[backend]}" "${DIG[frontend]}" "${DIG[backup]}"; echo "exit=$?")"
printf '%s\n' "$out" >"$TMP/deploy2.out"
check "deploy takes a backup first, then rolls out" "grep -q 'Deployed smoke-v2' <<<'$out' && grep -q exit=0 <<<'$out' && (( \$(nb) == b0 + 1 ))"
check "deploy recorded the version (release.vars)" "grep -qx 'DATACORE_VERSION=smoke-v2' '$TMP/release/release.vars'"
check "api and frontend run the pulled images" "docker inspect -f '{{.Config.Image}}' $P-api-1 | grep -qx '$REG/datacore-backend:smoke-v2' && docker inspect -f '{{.Config.Image}}' $P-frontend-1 | grep -qx '$REG/datacore-frontend:smoke-v2'"
check "DataCore answers after the deploy" "\"\${CURL[@]}\" -f $URL/api/health/ready >/dev/null"
check "deploy output holds no secret" "! grep -qF -e '$APP_PW' -e '$OWNER_PW' -e '$SECRET_KEY' <<<'$out'"

# Release checks (14e): security, load and ZAP, only when asked (scripts/release-check.sh).
if [[ -n "${SMOKE_EXTRA:-}" && $fail -eq 0 ]]; then
  # shellcheck source=/dev/null
  source "$SMOKE_EXTRA"
fi

if [[ $fail -ne 0 ]]; then
  echo; echo "Production smoke test FAILED"
  for f in "$TMP"/deploy*.out; do [[ -f "$f" ]] && { echo "--- $f (last 25 lines)"; tail -25 "$f"; }; done
  "${COMPOSE[@]}" logs --tail 30; exit 1
fi
echo; echo "Production smoke test passed"
