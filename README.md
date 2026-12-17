# DataCore

A self-hosted web application for running database operations from one place: environments and
connections, PostgreSQL, ClickHouse, Redis and Kafka/Redpanda administration, a SQL workspace,
data transfers between environments, schema migrations, retention policies, monitoring,
approvals and an append-only audit trail.

Employees sign in with a password and two-factor authentication (TOTP or passkeys). What each
person can see and change is set by roles scoped to environments, clusters and endpoints;
production is read-only by default, and sensitive operations need approval. The browser never
talks to a managed database: every operation goes through the backend, which checks
permissions again in the background workers before it runs.

## Stack

| Part | Technology |
|---|---|
| Frontend | React, TypeScript, Vite, Tailwind CSS, TanStack Query, Monaco, ECharts |
| Backend | Python, FastAPI, Pydantic, SQLAlchemy, Alembic |
| Background jobs | Celery workers and a scheduler, Redis as the broker |
| Metadata database | PostgreSQL 17 |
| Engine adapters | psycopg 3, clickhouse-connect, redis-py, confluent-kafka |
| Production | Docker Compose, Traefik v3 (Let's Encrypt), Infisical for secrets |

## Run it locally

You need Docker with Compose. Nothing else is installed on your machine: builds and tests run
in containers. Run the commands from the repository root.

1. Create the local secrets file (random values in `deployment/.env`, which git ignores;
   every setting is explained in [deployment/env.example](deployment/env.example)):

   ```bash
   deployment/scripts/dev-init-env.sh
   ```

2. Build and start the stack (the first build takes a few minutes):

   ```bash
   docker compose -f deployment/compose.yaml up -d --build --wait
   ```

3. Open <http://localhost:8080>. On a fresh install it shows the setup page for the first
   admin. Get a one-time setup code on the server and enter it there with your name, email
   and password:

   ```bash
   docker compose -f deployment/compose.yaml exec api python -m app.cli setup-code
   ```

   The code works once and expires after 30 minutes. You're then signed in and asked to set
   up two-factor authentication. After that the setup page is gone for good: there is no
   self sign-up, and admins invite everyone else from the Employees page.

4. Alternatively, create the first admin from the command line (it asks for a password):

   ```bash
   docker compose -f deployment/compose.yaml exec api python -m app.cli create-employee --email you@example.com --name "Your Name" --role admin
   ```

Emails (invitations, password resets) are caught by Mailpit at <http://localhost:8025>.

Ports listen on localhost only. If 8080, 8000 or 8025 are taken, set `DATACORE_DEV_WEB_PORT`,
`DATACORE_DEV_API_PORT` or `DATACORE_DEV_MAIL_PORT` before starting.

### Connecting a database in development

- Add an environment, a cluster and an endpoint in the UI.
- Endpoint passwords come from `deployment/secrets/dev-secrets.json` (git ignores it): a JSON
  object of `{"project/environment/path/KEY": "value"}`, matching the secret reference you
  give the endpoint. Outside development they come from Infisical.
- Endpoints may only resolve into networks you allow: set `DATACORE_ENDPOINT_ALLOWED_NETWORKS`
  (a JSON list of CIDRs, e.g. `'["172.16.0.0/12"]'`) before starting. Empty refuses every
  connection.

### Everyday commands

```bash
docker compose -f deployment/compose.yaml logs -f api worker
```

```bash
docker compose -f deployment/compose.yaml down
```

`down -v` also deletes the local database.

## Tests

```bash
deployment/scripts/test.sh
```

Runs everything in containers (about 15 minutes): backend unit and integration tests, lint and
type checks, the frontend build, the dev stack, a production smoke test (TLS, backup, restore
and deploy), and secret, dependency and image scans.

Before a release, `deployment/scripts/release-check.sh` also runs security checks, a load test
and OWASP ZAP against a disposable production stack.

## Deployment

Production runs with `deployment/compose.prod.yaml` behind Traefik, with secrets from Infisical
and private network access to the managed databases. CI/CD is a Jenkins pipeline
(`Jenkinsfile`) that tests every change and publishes images, plus an approved deploy job
(`Jenkinsfile.deploy`).

| Document | Contents |
|---|---|
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Production setup |
| [docs/RUNBOOKS.md](docs/RUNBOOKS.md) | Backups, restore, upgrades, secret rotation, incidents |
| [docs/RELEASE_CHECKLIST.md](docs/RELEASE_CHECKLIST.md) | Before the first and every release |
| [deployment/ci/README.md](deployment/ci/README.md) | CI/CD setup |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Architecture and module boundaries |
| [docs/SPEC.md](docs/SPEC.md) | Product and technical specification |
| [docs/SEC.md](docs/SEC.md), [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) | Security requirements and threat model |
| [docs/BUILD_STATUS.md](docs/BUILD_STATUS.md) | What is built and tested |
| [docs/DECISIONS.md](docs/DECISIONS.md), [docs/KNOWN_ISSUES.md](docs/KNOWN_ISSUES.md) | Decisions and open issues |

## Repository layout

```
backend/      FastAPI app, workers, engine adapters, Alembic migrations, tests
frontend/     React app
deployment/   Compose files, Traefik and nginx config, scripts, CI runner image
docs/         Specification, security, operations and status documents
```
