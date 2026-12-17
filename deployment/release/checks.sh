# DataCore release checks (Phase 14e). Sourced by deployment/scripts/prod-smoke.sh when
# SMOKE_EXTRA points here (deployment/scripts/release-check.sh does that), after every smoke
# check passed, against the running production stack. Uses the smoke script's check(),
# step(), rnd(), CURL, URL, P, TMP and passwords. Adds:
#   - black-box security checks over HTTPS through Traefik (TLS, headers, cookies, default
#     deny for every GET route, CSRF, cross-site, error bodies, body size, rate limits, and a
#     Viewer without scope reaching nothing)
#   - a k6 load test straight at the web proxy (deployment/release/loadtest.js)
#   - OWASP ZAP: baseline scan through Traefik, API scan of every route at the web proxy
# Reports land in $RELEASE_REPORTS (default deployment/release/reports, gitignored).
K6_IMAGE="grafana/k6:1.4.2@sha256:3656673de3f30424e8ebcfa46acd9558d83b6a43612d0f668ffeac953950c6c7"
ZAP_IMAGE="zaproxy/zap-stable@sha256:d0fa70b1d435b883ed66ab97f8b50a5406dc75e9fbaeef80a8884293c8f9437c"
REPORTS="${RELEASE_REPORTS:-$ROOT/deployment/release/reports}"
mkdir -p "$REPORTS" "$TMP/zap"
chmod 0777 "$TMP/zap"   # ZAP runs as its own user and writes its reports here
ORIGIN="https://$DOMAIN"
NET="${P}_proxy"
inapi() { docker exec -i "$P-api-1" python -m app.core.bootstrap --inherit -- "$@"; }
hcode() { "${CURL[@]}" -o /dev/null -w '%{http_code}' "$@"; }
cookie_of() { grep -i '^set-cookie:' "$1" | head -1 | sed -E 's/^[Ss]et-[Cc]ookie: ([^;]+);.*/\1/' | tr -d '\r'; }
csrf_of() { sed -E 's/.*"csrf_token":"([0-9a-f]{64})".*/\1/' <<<"$1"; }

# Signs in and enrols TOTP (mandatory MFA); sets SESSION and CSRF.
signin() {
  local email="$1" pw="$2" h body secret otp
  h="$TMP/h.$$"
  body="$("${CURL[@]}" -fsS -D "$h" -H 'content-type: application/json' -H "origin: $ORIGIN" \
    -d "{\"email\":\"$email\",\"password\":\"$pw\"}" "$URL/api/auth/login")"
  SESSION="$(cookie_of "$h")"; CSRF="$(csrf_of "$body")"
  secret="$("${CURL[@]}" -fsS -X POST -H "cookie: $SESSION" -H "x-csrf-token: $CSRF" -H "origin: $ORIGIN" \
    "$URL/api/auth/mfa/totp/setup" | sed -E 's/.*"secret":"([A-Z2-7]+)".*/\1/')"
  otp="$(printf '%s' "$secret" | inapi python -c \
    'import sys; from app.auth import totp; s=sys.stdin.read().strip(); print(totp.code_at(s, totp.current_step()))')"
  body="$("${CURL[@]}" -fsS -D "$h" -H "cookie: $SESSION" -H "x-csrf-token: $CSRF" -H "origin: $ORIGIN" \
    -H 'content-type: application/json' -d "{\"code\":\"$otp\"}" "$URL/api/auth/mfa/totp/confirm")"
  SESSION="$(cookie_of "$h")"; CSRF="$(csrf_of "$body")"; rm -f "$h"
}
post() { "${CURL[@]}" -fsS -H "cookie: $SESSION" -H "x-csrf-token: $CSRF" -H "origin: $ORIGIN" \
  -H 'content-type: application/json' -d "$2" "$URL/api$1"; }

step "Release checks (14e): security"
ADMIN_EMAIL="rc-admin@smoke.test" ADMIN_PW="rc $(rnd 24) pass"
VIEWER_EMAIL="rc-viewer@smoke.test" VIEWER_PW="rc $(rnd 24) pass"
printf '%s\n' "$ADMIN_PW" | inapi python -m app.cli create-employee --email "$ADMIN_EMAIL" --name "RC Admin" --role admin >/dev/null
# No role from the CLI (that would be organization-wide); the admin scopes it below.
printf '%s\n' "$VIEWER_PW" | inapi python -m app.cli create-employee --email "$VIEWER_EMAIL" --name "RC Viewer" >/dev/null

tls() { docker run --rm --network host alpine:3 sh -c "apk add -q --no-cache openssl >/dev/null 2>&1 && \
  openssl s_client -connect 127.0.0.1:$PORT -servername $DOMAIN $1 </dev/null >/dev/null 2>&1"; }
check "TLS 1.2 and 1.3 accepted" "tls -tls1_2 && tls -tls1_3"
check "TLS 1.0 and 1.1 refused" "! tls -tls1 && ! tls -tls1_1"

"${CURL[@]}" -sS -D "$TMP/root.h" -o /dev/null "$URL/"
hdr() { grep -qi "^$1" "$TMP/root.h"; }
check "security headers (HSTS, CSP, frame, nosniff, referrer)" \
  "hdr 'strict-transport-security: max-age=31536000' && hdr 'content-security-policy: default-src .self.' && hdr 'x-frame-options: DENY' && hdr 'x-content-type-options: nosniff' && hdr 'referrer-policy: no-referrer'"
check "no server version disclosed" "! grep -qiE '^server: .*[0-9]' '$TMP/root.h' && ! grep -qi '^x-powered-by' '$TMP/root.h'"
check "API docs and OpenAPI not served in production" "[[ \$(hcode $URL/api/docs) != 200 && \$(hcode $URL/api/openapi.json) != 200 ]]"

"${CURL[@]}" -sS -D "$TMP/login.h" -o "$TMP/login.b" -H 'content-type: application/json' -H "origin: $ORIGIN" \
  -d "{\"email\":\"$ADMIN_EMAIL\",\"password\":\"$ADMIN_PW\"}" "$URL/api/auth/login"
check "session cookie is Secure, HttpOnly and SameSite" \
  "grep -i '^set-cookie:' '$TMP/login.h' | grep -i secure | grep -i httponly | grep -qiE 'samesite=(strict|lax)'"

# Every GET route of the API, without a session: only health may answer 2xx.
inapi python -c 'import json; from app.main import create_app; print(json.dumps(sorted(p for p, ops in create_app().openapi()["paths"].items() if "get" in ops)))' \
  | tr -d '[]" ' | tr ',' '\n' >"$TMP/get-routes"
open_routes=""
while read -r route; do
  [[ -z "$route" ]] && continue
  path="$(sed -E 's/\{[a-z_]+\}/00000000-0000-4000-8000-000000000000/g' <<<"$route")"
  c="$(hcode "$URL$path")"
  # Public by design: health checks, and whether first-run setup is open (D-113).
  if [[ "$c" == 2* && "$route" != /api/health/* && "$route" != /api/setup/status ]]; then
    open_routes+=" $route=$c"
  fi
done <"$TMP/get-routes"
check "setup is closed once an admin exists" "[[ \$(\"\${CURL[@]}\" -s $URL/api/setup/status) == '{\"required\":false}' ]]"
check "the setup endpoint refuses a new admin once closed" "[[ \$(\"\${CURL[@]}\" -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -H 'Sec-Fetch-Site: same-origin' -d '{\"code\":\"AAAAA-BBBBB-CCCCC-DDDDD\",\"email\":\"x@example.com\",\"display_name\":\"X\",\"password\":\"correct horse battery staple\"}' $URL/api/setup) == 409 ]]"
check "default deny: no GET route answers without a session ($(wc -l <"$TMP/get-routes") routes)" "[[ -z '$open_routes' ]] || { echo '   open:$open_routes'; false; }"

signin "$ADMIN_EMAIL" "$ADMIN_PW"
ADMIN_SESSION="$SESSION" ADMIN_CSRF="$CSRF"
check "CSRF: a write without the token is refused" "[[ \$(hcode -X POST -H 'cookie: $SESSION' -H 'origin: $ORIGIN' $URL/api/auth/logout) == 403 ]]"
xlogin() { hcode -H 'content-type: application/json' "$@" -d "{\"email\":\"$ADMIN_EMAIL\",\"password\":\"x\"}" "$URL/api/auth/login"; }
check "cross-site login is refused (Fetch Metadata, and Origin for older browsers)" \
  "[[ \$(xlogin -H 'sec-fetch-site: cross-site') == 403 && \$(xlogin -H 'origin: https://evil.example') == 403 ]]"
"${CURL[@]}" -sS -o "$TMP/err.b" -H 'content-type: application/json' -H "origin: $ORIGIN" -d '{"email":' "$URL/api/auth/login"
check "malformed input gets a plain error, no stack trace" "! grep -qE 'Traceback|File \"/|sqlalchemy|psycopg' '$TMP/err.b'"
head -c 2097152 /dev/zero | tr '\0' 'a' >"$TMP/big.b"
check "request bodies over 1 MB are refused" "[[ \$(hcode -H 'content-type: application/json' -H 'origin: $ORIGIN' --data-binary @'$TMP/big.b' $URL/api/auth/login) == 413 ]]"

ENV_ID="$(post /environments '{"name":"RC load"}' | sed -E 's/^\{"id":"([^"]+)".*/\1/')"
CL_ID="$(post "/environments/$ENV_ID/clusters" '{"name":"pg","engine":"postgresql"}' | grep -o '"clusters":\[{"id":"[^"]*"' | sed -E 's/.*"id":"([^"]+)"/\1/')"
EP_ID="$(post "/clusters/$CL_ID/endpoints" '{"name":"primary","host":"db.example.internal","port":5432,"secret_ref":{"project":"datacore","environment":"prod","path":"/pg","key":"PASSWORD"}}' \
  | grep -o '"endpoints":\[{"id":"[^"]*"' | sed -E 's/.*"id":"([^"]+)"/\1/')"
check "admin created an environment, cluster and endpoint" "[[ -n '$ENV_ID' && -n '$CL_ID' && -n '$EP_ID' ]]"

# Pick an id out of a JSON list (or {"items": [...]}) by one field, with the API image's Python.
pick() { inapi python -c 'import json,sys; d=json.load(sys.stdin); d=d.get("items", d) if isinstance(d, dict) else d; print(next(x["id"] for x in d if x.get(sys.argv[1]) == sys.argv[2]))' "$1" "$2"; }
STAGING_ID="$("${CURL[@]}" -fsS -H "cookie: $SESSION" "$URL/api/environments" | pick slug staging)"
VIEWER_ID="$("${CURL[@]}" -fsS -H "cookie: $SESSION" "$URL/api/employees" | pick email "$VIEWER_EMAIL")"
post "/employees/$VIEWER_ID/grants" "{\"role\":\"viewer\",\"scope\":{\"level\":\"environment\",\"id\":\"$STAGING_ID\"}}" >/dev/null
check "admin granted Viewer on staging only" "[[ -n '$STAGING_ID' && -n '$VIEWER_ID' ]]"
signin "$VIEWER_EMAIL" "$VIEWER_PW"
check "Viewer sees staging, its own scope" "[[ \$(hcode -H 'cookie: $SESSION' $URL/api/environments/$STAGING_ID) == 200 ]]"
check "Viewer scoped to staging can't read another environment (no IDOR)" "[[ \$(hcode -H 'cookie: $SESSION' $URL/api/environments/$ENV_ID) =~ ^(403|404)$ ]]"
check "Viewer's environment list leaves the other environment out" "! \"\${CURL[@]}\" -sS -H 'cookie: $SESSION' $URL/api/environments | grep -q '$ENV_ID'"
check "Viewer can't create an environment" "[[ \$(hcode -H 'cookie: $SESSION' -H 'x-csrf-token: $CSRF' -H 'origin: $ORIGIN' -H 'content-type: application/json' -d '{\"name\":\"nope\"}' $URL/api/environments) == 403 ]]"
check "Viewer can't start a connection test" "[[ \$(hcode -X POST -H 'cookie: $SESSION' -H 'x-csrf-token: $CSRF' -H 'origin: $ORIGIN' $URL/api/endpoints/$EP_ID/test) =~ ^(403|404)$ ]]"

for _ in 1 2 3 4 5 6; do
  last="$(hcode -H 'content-type: application/json' -H "origin: $ORIGIN" -d '{"email":"nobody@smoke.test","password":"wrong password 1"}' "$URL/api/auth/login")"
done
check "login is rate limited per account (429 after 5 tries)" "[[ '$last' == 429 ]]"
# Edge limit: 300 requests from one client as fast as possible; some must be refused, and the
# client gets through again a few seconds later.
seq 300 | xargs -P 30 -I{} "${CURL[@]}" -s -o /dev/null -w '%{http_code}\n' "$URL/api/health/live" >"$TMP/flood"
check "Traefik limits one client's request rate ($(grep -c 429 "$TMP/flood") of 300 refused with 429)" "grep -q '^429$' '$TMP/flood' && grep -q '^200$' '$TMP/flood'"
sleep 3
check "the client gets through again after the burst" "[[ \$(hcode $URL/api/health/live) == 200 ]]"

step "Release checks (14e): load (k6, 70 s)"
SESSION="$ADMIN_SESSION" CSRF="$ADMIN_CSRF"
mkdir -p "$TMP/k6" && chmod 0777 "$TMP/k6"   # k6 runs as its own user and writes the summary
cp "$ROOT/deployment/release/loadtest.js" "$TMP/k6/loadtest.js" && chmod 0644 "$TMP/k6/loadtest.js"
# Sample the API's CPU while k6 runs.
( for _ in $(seq 35); do docker stats --no-stream --format '{{.CPUPerc}}' "$P-api-1"; sleep 2; done >"$TMP/k6/cpu" 2>/dev/null ) &
cpu_pid=$!
k6out="$(docker run --rm --network "$NET" -v "$TMP/k6:/w" -w /w \
  -e BASE=http://frontend:8080 -e COOKIE="$SESSION" -e CSRF="$CSRF" -e ORIGIN="$ORIGIN" \
  -e ENV_ID="$ENV_ID" -e EP_ID="$EP_ID" -e OUT=/w/k6-summary.json \
  "$K6_IMAGE" run --quiet --no-color loadtest.js 2>&1; echo "exit=$?")"
wait "$cpu_pid" 2>/dev/null || true
{ echo "$k6out" | grep -E '^typical|^  /api|level=error' | sed 's/^/   /'; } || true
echo "   API CPU (1 CPU limit): max $(tr -d '%' <"$TMP/k6/cpu" | sort -n | tail -1)%"
cp "$TMP/k6/k6-summary.json" "$REPORTS/k6-summary.json" 2>/dev/null || true
check "load test thresholds met (typical p95 < 300 ms, peak p95 < 1 s, < 1% errors, job round trip p95 < 5 s)" "grep -q 'exit=0' <<<'$k6out'"
check "stack healthy after the load" "\"\${CURL[@]}\" -f $URL/api/health/ready >/dev/null"

step "Release checks (14e): OWASP ZAP"
# Baseline (passive, spider) through Traefik as a browser sees it; -I: warnings don't fail.
zb=0
docker run --rm --network host --add-host "$DOMAIN:127.0.0.1" -v "$TMP/zap:/zap/wrk:rw" "$ZAP_IMAGE" \
  zap-baseline.py -t "$URL" -I -m 1 -r baseline.html -J baseline.json >"$TMP/zap/baseline.out" 2>&1 || zb=$?
{ grep -E '^(FAIL-NEW|WARN-NEW|PASS):' "$TMP/zap/baseline.out" | tail -3 | sed 's/^/   /'; } || true
check "ZAP baseline: no failures" "[[ $zb -eq 0 ]] || { grep -E '^FAIL' '$TMP/zap/baseline.out' | head -10; false; }"
# API scan (active) of every route at the web proxy, without a session, from the OpenAPI
# document the API builds; Traefik's limit would only slow it down.
inapi python -c 'import json; from app.main import create_app; d=create_app().openapi(); d["servers"]=[{"url":"http://frontend:8080"}]; print(json.dumps(d))' >"$TMP/zap/openapi.json"
chmod 0644 "$TMP/zap/openapi.json"
za=0
docker run --rm --network "$NET" -v "$TMP/zap:/zap/wrk:rw" "$ZAP_IMAGE" \
  zap-api-scan.py -t /zap/wrk/openapi.json -f openapi -I -r api.html -J api.json >"$TMP/zap/api.out" 2>&1 || za=$?
{ grep -E '^(FAIL-NEW|WARN-NEW|PASS):' "$TMP/zap/api.out" | tail -3 | sed 's/^/   /'; } || true
check "ZAP API scan: no failures" "[[ $za -eq 0 ]] || { grep -E '^FAIL' '$TMP/zap/api.out' | head -10; false; }"
cp "$TMP"/zap/*.html "$TMP"/zap/*.json "$TMP"/zap/*.out "$REPORTS/" 2>/dev/null || true
echo "   reports: $REPORTS"
