#!/usr/bin/env bash
# Runs every DataCore check locally inside containers. Nothing runs on the host toolchain.
#   1. Backend: ruff, mypy, pytest (unit + integration on disposable PostgreSQL 17, plus
#      PostgreSQL 14, ClickHouse, Redis, Redpanda and Kafka as connection-test targets), alembic check
#   2. Frontend: tsc + vite build, oxlint (Node 22 container)
#   3. Stack acceptance: compose up, all services healthy, readiness via the nginx proxy,
#      worker end to end (system job runs, non-system actor refused)
#   4. Production stack smoke test: compose.prod.yaml against a stand-in Infisical and
#      PostgreSQL (scripts/prod-smoke.sh)
#   5. Security scans: gitleaks, Trivy, Syft (skip with --no-scan)
# Usage: deployment/scripts/test.sh [--no-scan] [--keep-running] [--backend-only]
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
COMPOSE=(docker compose -f "$ROOT/deployment/compose.yaml")
SCAN=1 KEEP=0 BACKEND_ONLY=0
for a in "$@"; do
  case "$a" in
    --no-scan) SCAN=0 ;;
    --keep-running) KEEP=1 ;;
    --backend-only) BACKEND_ONLY=1 ;;
    *) echo "unknown option: $a" >&2; exit 2 ;;
  esac
done

RUN_ID="${DATACORE_RUN_ID:-dc-test-$$}"
# Host ports of the dev stack (overridable for a shared CI host, 14d).
WEB="http://127.0.0.1:${DATACORE_DEV_WEB_PORT:-8080}"
MAIL="http://127.0.0.1:${DATACORE_DEV_MAIL_PORT:-8025}"
cleanup() {
  docker rm -f "$RUN_ID-pg" "$RUN_ID-redis" "$RUN_ID-pg14" "$RUN_ID-pg17" "$RUN_ID-ch" "$RUN_ID-redis-auth" \
    "$RUN_ID-redpanda" "$RUN_ID-kafka" "$RUN_ID-kafka-sasl" "$RUN_ID-prom" >/dev/null 2>&1 || true
  docker network rm "$RUN_ID" >/dev/null 2>&1 || true
  if [[ $KEEP -eq 0 ]]; then "${COMPOSE[@]}" down >/dev/null 2>&1 || true; fi
}
trap cleanup EXIT
step() { printf '\n\033[1m== %s\033[0m\n' "$*"; }

step "1/5 Backend: lint, types, tests (disposable PostgreSQL 14/17, ClickHouse, Redis, Redpanda, Kafka, Kafka with SCRAM+ACLs)"
docker network create "$RUN_ID" >/dev/null
PW="$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')"
# Disposable connection-test targets (Phase 3b). Started first: they take a while to boot.
TPW="$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')"
docker run -d --rm --name "$RUN_ID-pg14" --network "$RUN_ID" \
  -e POSTGRES_USER=probe -e POSTGRES_PASSWORD="$TPW" postgres:14-alpine >/dev/null
# PostgreSQL 17 transfer target (Phase 9a: 14 -> 17 copies).
docker run -d --rm --name "$RUN_ID-pg17" --network "$RUN_ID" \
  -e POSTGRES_USER=probe -e POSTGRES_PASSWORD="$TPW" postgres:17-alpine >/dev/null
docker run -d --rm --name "$RUN_ID-ch" --network "$RUN_ID" -e CLICKHOUSE_USER=probe \
  -e CLICKHOUSE_PASSWORD="$TPW" -e CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1 \
  clickhouse/clickhouse-server:26.5 >/dev/null
# Users come from an ACL file (the same default user as --requirepass), so ACL SAVE works (KI-051).
docker run -d --rm --name "$RUN_ID-redis-auth" --network "$RUN_ID" redis:8-alpine sh -c \
  "printf 'user default on >$TPW ~* &* +@all\\n' > /data/users.acl && exec redis-server --save '' --appendonly no --aclfile /data/users.acl" >/dev/null
# Throwaway Prometheus (same version as the shared one) scraping only itself (Phase 12b).
docker run -d --rm --name "$RUN_ID-prom" --network "$RUN_ID" prom/prometheus:v2.55.1 >/dev/null
docker run -d --rm --name "$RUN_ID-redpanda" --network "$RUN_ID" redpandadata/redpanda:v25.1.2 \
  redpanda start --mode dev-container --smp 1 --memory 512M --overprovisioned \
  --kafka-addr PLAINTEXT://0.0.0.0:9092 --advertise-kafka-addr "PLAINTEXT://$RUN_ID-redpanda:9092" \
  --rpc-addr 0.0.0.0:33145 --advertise-rpc-addr "$RUN_ID-redpanda:33145" >/dev/null
docker run -d --rm --name "$RUN_ID-kafka" --network "$RUN_ID" -e KAFKA_NODE_ID=1 \
  -e KAFKA_PROCESS_ROLES=broker,controller -e KAFKA_LISTENERS=PLAINTEXT://:9092,CONTROLLER://:9093 \
  -e KAFKA_ADVERTISED_LISTENERS="PLAINTEXT://$RUN_ID-kafka:9092" \
  -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER \
  -e KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT \
  -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@localhost:9093 -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 \
  apache/kafka:4.1.0 >/dev/null
# Kafka with SCRAM logins and the ACL authorizer (Phase 7b). The localhost-only INTERNAL
# listener lets the setup below create the first SCRAM user.
docker run -d --rm --name "$RUN_ID-kafka-sasl" --network "$RUN_ID" -e KAFKA_NODE_ID=1 \
  -e KAFKA_OPTS=-Ddatacore.test=1 -e KAFKA_PROCESS_ROLES=broker,controller \
  -e KAFKA_LISTENERS=SASL_PLAINTEXT://:9092,INTERNAL://127.0.0.1:9094,CONTROLLER://127.0.0.1:9093 \
  -e KAFKA_ADVERTISED_LISTENERS="SASL_PLAINTEXT://$RUN_ID-kafka-sasl:9092,INTERNAL://127.0.0.1:9094" \
  -e KAFKA_CONTROLLER_LISTENER_NAMES=CONTROLLER -e KAFKA_INTER_BROKER_LISTENER_NAME=INTERNAL \
  -e KAFKA_LISTENER_SECURITY_PROTOCOL_MAP=CONTROLLER:PLAINTEXT,INTERNAL:PLAINTEXT,SASL_PLAINTEXT:SASL_PLAINTEXT \
  -e KAFKA_CONTROLLER_QUORUM_VOTERS=1@127.0.0.1:9093 -e KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR=1 \
  -e KAFKA_SASL_ENABLED_MECHANISMS=SCRAM-SHA-256 \
  -e KAFKA_AUTHORIZER_CLASS_NAME=org.apache.kafka.metadata.authorizer.StandardAuthorizer \
  -e "KAFKA_SUPER_USERS=User:ANONYMOUS;User:probe" \
  -e "KAFKA_LISTENER_NAME_SASL__PLAINTEXT_SCRAM___SHA___256_SASL_JAAS_CONFIG=org.apache.kafka.common.security.scram.ScramLoginModule required;" \
  apache/kafka:4.1.0 >/dev/null
docker build -q --target test -t datacore-backend:test "$ROOT/backend" >/dev/null
docker run -d --rm --name "$RUN_ID-pg" --network "$RUN_ID" \
  -e POSTGRES_USER=t -e POSTGRES_DB=t -e POSTGRES_PASSWORD="$PW" postgres:17-alpine >/dev/null
docker run -d --rm --name "$RUN_ID-redis" --network "$RUN_ID" redis:8-alpine \
  redis-server --save '' --appendonly no >/dev/null
timeout 60 sh -c "until docker exec $RUN_ID-pg pg_isready -U t -d t -h 127.0.0.1 >/dev/null 2>&1; do sleep 1; done"
wait_for() { timeout 120 sh -c "until $2 >/dev/null 2>&1; do sleep 2; done" || { echo "$1 didn't start"; exit 1; }; }
wait_for pg14 "docker exec $RUN_ID-pg14 pg_isready -U probe -h 127.0.0.1"
wait_for pg17 "docker exec $RUN_ID-pg17 pg_isready -U probe -h 127.0.0.1"
wait_for clickhouse "docker exec $RUN_ID-ch clickhouse-client --user probe --password $TPW -q 'SELECT 1'"
wait_for redpanda "docker exec $RUN_ID-redpanda rpk cluster health --exit-when-healthy"
wait_for kafka "docker exec $RUN_ID-kafka /opt/kafka/bin/kafka-broker-api-versions.sh --bootstrap-server localhost:9092"
wait_for kafka-sasl "docker exec $RUN_ID-kafka-sasl /opt/kafka/bin/kafka-broker-api-versions.sh --bootstrap-server 127.0.0.1:9094"
docker exec "$RUN_ID-kafka-sasl" /opt/kafka/bin/kafka-configs.sh --bootstrap-server 127.0.0.1:9094 \
  --alter --add-config "SCRAM-SHA-256=[password=$TPW]" --entity-type users --entity-name probe >/dev/null
URL="postgresql+psycopg://t:$PW@$RUN_ID-pg:5432/t"
RURL="redis://$RUN_ID-redis:6379/0"
docker run --rm --network "$RUN_ID" -e DATACORE_DATABASE_URL="$URL" -e TEST_DATABASE_URL="$URL" \
  -e DATACORE_REDIS_URL="$RURL" -e TEST_REDIS_URL="$RURL" \
  -e TEST_TARGET_PREFIX="$RUN_ID" -e TEST_TARGET_PASSWORD="$TPW" \
  -e DATACORE_SECRET_KEY="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')" \
  -e DATACORE_DATA_KEY="$(head -c 48 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')" \
  datacore-backend:test sh -ec '
    ruff check .
    ruff format --check .
    mypy
    alembic upgrade head
    alembic check
    pytest -q -rs'

if [[ $BACKEND_ONLY -eq 1 ]]; then printf '\n\033[1;32mBackend checks passed.\033[0m\n'; exit 0; fi

step "2/5 Frontend: type-check, build, lint (Node 22)"
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -e COREPACK_HOME=/tmp/corepack \
  -e COREPACK_ENABLE_DOWNLOAD_PROMPT=0 -e npm_config_store_dir=/tmp/pnpm-store \
  -v "$ROOT/frontend":/w -w /w node:22-alpine sh -ec '
    mkdir -p /tmp/bin && corepack enable --install-directory /tmp/bin && export PATH=/tmp/bin:$PATH
    pnpm install --frozen-lockfile --silent && pnpm build && pnpm lint'

step "3/5 Stack acceptance (docker compose)"
"$ROOT/deployment/scripts/dev-init-env.sh"
"${COMPOSE[@]}" up -d --build --wait --wait-timeout 180
"${COMPOSE[@]}" ps --format 'table {{.Service}}\t{{.Status}}'
body="$(curl -fsS $WEB/api/health/ready)"
[[ "$body" == '{"status":"ok","checks":{"database":"ok","redis":"ok"}}' ]] \
  || { echo "readiness failed: $body"; exit 1; }
echo "readiness via proxy: ok"
[[ "$(curl -s -o /dev/null -w '%{http_code}' $WEB/environments)" == 200 ]] \
  || { echo "SPA route failed"; exit 1; }
echo "SPA routing: ok"
# Security headers on every kind of response: the app page, a static asset, the API (KI-152).
asset="$(curl -fsS $WEB/ | grep -oE '/assets/[^"]+\.js' | head -1)"
for path in /environments "$asset" /api/health/live; do
  h="$(curl -sSI "$WEB$path" | tr -d '\r')"
  for name in X-Content-Type-Options X-Frame-Options Referrer-Policy Permissions-Policy Content-Security-Policy; do
    printf '%s' "$h" | grep -qi "^$name:" || { echo "headers: $name missing on $path"; exit 1; }
  done
done
csp="$(curl -sSI "$WEB/" | tr -d '\r' | grep -i '^Content-Security-Policy:')"
printf '%s' "$csp" | grep -q "frame-src " || { echo "headers: CSP has no frame-src (D-149)"; exit 1; }
printf '%s' "$csp" | grep -q "frame-ancestors 'none'" || { echo "headers: CSP lost frame-ancestors"; exit 1; }
echo "security headers: on pages, assets and API responses; frames limited by frame-src"
read -r ok_id deny_id < <("${COMPOSE[@]}" exec -T api python - <<'PY2'
import uuid
from app.workers.tasks import ping
ok = ping.delay({"job_id": str(uuid.uuid4()), "actor_id": None, "actor_kind": "system"})
deny = ping.delay({"job_id": str(uuid.uuid4()), "actor_id": str(uuid.uuid4()), "actor_kind": "employee"})
print(ok.id, deny.id)
PY2
)
timeout 30 sh -c "until ${COMPOSE[*]} logs worker 2>&1 | grep -q '$deny_id\] raised unexpected: PermissionError'; do sleep 1; done" \
  || { echo "worker: employee job was not refused"; exit 1; }
"${COMPOSE[@]}" logs worker 2>&1 | grep -q "$ok_id\] succeeded" \
  || { echo "worker: system job did not succeed"; exit 1; }
echo "worker E2E: system job ran; employee actor refused"

# Auth E2E through the nginx proxy: CLI-created employee, login, CSRF-protected logout.
E2E_EMAIL="e2e-$RUN_ID@example.com"
E2E_PW="e2e $(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9') pass"
printf '%s\n' "$E2E_PW" | "${COMPOSE[@]}" exec -T api python -m app.cli create-employee \
  --email "$E2E_EMAIL" --name "E2E User" --role admin >/dev/null
hdrs="$(mktemp)"
login_body="$(curl -fsS -D "$hdrs" -H 'content-type: application/json' \
  -d "{\"email\":\"$E2E_EMAIL\",\"password\":\"$E2E_PW\"}" $WEB/api/auth/login)"
cookie="$(grep -i '^set-cookie:' "$hdrs" | sed -E 's/^[Ss]et-[Cc]ookie: ([^;]+);.*/\1/' | tr -d '\r')"
grep -i '^set-cookie:' "$hdrs" | grep -q 'HttpOnly' || { echo "auth: cookie not HttpOnly"; exit 1; }
rm -f "$hdrs"
csrf="$(printf '%s' "$login_body" | sed -E 's/.*"csrf_token":"([0-9a-f]{64})".*/\1/')"
code() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
[[ "$(code -H "cookie: $cookie" $WEB/api/auth/me)" == 200 ]] || { echo "auth: /me failed"; exit 1; }
# MFA policy: a password-only session can't reach protected routes until a factor is enrolled.
[[ "$(code -H "cookie: $cookie" $WEB/api/auth/mfa/passkeys)" == 403 ]] \
  || { echo "mfa: password-only session reached a protected route"; exit 1; }
secret="$(curl -fsS -X POST -H "cookie: $cookie" -H "x-csrf-token: $csrf" \
  $WEB/api/auth/mfa/totp/setup | sed -E 's/.*"secret":"([A-Z2-7]+)".*/\1/')"
otp="$(printf '%s' "$secret" | "${COMPOSE[@]}" exec -T api python -c \
  'import sys; from app.auth import totp; s=sys.stdin.read().strip(); print(totp.code_at(s, totp.current_step()))')"
hdrs="$(mktemp)"
enrolled="$(curl -fsS -D "$hdrs" -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' \
  -d "{\"code\":\"$otp\"}" $WEB/api/auth/mfa/totp/confirm)"
old_cookie="$cookie"
cookie="$(grep -i '^set-cookie:' "$hdrs" | sed -E 's/^[Ss]et-[Cc]ookie: ([^;]+);.*/\1/' | tr -d '\r')"
rm -f "$hdrs"
csrf="$(printf '%s' "$enrolled" | sed -E 's/.*"csrf_token":"([0-9a-f]{64})".*/\1/')"
printf '%s' "$enrolled" | grep -q '"recovery_codes":\["' || { echo "mfa: no recovery codes issued"; exit 1; }
[[ "$(code -H "cookie: $cookie" $WEB/api/auth/mfa/passkeys)" == 200 ]] \
  || { echo "mfa: enrolled session refused"; exit 1; }
[[ "$(code -H "cookie: $old_cookie" $WEB/api/auth/me)" == 401 ]] \
  || { echo "mfa: pre-MFA session token still valid"; exit 1; }
echo "mfa E2E: enrolment enforced, TOTP enrolled, session rotated, recovery codes issued"
# RBAC + invitations: the admin invites someone; the email lands in Mailpit, and the API
# response carries no link (it was delivered, so nobody else sees the token).
[[ "$(code -H "cookie: $cookie" $WEB/api/employees)" == 200 ]] \
  || { echo "rbac: admin can't list employees"; exit 1; }
INVITEE="invitee-$RUN_ID@example.com"
inv="$(curl -fsS -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' \
  -d "{\"email\":\"$INVITEE\",\"display_name\":\"Invitee\",\"role\":\"viewer\"}" \
  $WEB/api/employees)"
printf '%s' "$inv" | grep -q '"delivered":true,"link":null' || { echo "invite: not delivered by mail: $inv"; exit 1; }
timeout 15 sh -c "until curl -fsS '$MAIL/api/v1/search?query=to:$INVITEE' | grep -q '\"messages_count\":1'; do sleep 1; done" \
  || { echo "invite: email not received by Mailpit"; exit 1; }
echo "rbac E2E: admin listed employees, invitation emailed via SMTP (Mailpit)"
# Environments: an environment (with its secret location), cluster and endpoint can be
# added through nginx, and no secret value is ever part of the payload. It is deleted again
# at the end of these checks (D-135).
post() { curl -fsS -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' -d "$2" "$WEB/api$1"; }
env_id="$(post /environments "{\"name\":\"E2E $RUN_ID\",\"secret_scope\":{\"project\":\"datacore\",\"environment\":\"dev\",\"path\":\"/\"}}" | sed -E 's/^\{"id":"([^"]+)".*/\1/')"
cl_id="$(post "/environments/$env_id/clusters" '{"name":"pg","engine":"postgresql"}' \
  | grep -o '"clusters":\[{"id":"[^"]*"' | sed -E 's/.*"id":"([^"]+)"/\1/')"
ep_json="$(post "/clusters/$cl_id/endpoints" '{"name":"primary","host":"db.example.internal","port":5432,"secret_ref":{"project":"datacore","environment":"dev","path":"/pg","key":"PASSWORD"}}')"
printf '%s' "$ep_json" | grep -q '"health_status":"unknown"' || { echo "env: endpoint not created"; exit 1; }
ep_id="$(printf '%s' "$ep_json" | grep -o '"endpoints":\[{"id":"[^"]*"' | sed -E 's/.*"id":"([^"]+)"/\1/')"
echo "environments E2E: environment, cluster and endpoint added"
# Connection test through the real worker: the dev allowlist is empty, so the worker must
# refuse to connect and record why (D-042), and the API process never connects itself.
job_id="$(post "/endpoints/$ep_id/test" '' | sed -E 's/^\{"id":"([^"]+)".*/\1/')"
timeout 30 sh -c "until curl -fsS -H 'cookie: $cookie' $WEB/api/jobs/$job_id | grep -q '\"state\":\"succeeded\"'; do sleep 1; done" \
  || { echo "connectivity: test job did not finish"; exit 1; }
curl -fsS -H "cookie: $cookie" "$WEB/api/environments/$env_id" \
  | grep -q '"health_status":"unhealthy","health_detail":"No networks are allowed' \
  || { echo "connectivity: allowlist refusal not recorded"; exit 1; }
"${COMPOSE[@]}" ps --status running --services | grep -qx scheduler || { echo "scheduler not running"; exit 1; }
echo "connectivity E2E: worker ran the test, refused the non-allowlisted host; scheduler running"
# PostgreSQL explorer: the API hands the read to a worker on the interactive queue and waits
# for the reply (D-052). The worker answers with the allowlist refusal, so the round trip works.
pg="$(curl -sS -w '\n%{http_code}' -H "cookie: $cookie" "$WEB/api/endpoints/$ep_id/postgres/databases")"
printf '%s' "$pg" | tail -1 | grep -qx 502 && printf '%s' "$pg" | grep -q 'No networks are allowed' \
  || { echo "postgres: worker round trip failed: $pg"; exit 1; }
curl -fsS -H "cookie: $cookie" $WEB/api/postgres/endpoints | grep -q "\"id\":\"$ep_id\"" \
  || { echo "postgres: endpoint not listed"; exit 1; }
echo "postgres E2E: explorer read went API -> interactive queue -> worker -> reply"
# Changes: without a management login the API refuses role changes outright; a query cancel
# (no management login needed) reaches the worker, which refuses the non-allowlisted host.
chg() { curl -sS -w '\n%{http_code}' -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' -d "$2" "$WEB/api/endpoints/$ep_id/postgres/changes/$1"; }
r="$(chg create_user '{"params":{"name":"e2e_user"}}')"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'no management login' \
  || { echo "postgres: change without management login not refused: $r"; exit 1; }
r="$(chg cancel_query '{"params":{"pid":12345}}')"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'No networks are allowed' \
  || { echo "postgres: change round trip failed: $r"; exit 1; }
echo "postgres E2E: changes refused without a management login; cancel went through the worker"
# ClickHouse explorer: same worker round trip on the interactive queue.
ch_cl="$(post "/environments/$env_id/clusters" '{"name":"ch","engine":"clickhouse"}' \
  | grep -o '"id":"[^"]*","environment_id":"[^"]*","name":"ch"' | sed -E 's/^"id":"([^"]+)".*/\1/')"
ch_ep="$(post "/clusters/$ch_cl/endpoints" '{"name":"primary","host":"ch.example.internal","port":8123}' \
  | grep -o '"id":"[^"]*","cluster_id":"'"$ch_cl"'"' | sed -E 's/^"id":"([^"]+)".*/\1/')"
r="$(curl -sS -w '\n%{http_code}' -H "cookie: $cookie" "$WEB/api/endpoints/$ch_ep/clickhouse/databases")"
printf '%s' "$r" | tail -1 | grep -qx 502 && printf '%s' "$r" | grep -q 'No networks are allowed' \
  || { echo "clickhouse: worker round trip failed (cluster=$ch_cl endpoint=$ch_ep): $r"; exit 1; }
echo "clickhouse E2E: explorer read went API -> interactive queue -> worker -> reply"
chch() { curl -sS -w '\n%{http_code}' -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' -d "$2" "$WEB/api/endpoints/$ch_ep/clickhouse/changes/$1"; }
r="$(chch create_user '{"params":{"name":"e2e_user"}}')"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'no management login' \
  || { echo "clickhouse: change without management login not refused: $r"; exit 1; }
r="$(chch cancel_query '{"params":{"query_id":"e2e-query"}}')"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'No networks are allowed' \
  || { echo "clickhouse: change round trip failed: $r"; exit 1; }
echo "clickhouse E2E: changes refused without a management login; cancel went through the worker"
rd_cl="$(post "/environments/$env_id/clusters" '{"name":"rd","engine":"redis"}' \
  | grep -o '"id":"[^"]*","environment_id":"[^"]*","name":"rd"' | sed -E 's/^"id":"([^"]+)".*/\1/')"
rd_ep="$(post "/clusters/$rd_cl/endpoints" '{"name":"primary","host":"redis.example.internal","port":6379}' \
  | grep -o '"id":"[^"]*","cluster_id":"'"$rd_cl"'"' | sed -E 's/^"id":"([^"]+)".*/\1/')"
r="$(curl -sS -w '\n%{http_code}' -H "cookie: $cookie" "$WEB/api/endpoints/$rd_ep/redis/keys?match=user:*")"
printf '%s' "$r" | tail -1 | grep -qx 502 && printf '%s' "$r" | grep -q 'No networks are allowed' \
  || { echo "redis: worker round trip failed (cluster=$rd_cl endpoint=$rd_ep): $r"; exit 1; }
echo "redis E2E: key scan went API -> interactive queue -> worker -> reply"
rdch() { curl -sS -w '\n%{http_code}' -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' -d "$2" "$WEB/api/endpoints/$rd_ep/redis/changes/$1"; }
r="$(rdch delete_key '{"params":{"key":"e2e:key"}}')"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'no management login' \
  || { echo "redis: change without management login not refused: $r"; exit 1; }
r="$(rdch client_kill '{"params":{"client_id":1}}')"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'No networks are allowed' \
  || { echo "redis: change round trip failed: $r"; exit 1; }
echo "redis E2E: changes refused without a management login; client kill went through the worker"
kf_cl="$(post "/environments/$env_id/clusters" '{"name":"kf","engine":"redpanda"}' \
  | grep -o '"id":"[^"]*","environment_id":"[^"]*","name":"kf"' | sed -E 's/^"id":"([^"]+)".*/\1/')"
kf_ep="$(post "/clusters/$kf_cl/endpoints" '{"name":"primary","host":"redpanda.example.internal","port":9092}' \
  | grep -o '"id":"[^"]*","cluster_id":"'"$kf_cl"'"' | sed -E 's/^"id":"([^"]+)".*/\1/')"
r="$(curl -sS -w '\n%{http_code}' -H "cookie: $cookie" "$WEB/api/endpoints/$kf_ep/kafka/topics")"
printf '%s' "$r" | tail -1 | grep -qx 502 && printf '%s' "$r" | grep -q 'No networks are allowed' \
  || { echo "kafka: worker round trip failed (cluster=$kf_cl endpoint=$kf_ep): $r"; exit 1; }
echo "kafka E2E: topic list went API -> interactive queue -> worker -> reply"
kfch() { curl -sS -w '\n%{http_code}' -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' -d "$2" "$WEB/api/endpoints/$kf_ep/kafka/changes/$1"; }
r="$(kfch create_topic '{"params":{"topic":"e2e.t","partitions":1,"replication_factor":1}}')"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q "hasn't allowed changes" \
  || { echo "kafka: change without permission to change not refused: $r"; exit 1; }
r="$(curl -sS -w '\n%{http_code}' -X PATCH -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' \
  -d '{"changes_allowed":true}' "$WEB/api/endpoints/$kf_ep")"
printf '%s' "$r" | tail -1 | grep -qx 200 || { echo "kafka: allowing changes failed: $r"; exit 1; }
r="$(kfch create_topic '{"params":{"topic":"e2e.t","partitions":1,"replication_factor":1}}')"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'No networks are allowed' \
  || { echo "kafka: change round trip failed: $r"; exit 1; }
echo "kafka E2E: changes refused until an Admin allowed them; create topic then went through the worker"
# SQL workspace: queries go to the worker-sql service on the `sql` queue (D-071), which
# refuses the non-allowlisted host; the query is recorded in the caller's history.
"${COMPOSE[@]}" ps --status running --services | grep -qx worker-sql || { echo "worker-sql not running"; exit 1; }
r="$(curl -sS -w '\n%{http_code}' -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' \
  -d '{"endpoint_id":"'"$ep_id"'","sql":"SELECT 1"}' $WEB/api/sql/queries)"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'No networks are allowed' \
  || { echo "sql: worker round trip failed: $r"; exit 1; }
curl -fsS -H "cookie: $cookie" "$WEB/api/sql/history?endpoint_id=$ep_id" | grep -q '"state":"failed"' \
  || { echo "sql: query not in history"; exit 1; }
"${COMPOSE[@]}" logs worker-sql 2>&1 | grep -q 'datacore.sql.query' || { echo "sql: query did not run on worker-sql"; exit 1; }
echo "sql E2E: query went API -> sql queue -> worker-sql -> reply; recorded in history"
r="$(curl -sS -w '\n%{http_code}' -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' \
  -d '{"endpoint_id":"'"$ep_id"'","sql":"DELETE FROM t"}' $WEB/api/sql/write/preview)"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'no management login' \
  || { echo "sql: write preview without a management login not refused: $r"; exit 1; }
r="$(curl -sS -w '\n%{http_code}' -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' \
  -d '{"endpoint_id":"'"$ep_id"'","sql":"DELETE FROM t","mode":"write","confirm":"DELETE"}' $WEB/api/sql/queries)"
printf '%s' "$r" | tail -1 | grep -qx 400 || { echo "sql: unpreviewed write not refused: $r"; exit 1; }
echo "sql E2E: writes refused without a management login or a preview"
# Data transfers (D-075): the worker-transfer service is up; a preview between two endpoints
# goes API -> interactive queue -> worker, which refuses the non-allowlisted hosts; a start
# without a preview token is refused.
"${COMPOSE[@]}" ps --status running --services | grep -qx worker-transfer || { echo "worker-transfer not running"; exit 1; }
"${COMPOSE[@]}" logs worker-transfer 2>&1 | grep -q 'datacore.transfer.run' || { echo "transfer: run task not registered on worker-transfer"; exit 1; }
dst_json="$(post "/clusters/$cl_id/endpoints" '{"name":"copy","host":"db2.example.internal","port":5432,"secret_ref":{"project":"datacore","environment":"dev","path":"/pg","key":"PASSWORD"},"manage_username":"writer","manage_secret_ref":{"project":"datacore","environment":"dev","path":"/pg","key":"PASSWORD"}}')"
dst_id="$(printf '%s' "$dst_json" | "${COMPOSE[@]}" exec -T api python -c 'import json,sys; d=json.load(sys.stdin); print(next(e["id"] for c in d["clusters"] for e in c["endpoints"] if e["name"]=="copy"))')"
tplan='{"source_endpoint_id":"'"$ep_id"'","target_endpoint_id":"'"$dst_id"'","tables":[{"name":"t"}]}'
r="$(curl -sS -w '\n%{http_code}' -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' \
  -d "$tplan" $WEB/api/transfers/preview)"
printf '%s' "$r" | tail -1 | grep -qx 400 && printf '%s' "$r" | grep -q 'No networks are allowed' \
  || { echo "transfer: preview round trip failed: $r"; exit 1; }
r="$(curl -sS -w '\n%{http_code}' -H "cookie: $cookie" -H "x-csrf-token: $csrf" -H 'content-type: application/json' \
  -d '{"plan":'"$tplan"',"plan_token":"1.x"}' $WEB/api/transfers)"
printf '%s' "$r" | tail -1 | grep -qx 400 || { echo "transfer: start without a preview not refused: $r"; exit 1; }
echo "transfer E2E: preview went through the worker; start refused without a preview token"
post "/environments/$env_id/delete" "{\"confirm\":\"E2E $RUN_ID\"}" | grep -q '"deleted":true' \
  || { echo "env: delete failed"; exit 1; }
[[ "$(code -H "cookie: $cookie" "$WEB/api/environments/$env_id")" == 404 ]] \
  || { echo "env: deleted environment still there"; exit 1; }
echo "environments E2E: the test environment and everything in it deleted"
[[ "$(code -X POST -H "cookie: $cookie" $WEB/api/auth/logout)" == 403 ]] \
  || { echo "auth: logout without CSRF was not rejected"; exit 1; }
[[ "$(code -X POST -H "cookie: $cookie" -H "x-csrf-token: $csrf" $WEB/api/auth/logout)" == 204 ]] \
  || { echo "auth: logout failed"; exit 1; }
[[ "$(code -H "cookie: $cookie" $WEB/api/auth/me)" == 401 ]] \
  || { echo "auth: revoked session still valid"; exit 1; }
[[ "$(code -H 'content-type: application/json' -d "{\"email\":\"$E2E_EMAIL\",\"password\":\"wrong password here\"}" \
  $WEB/api/auth/login)" == 401 ]] || { echo "auth: bad password accepted"; exit 1; }
echo "auth E2E: login, CSRF enforcement, logout, revoked-session refusal"
if "${COMPOSE[@]}" logs api worker migrate 2>&1 \
  | grep -qiE 'postgresql(\+psycopg)?://[^:]+:[A-Za-z0-9]{8,}@|redis://[^:]*:[A-Za-z0-9]{8,}@'; then
  echo "secret found in container logs"; exit 1
fi
if "${COMPOSE[@]}" logs api worker 2>&1 | grep -qF -e "$E2E_PW" -e "$secret"; then
  echo "test password or TOTP secret found in container logs"; exit 1
fi
echo "log secret check: ok"

step "4/5 Production stack smoke test (compose.prod.yaml, stand-in Infisical and PostgreSQL)"
"$ROOT/deployment/scripts/prod-smoke.sh"

if [[ $SCAN -eq 1 ]]; then
  step "5/5 Security scans"
  "$ROOT/deployment/scripts/scan.sh"
else
  step "5/5 Security scans skipped (--no-scan)"
fi

printf '\n\033[1;32mAll checks passed.\033[0m\n'
