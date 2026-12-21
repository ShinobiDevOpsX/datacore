# DataCore — Build Status

_Last updated: 2026-12-21_

Phases come from [SPEC.md §11](SPEC.md#11-development-roadmap). Security rules in [SEC.md](SEC.md) are mandatory in every phase. A phase needs tests, documentation, the SEC.md §12 checklist and owner acceptance before the next one starts.

## Phase summary
| Phase | Name | Status |
|---|---|---|
| 0 | Architecture and repository discovery | ✅ Complete: owner accepted 2026-12-14 |
| 1 | Application foundation | ✅ Complete: owner accepted 2026-12-14 |
| 2a | Core auth: employee accounts, Argon2id, server-side sessions, CSRF, login/logout, rate limiting, bootstrap admin, auth audit events, login UI | ✅ Complete: owner accepted 2026-12-14 |
| 2b | 2FA: TOTP + WebAuthn passkeys, recovery codes, MFA policy enforcement, 2FA UI | ✅ Complete: owner accepted 2026-12-14 |
| 2c | Employees: invitations, activation/deactivation, roles and environment-scoped grants (wired into `authorize()`), session list/revoke, password reset, account activity, admin UI | ✅ Complete: owner accepted 2026-12-14 |
| 2d | Entra ID SSO (OIDC + PKCE) | ⏸ Deferred until the owner provides an Entra tenant (D-022); access-request design decided (D-113) |
| 3a | Environments, clusters, endpoints (incl. Redpanda), secret references, environment/cluster/endpoint-scoped grants, UI | ✅ Complete: owner accepted 2026-12-14 |
| 3b | Secret provider (Infisical), connection tests and version detection for all engines, endpoint allowlist, health checks | ✅ Complete: owner accepted 2026-12-14 |
| 4a | PostgreSQL explorer and monitoring (read-only): databases, schemas, tables, columns, indexes, constraints, sequences, functions, roles, privileges, sessions, locks, statistics, sizes | ✅ Complete: owner accepted 2026-12-14 |
| 4b | PostgreSQL changes: create/disable users, password rotation, grant/revoke, query cancellation; production changes blocked until Phase 13 approvals | ✅ Complete: owner accepted 2026-12-14 |
| 5a | ClickHouse explorer and monitoring (read-only): databases, tables, columns, definitions and TTL, partitions, parts, users, roles, grants, running queries, query history, storage, disks, memory, merges, mutations | ✅ Complete: owner accepted 2026-12-14 |
| 5b | ClickHouse changes: users, roles, grants, query cancellation, TTL changes; production blocked until Phase 13 | ✅ Complete (accepted 2026-12-14, D-062) |
| 6a | Redis read-only: SCAN key explorer, bounded value viewers, server, memory, replication/persistence, ACL users, clients, slow log | ✅ Complete (accepted 2026-12-14, D-064) |
| 6b | Redis changes: keys, TTL, ACL users, client kill; production blocked until Phase 13 | ✅ Complete (accepted 2026-12-14, D-066) |
| 7a | Kafka/Redpanda read-only: cluster and brokers, topics, partitions, offsets, configs, consumer groups and lag, ACLs; advertised-broker allowlist check | ✅ Complete (accepted 2026-12-14, D-068) |
| 7b | Kafka/Redpanda changes: topics, settings/retention, partitions, deletion safeguards, offset reset, ACLs | ✅ Complete (accepted 2026-12-14, D-070) |
| 8a | SQL workspace: read-only PostgreSQL/ClickHouse queries, Monaco editor, history, cancel, limits, audit | ✅ Complete (accepted 2026-12-14, D-073) |
| 8b | SQL workspace: write queries (non-production, Admin, management login, confirmation) | ✅ Complete (accepted 2026-12-14, D-074) |
| 9a | Data transfer core: PG→PG and CH→CH, tables/columns/filters, schema/data/both, preview, batches, checkpoints, resume, retry, cancel, conflict modes, validation, history | ✅ Complete (accepted 2026-12-14, D-077) |
| 9b | Masking and transformation: per-column masks, renames, type casts, sensitive-column suggestions, production masking rule | ✅ Accepted (D-079) |
| 9c | Incremental, whole database, cross-engine | ✅ Accepted (D-081) |
| 10a | Schema migrations: tracks and stages, versioned drafts with checksums and dependencies, static checks (destructive, non-transactional, refused statements), dry runs (PostgreSQL rolled back, ClickHouse syntax), schema comparison, UI | ✅ Accepted (D-083) |
| 10b | Migration execution: stage order and dependency rules, typed confirmations, all-or-nothing or statement-by-statement runs, recovery runs, cancel queued, mark interrupted, run logs and history, UI | ✅ Accepted (D-085) |
| 11a | Retention overview and partition lifecycle: PostgreSQL partitioned tables (archive/drop old partitions, create upcoming), ClickHouse partitions (archive/drop) and TTLs, Kafka topic retention, UI | ✅ Accepted (D-087) |
| 11b | Retention policies with scheduled cleanup; Redis TTL coverage and bulk TTL | ✅ Accepted (D-089) |
| 12a | Monitoring dashboard: endpoint health and figures per environment (48 h trends), background jobs (queues, workers, failed or stuck runs), service-to-database map | ✅ Accepted (D-092) |
| 12b | Prometheus and Grafana: server and container figures per endpoint from the shared Prometheus, admin mapping, Grafana links, DataCore `/metrics` | ✅ Accepted (D-094) |
| 13a | Approvals core (requests bound to a plan fingerprint, single/dual, per-environment policies, worker check), audit trail viewer, limited app database role | ✅ Accepted (D-096) |
| 13b | Approvals for engine changes and production SQL writes | ✅ Accepted (D-098) |
| 13c | Approvals for transfers, migrations, retention; Redis bulk delete | ✅ Accepted (D-100) |
| 14a | Production compose and runtime hardening | ✅ Accepted (D-103) |
| 14b | Local Traefik (NetBird only), TLS, connectivity check | ✅ Accepted (D-105) |
| 14c | Backup, restore, runbooks | ✅ Accepted (D-107) |
| 14d | Jenkins CI and deploys | ✅ Accepted (D-109); owner setup pending (KI-118) |
| 14e | Load and security testing, release candidate | ✅ Accepted (D-111) |
| 15a | First-admin setup page with a one-time server code | ✅ Accepted (D-114) |
| 16a | Settings page (view only) and integration tests | ✅ Accepted (D-118) |
| 16b | Custom roles | ✅ Accepted (D-120) |
| 16c | Policies editable in the UI | ✅ Accepted (D-122) |
| 17a | Simple PostgreSQL users: Users tab, create with read-only/read-write/custom for one or all databases (future tables via default privileges), edit as a previewed diff, delete with ownership reassignment (D-123) | ✅ Accepted (D-124) |
| 17b | Simple ClickHouse users: same Users tab, read-only/read-write/custom on one or all databases (`db.*`, future tables included), edit as a previewed diff, delete with typed confirmation (D-125) | ✅ Accepted (D-126) |
| 18a | Dark theme and visual refresh: dark default with light/system switch, grouped sidebar, ⌘K jump list, refreshed cards, tables, badges, buttons, inputs and tabs, charts and SQL editor follow the theme (D-129) | ✅ Accepted (D-130) |
| 18b | Overview dashboard: figures, environment cards with endpoint health, needs attention, recent activity, from existing server-filtered APIs (D-131) | ✅ Accepted (D-132) |
| 19a | Redis simple users: Users tab, three access levels, key and channel patterns, typed delete (D-141) | ✅ Complete: owner accepted 2026-12-18 (D-142) |
| 19b | Kafka / Redpanda users: SCRAM logins, access presets, Admin-set superusers list (D-143) | ✅ Complete: owner accepted 2026-12-18 (D-144) |
| 20 | Fix-up batch: Redis Save to ACL file, new password and disconnect, end PostgreSQL sessions on Disable login, SQL stuck-query reaper (D-145) | ✅ Complete: owner accepted 2026-12-18 (D-146) |
| 21 | New Overview: environment filter, container load (alert only), Background jobs and Services cards; Monitoring page removed (D-149). Embedded Grafana panels removed afterwards (D-151) | ✅ Complete: owner accepted 2026-12-21 (D-150) |

## Phase 0 completion checklist
- [x] Repository inspected (it was empty apart from the project brief)
- [x] SPEC.md and SEC.md in place
- [x] Architecture and module boundaries → ARCHITECTURE.md §1–10
- [x] Project structure finalized → SPEC.md §8 (adopted as-is)
- [x] Technology and dependency decisions → ARCHITECTURE.md §2
- [x] Coding standards → ARCHITECTURE.md §12
- [x] Threat and permission review → THREAT_MODEL.md
- [x] Infrastructure prerequisites → INFRA_DISCOVERY.md (dev host discovered; servers unknown)
- [x] Tracking docs (BUILD_STATUS, DECISIONS, KNOWN_ISSUES, IMPLEMENTATION_MAP)
- [x] git initialized with a secret-safe `.gitignore`. No commits yet.
- [x] Owner decisions OPEN-1, OPEN-2 and OPEN-5 accepted (D-010)

## Phase 1 checklist
- [x] Backend: FastAPI app factory, Pydantic settings (secrets required, errors never echo values), JSON logging with redaction, request-ID, security headers, body-size limit, safe error handlers, `/api/health/live` and `/api/health/ready`
- [x] SQLAlchemy 2 (async API, sync workers) + Alembic; migration `0001`: append-only, hash-chained `audit_event` (trigger blocks UPDATE/DELETE/TRUNCATE) and `job`
- [x] Central `authorize()`: default-deny, downward inheritance, explicit deny wins, no wildcards, strict scope paths
- [x] Celery + Redis; `DataCoreTask` base revalidates the actor's permission at run time and rejects secret-bearing payloads; `datacore.system.ping` task
- [x] Frontend: Vite, React 19, TS strict, Tailwind v4, shadcn-style components, TanStack Query, Zustand, React Router; app shell and navigation; live health card
- [x] `deployment/compose.yaml` (dev): postgres:17, redis:8, migrate, api, worker, frontend; private `internal` network, non-root, read-only rootfs, `cap_drop: ALL`, resource limits, healthchecks; only 127.0.0.1 ports published
- [x] Tooling: ruff, mypy --strict, pytest, oxlint, tsc; `scripts/scan.sh` (gitleaks, Trivy, Syft SBOM)
- [x] Acceptance: `docker compose up` brings all services up healthy; the UI shows API health

## Phase 1 test results (2026-12-14)
| Check | Result |
|---|---|
| Backend pytest (41 unit + 5 integration on disposable PG17) | ✅ 46 passed |
| `alembic check` (models match migration) | ✅ no drift |
| ruff / ruff format / mypy --strict | ✅ clean |
| Frontend `tsc -b && vite build` / oxlint | ✅ clean |
| Compose stack: all 6 services healthy; readiness 200 through the nginx proxy | ✅ |
| Worker E2E: system ping succeeded; same task as an employee refused at run time | ✅ |
| Log scan: no secrets in api/worker/migrate logs (Celery masks the broker password) | ✅ |
| gitleaks / Trivy fs+image (HIGH, CRITICAL) / Syft SBOMs | ✅ pass (after OS-package patching, D-017) |
| Browser check: shell, navigation, health card; no console or CSP errors | ✅ |
| `deployment/scripts/test.sh` (all of the above, end to end in containers) | ✅ all checks passed |

## Phase 2a checklist
- [x] `employee` and `auth_session` tables (migration 0002). Emails are stored lowercase. Only the SHA-256 of a session token is stored.
- [x] Argon2id hashing (m=64 MiB, t=3, p=2), rehash on login, a password policy of 12–128 characters, and a timing-equalized check for unknown accounts.
- [x] Server-side sessions: a new token at each login, a 30-minute idle timeout, a 12-hour absolute limit, and refusal once the employee is disabled. Cookie is `__Host-`, HttpOnly, Secure and SameSite=Lax.
- [x] CSRF protection: a per-session HMAC token in the `X-CSRF-Token` header on every unsafe method, plus `Sec-Fetch-Site` cross-site rejection (which also blocks login CSRF).
- [x] Abuse controls: Redis rate limits per IP (20) and per account (5) per 5 minutes, failing closed with a 503. Lockout after 10 consecutive failures, for 15 minutes.
- [x] One generic failure message for unknown, wrong, disabled and locked accounts.
- [x] Audit: `auth.login` (success and denied, with reason), `auth.logout`, `employee.create`. No passwords anywhere.
- [x] Bootstrap: `python -m app.cli create-employee` reads the password from a prompt or stdin, never argv.
- [x] Frontend: login page, route guard, sign-out. The CSRF token is held in memory only, and post-login redirects accept same-app paths only.

## Phase 2a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 82 tests (unit, plus integration against real PostgreSQL 17 and Redis), with ruff, format and mypy --strict | ✅ |
| Auth integration: cookie flags, token hashing, identical failures, disabled account, lockout, rate limit, Redis outage failing closed, CSRF missing/wrong/foreign, cross-site, idle and absolute expiry, disable killing a live session, revoked-token replay, secret-free audit | ✅ |
| Compose auth E2E through nginx: CLI-created user, login, `/me`, logout refused without CSRF, logout, revoked session refused, bad password refused, password absent from logs | ✅ |
| Browser: redirect to `/login?next=`, error message on a bad password, login and return to the target page, cookie hidden from JavaScript, nothing in web storage, sign-out | ✅ |
| gitleaks / Trivy / Syft | ✅ pass |
| `test.sh` full run | ✅ all checks passed |

## Phase 2b checklist
- [x] Session MFA states `complete / verify / enroll / optional` (migration 0003). Pending sessions last 10 minutes. Protected routes (`PrincipalDep`) need a complete session; otherwise they return 403 `mfa_required`.
- [x] Policy setting `DATACORE_MFA_REQUIRED` (default on). With no factor enrolled, login goes to `enroll`; with one, it goes to `verify`.
- [x] TOTP (RFC 6238, own 40-line implementation, tested against the RFC vectors): ±1 step of drift, each code usable once, and the secret AES-256-GCM encrypted with a key derived from the new `DATACORE_DATA_KEY` and bound to the employee row.
- [x] Passkeys (WebAuthn, py_webauthn 3): registration and authentication with single-use 5-minute challenges, an origin and RP ID check, a check that the credential belongs to the employee, and clone detection via the signature counter.
- [x] Recovery codes: 10 single-use codes stored as HMAC hashes, shown once, and regenerated only after a password check.
- [x] Finishing MFA issues a new session token. The pre-MFA token is revoked.
- [x] A `verify` session can only verify. It can never enrol a factor, so a stolen password can't plant an attacker's authenticator.
- [x] Abuse controls: MFA attempts rate-limited per account (fail closed), and the pending session revoked after 5 failures.
- [x] Removing a factor needs the password. The last factor can't be removed while MFA is required. Another employee's passkey ID gives "not found".
- [x] Audit: `auth.mfa.enroll / verify / remove / recovery_code_used / recovery_codes_issued`, with no secrets.
- [x] Frontend: verify step (code, passkey, recovery code), required setup screen (QR from a server-side SVG data URI), one-time recovery-code display with copy/download, and an Account security page.

## Phase 2b test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 108 tests, including 14 MFA integration tests with a software WebAuthn authenticator, and ruff/mypy | ✅ |
| MFA integration: enrolment forced, session rotation, encrypted secret and hashed codes, verify-state lockdown, TOTP replay, single-use recovery codes, failure revocation, rate limit, passkey enrol/sign-in, phishing origin, foreign credential, cloned counter, challenge reuse, password-gated removal, last-method guard, IDOR on removal, optional policy | ✅ |
| Compose E2E: password-only session refused, TOTP enrolled through nginx, token rotated, recovery codes issued, TOTP secret absent from logs | ✅ |
| Browser (http://localhost:8080): setup with QR, TOTP confirm, recovery codes, security page, sign-in with a recovery code, no CSP errors | ✅ |
| Passkey in a real browser authenticator | ⚠️ Not exercised: the built-in browser has no authenticator. Covered by the software-authenticator tests. |
| gitleaks / Trivy / Syft | ✅ pass |

## Phase 2c checklist
- [x] Roles (Viewer, Editor, Admin; seeded by migration 0004), the permission catalog (`modules/access/catalog.py`), and grants of a role or a single permission with allow/deny at a scope path.
- [x] `authorize()` is fed from the DB on every request (`access.service.check`) and in workers at execution time (`DataCoreTask.load_grants`). Revocation is immediate, and deny wins.
- [x] Escalation guards: no self-grants, you can only grant or revoke permissions you hold, the last access manager is protected, and a grant ID is bound to its employee (IDOR).
- [x] Environment-scoped grants are modelled and stored, but only organization scope is creatable until environments exist (D-034).
- [x] Per-role MFA (`role.mfa_required`, Admin = on) on top of the global policy. Granting such a role revokes the employee's MFA-skipping sessions.
- [x] Invitations: one-time token (72 h, stored as a SHA-256 hash, in the URL fragment), accept page, emailed via SMTP, or the link shown once to the admin when no mail is configured.
- [x] Password reset: self-service (identical answer for unknown emails, rate-limited per IP and per account) and admin-issued. Reset revokes all sessions and clears lockout; MFA still applies afterwards.
- [x] Deactivate/reactivate (revokes sessions and outstanding tokens), unlock, admin MFA reset (lost device), sign out everywhere, own password change (revokes other sessions).
- [x] Sessions list and revoke (own; admin view), account activity (own; others need `audit.read`), and `/me` returns org permissions for UI gating.
- [x] Break-glass: `python -m app.cli grant-role` (shell access only, audited as `access.grant.break_glass`), and `create-employee --role admin` for bootstrap.
- [x] Dev Mailpit inbox (http://127.0.0.1:8025).
- [x] Frontend: Employees list and invite, employee detail (actions, grants, sessions, activity), invite/reset/forgot pages, and Security page panels (password, sessions, activity). The Employees nav item is shown only with `employee.read`.

## Phase 2c test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 124 tests (16 new RBAC/lifecycle integration tests), ruff, mypy --strict | ✅ |
| RBAC integration: default deny, admin permissions, invitation lifecycle (token hashed, not in audit, single use, weak password refused), invited user can't sign in, no escalation, no self-grant, env scope refused, immediate revocation, deny wins, grant IDOR, disable/enable, unlock, MFA reset, password reset (identical forgot response, sessions revoked, single use, MFA still required), password change, own sessions, foreign session refused, activity permission, per-role MFA, worker-side grants (incl. disabled employee) | ✅ |
| Compose E2E: CLI admin bootstrap, employee list, invitation delivered over SMTP to Mailpit with no link in the response | ✅ |
| Browser: login + TOTP as admin, employee list, invite from UI, invitation link from Mailpit (token stripped from the URL), set password, detail page, password reset email, security page sessions/activity | ✅ |
| gitleaks / Trivy / Syft | ✅ pass (Mailpit is dev-only and not scanned) |

## Phase 3a checklist
- [x] Environment → Cluster → Endpoint hierarchy as data (migration 0005). Staging, UAT, Production and Data Production seeded once as editable records; production keys off `is_production`, never names.
- [x] Engines: PostgreSQL, ClickHouse, Redis, Kafka and Redpanda (its own engine, optional Admin API port).
- [x] Endpoints store host, port, role, TLS mode, optional username/default database, and a secret *reference* (Infisical project/environment/path/key). No secret values anywhere. The reference is shown only to people who can manage the endpoint.
- [x] Validation: bare hostname or IP only (no scheme, port, credentials or path), port ranges, reference characters (no `..`), engine-specific fields.
- [x] Enable/disable/archive at every level; a disabled or archived parent makes children unusable (`effective_status`); archived items are read-only and can be restored.
- [x] Permissions `environment.read`/`manage`, `connection.read`/`manage`; Viewer and Editor get read, Admin gets all. Creating environments and changing the production flag need organization scope.
- [x] Grants at environment, cluster or endpoint scope, built server-side from looked-up IDs. Organization-only permissions (and roles containing them) are refused below org scope. Grant lists show a readable scope label.
- [x] Objects you can't read are reported as not found (no existence leak). Every change is audited with before/after and the environment ID.
- [x] Frontend: Environments list (with archived toggle), environment detail with clusters and endpoints, endpoint form, scope picker on the employee grant form.

## Phase 3a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 131 tests (7 new environment tests), ruff, mypy --strict | ✅ |
| Environment integration: seeded records and role/catalog match, default deny with 404s, admin hierarchy + validation + audit, scoped grants (visibility, deny-wins on an endpoint, cluster-only manage, no secret reference for read-only), org-only refusals, production flag needs org scope, disable/archive/restore | ✅ |
| Compose E2E: seeded environments listed; environment, cluster and endpoint created through nginx | ✅ |
| Browser: environment list, add Redpanda cluster and endpoint (partial secret reference warning), cluster-scoped grant labelled on the employee page | ✅ |

## Phase 3b checklist
- [x] Secret providers: Infisical (Universal Auth machine identity, REST, token reuse), dev file (dev/test only, refused in prod), none. 5-minute in-memory cache, dropped after a failed connection so rotations are picked up.
- [x] Allowlist: hosts must resolve entirely inside `DATACORE_ENDPOINT_ALLOWED_NETWORKS`; empty refuses everything. Checked before any secret is fetched; the resolved address is the one dialled (except TLS verify-full).
- [x] Probes with connect/operation timeouts and version detection: PostgreSQL (14/17 supported, others flagged), ClickHouse, Redis, Kafka (broker count; version not exposed), Redpanda (Admin API `/v1/brokers` for version). TLS modes and Kafka SASL (PLAIN, SCRAM-SHA-256/512) supported. Driver errors are scrubbed of the password.
- [x] Only workers connect (D-043). `POST /endpoints/{id}/test` queues a job; the worker re-checks the actor's `connection.test` permission and the endpoint state at execution time. `GET /jobs/{id}` is visible only to the job's creator.
- [x] Scheduled health sweep (celery beat `scheduler` container, every 5 minutes, system actor, Redis lock against overlap). Manual tests are always audited; sweeps only audit health changes.
- [x] New permission `connection.test` (Admin, Editor). UI: Test connection button with job polling, health detail and check time, SASL field.

## Phase 3b test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 144 tests (7 unit + 6 integration new), ruff, mypy --strict | ✅ |
| Real probes against disposable PostgreSQL 14 and 17, ClickHouse 26.5, Redis 8 (auth), Redpanda v25.1.2 (with Admin API) and Kafka 4.1 (KRaft); wrong passwords fail without echoing them | ✅ |
| Flow: queued test → worker → healthy with version; missing secret and non-allowlisted host recorded as unhealthy; jobs private to their creator; viewers refused; disabled endpoints refused; grant revoked while queued → job fails "Not permitted." and nothing connects; sweep audits only changes; no password in any audit row | ✅ |
| Secret providers: Infisical against a local fake (login, token reuse, project ID vs slug, 404/401/unreachable), dev file, cache; prod refuses the dev file | ✅ |
| Compose E2E: worker runs the test through nginx and records the allowlist refusal; scheduler running | ✅ |
| Browser: Test connection on an endpoint shows the result and reason | ✅ |

## Phase 4a checklist
- [x] Fixed, parameterised catalog queries (`app/adapters/postgres_catalog.py`) for 14 and 17: databases, schemas, tables/views (rows, sizes), columns, indexes, constraints, table statistics, table/schema/database privileges, sequences, functions, roles with memberships, sessions (with blockers), lock waits, database statistics, largest tables. READ ONLY sessions, statement and lock timeouts, 1000-row cap, query text cut to 2000 characters.
- [x] Request/reply over Redis (D-052): the API checks permission and endpoint state, a worker on the `interactive` queue re-checks the permission and connects, the reply expires after 60 s and is never stored.
- [x] Permissions `postgres.read` (Viewer, Editor, Admin) and `postgres.monitor` (Editor, Admin), grantable on environment, cluster or endpoint (migration 0007). Viewing sessions or locks is audited.
- [x] UI: PostgreSQL endpoint list grouped by environment; per endpoint, Explorer, Users & privileges, Activity (refresh and auto-refresh, blockers in red) and Statistics.

## Phase 4a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 149 tests (5 new), ruff, mypy --strict | ✅ |
| Explorer against disposable PostgreSQL 14 with a sample schema (tables, index, check, sequence, function, roles, grants): every view returns the expected objects | ✅ |
| Every operation runs on PostgreSQL 17 | ✅ |
| A real lock wait: sessions show who blocks whom; locks show the holder and the waiter; both views are audited; catalog browsing isn't | ✅ |
| Viewer can browse but not see sessions (403); non-PostgreSQL, disabled and non-allowlisted endpoints refused; the worker refuses an actor without permission and unknown operations; no password in any reply | ✅ |
| Compose E2E: explorer read goes API → interactive queue → worker → reply | ✅ |
| Browser: endpoint list and endpoint page with tabs; the allowlist refusal is shown | ✅ |

## Phase 4b checklist
- [x] Optional per-endpoint management login (`manage_username` + `manage_secret_ref`, both or neither; migration 0008). Without it an endpoint is read-only.
- [x] Changes (`app/adapters/postgres_admin.py`): create user (generated password, plain login, optional groups and connection limit), enable/disable login, rotate password, add/remove group membership, grant/revoke database, schema, table, sequence and function privileges, cancel a running query.
- [x] Safeguards: names only via `sql.Identifier`, privilege keywords from fixed lists; never superuser/CREATEROLE/CREATEDB/replication/BYPASSRLS; privileged roles and DataCore's own logins can't be changed, granted to or handed out; only read/monitor built-in roles grantable; no PUBLIC, no WITH GRANT OPTION, no CASCADE; passwords sent as SCRAM verifiers, shown once, never stored or logged.
- [x] Production: only query cancellation; everything else refused in both API and worker until Phase 13.
- [x] Permissions `postgres.query.cancel` (Editor, Admin), `postgres.role.manage` and `postgres.privilege.manage` (Admin). Every change that reaches the database is audited with outcome; login changes record the previous state.
- [x] UI: management login on the endpoint form; create user with show-once password; per-user disable/enable and rotate; membership and privilege forms; cancel buttons on active sessions; read-only reason shown.

## Phase 4b test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 152 tests (3 new, against disposable PostgreSQL 14), ruff, mypy --strict | ✅ |
| Lifecycle: created user logs in with the shown password; rotation invalidates the old one; disable/enable login works; group and built-in membership; table, sequence (all in schema), schema, function and database grants and revokes verified with `has_*_privilege` | ✅ |
| Refusals: no management login; half a management login; bad names; DataCore's own login, PUBLIC, privileged and unsafe built-in roles; wrong privilege for the object type; a hostile object name is quoted (table survives); unknown change 404 | ✅ |
| Production: role changes refused (API and worker); editors may cancel but not manage roles; cancel stops another user's query, refuses DataCore's own session and ended sessions | ✅ |
| Worker re-checks permission and unknown changes; audit rows hold no password | ✅ |
| Compose E2E: role change refused without a management login; cancel goes through the worker on the interactive queue | ✅ |
| Browser: read-only banner on Users & privileges; management login section on the endpoint form | ✅ |

## Phase 5a checklist
- [x] Fixed system-table queries (`app/adapters/clickhouse_catalog.py`) with server-side bound parameters: server, databases, tables (rows, size, compression, parts, keys), columns (codecs, keys, sizes), table definition with extracted TTL, partitions (with TTL expiry), parts, users (`SELECT *`, known columns kept, so versions differ safely), roles, role grants, grants, running queries, query history (last 1–24 h, user and failed filters, 500 rows), largest tables, disks, memory metrics, merges, mutations.
- [x] Shared worker read task (`EngineReadTask`) for PostgreSQL and ClickHouse; shared route helpers (`app/api/engines.py`).
- [x] Permissions `clickhouse.read` (Viewer, Editor, Admin) and `clickhouse.monitor` (Editor, Admin), migration 0009. Viewing running queries or history is audited, with the filters used.
- [x] UI: ClickHouse endpoint list; per endpoint, Explorer (databases, tables, table detail with columns, definition & TTL, partitions, parts), Users & grants (config-file users marked), Queries (only with `clickhouse.monitor`), Storage, Memory & merges.

## Phase 5a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 155 tests (3 new, against disposable ClickHouse 26.5 with a sample MergeTree table with TTL, a SQL user and role, and a failed query), ruff, mypy --strict | ✅ |
| Every view returns the expected objects; TTL extracted from the definition; failed-query and user filters; history window capped at 24 h; unexpected parameters refused | ✅ |
| Viewer can browse but not see queries or history (403); wrong-engine endpoints refused both ways; a missing secret fails without echoing passwords; monitor views audited, catalog browsing not | ✅ |
| Compose E2E: ClickHouse read goes API → interactive queue → worker → reply | ✅ |
| Browser: endpoint list and endpoint page with tabs; the allowlist refusal is shown | ✅ |

## Phase 5b checklist
- [x] Management login now also for ClickHouse endpoints.
- [x] Changes (`app/adapters/clickhouse_admin.py`): create user (generated password sent as a SHA-256 hash, optional roles and default database), create role, block/allow login (`HOST NONE` / `HOST ANY`, previous hosts recorded in audit), rotate password, grant/revoke role, grant/revoke privileges on `db.*` or `db.table` from a fixed list, cancel query (`KILL QUERY … ASYNC`), TTL preview and change (column + amount + unit, or remove).
- [x] Safeguards: identifiers backtick-quoted and escaped, new names strict, privileges and units from fixed lists; no `*.*` grants or GRANT OPTION; DataCore's own logins, config-file users and users/roles with global admin grants are off limits; adding or shortening a TTL (or one that can't be compared) needs `confirm_data_loss` and the preview counts rows already past it.
- [x] Shared change task (`EngineChangeTask`) and route logic (`run_change`) for both engines; TTL previews aren't audited, every other change is, with outcome.
- [x] Production: query cancellation and TTL preview only. Permissions `clickhouse.query.cancel` (Editor, Admin), `clickhouse.access.manage`, `clickhouse.ttl.manage` (Admin), migration 0010.
- [x] UI: create user/role with show-once password; per-user block/allow and rotate; role membership and grant forms; cancel buttons on running queries; TTL editor in the table's Definition & TTL tab with preview, data-loss warning and confirmation.

## Phase 5b test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 159 tests (4 new, against disposable ClickHouse 26.5), ruff, mypy --strict | ✅ |
| Users: created user logs in with the shown password and gets its default role; rotation invalidates the old password; block/allow login works; roles created; grants and revokes verified in `system.grants`; role membership | ✅ |
| Refusals: no management login; bad names; a user given as a role; administrative roles; DataCore's own login; config-file users; privileges outside the list; hostile table name (table survives); bad query IDs; unknown change 404 | ✅ |
| TTL: preview shows current/new and rows past it; shortening refused without confirmation, applied with it; lengthening needs none; non-date column and malformed input refused; removal | ✅ |
| Production: user and TTL changes refused (API and worker); TTL preview and cancel allowed; editors cancel but can't manage access; cancel stops another user's query, refuses DataCore's own | ✅ |
| Worker re-checks permission; audit rows hold no password; previews not audited | ✅ |
| Compose E2E: ClickHouse change refused without a management login; cancel goes through the worker | ✅ |
| Browser: read-only banner on Users & grants | ✅ |

## Phase 6a checklist
- [x] `app/adapters/redis_catalog.py`: fixed read commands only, all bounded. Keys via `SCAN` (500 a page, at most 50 calls a page, cursor continues; never `KEYS`), optional glob and type filter (server-side `TYPE` on Redis 6+), databases 0–255.
- [x] Key metadata (type, TTL, length, encoding, memory) for `redis.read`; contents for `redis.data.read`: strings up to 64 KiB, hashes/sets by `HSCAN`/`SSCAN`, lists and sorted sets by range, streams 100 entries a page plus consumer groups. Items cut at 4 KiB; non-UTF-8 keys and values shown as hex and addressable by `key_hex`.
- [x] Server, memory (`INFO memory`, `MEMORY STATS`), replication and persistence, ACL users (password hashes dropped), clients and slow log (`redis.monitor`, audited).
- [x] Value reads on production endpoints audited (key name only, never the value); `RedisReadTask` on the interactive queue re-checks permission.
- [x] Permissions `redis.read` (Viewer+), `redis.monitor`, `redis.data.read` (Editor+), migration 0011.
- [x] UI: Redis list and endpoint pages (Keys with incremental scan and key detail/contents, Server & memory, Replication & persistence, ACL users, Clients & slow log).

## Phase 6a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 162 tests (3 new, against disposable Redis 8), ruff, mypy --strict | ✅ |
| SCAN paging finds all 1 300 sample keys over several pages; type filter; other database; binary keys as hex and readable by `key_hex` | ✅ |
| Values: string, 80 KB string cut at 64 KiB without breaking a character, binary, hash paging (1 200 fields), list range, set, sorted set, stream paging and groups; missing key | ✅ |
| Server, memory, replication/persistence, ACL users without password hashes, clients (DataCore's own marked), slow log | ✅ |
| Viewers see metadata but not contents, clients or slow log (API and worker); production value reads audited without the value; monitor views audited | ✅ |
| Bad parameters (type, db, cursor, key/key_hex, stream ID) refused; unknown operation 404 | ✅ |
| Compose E2E: key scan through the worker reaches the allowlist refusal | ✅ |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ |
| Browser: Redis list, endpoint page tabs and refusal message | ✅ |

## Phase 6b checklist
- [x] Management login now also for Redis endpoints.
- [x] Key changes (`app/adapters/redis_admin.py`): create a key of any type only if absent (optional TTL), edit by type (string value with TTL kept; hash field set/remove; list push/replace/remove; set and sorted-set members; stream add/delete entry), rename with `RENAMENX`, set/remove TTL, delete one key with `UNLINK`. Type checked first; edits never create keys; values UTF-8 text ≤ 512 KiB; writes refused on replicas.
- [x] ACL users: create with generated password (sent as `#sha256`), replace rules from fixed categories plus checked key/channel patterns, enable/disable (disabling closes the user's connections), rotate password. Never `@admin`/`@dangerous`/`+@all`; `default`, DataCore's own logins and users with admin rights are off limits.
- [x] Client kill by ID (allowed on production); DataCore's own logins refused.
- [x] No bulk/pattern deletes or FLUSH (D-063). Audit: every change with outcome; key names shortened, values and set members as byte counts, never passwords; before-state for deletes, TTL, ACL rules and killed clients.
- [x] Permissions `redis.client.kill` (Editor, Admin), `redis.data.write`, `redis.acl.manage` (Admin), migration 0012.
- [x] UI: new-key form, key actions (TTL, rename, delete with typed confirmation), per-type editors and row removal, ACL create/enable/disable/rotate/edit rules with show-once password, disconnect buttons on clients.

## Phase 6b test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 166 tests (4 new, against disposable Redis 8), ruff, mypy --strict | ✅ |
| Keys: create each type, existing key refused, string edit keeps TTL, hash/list/set/zset/stream edits, type mismatch and missing key refused (no key created), rename never overwrites, TTL set/remove, delete, binary key by hex, other database | ✅ |
| Refusals: no management login, oversized value, NUL in text, bad type, both key forms, unknown change 404; a pattern is treated as one key name | ✅ |
| ACL: created user limited to its categories and key pattern; rules replaced; rotation invalidates old password; disabling blocks logins and closes connections; `default`, admin users, admin/dangerous categories and bad patterns refused | ✅ |
| Production: key and ACL changes refused (API and worker); editors disconnect another user's client but not DataCore's own; viewers and editors can't edit keys | ✅ |
| Audit holds no values, set members or passwords; replica writes refused (unit) | ✅ |
| Compose E2E: change refused without a management login; client kill goes through the worker | ✅ |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ |
| Browser: read-only banner on the Redis endpoint page | ✅ |

## Phase 7a checklist
- [x] `app/adapters/kafka_catalog.py` (confluent-kafka AdminClient + Redpanda Admin API): cluster (ID, controller, brokers, key broker settings; Redpanda version and health), topics (partitions, RF, under-replicated/offline; internal hidden by default), topic detail (partition leaders/replicas/ISR, earliest/latest offsets, settings with source, sensitive values hidden), consumer groups (state, members, assignment, committed offsets, lag), ACLs (empty when no authorizer). Never reads messages.
- [x] Advertised broker addresses are checked against the allowlist after bootstrap, before any further request (D-067; closes KI-031 for DataCore's own connections).
- [x] `KafkaReadTask` serves Kafka and Redpanda endpoints (tasks now declare the engines they accept); `app/api/kafka_api.py`; `endpoint_for`/`list_endpoints` accept several engines.
- [x] Permission `kafka.read` (Viewer+), migration 0013.
- [x] UI: Kafka / Redpanda list and endpoint pages (Topics with detail, Consumer groups with lag and optional refresh, Cluster & brokers, ACLs).
- [x] Fixed a race in the ClickHouse cancel test (its lookup could pick its own `system.processes` query).

## Phase 7a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 170 tests (4 new, against disposable Redpanda v25.1.2 and Kafka 4.1), ruff, mypy --strict | ✅ |
| On both engines: cluster and brokers (Redpanda version and health via Admin API; Kafka broker settings), topic list and internal filter, partitions with offsets and message counts, topic settings, consumer group with committed offsets and lag, ACL list | ✅ |
| No message contents in responses; missing topic and bad names refused; unknown operation 404 | ✅ |
| Viewers can read; worker re-checks permission; advertised broker outside the allowlist refused (unit) | ✅ |
| Compose E2E: topic list through the worker reaches the allowlist refusal | ✅ |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ |
| Browser: Kafka / Redpanda list and endpoint page tabs, refusal message | ✅ |

## Phase 7b checklist
- [x] `app/adapters/kafka_admin.py`: create topic (settings from a fixed list, RF ≤ brokers, `min.insync.replicas` ≤ RF), change settings with preview (data-loss changes need `confirm_data_loss`), add partitions (grow only), delete topic (preview, refused while a group has active members on it, typed name), reset offsets (earliest/latest/time/offset, empty groups only, preview), create/delete ACLs (topics and groups, READ/WRITE/DESCRIBE/DESCRIBE_CONFIGS/CREATE, never cluster/All/wildcards or DataCore's own logins). Internal topics never changed.
- [x] `KafkaChangeTask` (`datacore.kafka.change`, interactive queue); `POST /endpoints/{id}/kafka/changes/{op}`; Kafka endpoints list `has_manage_login`, `changes_allowed`, `changes_blocked`.
- [x] Management login now also for Kafka/Redpanda; clusters without logins get the Admin-only, audited `changes_allowed` switch (refused on other engines and on clusters with logins). Migration 0014 (column + `kafka.topic.manage`, `kafka.group.manage`, `kafka.acl.manage`, Admin only).
- [x] Production: only previews; every change blocked until Phase 13.
- [x] UI: New topic, per-topic settings/partitions/delete panels, offset reset in group detail, New ACL and Remove; endpoint form has the Kafka management login and the switch.
- [x] Test Kafka with SCRAM-SHA-256 logins and the ACL authorizer in `test.sh` (KI-032 SCRAM part, locally).

## Phase 7b test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 176 tests (6 new, against disposable Redpanda, Kafka, and Kafka with SCRAM+ACLs), ruff, mypy --strict | ✅ |
| Topics on Redpanda (switch) and SCRAM Kafka (management login): create, settings preview and confirmation, partitions, delete refused while a consumer reads, typed name, internal topics refused, audit rows without secrets | ✅ |
| Offset reset preview and apply (earliest/latest/offset), refused for an active group; ACL create/delete, refused for All/cluster/wildcards/DataCore's login | ✅ |
| Switch refused for PostgreSQL and SASL clusters; audited; production blocked except previews; Editors refused | ✅ |
| Compose E2E: change refused until allowed, then create topic through the worker | ✅ |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ |
| Browser: New topic form (server-side value check, worker refusal), ACL form, read-only banner | ✅ (topic detail panels need a reachable cluster: covered by tests only) |

## Phase 8a checklist
- [x] `app/adapters/sql_workspace.py`: lexer-level guard (reading statements only; ClickHouse refuses SETTINGS/FORMAT/INTO OUTFILE and outside-reaching table functions), PostgreSQL READ ONLY transaction via extended protocol (one statement), ClickHouse `readonly=2`, row/time/cell/result-size limits, cancel by application_name / query_id with the same login.
- [x] `app/workers/sql_tasks.py`: `SqlQueryTask` (`sql` queue), `SqlCancelTask` (interactive, own queries only), `SqlPurgeTask` (daily, 90 days); history row and `sql.query` audit event (full text, never results) for every query, refused ones included.
- [x] `app/api/sql_api.py`: `GET /sql/endpoints`, `POST /sql/queries`, `POST /sql/queries/{id}/cancel`, `GET /sql/history` (own only). Model `app/modules/sql/models.py`; migration 0015 (`sql_query`, `sql.query` Editor+Admin, `sql.query.production` Admin).
- [x] `worker-sql` Compose service (concurrency 4, own queue).
- [x] UI: SQL Workspace page with Monaco (bundled, lazy-loaded chunk), endpoint/database/limit/timeout, Run (Ctrl/Cmd+Enter), Cancel, results, history.
- [x] CSP `style-src 'self' 'unsafe-inline'` for Monaco (D-072); `script-src` unchanged.

## Phase 8a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 181 tests (5 new, against disposable PostgreSQL 14 and ClickHouse 26.5), ruff, mypy --strict | ✅ |
| Results, types, truncation, binary/long cells; writes refused (guard and read-only transaction) with data unchanged; multi-statement, timeout, 20 KB limit, query-ID reuse | ✅ |
| ClickHouse SETTINGS/FORMAT/url()/remote()/DDL/INSERT refused; timeout | ✅ |
| Cancel on both engines; someone else can't cancel | ✅ |
| Permissions: Viewers refused, production needs `sql.query.production`, worker re-check; history private; audit without results or passwords; purge system-only | ✅ |
| Compose E2E: query through worker-sql, recorded in history | ✅ |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ |
| Browser: editor with highlighting under the new CSP, typing, Ctrl/Cmd+Enter, refusal shown, history | ✅ |

## Phase 8b checklist
- [x] `sql_workspace.check_write`: refuses transaction control, COPY, SET/RESET, DO, LISTEN/NOTIFY, GRANT/REVOKE and CREATE/ALTER/DROP USER/ROLE/… (privilege changes stay on the users and roles screens); ClickHouse also SYSTEM/KILL, SETTINGS/FORMAT/OUTFILE and outside-reaching table functions. Flags destructive statements (DROP, TRUNCATE, DELETE/UPDATE without WHERE, ALTER … DROP/DELETE).
- [x] `run_write`: management login; PostgreSQL in one transaction (commit on success, rollback on error/timeout/cancel), RETURNING rows shown; ClickHouse with no rollback (said in the UI and errors).
- [x] `app/modules/sql/plan.py`: preview tokens bound to actor, endpoint, database and exact text (10 min); confirmation phrase is the statement, or `<statement> in <environment>` when destructive. API and worker both verify.
- [x] `POST /sql/write/preview`; `POST /sql/queries` with `mode: write`; endpoint list `can_write`/`write_blocked`; history `mode`; audit `sql.write` with text, destructiveness and affected rows.
- [x] Permission `sql.write` (Admin), migration 0016. Production writes blocked (Phase 13); endpoints without a management login can't write.
- [x] UI: Read-only / Write switch, Preview write, confirmation panel with warnings, Run write.

## Phase 8b test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 185 tests (4 new), ruff, mypy --strict | ✅ |
| PostgreSQL: update/insert RETURNING/delete-all/create/drop applied; confirmation bound to the exact text and phrase; errors and timeouts roll back with data unchanged; refused statements; history and audit | ✅ |
| ClickHouse: create/insert/alter delete/drop; url(), SETTINGS, CREATE USER, GRANT, SYSTEM, KILL refused | ✅ |
| No management login and production refused; Editors refused; worker refuses an Editor holding an Admin's token | ✅ |
| Compose E2E: write refused without a management login or a preview | ✅ |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ |
| Browser: write switch, destructive preview and phrase, confirmed run reached the worker, history marks writes | ✅ |

## Phase 9a checklist
- [x] `transfer` table (migration 0017): plan + SHA-256, state, run_id, checkpoint per table, report, validation; permissions `transfer.read` (Editor, Admin), `transfer.create` (Admin) (D-076).
- [x] `app/modules/transfers/plan.py`: plan model (≤200 tables, columns, row filter, mode empty_only/append/upsert/replace, batch 100–100,000), normalization, checksum, preview token bound to actor + checksum, `REPLACE in <env>` phrase.
- [x] `app/adapters/transfer_engine.py`: row-filter guard; inspection and compatibility checks; PostgreSQL COPY-to-COPY piping (text format), upsert via staging table, table creation (columns, types, NOT NULL, PK, optional indexes); ClickHouse Native streaming, creation from the source definition; key-range batches with ties kept together; keyless tables in one pass.
- [x] `app/workers/transfer_tasks.py`: run (claim with run_id, checkpoint after every batch, access/endpoint/production re-check at every checkpoint, cancel, 3 retries on lost connections, row-count validation), preview, table list.
- [x] API `/transfers` (endpoints, source-tables, preview, start, list, detail, cancel, resume); audit `transfer.create/run/cancel/resume`.
- [x] `worker-transfer` service (queue `transfer`, concurrency 2); PostgreSQL 17 test target.
- [x] UI: Data Transfers page (plan builder, table picker and add-by-name, preview with issues/warnings, typed phrase, progress, per-table status and validation, cancel/resume, history).

## Phase 9a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 190 tests (5 new), ruff, mypy --strict | ✅ |
| PostgreSQL 14 → 17: types (numeric, arrays, jsonb, timestamptz, bytea, generated), filter, index, keyless table, missing enum type flagged, token bound to the plan, append/replace/upsert, replace phrase, audit | ✅ |
| Resume after failure (no duplicates), automatic retry after a lost connection, cancel then resume | ✅ |
| ClickHouse: MergeTree with MATERIALIZED column, non-unique sorting key (ties), Log table streamed, replace, upsert refused, url() filter refused, same-table refused | ✅ |
| Production and no-management-login refused; Editors read-only; worker refuses an Editor's run; filter guard | ✅ |
| Compose E2E: worker-transfer up with the run task; preview through the worker; start without a token refused | ✅ |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ |
| Browser: page, endpoint selects, table list error, add table by name, preview round trip, filter guard message, narrow layout | ✅ |

## Phase 9b checklist
- [x] Plan: per-column rules (mask, destination name, type for new tables); fixed values need a value; type names are letters/digits/spaces/commas/parentheses only; rules only for copied columns; normalized into the plan checksum.
- [x] `app/adapters/masking.py`: masks null, fixed, hash (keyed HMAC-SHA256, 32 hex), fake email, partial, date shift (±N days, same per value); NULL stays NULL; key derived from DATACORE_DATA_KEY, never leaves the worker (D-078); name-based sensitive-column detection with suggested masks.
- [x] Checks: mask/type compatibility, NULL masks vs NOT NULL or ClickHouse keys, duplicate destination names, renamed ClickHouse key columns, masked key columns warned, unmasked sensitive columns warned (blocking from production to lower environments, enforced by the same checks for Phase 13).
- [x] Copy: masked tables read row by row (PostgreSQL text values, dates native) and written with COPY / ClickHouse typed inserts; unmasked tables keep the fast path, renames via column lists (PostgreSQL) or aliases (ClickHouse Native).
- [x] Creation honours renames, types and NULL masks (PostgreSQL drops NOT NULL; ClickHouse wraps Nullable and builds from columns); indexes on renamed/re-typed columns skipped.
- [x] ClickHouse connections no longer pick a default database, so a missing destination database is reported as an issue.
- [x] UI: "Columns and masking" per table: mask, option, destination name, type; sensitive-looking columns flagged; one-click suggested masks.

## Phase 9b test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 194 tests (4 new), ruff, mypy --strict | ✅ |
| PostgreSQL 14 → 17: every mask applied, NULL kept, rename, timestamptz → date cast, masks repeatable within and across transfers, unique inputs stay distinct, invalid rules reported, bad type names refused | ✅ |
| Production rule: unmasked sensitive columns block, masked ones pass | ✅ |
| ClickHouse: email/partial/null/date-shift masks, rename, Nullable created, keyless table with masks, missing database reported, key rename and NULL key refused | ✅ |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ (194 passed, no leaks, scans passed) |
| Browser: rules editor, one-click suggestions, rename, request body; narrow layout scrolls inside the table (stand-in preview reply: the dev stack can't reach databases) | ✅ |

## Phase 9c checklist
- [x] Whole database: `all_tables` (PostgreSQL optionally `schemas`, mode `all_mode`) expanded by the preview into the exact table list; only that returned plan can start; views, partitions, system schemas and unsupported ClickHouse engines left out; more than 200 tables refused.
- [x] Incremental: per-table `watermark` (integer, decimal, date or timestamp; warned when not indexed); each run fixes its upper bound at the start and records it as the table's high-water mark; `GET /transfers/{id}/incremental-plan` builds the "only new rows" plan (`since`, append or upsert, data only, `previous_transfer_id`), leaving out tables without a watermark; no new rows finishes with 0 rows; deletes aren't carried over (warned).
- [x] Cross-engine PostgreSQL ↔ ClickHouse: `app/adapters/type_map.py` fixed mapping shown per column; unmapped types (json, arrays, Map, …) block until given a type; destination type names checked; PG→CH creates MergeTree ORDER BY the primary key (or tuple()), NULLable columns Nullable; CH→PG creates columns and NOT NULL, no primary key (so no upsert into a created table); text destinations read as text; date-range, UTC and precision notes; masks and renames work across engines.
- [x] Engine: shared PostgreSQL read/write helpers, watermark range in every source filter (counts, batch bounds, copies, validation), `CrossEngine` over one engine per side; ClickHouse single-column keys created without parentheses so they stay resumable.
- [x] UI: endpoints of either engine as destination, whole-database option, destination schema (ClickHouse → PostgreSQL), watermark per table, mapped destination types in the column editor, "Run again: only new rows" with its own preview, link to the previous run.

## Phase 9c test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 198 tests (4 new), ruff, mypy --strict | ✅ |
| Whole database: listed tables (views left out), missing type blocks then passes, only the returned plan starts, all schemas, bad schema refused | ✅ |
| Incremental: first run records the mark; re-run copies 50 new + 5 updated rows by upsert, deleted rows stay; third run copies nothing; invalid starting value, text watermark, replace mode, bogus previous transfer refused | ✅ |
| PostgreSQL → ClickHouse → PostgreSQL: every mapped type, NULLs, Decimal sums, json/array via text; the round trip equals the original; types and sorting key as designed; Array column blocks | ✅ |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ (198 passed, no leaks, scans passed) |
| Browser: ClickHouse source offers PostgreSQL destinations (no dev ClickHouse endpoint has a management login, so none is offered as a destination), destination schema field, whole-database plan, watermark per table, request bodies (stand-in preview reply) | ✅ |

## Phase 10a checklist
- [x] Metadata: `migration_track`, `migration_stage`, `migration` (migration 0018); permissions `migration.read`/`write` (editor, admin), `migration.run`/`manage` (admin)
- [x] Static checks (`app/adapters/migrations.py`): normalized script and SHA-256 checksum, top-level statement splitting (quotes, dollar quotes, comments), SQL workspace write rules per statement, maintenance commands refused, destructive and non-transactional statements flagged
- [x] Dry runs on the interactive worker: PostgreSQL in one transaction always rolled back (management login, 3 s lock wait, 60 s statement limit); ClickHouse `EXPLAIN AST` read-only; production refused until Phase 13; result stored per stage and tied to the checksum
- [x] Schema snapshots (tables, columns, indexes, constraints; ClickHouse engines and skipping indices) and comparison across two databases of one engine
- [x] API: tracks with ordered stages (visible only with permission on every stage), drafts (version auto-numbered, dependencies on earlier versions, editing clears stale dry runs, deletion blocked when depended on), analyze, dry-run, compare; audit events for every change and dry run
- [x] UI: Schema Migrations page with track editor, Monaco script editor, check results per statement, recovery script and notes, dependencies, per-stage dry runs, schema comparison
- [ ] Browser check: skipped by the owner at acceptance (D-083)

## Phase 10a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 202 tests (4 new), ruff, mypy --strict | ✅ |
| PostgreSQL: track rules, checks, dry run passes and leaves nothing, failing statement stops the rest, CONCURRENTLY not checked, lock wait refused quickly, checksum-bound results, draft editing and dependency rules, refused statements, comparison, stage change clears results, archive | ✅ |
| ClickHouse: dry run parses only (no table created), syntax error reported, external functions refused, comparison of types, columns and engines | ✅ |
| Permissions: Editor can author but not dry-run or manage tracks; Viewer sees nothing; production stage refused | ✅ |
| Frontend build, oxlint | ✅ (0 warnings) |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ (202 passed, no leaks, scans passed) |
| Browser check | ⏭ Skipped by the owner |

## Phase 10b checklist
- [x] `migration_run` (migration 0019), one active run per stage, queueing locks the migration
- [x] Rules shared by API and worker (`app/modules/migrations/rules.py`): order, dependencies, current passing dry run, recovery plan, production refused, typed confirmation for risky runs and every recovery
- [x] Worker `datacore.migration.run` on the `migration` queue (worker-transfer service): re-checks permission, checksum and rules; PostgreSQL atomic or statement by statement with an advisory lock; ClickHouse statement by statement; per-statement results and timings; audit at queue, start and finish
- [x] Recovery runs; cancel queued runs; mark a lost run interrupted (state unknown)
- [x] API: `POST /migrations/{id}/runs`, `GET /migrations/runs/{id}`, `POST /migrations/runs/{id}/cancel`, `POST /migrations/runs/{id}/mark-interrupted`, `GET /migrations/tracks/{id}/runs`; per-stage status and run checks in migration and track views
- [x] UI: per-stage status in the track table, apply and recovery controls with reasons and typed confirmation, live run results, history

## Phase 10b test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 205 tests (3 new), ruff, mypy --strict | ✅ |
| PostgreSQL: order and dry-run rules, success locks the migration and blocks stage changes, failing transactional run changes nothing, dependencies, recovery blocked by an applied dependant, non-transactional partial failure then recovery, promotion, one active run per stage, cancel, worker refusal after access loss, mark interrupted then confirmed retry, history, Editor can't run | ✅ |
| ClickHouse: typed confirmation, partial failure (table left), recovery removes it | ✅ |
| Rule units (status replay, production refused) | ✅ |
| Frontend build, oxlint | ✅ (0 warnings) |
| Full run with scans (gitleaks, Trivy, SBOM); worker-transfer consumes the `migration` queue | ✅ (205 passed, no leaks, scans passed) |
| Browser check (local test admin `ui-check-10`, created with your approval): track and draft created, statement checks, stage statuses, blocked-run reasons, typed confirmation gates Apply and the request body is right (stand-in reply: the dev stack can't reach real databases); fixed statement numbering off by one and sideways scrolling on narrow screens | ✅ |

## Phase 11a checklist
- [x] Permissions `retention.read` (Viewer, Editor, Admin) and `retention.manage` (Admin), migration 0020
- [x] `app/adapters/retention.py`: PostgreSQL RANGE partitions on one date/timestamp column (14 and 17) and ClickHouse partitions with recorded date/time ranges; eligibility for a cutoff (never default or newest, cutoff not in the future); archive = DETACH, drop; at most 50 per change, one at a time, stop at the first failure; upcoming PostgreSQL partitions (day/week/month)
- [x] Worker tasks `datacore.retention.read` / `.change` (interactive queue): re-check permission, production block and management login; re-plan and act only on requested partitions still eligible; audited
- [x] API `/api/retention/...`: endpoints, tables, preview, apply (typed table name; "drop <table>" for drops), upcoming, create
- [x] Kafka `retention` read operation (topic retention.ms, retention.bytes, cleanup.policy) for the overview
- [x] UI: Retention page (endpoint picker, tables with partition key and TTL, partition preview with reasons and totals, archive/drop with confirmation, upcoming partitions, Kafka topic retention, links to the ClickHouse and Kafka pages for TTL/retention changes)

## Phase 11a test results (2026-12-14)
| Check | Result |
|---|---|
| Backend: 208 tests (3 new, Kafka retention check added), ruff, mypy --strict | ✅ |
| PostgreSQL 17: listing, eligibility reasons, future cutoff refused, wrong confirmation, ineligible/default partitions refused, archive keeps the data as a table, drop removes it, upcoming partitions created, clash with the default reported per partition, LIST tables unsupported; PostgreSQL 14 timestamptz bounds; production refused; Viewer can preview but not change; audit events | ✅ |
| ClickHouse: TTL and partition key listed, eligibility by recorded dates, unpartitioned-by-date refused, detach (in detached parts), drop, newest refused | ✅ |
| Frontend build, oxlint | ✅ (0 warnings) |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ (208 passed, no leaks, scans passed) |
| Browser (local test admin; stand-in replies because the dev stack can't reach real databases): table list, preview with pre-selected eligible partitions and totals, typed confirmation gates Archive, request body, results and refresh, no sideways scrolling | ✅ |

## Phase 11b checklist
- [x] `retention_policy` and `retention_policy_run`, migration 0021 (one running run per policy)
- [x] Runner (`app/modules/retention/runner.py`): cutoff from keep_days, owner/endpoint re-checks, re-plan, hold over the limit, pause on refusal or hold (scheduled), audit
- [x] Hourly scheduler entry `datacore.retention.policies` on the long-job worker; stuck runs marked interrupted after 3 h
- [x] API: list, create (table validated by the worker; "drop <table>" for drop), edit (owner becomes the editor; phrase for riskier changes), pause, resume, run now, delete (archive), runs
- [x] Redis: TTL coverage by prefix and bulk TTL for keys without one (≤10,000 keys, prefix pattern, typed pattern, Redis 7+ EXPIRE NX, non-production, management login, audited)
- [x] UI: Daily policies card (status, reason, last run, edit, run now, pause/resume, runs, delete), policy form on a table's partition screen, Redis key expiry panel

## Phase 11b test results (2026-12-15)
| Check | Result |
|---|---|
| Backend: 212 tests (4 new), ruff, mypy --strict | ✅ |
| Policies (PostgreSQL 17): drop needs the phrase, production and unknown tables refused, duplicate refused, run now held over the limit (not paused), succeeds after raising it (partitions detached), then "nothing"; riskier edits need the phrase; scheduled run held and paused; disabled owner refused and paused; paused not run; resume changes the owner and the next scheduled run succeeds; Viewer reads only; delete; audit events | ✅ |
| Policy (ClickHouse): run now archives due partitions | ✅ |
| Redis: coverage by prefix, dry run, wrong phrase, no-prefix pattern and too-short TTL refused, TTL set only on keys without one, production refused, Viewer can preview but not apply, audit | ✅ |
| Frontend build, oxlint | ✅ (0 warnings) |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ (212 passed, no leaks, scans passed) |
| Browser (local test admin; stand-in replies): paused policy with reason and last run, edit to drop gated by the phrase, request body; Redis scan, "Give these a TTL", preview, typed pattern gates apply, result, no sideways scrolling | ✅ |
| Scheduler | Entry registered; worker-transfer lists the task. First live tick is an hour after the scheduler starts (sweep tested by direct call). |

## Phase 12a checklist
- [x] `endpoint_metric`, `monitored_service`, `monitored_service_link`; permissions `monitoring.read` (Viewer, Editor, Admin) and `monitoring.manage` (Admin), migration 0022
- [x] Figures (`app/adapters/monitoring.py`), read by the scheduled health sweep after each healthy check with the read-only login and kept 48 h: PostgreSQL sessions, active, over 5 min, waiting on locks, hidden; ClickHouse running queries and memory; Redis memory and clients; Kafka/Redpanda total lag for at most 50 groups. A failed read is stored as a message and never changes health.
- [x] API (`app/api/monitoring_api.py`): endpoints with latest figures, figure history (≤48 h), background jobs (queues and workers need org-wide `monitoring.read`; failed or stuck runs only for endpoints in scope), service map (create, edit, delete, add or remove links; audited)
- [x] UI: Monitoring page with Endpoints (health tally, filters, per-environment lists, trend chart or table per measure), Background jobs, Services; ECharts loaded only when a trend opens

## Phase 12a test results (2026-12-15)
| Check | Result |
|---|---|
| Backend: 216 tests (4 new), ruff, mypy --strict, alembic check | ✅ |
| Figures from real PostgreSQL 17, ClickHouse, Redis and Kafka (a group with lag 18) via the scheduled sweep; unreachable endpoint gets no figures; a failed read is stored as a message without changing health; history ≤48 h (49 refused); rows older than 48 h purged | ✅ |
| Scope: a viewer scoped to one environment sees only its endpoints and runs, gets 404 on others' history, no queues or workers; an org-wide viewer sees queues and workers but can't change services; failed retention run and silent transfer listed for the admin | ✅ |
| Services: control characters and duplicate names refused; wrong link type for the engine, missing name and non-numeric Redis database refused; duplicate link refused; whole-endpoint links drop the name; scoped viewer sees only in-scope links and no hidden count, and gets 403 on every change; services with no visible links hidden from scoped viewers only; edit, remove link, delete; five audit actions | ✅ |
| Frontend build, oxlint | ✅ (0 warnings; ECharts in its own lazily loaded chunk) |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ (216 passed, no leaks, scans passed) |
| Browser (local test admin): live page lists real dev endpoints and their health; with stand-in replies: health tally, per-engine figure summaries (hidden PostgreSQL sessions, partial Kafka groups, figure error, unhealthy detail), trend chart with tooltip and table view, background jobs, services, link form narrows types by engine and sends the right body, delete needs a second click; no sideways scrolling | ✅ |
| Live worker status | ✅ All three dev workers answer with their queues |

## Phase 12b checklist
- [x] Shared Prometheus inspected read-only (label names and values only): servers carry `host` (gear5, ghostnode, tsukuyomi, data-prod, gogreen), containers the cAdvisor `name`; node, cAdvisor and per-engine exporter jobs exist
- [x] Settings: `DATACORE_PROMETHEUS_URL`, optional `_USERNAME` and `_SECRET_REF` (Infisical reference; bearer token when no username), label names (`host`, `name` by default), `DATACORE_GRAFANA_URL`, `DATACORE_METRICS_ENABLED`, `DATACORE_METRICS_TOKEN`
- [x] Client (`app/integrations/prometheus.py`): fixed queries only (server CPU, memory, fullest disk, load; container CPU and memory; engine exporter up), checked and quoted label values, 2 MB response cap, login never echoed
- [x] Worker tasks `datacore.monitoring.prometheus` (`monitoring.read` on the endpoint; mapping read from DataCore's database) and `datacore.monitoring.labels` (`monitoring.manage`); interactive queue
- [x] `monitoring_target` and `grafana_link`, migration 0023; mapping and links audited
- [x] Grafana links must use the configured Grafana scheme and host, under its path; environment links need `monitoring.read` on the environment, endpoint links on the endpoint
- [x] `/metrics` outside `/api` (never proxied by the web frontend), off by default, optional bearer token; request counts and durations by route template and status, plus process metrics
- [x] `deployment/compose.monitoring.yaml`: only the interactive worker joins `central_monitoring`
- [x] UI: per endpoint, "Server and container" figures, trend and exporter status, admin mapping form (hosts and containers read from Prometheus), Grafana links per endpoint and environment

### Owner steps to turn it on (on the server)
1. In `deployment/.env`: `DATACORE_PROMETHEUS_URL=http://prometheus:9090` (the container name on `central_monitoring`; adjust if different) and `DATACORE_GRAFANA_URL=<your Grafana address>`.
2. Start with the override: `docker compose -f compose.yaml -f compose.monitoring.yaml up -d`.
3. Optional, DataCore's own metrics: set `DATACORE_METRICS_ENABLED=true` and a `DATACORE_METRICS_TOKEN`, then add a scrape job to your Prometheus (Prometheus must be able to reach the API container, e.g. by attaching the API to a shared network):
   ```yaml
   - job_name: datacore
     metrics_path: /metrics
     authorization: { credentials_file: /etc/prometheus/datacore-token }
     static_configs: [{ targets: ["<datacore api>:8000"] }]
   ```
4. In DataCore → Monitoring, open each endpoint and link it to its host (and container).

## Phase 12b test results (2026-12-15)
| Check | Result |
|---|---|
| Backend: 222 tests (6 new), ruff, mypy --strict, alembic check | ✅ |
| Real Prometheus v2.55.1 (throwaway container): instant and range queries, label values, a bad query refused, unreachable address refused | ✅ |
| Stand-in Prometheus requiring basic auth: exact queries with the mapped host and container, exporter job per engine, login header on every request, wrong login refused without echoing the token, range step, unknown measure and over-48 h refused, unsafe label values dropped or refused (422) | ✅ |
| Permissions: org-wide viewer reads but can't map or list labels (403); viewer of another environment gets 404; mapping set and cleared audited | ✅ |
| Grafana links: other host, other scheme, outside the base path, embedded login and `javascript:` refused; environment and endpoint links; scoped viewer sees only its own and can't change them; audited | ✅ |
| `/metrics`: off → 404; token required (401 without or wrong); route templates such as `/api/monitoring/endpoints/{eid}/figures`; token not in output | ✅ |
| Frontend build, oxlint | ✅ (0 warnings) |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ (222 passed, no leaks, scans passed) |
| Browser (local test admin; dev API and worker briefly restarted with a Grafana address and a placeholder Prometheus address, then put back): server and container figures, exporter badge, server trend, change mapping (hosts and containers listed, request body), Grafana links per environment and endpoint (`noopener`), add link request body, no sideways scrolling | ✅ |
| Compose override `compose.monitoring.yaml` | ✅ `docker compose config` valid; not started here (the `central_monitoring` network exists only on the server) |

## Phase 13a checklist
- [x] `approval_request`, `approval_decision`, `approval_policy` (migration 0024); permissions `approval.decide` (environment-scoped) and `approval.policy.manage`, both granted to Admin; `audit.read` now covers the whole audit trail
- [x] Plan fingerprint: SHA-256 over canonical JSON of kind, environment, endpoint and plan; plans holding secret-looking fields are refused
- [x] Rules: requester never decides; dual = two different approvers; reject needs a comment; pending requests lapse after 7 days, approvals after 24 hours; one request per requester and plan; a policy tightened while pending raises what's needed
- [x] `consume` (worker) and `check_usable` (API): requester only, same kind/environment/endpoint, recomputed fingerprint, not expired, current policy still met; marked used under a row lock; denied uses audited
- [x] Every step audited with `approval_ref` (request, approve, reject, cancel, expire, use, policy changes)
- [x] Email to eligible approvers (`notify_approvers`, called by modules after commit in 13b/13c): summary and link, no plan
- [x] Audit viewer: filters (action, target, outcome, dates), paging, chain check, CSV export capped at 10,000 rows with formula-safe cells; export and check audited
- [x] Limited app role (`app/core/db_role.py`, run by the migrate service): no DDL, no UPDATE/DELETE/TRUNCATE on `audit_event`, no writes to `alembic_version`; password sent as a SCRAM verifier only; API and workers connect as it (KI-012)
- [x] Audit & Approvals page: approvals inbox (detail, exact plan, decide, cancel), audit trail (needs `audit.read`), policies (lowering a production policy asks to confirm)
- [ ] No module creates requests yet: production stays blocked until 13b/13c connect them

## Phase 13a test results (2026-12-16)
| Check | Result |
|---|---|
| Backend: 226 tests (4 new), ruff, mypy --strict, alembic check | ✅ |
| Approval rules: no approval outside policy, secret-looking plan refused, short reason refused, same plan reuses the request, requester can't decide (403), outsider sees nothing (404), reject needs a comment, single and dual approval, second decision by the same approver refused, policy tightened while pending raises what's needed, requester-only cancel, expiry | ✅ |
| Using an approval: not yet approved, other employee, changed plan, other kind, policy tightened after approval and second use all refused and audited; the exact plan used once | ✅ |
| Environment-scoped approver: decides in their environment, can't see another (404); approver emails exclude the requester | ✅ |
| Audit viewer: `audit.read` required (403), action/target/outcome filters, paging, bad filter 422, CSV with formula-safe cells, export audited with its filters, chain check | ✅ |
| Limited role: no UPDATE/DELETE/TRUNCATE on `audit_event`, no CREATE/ALTER/DROP TRIGGER, no `alembic_version` writes, normal reads and audit appends work, stored as SCRAM, repeatable, bad name/short password/owner name refused | ✅ |
| Frontend build, oxlint | ✅ (0 warnings) |
| Full run with scans (gitleaks, Trivy, SBOM) | ✅ (226 passed, no leaks, scans passed). First attempt: Trivy found CVE-2026-150246 (HIGH) in Debian `login.defs`/`passwd` from a cached image layer; rebuilt without cache to 1:4.17.5-0+deb13u1. Second attempt: Docker Hub DNS timeout; third passed |
| Dev stack: migrate prints "app role: datacore_app ready"; API connects as `datacore_app` | ✅ |
| Browser (local test admin): real audit trail (742 records, chain intact), denied-sign-in filter and export link, record detail; real policies for all environments with production defaults; lowering a production policy asks first (stand-in save); approvals inbox, plan, fingerprint, decisions, reject needs a comment, approve and cancel request bodies (stand-in replies); no sideways scrolling | ✅ |

## Phase 13b checklist
- [x] Production blocks removed from PostgreSQL, ClickHouse, Redis and Kafka changes and from SQL writes; the environment's approval policy decides (D-097)
- [x] Operation → kind mapping (`app/modules/approvals/plans.py`); cancellation, client kill and previews never need approval
- [x] API: 409 `approval_required` without approval; a reason creates the request (202) and emails approvers; an approved request id runs it after `check_usable`
- [x] Worker: re-checks the policy and calls `consume` with the plan rebuilt from the job before connecting; refusals audited
- [x] SQL: preview reports the approval needed; `POST /sql/write/request`; run needs the approved id plus preview and typed confirmation; production writes need `sql.query.production`
- [x] UI: "needs approval" dialog for any engine change (shared change hook); Run it now on approved engine requests (with show-once passwords); approved SQL opens in the workspace to run; workspace asks for approval inline
- [x] Transfers, migrations, retention policies and Redis bulk delete: 13c

## Phase 13b test results (2026-12-16)
| Check | Result |
|---|---|
| `test.sh --keep-running` (full, scans) | 229 passed (3 new in `test_approval_runs.py`; old production-block tests updated to expect approval); frontend build OK; oxlint 0 warnings; gitleaks no leaks; Trivy/SBOM "Scans passed"; "All checks passed" |
| End-to-end (real PostgreSQL 14) | Production create_user → 409, with reason → 202 request; running before approval, with changed params, or by someone else refused; run after approval creates the user once; a second run refused; policy "none" lets it through; non-production policy can require it. SQL: preview shows the approval needed, request → approve → run with typed confirmation; changed statement and reuse refused; DELETE needs two approvers |
| Worker | Production change queued without an approval refused ("needs an approved request") for PostgreSQL, ClickHouse, Redis |
| Browser (stand-in replies for changes) | "Needs approval" dialog on Create user, reason sent, neutral "Sent for approval" notice; Run it now sends the approved params plus request id and shows the password once; approved SQL opens in the workspace (SQL in history state, not the URL) with write mode, preview, typed confirmation, approval_id; workspace inline request form posts to `/sql/write/request`; no sideways scrolling. After the run, the notice styling changed (frontend only): rebuilt, oxlint 0 warnings |

## Phase 13c checklist
- [x] Shared API gate `approval_gate` (engine changes use it too) and worker helper `use_sync`; `aconsume` for policy activation in the API (D-099)
- [x] Transfers: production endpoints usable; kind and deciding environment per D-099; first run uses the approval; resume only under its own approval; `transfer.approval_id`
- [x] Migrations: production runs approved per run (script and checksum in the plan); no production dry runs, lower stage first; `migration_run.approval_id`; approval used in the same commit as "running"
- [x] Retention: apply, create and Redis TTL gated; worker uses the approval before acting
- [x] Redis bulk delete with dry run, key limit, complete-scan rule, typed phrase (new)
- [x] Policies: approved definition, paused until activated, re-approval on change, runner check; `retention_policy.approval_id/approved_sha256`
- [x] Migration 0025
- [x] UI: approval dialog on transfer start, migration runs, retention changes and policies; Audit & Approvals runs approved transfers (re-check then start), migrations, retention changes, bulk deletes and activates policies; Redis bulk delete panel; policy "needs approval" note; outdated "Phase 13" texts replaced (also on the PostgreSQL, ClickHouse and Redis pages left over from 13b)

## Phase 13c test results (2026-12-16)
| Check | Result |
|---|---|
| `test.sh --keep-running` (full, scans) | 233 passed (4 new 13c tests; old production-block tests updated); frontend build OK; oxlint 0 warnings; gitleaks no leaks; Trivy/SBOM "Scans passed"; "All checks passed" |
| Transfers (real PostgreSQL 14 → 17) | Production → lower: 409 without approval, request filed against the source environment (dual), two approvals, fresh preview, start with approval id → 1,200 rows copied; request used; a second start with it refused; `transfer.approval_id` recorded |
| Migrations (real PostgreSQL 17) | Production dry run refused; production run refused until applied on the lower stage; 409, request (plan has script, stage, database), approve, typed database name required, run succeeded; destructive recovery needs dual; `migration_run.approval_id` recorded |
| Redis bulk delete (real Redis) | Dry run counts and changes nothing; no-prefix pattern refused; key limit required and enforced; typed phrase required; 25 keys deleted; production 409 → dual request → two approvals → changed limit refused, approved run deletes 5, reuse refused; audited |
| Retention policies (real PostgreSQL 17) | Production policy 409 without reason; with reason saved paused, "needs approval"; resume and Run now refused; activation by approver refused, by requester after approval → active, Run now succeeds; rename needs nothing; keeping less → 409, then paused awaiting a new approval, runs refused |
| Browser (stand-in replies for changes) | Redis bulk delete panel: preview, delete disabled until limit and phrase, production note, approval dialog → neutral "Sent for approval"; Audit & Approvals: Apply it now (database typed), Delete the keys now (phrase typed), Activate the policy, transfer re-check then Start, each sending the approved plan and request id; no sideways scrolling |

## Phase 14a checklist
- [x] `compose.prod.yaml`: no dev services, non-root read-only containers, limits, health checks, log rotation, private networks, no published API port
- [x] Secrets from Infisical at start (`app/core/bootstrap.py`), least privilege per service; only the identity's client secret on the host
- [x] Redis password through a memory-only volume; broker persistence (AOF, noeviction)
- [x] App role in production (KI-012); app password kept once (in the app URL)
- [x] Production settings refuse dev defaults (URLs, passkeys, cookies, SMTP, metrics token)
- [x] Forwarded-IP spoofing fixed (KI-108)
- [x] Base images pinned by digest (KI-014)
- [x] Monitoring network add-on and scrape job documented (KI-098)
- [x] `prod-smoke.sh` added to `test.sh`; `docs/DEPLOYMENT.md`

## Phase 14a test results (2026-12-16)
| Check | Result |
|---|---|
| `test.sh` (full, scans) | 240 backend tests passed (7 new in `test_bootstrap.py`); ruff, mypy clean; frontend build OK, oxlint 0 warnings; dev stack acceptance OK with the nginx change; gitleaks no leaks; Trivy/SBOM "Scans passed"; "All checks passed" |
| `prod-smoke.sh` (step 4 of `test.sh`) | 21/21: production stack healthy against a stand-in Infisical and PostgreSQL 17; no secret in `docker inspect` or logs; all containers non-root, read-only, unprivileged; API port unpublished; only workers hold the Infisical client secret, only migrate the owner login; app connects as `datacore_app`, which can't change the audit trail; Redis refuses unauthenticated clients and restarts with its memory-only config; a client-sent X-Forwarded-For doesn't reach the audit trail; `/metrics` needs the token; a missing secret stops startup with exit 78, naming the secret only |

## Phase 14b checklist
- [x] Traefik v3 on the NetBird address only (443, 80 → 443), file provider, no Docker socket, non-root, read-only
- [x] Let's Encrypt via Cloudflare DNS-01; token from Infisical as a memory-only file
- [x] TLS 1.2+, strict SNI, HSTS
- [x] Real client address through Traefik → nginx → API (KI-018)
- [x] Engine TLS pinning for PostgreSQL, ClickHouse, Redis (KI-029)
- [x] `check-endpoints` connectivity check (allowlist, TCP, audited connection test)
- [x] Smoke test covers HTTPS, redirect, headers, TLS floor, published ports, client address

## Phase 14b test results (2026-12-16)
| Check | Result |
|---|---|
| `test.sh` (full, scans) | 244 backend tests passed (4 new: connectivity report against real PostgreSQL 14, Redis TLS pinning, dial-address rule, secret files); ruff, mypy clean; frontend build OK, oxlint 0 warnings; dev stack acceptance OK; gitleaks no leaks; Trivy/SBOM "Scans passed"; "All checks passed" |
| `prod-smoke.sh` (step 4) | 25/25: Traefik healthy and serving HTTPS on the bind address only; HTTP → HTTPS redirect; HSTS and CSP; TLS 1.1 and older refused; only Traefik publishes ports, no Docker socket mounted; the API records the client address Traefik saw, never a forged X-Forwarded-For; all 14a checks still pass |
| `check-endpoints` (integration) | healthy endpoint → network ok, healthy, audited as `endpoint.test` by system; closed port → unreachable, skipped; off-allowlist host → not allowed; CLI exits 1 while anything is unhealthy and prints no password |
| Not testable locally | Let's Encrypt issuance via Cloudflare (needs the real domain and token); TLS to real engines (none use TLS yet, KI-011/KI-032) |

## Phase 17b checklist
- [x] `clickhouse_users.py`: users, roles, grants and the privilege tree from system tables; access summary per user and database (full, partial, other); plan builder (GRANT/REVOKE diff on `db.*`), fingerprint, apply with re-check
- [x] Same six ops as 17a on the ClickHouse change route; previews allowed everywhere and not audited; changes audited with before and the statements
- [x] Delete: typed name, grants listed, DROP USER
- [x] Safety: own logins, `default`, config-file users and administrative users (direct or via role) refused by the worker; identifiers quoted, privileges from a fixed list; never `*.*`; approvals bound to the exact statements
- [x] Users tab on ClickHouse endpoints: list with login state and access per database, Create user, Edit access, Delete; password shown once

## Phase 17b test results (2026-12-17)
| Check | Result |
|---|---|
| `tests/unit/test_clickhouse_users.py` | 9 passed: registration, permissions, approval kinds and unaudited previews; request validation (custom-only privileges, fixed list, typed confirmation, fingerprint); summary levels incl. the ALTER group; partial (table grants, table revokes of `*.*`, database revokes of `*.*`); create plan for all databases; diff-only edits; notes for `*.*`, roles and other privileges; hostile database names quoted; protected users; fingerprint binds the statements |
| `tests/integration/test_clickhouse_users.py` (ClickHouse 26.5) | 2 passed: create read-only on all databases (password works, SELECT yes, INSERT no, a table created later readable), wrong or stale fingerprint refused (a database created after the preview), edit to read-write adds only the missing GRANT, custom and no-access diffs, hand-made table grants, ALTER group and `*.*` with a table revoke read correctly and fixed by one GRANT, `*.*` revoke note, delete with typed confirmation (login gone), audit with before and without the password; protected users (own login, admin via role) refused, reserved names, roles and bad names refused for create, production changes need approval (409), a `clickhouse.read`-only user lists but can't plan. Existing `test_clickhouse_admin.py` still passes |
| Frontend build, lint | ✅ oxlint 0 warnings |
| Browser, throwaway stack (project `dc17b-demo`, port 18180, disposable ClickHouse 26.5) | Users tab lists users with login state and access per database (`legacy_etl`: `analytics: Custom*` for a table grant, `sales: Custom`); DataCore's login and a user that is admin through a role are protected. Create `bi_reader`, read-only, All databases: 4-statement preview, password shown once, user logs in and reads, INSERT refused, a table created later is readable, ClickHouse stores only the hash. Edit to read-write on `sales`: form pre-filled, preview shows one GRANT, other databases unchanged. Delete `legacy_etl`: grants listed, DROP USER only, button disabled until the full name is typed, user gone. Audit has create/edit/delete with before and statements, previews not audited; password absent from audit, container logs and ClickHouse's query log |
| Full suite (`ci.sh test`, own project `datacore-17b` and ports, `DATACORE_ENDPOINT_ALLOWED_NETWORKS='[]'`) | On main 73ccec6: 295 backend tests passed; ruff, mypy, alembic check clean; frontend OK; dev stack acceptance and engine E2E OK; production smoke passed; gitleaks no leaks; Trivy and SBOM "Scans passed"; "All checks passed" |

## Phase 17 follow-up (2026-12-17, D-127)

- CREATEDB-only PostgreSQL roles: delete allowed with a warning, edit still refused; new integration test `test_createdb_only_role_is_delete_only`.
- Users tab and access preview read databases four at a time (`PARALLEL_READS`); about 3 s instead of 5.7 s on the 12 staging databases.
- The create/edit/delete form scrolls into view when it opens (PostgreSQL and ClickHouse).
- Checked in the dev stack against staging; backend suite rerun in containers.

## Phase 16c checklist
- [x] `policy_setting` overrides and `settings.manage` (Admin), migration 0029; applied on every request and in the SQL history purge
- [x] `PUT /api/settings/policies/{key}` within fixed bounds, reset to config, audited before/after
- [x] Organization-wide approval requests (`environment_id` optional), kind `org_two_factor`; `POST /api/settings/two-factor/request` and `/apply`
- [x] SQL workspace starts from the policy defaults (`GET /api/sql/defaults`)
- [x] Settings page: Change/Reset per policy, Request change for two-factor, Apply now once approved
- [x] Fixed: silent worker gave a 500 on the Settings page (RPC socket timeout)

## Phase 16c test results (2026-12-17)
| Check | Result |
|---|---|
| Targeted backend run (lint, mypy, alembic check, downgrade to 0028 and back, `test_policy_settings.py`, settings, approvals, roles, access, audit, unit) | ✅ 128 passed, 2 skipped (need target databases) |
| Frontend type-check, build, lint | ✅ |
| Full suite (`ci.sh test`, allowlist forced empty, KI-129) | 268 backend tests passed; frontend OK; dev E2E and production smoke passed. gitleaks: 3 values, all in the git-ignored `deployment/secrets/dev-secrets.json` (KI-129). Trivy flagged DS-0002 only in other sessions' worktrees in a hidden folder of the checkout (KI-133); with those skipped, Trivy (filesystem and images) and SBOMs passed |
| Browser, fresh demo stack (port 18080), two admins | Change and Reset of the lockout threshold ("Changed here" shown); two-factor Request change created an organization-wide request, listed to the second admin as "Whole organization" and approved; Apply now set two-factor to No; six audit events (two policy changes; request, approve, use; the two-factor change) |

## Phase 17a checklist
- [x] `postgres_users.py`: per-database facts (ACLs, owners, default ACLs), access summary per user and database, plan builder (GRANT/REVOKE diff, ALTER DEFAULT PRIVILEGES, owner rights kept), fingerprint, apply per database with re-check
- [x] Ops `users_overview`, `access_preview`, `create_user_with_access`, `set_user_access`, `drop_user_preview`, `drop_user` on the existing change route; previews allowed everywhere and not audited; changes audited with before (access per database) and after (statements)
- [x] Delete: typed name, owned objects listed, REASSIGN OWNED to a picked role then DROP OWNED in every database with objects or privileges, then DROP ROLE; refused when it owns objects and no role is picked, or has some in databases DataCore can't reach
- [x] Safety: protected roles (own logins, `postgres`, `pg_*`, superusers, administrative roles) refused by the worker; identifiers only via `sql.Identifier`; approvals bound to the exact statements; create and delete need both role and privilege management (API and worker)
- [x] Users tab: list with login state and access per database, Create user (name, level radio, custom checkboxes, database dropdown with "All databases" and its note), Edit access (pre-filled, preview, apply), Delete (reassign dropdown, typed confirmation); generated password shown once

## Phase 17a test results (2026-12-17)
| Check | Result |
|---|---|
| `tests/unit/test_postgres_users.py` | 17 passed: read-only plan from nothing (database, schemas, `ON ALL`, default privileges per creator), nothing to do when the state matches and summary says read-only, upgrade only adds, "no access" only revokes, partial grants completed and summarised as custom, owner rights kept (note instead of REVOKE ON ALL), unsettable creator becomes a note, user-owned objects skipped, hostile names quoted, bad specs refused, typed confirmation and fingerprint required, fingerprint binds the statements, permissions, approval kinds, previews unaudited |
| `tests/integration/test_postgres_users.py` (PostgreSQL 14 and 17) | 3 passed: read-only user on one database (login works, SELECT yes, INSERT no, other database no, a table created later readable, re-plan empty, overview level), stale fingerprint refused, edit to read-write (only GRANTs) and back (only REVOKEs), custom; all databases incl. a new schema and table created later; delete with typed confirmation; delete refused while it owns a table (other users' default privileges for it are not counted), unknown heir refused, REASSIGN to a picked role then drop (table kept, new owner); audit has before/after and no password. Protected roles (own login, `postgres`, superuser, `pg_monitor`) refused for plan and delete; reserved and existing names refused for create; Viewer sees the list but can't plan; role management without privilege management can't create or delete (API and worker); production previews work and changes need approval (409, and the worker refuses without one); a wrong fingerprint is refused by the worker and nothing is dropped |
| Frontend type-check, build, lint | ✅ oxlint 0 warnings |
| Browser, throwaway stack (project `dc17a-demo`, port 18180, disposable PostgreSQL 17 target) | Users tab lists users with login state and access per database (superuser shown as such, DataCore's login protected); Create user `bi_reader`, read-only, All databases: 33-statement preview, password shown once, user logs in and reads, a table created later is readable, INSERT refused; Edit to read-write on one database previews only 7 GRANTs; Delete of a user owning a table lists it, refuses without an heir, reassigns to the picked role (table kept, owner changed), role gone; audit shows before/after, password absent from audit and logs. Found and fixed: default-privilege entries counted as owned objects; superusers shown as "Custom" |
| Full suite (`ci.sh test`, own project `datacore-17a` and ports, `DATACORE_ENDPOINT_ALLOWED_NETWORKS='[]'`) | Rebased on 16b (16daae2): 284 backend tests passed; ruff, mypy, alembic check clean; frontend OK; dev stack acceptance and engine E2E OK; production smoke passed (45 ok); gitleaks no leaks; Trivy and SBOM "Scans passed"; "All checks passed" |

## Phase 16b checklist
- [x] `role.manage` permission (Admin) and `role.archived_at`, migration 0028
- [x] Create, edit, archive, restore and delete custom roles (`access/roles.py`, `/api/roles`), with escalation, self-change, last-admin and holder checks; audited before/after
- [x] Archived roles refused for new grants and hidden from the role pickers
- [x] Roles page: list with holders, permission picker grouped by area (permissions you don't hold are locked)

## Phase 16b test results (2026-12-17)
| Check | Result |
|---|---|
| Targeted backend run (lint, mypy, alembic check, downgrade to 0027 and back, `test_custom_roles.py`, `test_access_flow.py`, `test_audit_db.py`, `test_settings.py`, unit) | ✅ 124 passed |
| Frontend type-check, build, lint | ✅ |
| Full suite (`ci.sh test`) | 264 backend tests passed; frontend OK. First run: the dev-stack E2E check expecting "No networks are allowed" failed because `deployment/.env` now sets an endpoint allowlist for staging (another session's work, not 16b). Re-run with `DATACORE_ENDPOINT_ALLOWED_NETWORKS='[]'` for the test stack: dev E2E and production smoke passed. gitleaks then flagged 3 values, all in `deployment/secrets/dev-secrets.json` (git-ignored staging passwords file, never committed); Trivy (filesystem and images) and SBOMs run separately: passed |
| Browser, fresh demo stack (port 18080) | Roles in the sidebar; built-in roles listed read-only with holder counts; created, edited, archived (hidden from the invite role picker), restored and deleted a custom role; permissions grouped by area; five `role.*` audit events recorded |

## Phase 16a checklist
- [x] `settings.read` permission (Admin), migration 0027
- [x] `GET /api/settings`: integrations (API and worker side), effective policies with their source, audit log size; secrets only as set/not set
- [x] `POST /api/settings/test/{secrets,smtp,prometheus,grafana}`: worker-side tests, SMTP to the admin's own address, audited, rate-limited
- [x] Settings page; sidebar placeholder removed, item shown only with `settings.read`

## Phase 16a test results (2026-12-17)
| Check | Result |
|---|---|
| Targeted backend run (lint, mypy, alembic check, `test_settings.py`, `test_audit_db.py`, `test_access_flow.py`, unit) | 4 new tests pass: no secret values in the page, Viewer and signed-out refused, all four tests pass against stub Prometheus/Grafana and audited, failures explain why, page loads when no worker answers |
| Frontend type-check, build, lint | ✅ |
| Full suite (`ci.sh test`, isolated from the dev stack) | 260 backend tests passed; frontend OK; dev stack OK; production smoke 45/45; gitleaks no leaks. Trivy then failed on CVE-2026-38754 (HIGH, busybox in the frontend's Alpine base, published after the cached `apk upgrade` layer was built; unrelated to 16a). Rebuilt the frontend image without cache (busybox 1.37.0-r33) and re-ran the scans: "Scans passed" |
| Browser, fresh demo stack (port 18080) | Settings in the sidebar for an admin, no phase placeholder; worker details shown (secret provider, allowed network); test email arrived in Mailpit for the admin only; secret store, Prometheus and Grafana tests fail with clear reasons where not set up; badge wrapping fixed |

## Phase 15a checklist
- [x] `setup_code` table (migration 0026) and `app.cli setup-code`
- [x] `GET /api/setup/status`, `POST /api/setup` (code check, admin grant, sign-in, audit)
- [x] Setup page; sign-in page sends a fresh install there
- [x] Release checks: status route allowed as public; setup closed once an admin exists

## Phase 15a test results (2026-12-17)
| Check | Result |
|---|---|
| Targeted backend run (lint, mypy, alembic check, `test_setup.py`, `test_auth_flow.py`, unit) | 117 passed; 6 new: admin created and setup closed for good, no or wrong code refused and counted (5-try limit), expired code, weak password or bad email keeps the code, cross-site refused, 4 concurrent attempts create exactly one admin |
| Frontend type-check, build, lint | ✅ |
| Browser, fresh demo stack | sign-in page leads to setup; wrong code refused; right code creates the admin and opens 2FA enrolment; afterwards setup is closed (page redirects, status false, `setup-code` refuses); audit shows code issued, denied attempt, employee created, setup complete, login |
| `test.sh` (full, scans) | 256 backend tests passed (first run: the migration-revision test still expected 0025; updated to 0026 and to check the new table); ruff, mypy, alembic check clean; frontend OK; dev stack OK; production smoke 45/45; gitleaks no leaks; Trivy and SBOM "Scans passed"; "All checks passed" |

## Phase 14e checklist
- [x] Black-box security checks against the production stack (TLS, headers, cookies, default deny, CSRF, cross-site, errors, body size, scoped Viewer, rate limits)
- [x] k6 load test (typical and peak reads, worker round trips) with per-endpoint report
- [x] OWASP ZAP baseline and API scans
- [x] Findings fixed: edge rate limit (KI-123), Origin check (KI-124), monitoring latency (KI-127)
- [x] Release candidate checklist (docs/RELEASE_CHECKLIST.md)

## Phase 14e test results (2026-12-17)
| Check | Result |
|---|---|
| `release-check.sh` | 70 ok: 45 smoke checks, 21 security checks, load and ZAP checks. Load: typical 15/s p95 34 ms, peak 50/s p95 27 ms (max 1.0 s), 0 errors of 2,385, job round trip p95 240 ms, API CPU max 68% of its 1 CPU; per endpoint p95 17–22 ms, `/api/monitoring/jobs` 624 ms (one inspection per 10 s). Edge limit: 117 of 300 burst requests refused with 429, recovered after 3 s. ZAP baseline 0 failures, 7 warnings; API scan 0 failures, 1 warning (KI-126) |
| `test.sh` (full, scans) | 250 backend tests passed (2 new: foreign Origin refused, shared worker inspection); ruff, mypy clean; frontend OK; dev stack OK; production smoke 45/45; gitleaks no leaks; Trivy and SBOM "Scans passed"; "All checks passed" |

## Phase 14d checklist
- [x] CI runner image and `ci.sh` (checks and release images) that fit the shared Jenkins host
- [x] Build job: checks every PR and push, pushes `sha-` images from `main`, never overwrites
- [x] Deploy job: by hand, approval, pinned host key, digest check, backup first
- [x] `deploy.sh` with release record and schema-aware rollback, tested in the smoke run
- [ ] Owner setup and first real build and deploy (KI-118)

## Phase 14d test results (2026-12-17)
| Check | Result |
|---|---|
| Full suite through the CI runner (`ci.sh test`, as the build job runs it: host network, workspace at its path, CI ports and subnets) | 248 backend tests passed; ruff, mypy clean; frontend build and oxlint 0 warnings; dev stack acceptance OK on CI ports; production smoke 45/45 ok; gitleaks no leaks |
| Deploy test in `prod-smoke.sh` (7 new checks, throwaway registry) | refuses a digest mismatch and leaves the stack alone; backs up first, pulls, rolls out, records `release.vars`; api/frontend run the pulled images; DataCore answers; no secret in output. Found and fixed KI-122 (redeploy broke `file-secrets`) and two deploy.sh bugs on the way |
| Scans after the runner image's DS-0002 suppression | Trivy fs and the three images clean, "Scans passed" |
| `tests/unit/test_bootstrap.py` | 8 passed (rewrite of a read-only secret file added) |
| Jenkinsfiles | Groovy syntax check passed; not yet run on the real Jenkins (KI-118) |

## Phase 14c checklist
- [x] Encrypted backup (age public key; private key offline) with checksum and manifest from one snapshot
- [x] Backup reads with the app role; local copies pruned; cron wrapper for the owner's rclone upload
- [x] Restore into an empty database only, typed confirmation, verification of chain, counts and audit head
- [x] Backup and restore cycle in `prod-smoke.sh`
- [x] Runbooks: backups, restore, upgrades, secret rotation, incidents, disk pressure, certificates

## Phase 14c test results (2026-12-16)
| Check | Result |
|---|---|
| `test.sh` (full, scans) | 248 backend tests passed (4 new in `test_backup_ops.py`); ruff, mypy clean; frontend build OK, oxlint 0 warnings; dev stack acceptance OK; gitleaks no leaks; Trivy now also scans the backup image, "Scans passed"; "All checks passed" |
| `prod-smoke.sh` backup/restore (13 new checks, 38 in total) | `backup.sh` writes the encrypted dump, checksum and manifest; the file is age-encrypted with no PostgreSQL header; manifest has the audit head and holds no secret; restore refuses without the typed name, with the wrong key, into a non-empty database, and for a changed file; restore into an empty database verifies chain, counts and audit head; the app role works on the restored database and still can't delete audit events; no secret in restore output |

## How to run (dev)
```
./deployment/scripts/dev-init-env.sh                # once: random local secrets into deployment/.env
docker compose -f deployment/compose.yaml up -d --build --wait
# UI: http://localhost:8080 (passkeys need a domain, not 127.0.0.1)   API docs: http://127.0.0.1:8000/api/docs
./deployment/scripts/test.sh                         # ALL checks, in containers (required before phase acceptance)
./deployment/scripts/test.sh --no-scan --keep-running  # faster loop; leaves the stack up
./deployment/scripts/test.sh --backend-only          # backend lint/types/tests only
# first admin: printf '%s\n' "$PW" | docker compose -f deployment/compose.yaml exec -T api python -m app.cli create-employee --email you@example.com --name "You" --role admin
# dev mail inbox (invitations, resets): http://127.0.0.1:8025
# connection tests in dev: put passwords in deployment/secrets/dev-secrets.json ({"project/env/path/KEY": "value"}, gitignored)
# and set DATACORE_ENDPOINT_ALLOWED_NETWORKS='["<cidr>"]' in deployment/.env; by default every connection is refused
./deployment/scripts/scan.sh                         # security scans only
```
`test.sh` runs everything in local containers: backend lint/types/tests against a disposable PostgreSQL 17 (removed afterwards, because audit rows can't be deleted), frontend build and lint in Node 22, compose acceptance (health, proxy, SPA routing, worker E2E, secret-free logs), and the security scans. Last full run, 2026-12-15: **all checks passed**.

## Handoff summary (for a new session)
- Repo root: `/home/druv/Desktop/datacore`. Docs live in `docs/`.
- Read in this order: BUILD_STATUS → DECISIONS → KNOWN_ISSUES → IMPLEMENTATION_MAP. Read ARCHITECTURE.md for design and SPEC.md/SEC.md only when needed.
- Phases 2a, 2b and 2c are accepted (Phase 2 complete except 2d, deferred, D-022). Phase 3 is approved (D-039–D-045). 3a is accepted (D-047); 3b is accepted (D-051): Phase 3 is complete. Phase 4 is approved and split (4a read-only, 4b changes); 4a is accepted (D-055); 4b is accepted (D-058): Phase 4 is complete. Phase 5 is approved and split (D-059); Phase 5 is complete (5a D-060, 5b D-062). Phase 6 is approved and split (D-063); Phase 6 is complete (6a D-064, 6b D-066). Phase 7 is approved and split (D-067); 7a is accepted (D-068); Phase 7 is complete (7a D-068, 7b D-070). Phase 8 is approved and split (D-071); 8a is accepted (D-073); Phase 8 is complete (8a D-073, 8b D-074). Phase 9 approved and split (D-075); 9a accepted (D-077); 9b accepted (D-079); 9c accepted (D-081): Phase 9 is complete. Phase 10 approved and split (D-082); 10a accepted (D-083; browser check skipped by the owner); 10b accepted (D-085): Phase 10 is complete. Phase 11 approved and split (D-086); 11a accepted (D-087); 11b accepted (D-089): Phase 11 is complete. Phase 12 approved and split (D-090); 12a accepted (D-092); 12b accepted (D-094); Phase 12 complete. Phase 13 approved and split (D-095); 13a accepted (D-096); 13b accepted (D-098); 13c accepted (D-100): Phase 13 complete. Phase 14 approved and split (D-101); 14a accepted (D-103); 14b accepted (D-105); 14c accepted (D-107); 14d accepted (D-109); 14e accepted (D-111): Phase 14 complete; DataCore is a production deployment candidate pending the owner items in docs/RELEASE_CHECKLIST.md. Release: docs/RELEASE_CHECKLIST.md, `deployment/scripts/release-check.sh`. CI/CD setup: deployment/ci/README.md. Operations: docs/RUNBOOKS.md. Production runs from `deployment/compose.prod.yaml` per docs/DEPLOYMENT.md.
- Auth entry points: `app/auth/service.py` (login/resolve/logout), `app/auth/deps.py` (`PrincipalDep` gives authentication plus CSRF on unsafe methods; use it on every new route), `app/api/auth.py`.
- MFA lives in `app/auth/mfa.py` (logic) and `app/api/mfa.py` (state rules at the top of the file). New protected routes must use `PrincipalDep` (full session), never `AnyPrincipalDep`.
- RBAC: `app/modules/access/{catalog,models,service}.py`. New features add permissions to `catalog.py`, grant them to built-in roles in a migration, and call `access.check(db, actor, perm, scope)` in their service. Scopes come from `environments.service.resolve_scope` / `env_scope` / `cluster_scope` / `endpoint_scope`.
- Environments: `app/modules/environments/{models,service}.py`, `app/api/environments.py`. Connectivity: `app/integrations/secrets.py` (providers), `app/adapters/{base,probes}.py` (allowlist, probes), `app/modules/environments/connectivity.py` (worker check), `app/workers/tasks.py` (`EndpointTestTask`, `HealthSweepTask`). Phase 4+ adapters should reuse `build_target` (allowlist, secret, `Target`) and run in workers. PostgreSQL: `app/adapters/postgres_catalog.py` (fixed queries in `OPS`), `app/core/rpc.py` (request/reply), `PostgresReadTask`, `app/api/postgres.py`, `frontend/src/pages/Postgres*.tsx`. ClickHouse: `app/adapters/clickhouse_catalog.py`, `ClickHouseReadTask`, `app/api/clickhouse.py`, `frontend/src/pages/ClickHouse*.tsx`; Changes: `app/adapters/clickhouse_admin.py`, `ClickHouseChangeTask`; engines share `EngineReadTask`/`EngineChangeTask` and `app/api/engines.py` (`run_change`, `changes_blocked`). SQL workspace: `app/adapters/sql_workspace.py`, `app/workers/sql_tasks.py`, `app/api/sql_api.py`, `frontend/src/pages/SqlWorkspacePage.tsx`. Kafka/Redpanda: `app/adapters/kafka_catalog.py`, `app/adapters/kafka_admin.py`, `KafkaChangeTask`, `KafkaReadTask`, `app/api/kafka_api.py`, `frontend/src/pages/Kafka*.tsx`. Redis: `app/adapters/redis_catalog.py` (commands, not SQL: `OPS` of functions), `RedisReadTask`, changes `app/adapters/redis_admin.py` + `RedisChangeTask`, `app/api/redis_api.py`, `frontend/src/pages/Redis*.tsx`, `features/redis/api.ts`. Phase 6+ engines should plug into the same pieces. 4b added write operations: never format names into SQL (use `psycopg.sql.Identifier`), separate management login, production blocked.
- Employees: `app/modules/employees/admin.py` (lifecycle), `app/api/{employees,account}.py`.

## Phase 17 follow-up (2026-12-17, D-128)

- Redis ACL users list returns `protected` per user (default user, the endpoint's own logins, administrative rules), from the same `redis_admin.protected_reason` the change guard uses; the page shows "Protected" instead of the change buttons. Tests: `tests/unit/test_redis_protected.py`, `test_redis_explorer.py` assertions. Backend suite 302 passed; frontend lint and build pass; checked on staging.
- Staging: Redpanda NetBird listener on 29092 (staging-kafka endpoint moved to it); Kafka and Redis endpoints reuse their read login as management login (staging only).

## Phase 18a (2026-12-17, D-129)

Checklist:
- [x] Theme tokens in `index.css`: dark default, `.light` set, new `sidebar`, `accent`, `warning` tokens; bare `border` uses the border token.
- [x] `stores/theme.ts`: Dark / Light / System, saved in the browser, follows the OS in System; applied from `main.tsx` before render (CSP stays strict: no inline script).
- [x] Shell: sidebar grouped (Engines, Operate, Administration), header search button, theme switch, compact header on narrow screens.
- [x] ⌘K / Ctrl+K jump list (`layouts/CommandPalette.tsx`): permitted pages plus endpoints the server lists for the user; navigation only.
- [x] Cards, badges (new `warn` variant, label always shown), buttons, inputs, tabs and the shared table restyled; page headings unified.
- [x] 27 hardcoded amber/emerald pairs replaced with `text-warning` / `text-success`.
- [x] Trend chart axes/grid and Monaco follow the theme live; all text colours ≥ 4.5:1 contrast in both themes, chart lines ≥ 4:1.

Tests: frontend lint and build pass (no backend change). Browser check on staging data: dark and light, Environments, Kafka, SQL workspace, Monitoring with trend chart, ⌘K search and Enter navigation, narrow and 1400 px widths.

## Phase 18b (2026-12-18, D-131)

Checklist:
- [x] `features/overview/Dashboard.tsx` on the Overview page; no new backend route.
- [x] Figures: endpoints healthy / total, open approvals (and how many wait for you), jobs waiting in queues (org-wide monitoring only), failed or stuck jobs. Each links to its page.
- [x] Environment cards: every active environment you can see, its endpoints with engine, version and a labelled health dot; "Add endpoint" when empty; production marked.
- [x] Needs attention: unhealthy endpoints, queries over 5 min, lagging consumer groups, failed/stuck transfers, migrations and retention runs, approvals waiting for you.
- [x] Recent activity: the last 10 audit events by people (scheduled health checks left out), endpoint ids shown as names you can see; the card is left out without `audit.read`.
- [x] Monitoring stays the detailed page. The ⌘K hook moved to `layouts/useCommandPalette.ts` (oxlint fast-refresh warning).

Tests: `tests/integration/test_overview_sources.py` (a viewer scoped to one environment gets only that environment from every dashboard source, no queue/worker data, 403 on audit). Backend suite 303 passed. The audit-event helpers in the Redis and ClickHouse tests now order by id: an unordered query made `test_redis_admin` pick the wrong event once the new test added rows (test bug, not a product bug). Frontend lint (0 warnings) and build pass. Browser check on staging in dark and light.

## Security audit and high-severity fixes (2026-12-18, D-133)

Audit: four focused code reviews (auth and sessions, authorization and workers, engine adapters, frontend and deployment) plus the full `test.sh` run with gitleaks, Trivy and Syft. 16 findings verified against the code and recorded as KI-139 to KI-154. Scanner settings now skip the git-ignored `deployment/secrets/` and untracked hidden folders (local worktree copies).

Fixed (high):
- [x] KI-139: environment secret location (`environment.secret_scope`, migration 0030); endpoint secret references bound to it on save and in the worker (`connectivity.build_target`); UI on the environment page and the create form.
- [x] KI-140: PostgreSQL guard and Users tab treat inherited admin membership as privileged (`postgres_admin.INHERITS_ADMIN`).
- [x] KI-141: ClickHouse guard follows nested role grants.
- [x] KI-142: Redis rule sets end with `-@admin -@dangerous`; pre-fix DataCore users flagged "Re-save rules" and repairable.

Tests: new `test_secret_scope.py`, inherited-membership test (PostgreSQL 14 and 17), ClickHouse role-chain test, Redis category test and unit checks. Backend suite 310 passed; frontend lint (0 warnings) and build pass. Checked on staging: Staging's location was set by the migration and all four endpoints pass a connection test.

Still open from the audit: medium KI-143 to KI-147, low KI-148 to KI-154.

## Environment delete and empty new installs (2026-12-18, D-135)

- [x] `modules/environments/deletion.py`: impact preview, running-work check, one-transaction delete, audit event with counts.
- [x] API: `GET /environments/{id}/delete-preview`, `POST /environments/{id}/delete` (typed name, approval gate, org-level only).
- [x] Approval kind `environment_delete` (production: dual); run from Audit & Approvals.
- [x] New installs start with no environments; the empty Environments page tells admins to create one.
- [x] UI: Delete on the environment page with what will go, the cross-environment transfer warning, running work, approval reason.
- [x] `test.sh` stack checks no longer expect seeded environments and delete their E2E environment at the end.

Tests: `test_environment_delete.py` (everything removed, other environment untouched, scoped admin refused, typed name, running query refusal, production with two approvals).

## Medium audit fixes (2026-12-18, D-137)

- [x] KI-143: `access.holds_everything_of`, used by password reset, MFA reset and invite resend.
- [x] KI-144: `sql_workspace._lex` (comments, quoted names, nesting depth) and `external_call` with `CH_EXTERNAL_ENGINES`; transfer row filters use it too.
- [x] KI-145: `_destructive_reasons` / `_unfiltered`: per-level WHERE, MERGE, ClickHouse replace/exchange/rename/detach/TTL/partition/deduplicate.
- [x] KI-146: Kafka `Acl` model validator; form help updated.
- [x] KI-147: `Jenkinsfile` `TRUSTED_PR_AUTHORS` gate; CI README trust note.

Tests: `tests/unit/test_sql_guards.py`, `test_access_flow.py::test_helpdesk_cannot_recover_more_privileged_accounts`, Kafka unit checks.
Still open from the audit: low KI-148 to KI-154.

## Low audit fixes (2026-12-18, D-139)

- [x] KI-148 transfer resume by requester only (API and worker).
- [x] KI-149 TOTP row lock.
- [x] KI-150 role MFA when removing the last factor.
- [x] KI-151 `auth.service.check_current_password` with lockout.
- [x] KI-152 `frontend/security-headers.conf`; stack check for headers.
- [x] KI-153 query cache cleared on sign-in.
- [x] KI-154 hashed staging tables; dry runs skip lasting calls.

Tests: `test_low_fixes.py`, `test_sql_guards.py::test_migration_dry_run_skips_lasting_calls`, header check in `test.sh`.
All findings from the 2026-12-18 audit are now closed (KI-147 mitigated; its full fix is a credential-free Jenkins agent).

## Phase 19a: Redis simple users (2026-12-18, D-141)

- [x] Users tab on Redis endpoints (replaces the ACL users tab): login state, access level, keys and pub/sub channels per user; protected users and users needing a re-save marked.
- [x] Create user: name, level (read-only, read & write, custom categories), keys (all, prefixes, patterns), pub/sub (none, all, prefixes); the exact rules are shown before sending; password generated and shown once.
- [x] Edit access (pre-filled from the stored rules), disable/enable, new password, delete with the typed name (`acl_delete_user`: ACL DELUSER, connections closed, audited with the before-state).
- [x] `access_summary` reads levels back from the stored rules; pub/sub doesn't change the level; users made before KI-142 show by their grants with a re-save warning; anything else is custom or administrator.
- [x] Safety unchanged: `-@admin -@dangerous` after every grant, protected users refused by the worker, approvals (delete uses the access kind).

### Test results
| Check | Result |
|---|---|
| `tests/unit/test_redis_users.py` | 4 passed: levels round-trip, never admin, custom/none/admin/pub-sub/pre-KI-142 summaries, read-only key rules (`%R~`), typed delete, permission and approval kind |
| `test_redis_admin.py::test_acl` (Redis 7) | summary over the API, edit to read & write, delete refused for a wrong name and protected users, delete closes connections, audit has the before-state and no passwords |
| Backend suite (`test.sh --backend-only`) | 354 passed on the final code; ruff, mypy, alembic check clean |
| Frontend lint, build | 0 warnings |
| Browser, throwaway stack (`dc19a-demo`, port 18180, disposable Redis 7.4) | Users tab lists DataCore's login, `default` and an `+@all` user as protected; a hand-made `+@read +@write` user shows Custom with the re-save warning and was repaired by saving (Redis then had `-@admin -@dangerous`). Created `orders_reader` read-only on `orders:`: GET and SCAN work; SET, other keys, CONFIG and KEYS refused; only the hash stored. Edited to read & write with `orders.` channels: SET and PUBLISH on `orders.*` work, other channels and FLUSHDB refused. Deleted with the typed name. Four audit events, no password in them. Found and fixed: pub/sub made the level show Custom; pre-KI-142 users showed as Administrator |

19a accepted (D-142). Then: 19b Kafka users (Apache Kafka via AlterUserScramCredentials; Redpanda via its admin API on the endpoint's existing admin port).

## Phase 19b: Kafka / Redpanda users (2026-12-18, D-143)

- [x] Users tab on Kafka and Redpanda endpoints: each user's SCRAM login and mechanisms, its ACLs in one line, and protection (DataCore's own logins, superusers). Names that only have ACLs are shown as "no SCRAM login".
- [x] Create user (name, SCRAM-SHA-256/512, optional access preset), Add access, New password, Delete with the typed name (removes the login and all of its ACLs). Passwords are generated and shown once; existing users are never overwritten.
- [x] Presets: consumer (READ + DESCRIBE topic, READ group), producer (WRITE + DESCRIBE topic), both; topic name or prefix, group name or prefix; the same rules as single ACLs.
- [x] Apache Kafka via AlterUserScramCredentials / DescribeUserScramCredentials; Redpanda via its admin API on the endpoint's admin port (same login, same allowlist).
- [x] Superusers: Redpanda reports them; Kafka endpoints have an Admin-set Superusers list (migration 0031, endpoint form), and Kafka user changes stay off until it is set. Backstop: new users and new passwords are checked by logging in; a user with cluster-wide rights is removed again, or its new password withheld.
- [x] Approvals and permissions: `kafka.acl.manage`; access_change, credential_rotation for new passwords; worker re-checks as for every engine change.

### Test results
| Check | Result |
|---|---|
| `tests/unit/test_kafka_users.py` | 4 passed: presets to ACLs, request checks (names, mechanisms, wildcards, internal topics, short prefixes, consumer without group, typed delete), permissions and kinds, protection, the endpoint Superusers field |
| `test_kafka_admin.py::test_users_kafka` (Kafka 4.1, SCRAM, ACL authorizer) | refused until superusers are listed; superuser and own-login refused; create with a preset, real login works; duplicate refused; add access; new password (old login fails, new works); typed delete removes 5 ACLs and the login; backstops for an unlisted superuser (create removed again, new password withheld); no password in the audit log |
| `test_kafka_admin.py::test_users_redpanda` (Redpanda 25.1) | admin port required; create with a preset, list, new password, delete |
| Backend suite (`test.sh --backend-only`) | 360 passed on the final code; ruff, mypy, alembic check clean |
| Frontend lint, build | 0 warnings |
| Browser, throwaway stack (`dc19b-demo`) with throwaway Kafka SCRAM and Redpanda brokers | Kafka Users tab without a superusers list: note shown, no Create button. Saved `User:ANONYMOUS probe` in the endpoint form (stored as `ANONYMOUS`, `probe`). Created `orders-svc` as consumer of `orders.` / group `orders-`: Kafka's own tools could read `orders.*` with group `orders-a` and only saw `orders.*`; writing, creating topics and reading `payments` were refused. Add access (producer on `orders.out`), new password: old one refused, new one wrote to `orders.out`. Typed delete: login refused, no ACLs left. Redpanda: created `rp-reader` with a consumer preset (visible in `rpk security user list`). Audit had all changes and no passwords. Found and fixed during checks: Kafka's hidden `super.users` was read as "no superusers" (allowed creating `ANONYMOUS`); ordinary users failed the login check |

19b accepted (D-144). Phase 19 complete; committed as e6a213e.

## Phase 20: Fix-up batch (2026-12-18, D-145)

- [x] KI-051: Redis Users tab has Save to ACL file (`ACL SAVE`, `redis.acl.manage`, access_change approval). Servers without an ACL file get a clear refusal (KI-157).
- [x] KI-052: Redis New password asks whether to close the user's open connections (`CLIENT KILL USER`).
- [x] KI-037: PostgreSQL Disable login asks whether to end the role's open sessions. DataCore checks `pg_signal_backend` first and otherwise says how many stay (KI-158).
- [x] KI-060: `datacore.sql.reap` (scheduler, every 10 minutes) marks SQL queries running for over 20 minutes as failed, with a note to check the database.
- [x] PostgreSQL request errors show whole-request rules instead of "Invalid request".

### Test results
| Check | Result |
|---|---|
| `tests/unit/test_fixups_20.py` | 5 passed: end_sessions only when disabling, rotate/save params, permissions, approval kind, ACL SAVE refusals explained, stuck-query update |
| `test_redis_admin.py::test_rotate_disconnect_and_acl_save` (test Redis now loads users from an ACL file) | new password keeps or closes connections; ACL SAVE then ACL LOAD restores the user; audited |
| `test_postgres_admin.py::test_user_lifecycle_and_privileges` | end_sessions refused when enabling; disable with end_sessions ends the open session |
| Backend suite (`test.sh --backend-only`) | 366 passed; ruff, mypy, alembic check clean |
| Unit, ruff, mypy; frontend lint, build | 171 passed; clean; 0 warnings |
| Browser, throwaway stack (`dc20-demo`) with throwaway Redis 7 (ACL file) and PostgreSQL 17 | Redis: New password with disconnect closed the held connection (1 → 0); without it, kept open. Save to ACL file replaced the old password in the file; old password fails after ACL LOAD. PostgreSQL: Disable login with end sessions, login off and the held session ended (1 → 0). Reaper: an hour-old "running" query marked failed, a 2-minute-old one left alone. Audit rows complete, no passwords |

Phase 20 accepted (D-146).

## Fix-ups after Phase 20 (2026-12-18, D-147)

- [x] Kafka ↔ Redpanda engine switch on clusters (Environments page: Switch to Redpanda / Kafka); other engines stay fixed.
- [x] Kafka Cluster tab warns when the brokers are Redpanda; the Users tab explains the fix instead of the raw KIP-554 error.
- [x] DataCore User-Agent on Prometheus and Infisical requests (Cloudflare refused Python's default name; found on Grafana, since removed).

### Test results
| Check | Result |
|---|---|
| `test_environments.py::test_kafka_redpanda_engine_switch` | switch both ways; admin port dropped on Kafka, login and superusers kept; PostgreSQL and other engines refused; audited before/after |
| `test_kafka_users.py::test_user_api_missing_points_to_redpanda_switch` | Redpanda cluster ID points to the switch; others name KIP-554 |
| Backend suite (`test.sh --backend-only`) | 368 passed; ruff, mypy, alembic check clean |
| Unit, ruff, mypy; frontend lint, build | 172 passed; clean; 0 warnings |
| Dev stack against Staging | Cluster tab warning and Users message shown on staging-kafka (Redpanda). Grafana test: "Grafana is reachable (version 13.2.1)" after the User-Agent fix (HTTP 403 before); Staging Grafana link shown on Monitoring, other hosts refused |

## Grafana removed (2026-12-21, D-148)

- [x] Owner's decision: Grafana is no longer part of DataCore. Removed dashboard links (API, Monitoring UI), the Settings card and test, `DATACORE_GRAFANA_URL` (compose, examples) and the uncommitted 21a picker and 21b embedding work.
- [x] Migration 0032 drops `grafana_link`; past link changes stay in the audit trail.
- [x] Monitoring keeps DataCore's own figures and the Prometheus integration.

### Test results
| Check | Result |
|---|---|
| Unit, ruff, mypy; frontend lint, build | 172 passed; clean; 0 warnings |
| Backend suite | 367 passed; ruff, mypy, alembic check clean (migration 0032) |

## Phase 21: New Overview with Grafana panels (2026-12-21, D-149)

- [x] Monitoring page and sidebar item removed; `/monitoring` redirects to the Overview. Health checks and figure collection keep running.
- [x] Overview works on one environment at a time (choice kept in the browser), with a time range and a refresh button.
- [x] Summary tiles: endpoints healthy, containers watched, under heavy load, failed or stuck jobs.
- [x] Grafana panels per environment in sections PostgreSQL, ClickHouse, Redis, Kafka / Redpanda and Containers. Admins (`monitoring.manage` on the environment) paste a panel link; only uid, slug, panel id, org and `var-*` values are stored and the browser rebuilds the address from `DATACORE_GRAFANA_URL`. Viewing needs `monitoring.read` on the environment; others get 404. Adding and removing are audited.
- [x] CSP `frame-src` rendered at container start from the Grafana origin (`'none'` when unset); invalid values stop the container. Frames are sandboxed and send no referrer.
- [x] Container performance from Prometheus (current CPU and memory per linked endpoint); heavy load (server CPU ≥ 85 % or memory ≥ 90 %) is shown only, nothing is restarted. Prometheus host/container linking moved here.
- [x] Endpoint list with the key figures, Needs attention and Recent activity, filtered to the environment; compact Background jobs and Services cards (the full service editor opens from the card).
- [x] ~~Owner: Grafana embedding and `DATACORE_GRAFANA_URL`.~~ Panels shown working with live Staging data, then removed at the owner's request (D-151).

### Grafana panels removed (2026-12-21, D-151)
- [x] Panel model, routes, link parser and tests removed; migration 0034 drops `grafana_panel` (audit trail kept).
- [x] `grafana_url` removed from settings, `/monitoring/config` and the Settings page; `DATACORE_GRAFANA_URL` removed from compose files and examples.
- [x] Web proxy back to fixed security headers with no `frame-src` exception (the entrypoint script and template are gone).
- [x] Overview: panel sections and the time-range picker removed; Refresh reloads DataCore's own figures.

### Test results
| Check | Result |
|---|---|
| Unit, ruff, mypy; frontend lint, build | 191 passed; clean; 0 warnings |
| Full suite (test.sh --no-scan) | 388 backend passed; frontend build and lint; stack E2E incl. frame-src header check; production smoke test passed |

