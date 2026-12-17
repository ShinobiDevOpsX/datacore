# DataCore — Production Deployment

_Phase 14a (D-102), 14b (D-104), 14c (D-106: backups and operations are in docs/RUNBOOKS.md), CI/CD (14d) and the release checklist
(14e) extend this guide. Never put addresses, keys or passwords in this file._

## What runs

`deployment/compose.prod.yaml`, on the DataCore host (SSD Nodes):

| Service | Role | Networks |
|---|---|---|
| file-secrets | Writes the secrets Redis and Traefik read from files (Redis password config, Cloudflare token) into memory-only volumes, then idles to keep them | infisical |
| redis | Celery broker and login rate limits; append-only file, `noeviction` | internal |
| migrate | Runs once per start: migrations as the owner, then sets up the limited app role | db, infisical |
| api | FastAPI; no published port | internal, edge, egress (SMTP), db, infisical |
| worker, worker-sql, worker-transfer | Background jobs; only they open connections to managed engines | internal, egress, db, infisical |
| scheduler | Celery beat | internal, db, infisical |
| frontend | nginx: the UI and `/api` proxy; no published port | proxy, edge |
| acme-init | One-off: makes the certificate store writable by Traefik's user (the only root step) | none |
| traefik | TLS (Let's Encrypt via Cloudflare DNS-01) and HSTS; the only published ports, on the NetBird address | proxy, egress |

Not in production: Mailpit, the dev secrets file, a metadata PostgreSQL container (DataCore
uses its own database and role on the shared PostgreSQL 17, D-010).

Every container runs as a non-root user with a read-only filesystem, no capabilities,
`no-new-privileges`, CPU/memory/process limits, health checks, `restart: unless-stopped` and
rotated logs (10 MB × 5). Base images are pinned by digest.

## Before the first start (owner inputs)

1. **Disk:** the DataCore host was at 85% (KI-009). Free space first.
2. **Metadata database:** on the shared PostgreSQL 17, create database `datacore` owned by a
   dedicated login (the "owner"; not a superuser). DataCore creates its limited app role itself.
3. **Docker networks:** note the existing networks of the shared PostgreSQL and of Infisical
   (`docker network ls`, `docker network inspect`). DataCore joins them; it never creates them.
4. **Edge subnet:** check that `DATACORE_EDGE_SUBNET` (default `172.31.240.0/28`) overlaps no
   existing network; change it if it does.
5. **SMTP relay:** host, port, login. Production refuses to start without one (KI-017, KI-024).
6. **Domain:** the DataCore hostname (passkeys and email links are bound to it). In Cloudflare
   DNS, point it at the DataCore host's **NetBird address** (an A record that is not proxied:
   grey cloud). The certificate is issued by DNS-01, so no public port is ever opened.
7. **NetBird address** of the DataCore host: `DATACORE_BIND_ADDRESS`. Traefik publishes 443
   and 80 (redirect) on that address only. Never use `0.0.0.0` or a public IP.
8. **Docker Compose 2.24 or newer** on the host.

## Secrets in Infisical

Create a folder (e.g. `/datacore`) in the chosen project and environment with:

| Secret | Used by | Notes |
|---|---|---|
| `DATACORE_SECRET_KEY` | all but file-secrets | 48+ random characters |
| `DATACORE_DATA_KEY` | all but file-secrets | 48+ random characters, different from the above; encrypts TOTP seeds, keys masking. **Losing it loses 2FA enrolments** |
| `DATACORE_DATABASE_URL` | api, workers, scheduler, migrate | `postgresql+psycopg://datacore_app:<password>@<host>:5432/datacore`; the one place the app role's password is kept |
| `DATACORE_OWNER_DATABASE_URL` | migrate only | the owner login from step 2 |
| `DATACORE_REDIS_URL` | all | `redis://default:<password>@redis:6379/0`; password 24+ letters/digits/`._~-` |
| `DATACORE_SMTP_PASSWORD` | api only | optional |
| `DATACORE_METRICS_TOKEN` | api only | required if metrics are enabled |
| `DATACORE_CLOUDFLARE_DNS_TOKEN` | file-secrets → Traefik (as a file) | Cloudflare API token with **Zone → DNS → Edit on the DataCore zone only** |

Endpoint passwords (managed engines) stay where Phase 3 put them; workers read them at run time.

Create a **Universal Auth machine identity** for DataCore with **read-only** access to that
project/environment (and the folders holding endpoint passwords). Put its client ID in
`production.vars`. Its client secret is the only secret stored on the host:

```bash
sudo install -o 10001 -g 10001 -m 0400 /dev/stdin deployment/secrets/infisical_client_secret
```

(paste the client secret, then Ctrl-D). `deployment/secrets/` is gitignored. Rotate it in
Infisical and replace the file, then restart the stack.

How it works: each container starts `python -m app.core.bootstrap -- <command>`, which logs in
with the identity, reads only the secrets that service lists (`DATACORE_BOOTSTRAP_KEYS` in
the compose file), and replaces itself with the real command holding them. Nothing secret is
in the compose file, `production.vars` or `docker inspect`. A missing secret stops the
container with exit code 78 and names the secret, never its value.

## Settings and start

```bash
cd deployment
cp production.vars.example production.vars   # fill in; no secrets
docker compose --env-file production.vars -f compose.prod.yaml up -d --wait
```

Startup refuses development defaults in production: non-https or localhost public URL or
passkey origins, insecure cookies, no SMTP relay, metrics without a token.

**First admin**, either way (both work only while no account exists):

- *From the web (D-113):* open the site; it shows the setup page. Get a one-time code on the
  server and enter it there with your name, email and password:

  ```bash
  docker compose --env-file production.vars -f compose.prod.yaml exec api \
    python -m app.core.bootstrap --inherit -- python -m app.cli setup-code
  ```

  The code works once and expires after 30 minutes. Once the admin exists, the setup page is
  gone for good; everyone else joins by invitation.

- *From the command line* (the password is prompted, never on the command line):

```bash
docker compose --env-file production.vars -f compose.prod.yaml exec api \
  python -m app.core.bootstrap --inherit -- python -m app.cli create-employee --email <you> --name "<your name>"
```

`--inherit` gives the command the API process's loaded settings; the same applies to every
`app.cli` command in production. The new admin must enrol 2FA at first sign-in.

## TLS and access (14b)

- Traefik listens on `DATACORE_BIND_ADDRESS` only: reachable from NetBird peers, not from the
  internet. It reads routes from `deployment/traefik/dynamic.yaml`; the Docker socket is not
  mounted. TLS 1.2+ with forward-secret ciphers, strict SNI, HSTS (1 year).
- Certificates: Let's Encrypt via Cloudflare DNS-01, stored in the `acme` volume (kept across
  restarts; Let's Encrypt rate-limits re-issues). For a first try set
  `DATACORE_ACME_CA_SERVER` to the staging CA (see `production.vars.example`), then remove it
  and delete the `acme` volume to get a trusted certificate.
- Client addresses: Traefik ignores incoming `X-Forwarded-*` headers and sends the real peer;
  nginx trusts that only from the proxy network (`deployment/nginx/real-ip.conf`, which must
  match the `proxy` subnet in the compose file); the API trusts nginx only (edge subnet).
  Login limits and the audit trail therefore see the NetBird peer address.

## Checking connectivity to managed engines

After adding endpoints (and after any NetBird or firewall change):

```bash
docker compose --env-file production.vars -f compose.prod.yaml exec worker \
  python -m app.core.bootstrap --inherit -- python -m app.cli check-endpoints
```

For every active endpoint it reports the allowlist and TCP result, then runs the normal
connection test (login, TLS mode, version); results are audited as `endpoint.test` and the
command exits non-zero while any endpoint is unhealthy. It prints no secret. Run it in a
worker: only workers have the engine network and read endpoint passwords.

TLS to engines (when enabled): DataCore connects to the address it checked against the
allowlist and verifies the certificate against the configured hostname, so DNS isn't asked
twice (KI-029). Kafka/Redpanda with verify-full still let the client resolve broker names.

## Monitoring (optional)

Add `-f compose.prod.monitoring.yaml` to join the shared monitoring network, set
`DATACORE_METRICS_ENABLED=true` and store `DATACORE_METRICS_TOKEN` in Infisical. Then add a
scrape job to the existing Prometheus (owner step; DataCore never edits it):

```yaml
- job_name: datacore
  metrics_path: /metrics
  authorization: { credentials_file: /etc/prometheus/datacore_metrics_token }
  static_configs: [{ targets: ["<api container name>:8000"] }]
```

## Backups

Daily encrypted backups, restore and the other operating procedures: docs/RUNBOOKS.md.

## CI/CD

Jenkins builds, tests and pushes images; deploys are by hand with approval
(`deployment/scripts/deploy.sh`). Setup: deployment/ci/README.md.

## Upgrades

Set the new `DATACORE_VERSION`, then `up -d --wait`. `migrate` runs before the API and
workers start; if it fails, they don't start. Roll back by setting the previous version
only if no migration ran (migrations are forward-only; otherwise restore from backup, 14c).

## Checking it

`deployment/scripts/prod-smoke.sh` starts this compose locally against a stand-in Infisical
and PostgreSQL and checks health, secret handling, users, the app role, Redis auth and
forwarded-address handling through Traefik (with Traefik's own certificate instead of Let's
Encrypt). `deployment/scripts/test.sh` runs it as step 4.
