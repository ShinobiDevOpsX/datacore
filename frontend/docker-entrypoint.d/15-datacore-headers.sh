#!/bin/sh
# Renders the security headers (D-149). frame-src allows the origin of DATACORE_GRAFANA_URL
# only, so the Overview can show Grafana panels; unset, no page may be framed. The address
# is reduced to scheme://host[:port] and anything else refuses to start: a value that could
# add CSP directives never reaches the header.
set -eu
out=/tmp/datacore
url="${DATACORE_GRAFANA_URL:-}"
frame="'none'"
if [ -n "$url" ]; then
  origin="$(printf '%s' "$url" | sed -nE 's#^(https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?)(/[A-Za-z0-9._~/-]*)?$#\1#p')"
  if [ -z "$origin" ]; then
    echo "15-datacore-headers: DATACORE_GRAFANA_URL must be an http(s) address without a login, query or fragment" >&2
    exit 1
  fi
  frame="$origin"
fi
mkdir -p "$out"
sed "s#__FRAME_SRC__#$frame#" /etc/nginx/security-headers.conf.template > "$out/security-headers.conf"
echo "15-datacore-headers: frame-src $frame"
