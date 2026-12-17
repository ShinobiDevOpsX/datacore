# DataCore — Architecture (Phase 0)

_Status: proposed, 2026-12-14. Items marked **[OPEN]** need an owner decision before the phase that depends on them._
Governed by [SPEC.md](SPEC.md) and [SEC.md](SEC.md). If this document conflicts with either, they win.

## 1. Runtime topology

```
Browser ──HTTPS──▶ Traefik v3 (existing) ──▶ datacore-frontend (static SPA, nginx, non-root)
                                         └─▶ datacore-api (FastAPI, uvicorn, non-root)
                                                  │
              ┌───────────────────────────────────┼─────────────────────────────┐
              ▼                                   ▼                             ▼
   Metadata PostgreSQL 17              datacore-redis (broker,           Infisical (existing)
   (DataCore's own DB) [OPEN-1]        private network only)             secrets via machine identity
                                                  │
                                                  ▼
                                       datacore-worker (Celery) / datacore-beat
                                                  │
                                     NetBird private network (existing)
                                                  ▼
                 Managed engines on Hostinger: PostgreSQL 14/17, ClickHouse, Redis, Kafka/Redpanda
```

- One Compose project with private networks: `edge` (Traefik ↔ frontend/api) and `internal` (api, worker, beat, redis, metadata DB). Redis and the metadata DB are never on `edge`.
- Only the api and worker talk to managed engines, and only through adapters over NetBird (SEC §5).
- Monitoring and secrets reuse the existing Prometheus, Grafana and Infisical. Nothing duplicates them (SPEC §3).
- **[OPEN-2]** Celery broker: a DataCore-private Redis container is proposed. The spec lists no existing Redis on the SSD Nodes server, and a broker isn't monitoring or secrets infrastructure, so this doesn't break the no-duplicates rule.

## 2. Technology versions (proposed)

| Area | Choice | Note |
|---|---|---|
| Backend runtime | Python 3.12 in containers | The host has Python 3.14. Some drivers (confluent-kafka, psycopg binary) may lack 3.14 wheels, so containers pin 3.12. |
| Backend deps | `uv` + `pyproject.toml` + lockfile | uv runs inside the build image, so it doesn't need installing on the host. |
| ORM / DB | SQLAlchemy 2.x + psycopg3, Alembic | Async sessions in the API, sync sessions in Celery workers. |
| Frontend | React + TS + Vite, pnpm, Tailwind, shadcn/ui, TanStack Query, Zustand | Host has Node 20.20 and pnpm 10. |
| Jobs | Celery + Redis | |
| Scanning | Trivy, Syft, gitleaks (secret scanning, SEC §12.6) | Not installed on the host. Run as containers in CI and in the scan scripts. |

## 3. Backend module boundaries

Layout follows SPEC §8. Rules:

1. `app/core`: config, logging (with secret redaction), request IDs, errors, security headers. It has no business logic.
2. `app/auth` + `modules/access`: identity, sessions, MFA, and the **authorization service**. Every API route and worker task calls `authorize(actor, action, scope)`. Routes and modules never check roles themselves.
3. `modules/*`: one bounded context each. A module exposes a `service.py` interface. Other modules call that service and never import its ORM models or query its tables directly.
4. `adapters/<engine>`: the only place engine driver code is allowed. A lint or import check enforces this from Phase 1.
5. `integrations/*`: clients for Infisical, Prometheus, Grafana and Entra ID. They're configured from settings and never hardcode hosts.
6. `workers/`: Celery tasks are thin wrappers that call module services. Every task revalidates the actor, permissions and approval before acting (SEC §8).

## 4. Domain model (core)

Hierarchy (SPEC §4): `Organization → Environment → Cluster → Endpoint → Resource`.

- `Environment` is data, never an enum. It has name, slug, `is_production` (policy flag), status (`active|disabled|archived`) and policies. Production-protection rules key off policy flags, never environment names.
- `Endpoint` has engine, version, host/port (from discovery, never invented), TLS mode, and a **`secret_ref`** (Infisical project, environment, path and key). It never stores a secret value.
- `Resource` is engine-specific (database, schema, table, topic, key pattern, etc.) and is addressed by a scope path.

## 5. Authorization model

- Default-deny. Grants are `(principal, role_or_permission, scope_path)`, where scope_path runs from Organization down to Resource (SEC §3).
- Initial roles: Viewer, Editor, Admin. These are bundles of fine-grained permissions such as `postgres.role.grant` or `transfer.execute`.
- A grant at a scope inherits downward. **[OPEN-3]** Should explicit deny at a lower scope be supported, overriding an inherited allow? Proposed: yes.
- Dashboard permission ≠ database permission. Even with dashboard permission, the adapter uses the endpoint's own service identity, and production uses read-only identities by default. The engine's own privileges are the second check (SEC §5).
- Revocation takes effect immediately: sessions are server-side, and workers re-check permissions at execution time.

## 6. Sessions and authentication

- Server-side sessions stored in the metadata DB. The cookie holds an opaque random token and is `HttpOnly; Secure; SameSite=Lax`, with a `__Host-` prefix. No JWTs in browser storage. This makes revocation possible (SEC §2).
- CSRF protection uses a synchronizer token for state-changing requests (SEC §9).
- Entra ID uses OIDC Authorization Code + PKCE. Local passwords are hashed with Argon2id. MFA supports TOTP and WebAuthn.
- Identities are linked only through verified claims and explicit admin action. Email alone never links them.
- Break-glass access is a separate flow with mandatory enhanced auditing.

## 7. Credentials flow

`api/worker → authorize() → endpoint.secret_ref → Infisical (scoped machine identity) → adapter connection → discard`

- Secret values live in memory only, with a short TTL cache (5 minutes, D-044).
- They're never logged, serialized into Celery payloads, or returned to the frontend. Job payloads carry IDs only.

## 8. Approvals and audit

- An operation plan is canonical JSON. `plan_sha256` covers the target, operation and artifact checksum. An approval is bound to that `plan_sha256`, and any change produces a new hash, which invalidates the approval (SEC §6). Single and dual approval are policy-driven per environment.
- Audit table: append-only, with no UPDATE or DELETE grants for the app's DB role. Each row stores the hash of the previous row (hash chain) for tamper evidence. Fields follow SEC §10. Secrets and query results are never stored.

## 9. Background jobs

The job table records state (`queued|running|paused|succeeded|failed|cancelled`), progress, checkpoints, attempts, actor, request ID and job ID. Cancellation is cooperative, at checkpoint boundaries. Worker concurrency is bounded per queue (SPEC §9–10).

## 10. Configuration

- Pydantic Settings, from environment variables injected from Infisical. No defaults for secrets.
- Separate dev, staging and prod Infisical environments (SEC §4).
- Performance defaults from SPEC §10: query timeout 30s, result limit 1,000 rows. Both are configurable.

## 11. Open decisions

| ID | Question | Proposed default | Needed by |
|---|---|---|---|
| OPEN-1 | Metadata DB: a new database on the existing PostgreSQL 17, or a DataCore container? | New database plus a dedicated role on the existing PG17 | ✅ Accepted (D-010) |
| OPEN-2 | Celery broker | DataCore-private Redis container | ✅ Accepted (D-010) |
| OPEN-3 | Explicit deny at lower scopes | Supported; deny wins | Phase 2 |
| OPEN-4 | In-memory credential cache TTL | 5 minutes | ✅ Accepted (D-044) |
| OPEN-5 | Python version in containers | 3.12 | ✅ Accepted (D-010) |

## 12. Coding standards

**Backend**
- Typed Python 3.12. Lint and format with `ruff`; type-check with `mypy --strict` on `app/`. Tests use `pytest`, with `pytest-asyncio` where needed.
- Route handlers only validate input, call `authorize()` and call the module service. No business logic or SQL in routes.
- Pydantic schemas live at the API boundary. ORM models never leave their module.
- Every metadata schema change goes through an Alembic migration. Migrations are reviewed and never edited after merge.
- Engine drivers are imported only under `app/adapters/<engine>/`.
- Errors: domain exceptions map to safe HTTP errors with no stack traces or secrets. Each error response carries the request ID.
- Logs are structured JSON with request, actor and job IDs, plus a redaction filter.

**Frontend**
- TypeScript `strict` (+ `noUncheckedIndexedAccess`). Lint with oxlint (D-014).
- Server state goes through TanStack Query, client and UI state through Zustand. No secrets or credentials in frontend state.
- Authorization in the UI only shows or hides controls for convenience. The server is authoritative (SEC §9).

**Testing**
- Every feature gets unit tests plus authorization tests: allow and deny, cross-environment, and IDOR.
- Destructive operations are tested only against disposable containers, never real infrastructure.

**Git**
- Small commits per sub-task. Commit messages follow Conventional Commits (`feat:`, `fix:`, `docs:`, `chore:`).
- Secret scanning (gitleaks) runs pre-commit and in CI.
