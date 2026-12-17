# DataCore Product and Technical Specification

> SPEC.md is the primary product requirements document.

- **Product:** DataCore
- **Category:** Self-hosted Database Administration and Data Operations Platform
- **Architecture:** Modular Monolith
- **Deployment:** Docker Compose

## 1. Product Vision

DataCore is a centralized web application for managing database infrastructure, database access, data movement, schema migrations, retention policies, monitoring and operational auditing.

The objective is to replace multiple disconnected database administration tools with one secure control plane.

## 2. Supported Technologies

| Component | Technology |
|---|---|
| Frontend | React + TypeScript + Vite |
| UI | Tailwind CSS + shadcn/ui |
| API | Python + FastAPI |
| Validation | Pydantic |
| ORM | SQLAlchemy |
| Migrations | Alembic |
| SQL Editor | Monaco |
| Charts | Apache ECharts |
| Server state | TanStack Query |
| Client state | Zustand |
| PostgreSQL | psycopg3 |
| ClickHouse | clickhouse-connect |
| Redis | redis-py |
| Kafka | confluent-kafka |
| Background jobs | Celery |
| Job broker | Redis |
| Metadata database | PostgreSQL 17 |
| Authentication | Entra ID OIDC + Local Auth |
| Secrets | Infisical |
| Network | NetBird |
| Proxy | Traefik v3 |
| Monitoring | Prometheus + Grafana |
| Deployment | Docker Compose |
| Security scanning | Trivy + Syft |

## 3. Infrastructure Context

DataCore runs on a separate SSD Nodes server.

Managed database infrastructure is hosted on Hostinger servers.

Existing infrastructure:

- Traefik v3
- Infisical
- NetBird
- Prometheus
- Grafana
- PostgreSQL 17
- Docker

Reuse existing services where appropriate. Do not deploy duplicate monitoring or secrets-management infrastructure.

Do not assume actual IPs, ports, credentials or server capacity. Discover them before deployment.

## 4. Environment Architecture

Support unlimited environments.

Initial environments:

- Staging
- UAT
- Production
- Data Production

Environment names must never be hardcoded.

Hierarchy:

Organization → Environment → Cluster → Instance/Endpoint → Resource

Administrators must be able to:

- Create environments.
- Edit environments.
- Disable environments.
- Archive environments.
- Add multiple database endpoints.
- Test connections.
- Manage environment access.
- Configure environment-specific policies.

## 5. Application Modules

### Module 1: Authentication and Employees

- Entra ID SSO.
- Local login.
- MFA.
- Employee invitations.
- Employee activation/deactivation.
- Role assignment.
- Environment access.
- Session management.
- Password reset.
- Account activity.

### Module 2: Dashboard and Overview

Display:

- Environment health.
- Database availability.
- Connection status.
- Active database sessions.
- Running queries.
- Redis memory.
- Kafka consumer lag.
- ClickHouse query activity.
- Recent operational events.
- Background job status.

### Module 3: Environment and Connection Manager

- Unlimited environment management.
- Cluster management.
- Multiple instances.
- Database endpoint configuration.
- Connection testing.
- Secret integration.
- Engine and version identification.
- Connection health.
- Enable/disable/archive.

### Module 4: PostgreSQL Manager

Support PostgreSQL 14 and 17.

Features:

- Database explorer.
- Schema explorer.
- Table and column inspection.
- Index and sequence inspection.
- User and role management.
- Create and disable users.
- Password rotation.
- Grant/revoke privileges.
- Database, schema, table and sequence permissions.
- Active sessions.
- Running queries.
- Locks.
- Database statistics.
- Table sizes.
- Query cancellation.

### Module 5: ClickHouse Manager

Features:

- Database and table explorer.
- Column inspection.
- Users and roles.
- Grant/revoke privileges.
- Active queries.
- Query history.
- Storage statistics.
- Memory statistics.
- Parts and merges.
- TTL management.

### Module 6: Redis Manager

Features:

- Key explorer.
- Strings.
- Hashes.
- Lists.
- Sets.
- Sorted sets.
- Streams.
- Create/edit/delete/rename keys.
- TTL management.
- ACL user management.
- Client monitoring.
- Memory monitoring.
- Slow log.
- Replication and persistence.

Use bounded SCAN operations, never unbounded KEYS in production.

### Module 7: Kafka / Redpanda Manager

Features:

- Cluster and broker explorer.
- Topic management.
- Topic configuration.
- Partitions.
- Replication factor.
- Consumer groups.
- Consumer offsets.
- Consumer lag.
- ACL management.
- Retention settings.
- Topic deletion with safeguards.

### Module 8: SQL Workspace

- PostgreSQL and ClickHouse support.
- Monaco Editor.
- SQL syntax highlighting.
- Query execution.
- Results table.
- Query history.
- Query cancellation.
- Query timeout.
- Result limits.
- Environment selection.
- Query audit.

### Module 9: Data Transfer Engine

Support:

- Full database transfer.
- Selected table transfer.
- Selected columns.
- Filtered rows.
- Schema-only transfer.
- Data-only transfer.
- Incremental transfer where supported.
- Column mapping.
- Type conversion.
- Data transformation.
- Sensitive data masking.
- Conflict handling.
- Batch processing.
- Checkpoints.
- Retry and resume.
- Validation and reconciliation.
- Transfer history.

Transfers must execute through background workers.

Never overwrite target data silently.

Cross-engine transfers require explicit mapping and compatibility validation.

### Module 10: Schema Migration Manager

- Create migrations.
- Edit migrations.
- Schema comparison.
- Schema diff.
- SQL validation.
- Migration checksums.
- Dependency validation.
- Destructive-change detection.
- Lower-environment testing.
- Approval workflow.
- Migration execution.
- Execution logs.
- Recovery planning.
- Migration history.

### Module 11: Retention and Lifecycle Manager

PostgreSQL:

- Partition lifecycle.
- Archival.
- Scheduled cleanup.

ClickHouse:

- TTL expressions.
- Partition lifecycle.

Redis:

- Key expiration.
- TTL inspection.

Kafka:

- retention.ms.
- retention.bytes.
- cleanup.policy.

Use engine-specific implementation rather than pretending every engine supports the same retention behavior.

### Module 12: Monitoring and Observability

Integrate existing Prometheus and Grafana.

Features:

- Environment monitoring.
- Database health.
- PostgreSQL sessions.
- ClickHouse queries.
- Redis memory and clients.
- Kafka consumer lag.
- Service-to-database mapping.
- Background jobs.
- Monitoring dashboards.

Use native engine metrics where Prometheus does not provide the required information.

### Module 13: Audit and Approval Manager

Audit:

- Authentication.
- Employee changes.
- Role changes.
- Database grants.
- Queries.
- Transfers.
- Migrations.
- Kafka operations.
- Redis operations.
- Retention changes.
- Credential changes.
- Administrative actions.

Support approval workflows, including dual approval for configured high-risk operations.

### Module 14: Settings and Integrations

- Entra ID configuration.
- Infisical integration.
- Prometheus integration.
- Grafana integration.
- NetBird connectivity configuration.
- Environment policies.
- Session policies.
- Audit retention.
- Application settings.

## 6. End-to-End Workflows

### Workflow A: Employee Login

1. Employee opens DataCore.
2. Selects Microsoft login or local login.
3. Backend validates identity.
4. MFA is enforced according to policy.
5. Session is created.
6. Roles and environment permissions are loaded.
7. Dashboard displays authorized resources.

### Workflow B: Database Administration

1. Employee selects an environment.
2. Backend validates access.
3. Connection adapter retrieves authorized credentials.
4. Backend establishes a database connection.
5. Employee performs an authorized operation.
6. Operation is audited.
7. UI displays the result.

### Workflow C: Production to UAT Transfer

1. User selects Production as source.
2. User selects UAT as destination.
3. Selects database, tables or filtered rows.
4. DataCore previews row counts and compatibility.
5. Sensitive data masking is configured.
6. Transfer plan is validated.
7. Required approval is requested.
8. Background worker executes the transfer.
9. Checkpoints and progress are recorded.
10. Destination validation runs.
11. Final report and audit record are created.

### Workflow D: Schema Migration

1. Create migration.
2. Validate SQL.
3. Generate schema diff.
4. Review dependencies and risk.
5. Test in lower environment.
6. Obtain approval.
7. Execute against authorized target.
8. Verify resulting schema.
9. Record outcome and recovery information.

### Workflow E: Retention Change

1. Select engine and resource.
2. Inspect current policy.
3. Propose a new policy.
4. Preview impact.
5. Request approval if required.
6. Apply engine-specific configuration.
7. Verify the result.
8. Record audit event.

## 7. Application Architecture

Use a modular monolith with clear module boundaries.

Frontend communicates with FastAPI through authenticated APIs.

Backend contains:

- Authentication.
- RBAC.
- Employee management.
- Environment management.
- Database adapters.
- Query execution.
- Data transfer.
- Migration management.
- Retention management.
- Audit.
- Approval workflows.
- Integrations.

Background workers handle long-running operations.

Database-specific code must stay within adapters.

Do not introduce microservices or Kubernetes initially.

## 8. Suggested Repository Structure

```
datacore/
├── frontend/
│   └── src/
│       ├── components/
│       ├── layouts/
│       ├── pages/
│       ├── features/
│       ├── services/
│       ├── hooks/
│       ├── stores/
│       └── types/
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── auth/
│   │   ├── models/
│   │   ├── schemas/
│   │   ├── modules/
│   │   │   ├── employees/
│   │   │   ├── roles/
│   │   │   ├── environments/
│   │   │   ├── databases/
│   │   │   ├── access/
│   │   │   ├── queries/
│   │   │   ├── monitoring/
│   │   │   ├── audit/
│   │   │   ├── transfers/
│   │   │   ├── migrations/
│   │   │   └── retention/
│   │   ├── adapters/
│   │   │   ├── postgresql/
│   │   │   ├── clickhouse/
│   │   │   ├── redis/
│   │   │   └── kafka/
│   │   ├── integrations/
│   │   │   ├── infisical/
│   │   │   ├── prometheus/
│   │   │   ├── grafana/
│   │   │   └── microsoft/
│   │   ├── workers/
│   │   └── websocket/
│   ├── migrations/
│   └── tests/
├── deployment/
│   ├── compose.yaml
│   ├── traefik/
│   ├── configs/
│   └── scripts/
└── docs/
    ├── SEC.md
    ├── SPEC.md
    ├── BUILD_STATUS.md
    ├── DECISIONS.md
    ├── KNOWN_ISSUES.md
    └── IMPLEMENTATION_MAP.md
```

_Note: the original paste had no indentation. The nesting shown here is the most likely reading of it._

## 9. Background Jobs

Use Celery and Redis for:

- Data transfers.
- Schema migrations.
- Scheduled retention jobs.
- Bulk operations.
- Long-running administrative tasks.

Implement:

- Job states.
- Progress reporting.
- Checkpoints.
- Retries.
- Safe cancellation.
- Execution history.
- Worker authorization checks.

## 10. Initial Performance Targets

These are design targets, not verified capacity guarantees.

- 50–100 concurrent dashboard users.
- Initial API query timeout: 30 seconds, configurable.
- Default SQL result limit: 1,000 rows.
- Configurable maximum result limit.
- Bounded worker concurrency.
- Tunable polling intervals.
- No synchronous HTTP execution for long-running transfers.

Validate through load testing on actual infrastructure.

## 11. Development Roadmap

- Phase 0: Architecture and repository discovery.
- Phase 1: Application foundation.
- Phase 2: Authentication and employee management.
- Phase 3: Environment and connection management.
- Phase 4: PostgreSQL administration.
- Phase 5: ClickHouse administration.
- Phase 6: Redis management.
- Phase 7: Kafka/Redpanda management.
- Phase 8: SQL workspace.
- Phase 9: Data transfer engine.
- Phase 10: Schema migration manager.
- Phase 11: Retention manager.
- Phase 12: Monitoring and observability.
- Phase 13: Audit and approvals.
- Phase 14: Production hardening and deployment.

Every phase requires tests, documentation and acceptance review before the next phase begins.

## 12. Product Acceptance Principles

DataCore must:

- Support unlimited environments.
- Enforce server-side authorization.
- Keep database credentials out of the frontend.
- Support all four database technology families.
- Preserve engine-specific capabilities.
- Provide controlled cross-environment data transfers.
- Support schema migrations and retention management.
- Provide auditability.
- Integrate with existing infrastructure.
- Deploy using Docker Compose.
- Be maintainable and extensible.
