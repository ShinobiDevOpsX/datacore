# DataCore — Implementation Map

| Phase | Area | Files | Tests |
|---|---|---|---|
| 0 | Requirements, architecture, threats, infra | `docs/SPEC.md`, `SEC.md`, `ARCHITECTURE.md`, `THREAT_MODEL.md`, `INFRA_DISCOVERY.md` | n/a |
| 0 | Tracking | `docs/BUILD_STATUS.md`, `DECISIONS.md`, `KNOWN_ISSUES.md`, `IMPLEMENTATION_MAP.md` | n/a |
| 1 | Settings (secret-safe) | `backend/app/core/config.py` | `tests/unit/test_logging.py` |
| 1 | Logging and redaction | `backend/app/core/logging.py` | `tests/unit/test_logging.py` |
| 1 | Middleware (request ID, headers, body limit) | `backend/app/core/middleware.py` | `tests/unit/test_api.py` |
| 1 | Safe errors | `backend/app/core/errors.py` | `tests/unit/test_api.py` |
| 1 | DB engines/sessions | `backend/app/core/db.py`, `app/models/base.py` | integration |
| 1 | App factory, health | `backend/app/main.py`, `app/api/health.py` | `tests/unit/test_api.py` |
| 1 | Authorization | `backend/app/modules/access/authz.py` | `tests/unit/test_authz.py` |
| 1 | Audit (append-only, hash chain) | `backend/app/modules/audit/{models,service}.py` | `tests/integration/test_audit_db.py` |
| 1 | Jobs / workers | `backend/app/workers/{models,celery_app,base,tasks}.py` | `tests/unit/test_worker_base.py` |
| 1 | Migrations | `backend/alembic.ini`, `backend/migrations/` (`0001_initial`) | integration, `alembic check` |
| 1 | Backend build | `backend/pyproject.toml`, `uv.lock`, `Dockerfile` (runtime/test targets) | n/a |
| 1 | Frontend shell | `frontend/src/{main.tsx,layouts/AppShell.tsx,config/navigation.ts,pages/*,stores/ui.ts}` | tsc, oxlint |
| 1 | Frontend API and health | `frontend/src/services/api.ts`, `features/health/*`, `types/health.ts` | tsc, browser check |
| 1 | Frontend build/serve | `frontend/Dockerfile`, `nginx.conf`, `vite.config.ts`, `components.json` | n/a |
| 1 | Dev stack | `deployment/compose.yaml`, `scripts/dev-init-env.sh` | compose acceptance |
| 1 | Security scans | `deployment/scripts/scan.sh`, `.gitleaks.toml` | scan run |
| 1 | Containerized test runner | `deployment/scripts/test.sh` | runs all suites |
| 2a | Settings (secret key, session, rate limits) | `backend/app/core/config.py` | `tests/unit/test_logging.py` |
| 2a | Employee model and service | `backend/app/modules/employees/{models,service}.py` | `tests/unit/test_auth_primitives.py`, integration |
| 2a | Password hashing and policy | `backend/app/auth/passwords.py` | `tests/unit/test_auth_primitives.py` |
| 2a | Session and CSRF tokens | `backend/app/auth/tokens.py` | `tests/unit/test_auth_primitives.py` |
| 2a | Sessions, login, logout | `backend/app/auth/{models,service,deps}.py`, `app/api/auth.py` | `tests/integration/test_auth_flow.py` |
| 2a | Rate limiter (Redis, fail closed) | `backend/app/core/ratelimit.py` | unit and integration |
| 2a | Operator CLI | `backend/app/cli.py` | compose auth E2E in `test.sh` |
| 2a | Migration | `backend/migrations/versions/0002_employees_sessions.py` | `alembic check`, integration |
| 2a | Frontend auth | `frontend/src/{features/auth/*,pages/LoginPage.tsx,types/auth.ts}`, `services/api.ts` (CSRF), `layouts/AppShell.tsx` (sign-out) | tsc, oxlint, browser check |
| 2b | Encryption helpers (HKDF, AES-GCM, HMAC) | `backend/app/core/crypto.py` | `tests/unit/test_mfa_primitives.py` |
| 2b | TOTP | `backend/app/auth/totp.py` | `tests/unit/test_mfa_primitives.py` |
| 2b | MFA models and migration | `backend/app/auth/mfa_models.py`, `auth/models.py` (session state), `migrations/versions/0003_mfa.py` | `alembic check`, integration |
| 2b | MFA service and API | `backend/app/auth/mfa.py`, `app/api/mfa.py`, `auth/deps.py` (`AnyPrincipalDep` / `PrincipalDep`) | `tests/integration/test_mfa_flow.py`, `softauthn.py` |
| 2b | Frontend MFA | `frontend/src/features/auth/{mfa.ts,routing.ts,EnrollMethods.tsx,RecoveryCodes.tsx}`, `pages/{MfaVerifyPage,MfaSetupPage,SecurityPage}.tsx`, `layouts/AuthCard.tsx`, `components/ui/form.tsx` | tsc, oxlint, browser check |
| 2c | RBAC: catalog, models, grant service | `backend/app/modules/access/{catalog,models,service}.py`, `migrations/versions/0004_access.py` | `tests/integration/test_access_flow.py` |
| 2c | Employee lifecycle | `backend/app/modules/employees/admin.py`, `employees/models.py` (EmployeeToken) | `test_access_flow.py` |
| 2c | Mail | `backend/app/core/mail.py`, Mailpit in `deployment/compose.yaml` | compose rbac E2E |
| 2c | APIs | `backend/app/api/{employees,account}.py`, `/me` permissions in `api/auth.py` | integration |
| 2c | Worker grants | `backend/app/workers/base.py` (`load_grants`) | `test_access_flow.py::test_worker_reads_grants_at_execution_time` |
| 2c | CLI break-glass | `backend/app/cli.py` (`grant-role`, `--role`) | compose E2E |
| 2c | Frontend | `frontend/src/pages/{EmployeesPage,EmployeeDetailPage,PasswordPages}.tsx`, `features/employees/*`, `features/account/AccountPanels.tsx`, `features/auth/{SetPasswordForm.tsx,token.ts}`, `config/navigation.ts` | tsc, oxlint, browser check |
| 3a | Environment hierarchy | `backend/app/modules/environments/{models,service}.py`, `migrations/versions/0005_environments.py` | `tests/integration/test_environments.py` |
| 3a | Environments API + scoped grants | `backend/app/api/environments.py`, `api/employees.py` (`ScopeIn`, scope labels), `access/service.py` (`_require_supported_scope`) | `test_environments.py`, compose E2E |
| 3a | Frontend | `frontend/src/pages/{EnvironmentsPage,EnvironmentDetailPage}.tsx`, `features/environments/*`, `types/environments.ts`, scope picker in `EmployeeDetailPage.tsx` | tsc, oxlint, browser check |
| 3b | Secret providers | `backend/app/integrations/secrets.py` | `tests/unit/test_connectivity_units.py` |
| 3b | Allowlist + probes | `backend/app/adapters/{base,probes}.py` | `tests/integration/test_connectivity.py` (real engines from test.sh) |
| 3b | Worker check, tasks, schedule | `backend/app/modules/environments/connectivity.py`, `app/workers/tasks.py`, `app/workers/celery_app.py` (beat), `scheduler` in `deployment/compose.yaml`, migration 0006 | integration + compose E2E |
| 3b | API + UI | `POST /endpoints/{id}/test`, `GET /jobs/{id}` in `app/api/environments.py`; `useConnectionTest`, Test button, SASL field | browser check |
| 4a | PostgreSQL catalog/monitoring queries | `backend/app/adapters/postgres_catalog.py` | `tests/integration/test_postgres_explorer.py` (PG14 container, PG17 metadata DB) |
| 4a | API↔worker request/reply | `backend/app/core/rpc.py`, `PostgresReadTask` in `app/workers/tasks.py`, `interactive` queue (`celery_app.py`, worker `-Q` in compose) | integration + compose E2E |
| 4a | API + permissions | `app/api/postgres.py`, `envs.endpoint_for`/`list_endpoints`, catalog `postgres.read`/`postgres.monitor`, migration 0007 | integration |
| 4a | UI | `frontend/src/features/postgres/{api.ts,DataTable.tsx}`, `pages/PostgresPage.tsx`, `pages/PostgresEndpointPage.tsx` | browser check |
| 4b | PostgreSQL changes + safeguards | `backend/app/adapters/postgres_admin.py`, `PostgresChangeTask` in `app/workers/tasks.py`, `build_target(manage=True)` | `tests/integration/test_postgres_admin.py` |
| 4b | Management login, permissions | `Endpoint.manage_*` (models, service, API), catalog `postgres.query.cancel`/`role.manage`/`privilege.manage`, migration 0008 | integration |
| 4b | API + UI | `POST /endpoints/{id}/postgres/changes/{op}` in `app/api/postgres.py`; `frontend/src/features/postgres/Changes.tsx`, endpoint form | compose E2E, browser check |
| 5a | ClickHouse catalog/monitoring queries | `backend/app/adapters/clickhouse_catalog.py` | `tests/integration/test_clickhouse_explorer.py` |
| 5a | Shared read task + route helpers | `EngineReadTask`/`ClickHouseReadTask` in `app/workers/tasks.py`, `app/api/engines.py`, `app/api/clickhouse.py`, migration 0009 | integration + compose E2E |
| 5a | UI | `frontend/src/features/clickhouse/api.ts`, `pages/ClickHouse{,Endpoint}Page.tsx`, shared `components/ui/tabs.tsx` | browser check |
| 5b | ClickHouse changes + safeguards, TTL | `backend/app/adapters/clickhouse_admin.py`, `EngineChangeTask`/`ClickHouseChangeTask`, `app/api/engines.py` (`run_change`), migration 0010 | `tests/integration/test_clickhouse_admin.py` |
| 5b | UI | `frontend/src/features/clickhouse/Changes.tsx` (incl. `TtlEditor`), shared `useEngineChange` | compose E2E, browser check |
| 6a | Redis read-only views | `backend/app/adapters/redis_catalog.py`, `RedisReadTask` (`app/workers/tasks.py`), `app/api/redis_api.py`, migration 0011 | `tests/integration/test_redis_explorer.py` |
| 6a | UI | `frontend/src/features/redis/api.ts`, `frontend/src/pages/Redis{Page,EndpointPage}.tsx` | compose E2E, browser check |
| 6b | Redis changes + safeguards | `backend/app/adapters/redis_admin.py`, `RedisChangeTask`, `POST /endpoints/{id}/redis/changes/{op}` in `app/api/redis_api.py`, migration 0012 | `tests/integration/test_redis_admin.py` |
| 6b | UI | `frontend/src/features/redis/Changes.tsx` | compose E2E, browser check |
| 7a | Kafka/Redpanda read-only views | `backend/app/adapters/kafka_catalog.py`, `KafkaReadTask`, `app/api/kafka_api.py`, migration 0013 | `tests/integration/test_kafka_explorer.py` |
| 7a | UI | `frontend/src/features/kafka/api.ts`, `frontend/src/pages/Kafka{Page,EndpointPage}.tsx` | compose E2E, browser check |
| 7b | Kafka/Redpanda changes | `backend/app/adapters/kafka_admin.py`, `KafkaChangeTask`, `POST /endpoints/{id}/kafka/changes/{op}`, `endpoint.changes_allowed`, migration 0014 | `tests/integration/test_kafka_admin.py`, SCRAM Kafka in `test.sh` |
| 7b | UI | `frontend/src/features/kafka/Changes.tsx`, `pages/KafkaEndpointPage.tsx`, `features/environments/EndpointForm.tsx` | compose E2E, browser check |
| 8a | SQL workspace (read-only) | `backend/app/adapters/sql_workspace.py`, `app/workers/sql_tasks.py`, `app/api/sql_api.py`, `app/modules/sql/models.py`, migration 0015, `worker-sql` in compose | `tests/integration/test_sql_workspace.py` |
| 8a | UI | `frontend/src/pages/SqlWorkspacePage.tsx`, `features/sql/{api.ts,SqlEditor.tsx}`, CSP in `frontend/nginx.conf` | compose E2E, browser check |
| 8b | SQL workspace writes | `sql_workspace.check_write/run_write`, `app/modules/sql/plan.py`, `POST /sql/write/preview`, migration 0016 | `tests/integration/test_sql_write.py` |
| 9a | Data transfers | `app/modules/transfers/{models,plan}.py`, `app/adapters/transfer_engine.py`, `app/workers/transfer_tasks.py`, `app/api/transfers_api.py`, migration 0017, `worker-transfer` service, `frontend/src/pages/TransfersPage.tsx`, `features/transfers/api.ts` | `tests/integration/test_transfers.py`, compose E2E |
| 9b | Transfer masking | `app/adapters/masking.py`, rules in `app/modules/transfers/plan.py`, `plan_table`/`copy` in `app/adapters/transfer_engine.py`, `RulesEditor` in `frontend/src/pages/TransfersPage.tsx` | `tests/integration/test_transfer_masking.py` |
| 9c | Whole-database, incremental, cross-engine transfers | `app/adapters/type_map.py`, `CrossEngine` and watermark filters in `app/adapters/transfer_engine.py`, `expand` and `_open_engine` in `app/workers/transfer_tasks.py`, `GET /transfers/{id}/incremental-plan` in `app/api/transfers_api.py`, `IncrementalRun` in `frontend/src/pages/TransfersPage.tsx` | `tests/integration/test_transfer_9c.py` |
| 10a | Schema migrations (authoring, checks, dry runs, comparison) | `app/modules/migrations/models.py`, migration 0018, `app/adapters/migrations.py`, `app/workers/migration_tasks.py`, `app/api/migrations_api.py`, `frontend/src/pages/MigrationsPage.tsx`, `features/migrations/api.ts` | `tests/integration/test_migrations.py` |
| 10b | Migration runs | `MigrationRun` in `app/modules/migrations/models.py`, `app/modules/migrations/rules.py`, `execute` in `app/adapters/migrations.py`, `MigrationRunTask` in `app/workers/migration_tasks.py` (`migration` queue, worker-transfer), run endpoints in `app/api/migrations_api.py`, migration 0019, `RunsSection`/`History` in `frontend/src/pages/MigrationsPage.tsx` | `tests/integration/test_migration_runs.py` |
| 11a | Retention overview, partition lifecycle | `app/adapters/retention.py`, `app/workers/retention_tasks.py`, `app/api/retention_api.py`, `_retention` in `app/adapters/kafka_catalog.py`, migration 0020, `frontend/src/pages/RetentionPage.tsx`, `features/retention/api.ts` | `tests/integration/test_retention.py`, Kafka check in `test_kafka_explorer.py` |
| 11b | Retention policies, Redis key expiry | `app/modules/retention/{models,runner}.py`, `app/adapters/redis_retention.py`, policy and Redis routes in `app/api/retention_api.py`, `PolicyRunTask`/`PolicySweepTask` in `app/workers/retention_tasks.py`, beat entry in `celery_app.py`, migration 0021, `frontend/src/features/retention/{Policies,RedisExpiry}.tsx` | `tests/integration/test_retention_policies.py` |
| 12a | Monitoring dashboard | `app/adapters/monitoring.py`, `collect_figures`/`purge_figures` in `app/modules/environments/connectivity.py` (called from `HealthSweepTask`), `app/modules/monitoring/models.py`, `app/api/monitoring_api.py`, migration 0022, `frontend/src/features/monitoring/*`, `frontend/src/pages/MonitoringPage.tsx` | `tests/integration/test_monitoring.py` |
| 12b | Prometheus, Grafana, /metrics | `app/integrations/prometheus.py`, `app/workers/monitoring_tasks.py`, Prometheus/mapping/Grafana routes in `app/api/monitoring_api.py`, `MonitoringTarget`/`GrafanaLink` in `app/modules/monitoring/models.py`, migration 0023, `app/core/metrics.py`, `deployment/compose.monitoring.yaml`, `frontend/src/features/monitoring/Server.tsx` | `tests/integration/test_prometheus.py` |
| 13a | Approvals, audit viewer, app DB role | `app/modules/approvals/` (models, kinds, service), `app/api/audit_api.py`, migration 0024, `app/core/db_role.py`, `deployment/compose.yaml` (migrate + app role), `frontend/src/features/audit/`, `frontend/src/pages/AuditPage.tsx` | `tests/integration/test_approvals.py` |
| 13b | Approvals for engine changes and SQL writes | `app/modules/approvals/plans.py`, `run_change`/`ChangeIn` in `app/api/engines.py`, `EngineChangeTask.use_approval` in `app/workers/tasks.py`, `_use_approval` in `app/workers/sql_tasks.py`, `/sql/write/request` in `app/api/sql_api.py`, `frontend/src/features/audit/{request.ts,ApprovalPrompt.tsx}`, `stores/approvalPrompt.ts`, Run in `features/audit/Approvals.tsx`, `pages/SqlWorkspacePage.tsx` | `tests/integration/test_approval_runs.py` |
| 13c | Approvals for transfers, migrations, retention, Redis bulk delete | `approval_gate` in `app/api/engines.py`; `use_sync`/`aconsume` in `app/modules/approvals/service.py`; kinds/plans in `app/modules/approvals/plans.py`; `transfers_api.py` + `TransferRunTask._approval`; `migrations_api.py` + `migration_tasks._use_approval`, rules in `modules/migrations/rules.py`; `retention_api.py` (`_gate`, `/redis/delete`, policy `activate`), `retention_tasks.py`, `retention/runner._approval_problem`; `adapters/redis_retention.bulk_delete`; migration `0025_approval_refs.py`; `frontend/src/features/audit/RunApprovedOther.tsx`, `features/retention/RedisExpiry.tsx` (BulkDelete) | `test_transfers.py`, `test_migration_runs.py`, `test_retention_policies.py` (13c tests) |
| 14a | Production compose and runtime hardening | `deployment/compose.prod.yaml`, `compose.prod.monitoring.yaml`, `production.vars.example`; `app/core/bootstrap.py` (Infisical secrets at start, Redis config, `--inherit`); prod checks `_production_problems` in `app/core/config.py`; `db_role.main` reads the app URL; X-Forwarded-For in `frontend/nginx.conf` + `FORWARDED_ALLOW_IPS`; digest pins in both Dockerfiles; `docs/DEPLOYMENT.md` | `tests/unit/test_bootstrap.py`; `deployment/scripts/prod-smoke.sh` (+ `scripts/smoke/infisical_stub.py`), step 4 of `test.sh` |
| 14b | Traefik (NetBird only), TLS, client addresses, engine TLS pinning, connectivity check | `traefik`/`acme-init`/`file-secrets` in `deployment/compose.prod.yaml`, `deployment/traefik/dynamic.yaml`, `deployment/nginx/real-ip.conf`; `DATACORE_BOOTSTRAP_FILES` in `app/core/bootstrap.py`; `dial_address`, `network_step`, `reachability_report` in `app/modules/environments/connectivity.py`; `make_client` (pinned TLS) in `app/adapters/redis_catalog.py`; `check-endpoints` in `app/cli.py` | `test_check_endpoints_report` (`test_connectivity.py`), pinning tests in `test_connectivity_units.py`, `test_secret_files`; `prod-smoke.sh` Traefik checks |
| 14c | Encrypted backup, verified restore, runbooks | `backend/app/ops/backup.py`; `deployment/backup/Dockerfile`; `backup`/`restore` services (profile `ops`) in `compose.prod.yaml`; `deployment/scripts/backup.sh`; `docs/RUNBOOKS.md` | `tests/unit/test_backup_ops.py`; backup/restore section of `prod-smoke.sh` |
| 14d | CI/CD: Jenkins build and deploy jobs | `Jenkinsfile`, `Jenkinsfile.deploy` (repo root); `deployment/ci/` (runner Dockerfile, README); `deployment/scripts/ci.sh`, `deployment/scripts/deploy.sh`; settings for ports/subnets in `compose.yaml`, `compose.prod.yaml`, `test.sh`, `prod-smoke.sh` | deploy section of `prod-smoke.sh` (local registry); full suite through the runner |
| 14e | Release testing and checklist | `deployment/scripts/release-check.sh`, `deployment/release/checks.sh` (security, load, ZAP), `deployment/release/loadtest.js`; rate limit in `traefik/dynamic.yaml`; Origin check in `app/auth/deps.py`; shared worker inspection in `app/api/monitoring_api.py`; `docs/RELEASE_CHECKLIST.md` | `test_auth_flow.py::test_foreign_origin_rejected`, `tests/unit/test_monitoring_workers_cache.py`; reports in `deployment/release/reports/` (gitignored) |
| 15a | First-admin setup | `backend/app/auth/setup.py`, `app/api/setup_api.py`, `SetupCode` in `app/auth/models.py`, migration `0026_setup_code.py`, `app.cli setup-code`; `frontend/src/pages/SetupPage.tsx`, `features/auth/useSetupStatus.ts`, redirect in `LoginPage.tsx` | `tests/integration/test_setup.py`; release checks in `deployment/release/checks.sh` |
| 16a | Settings page (view only) | `backend/app/api/settings_api.py`, `app/workers/settings_tasks.py` (describe, test; interactive queue), `settings.read` in `access/catalog.py`, migration `0027_settings_read.py`; `frontend/src/pages/SettingsPage.tsx`, `config/navigation.ts` | `tests/integration/test_settings.py` |
| 16b | Custom roles | `backend/app/modules/access/roles.py`, `app/api/employees.py` (`/roles` routes), migration `0028_custom_roles.py`, `tests/integration/test_custom_roles.py`, `frontend/src/pages/RolesPage.tsx`, `features/employees/api.ts` (role hooks) |
| 16c | Policies editable in the UI | `backend/app/modules/settings/` (model, service), `app/auth/deps.py` (`get_app_settings`, `ConfigDep`), `app/api/settings_api.py` (policy and two-factor routes), `app/modules/approvals/` (org-wide requests, `org_two_factor`), `app/api/sql_api.py` (`/sql/defaults`), migration `0029_policy_settings.py`, `tests/integration/test_policy_settings.py`, `frontend/src/pages/SettingsPage.tsx` |
