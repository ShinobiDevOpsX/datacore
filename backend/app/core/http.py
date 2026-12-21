"""Outgoing HTTP to operator-configured services (Prometheus, Infisical)."""

# Python's default "Python-urllib/x" client name is blocked by some proxies (Cloudflare's
# bot rules answer HTTP 403); DataCore names itself instead of borrowing a browser's.
USER_AGENT = "DataCore (self-hosted database administration)"
