# DataCore Security Engineering Specification

> SEC.md is mandatory for every development phase.

## 1. Purpose

This document defines mandatory security requirements for DataCore. Every developer, AI coding agent, module and background worker must follow these requirements.

Security must be implemented from Phase 1, not postponed until production deployment.

No application can be guaranteed vulnerability-free. The objective is secure-by-design development, continuous testing and timely remediation.

## 2. Authentication

Support:

- Microsoft Entra ID using OIDC Authorization Code Flow with PKCE.
- Local username/password authentication.
- Argon2id password hashing.
- MFA using TOTP and WebAuthn/passkeys.
- Secure password reset.
- Invitation-based registration.
- Login rate limiting.
- Session revocation.
- Break-glass emergency administrator access with enhanced auditing.

Never automatically link local and SSO identities using an unverified email.

## 3. Authorization and RBAC

Implement granular, default-deny RBAC.

Initial roles:

- Viewer
- Editor
- Admin

Permissions must be independently configurable at:

- Organization
- Environment
- Cluster
- Connection
- Database
- Schema
- Table
- Resource

Dashboard Admin must not automatically receive native database superuser permissions.

Every API and background job must independently validate permissions.

Protect against IDOR, privilege escalation and cross-environment access.

## 4. Secrets Management

Use Infisical.

- Never hardcode secrets.
- Never commit credentials.
- Never expose secrets to frontend code.
- Never log passwords, tokens or connection strings.
- Use scoped machine identities.
- Support credential rotation.
- Mask sensitive values.
- Separate development, staging and production secrets.

## 5. Database Security

Support PostgreSQL, ClickHouse, Redis and Kafka/Redpanda.

- Connect through backend adapters only.
- Use private NetBird networking.
- Avoid public database ports.
- Use TLS where supported.
- Use dedicated service identities.
- Apply least privilege.
- Use read-only production identities by default.
- Enforce connection and query timeouts.
- Restrict concurrent operations.
- Validate database permissions independently of dashboard permissions.

## 6. Production Protection

Production operations require explicit permissions.

Approval policies must cover:

- Data extraction.
- Data transfer.
- Destructive SQL.
- Schema migrations.
- Database deletion.
- User and privilege changes.
- Bulk operations.
- Kafka topic deletion.
- Redis bulk deletion.
- Retention reductions.
- Credential rotation.

Support single and dual approval.

Approval must be tied to the exact operation plan, target and artifact checksum where relevant. Any material change invalidates approval.

## 7. Data Protection

- Mask sensitive production data before lower-environment transfers.
- Never silently overwrite destination data.
- Restrict exports.
- Validate transfer source and destination.
- Protect temporary data and checkpoints.
- Delete temporary files after completion.
- Audit all data operations.
- Restrict access to query results and sensitive values.

## 8. Background Worker Security

Every worker must:

- Revalidate the requesting actor.
- Revalidate permissions and approvals.
- Validate target environment and connection.
- Use scoped credentials.
- Validate job payloads.
- Record actor, request and job IDs.
- Avoid logging secrets.
- Enforce resource limits.

Queued jobs must not bypass revoked permissions.

## 9. API and Frontend Security

Follow OWASP guidance.

Implement:

- Input validation.
- Output encoding.
- CSRF protection.
- Secure cookies.
- CORS restrictions.
- Rate limiting.
- Request size limits.
- Security headers.
- Safe error handling.
- SSRF protection.
- Command injection protection.
- Path traversal protection.
- Secure WebSocket authorization.

Never trust frontend authorization checks.

## 10. Audit Logging

Audit authentication, employee changes, access changes, database operations, transfers, migrations, retention, approvals and administrative actions.

Record:

- Actor.
- Action.
- Target.
- Environment.
- Timestamp.
- Request ID.
- Job ID.
- Before/after values where appropriate.
- Approval reference.
- Outcome.

Audit records must be append-only to ordinary users and protected against tampering.

Do not log secrets or sensitive query results.

## 11. Infrastructure Security

- Docker Compose deployment.
- Non-root containers wherever practical.
- Private container networks.
- Traefik v3 ingress and TLS.
- NetBird private connectivity.
- Infisical secrets.
- Container resource limits.
- Restricted Docker socket access.
- Secure backup and restoration procedures.
- Regular OS and dependency updates.

## 12. Secure Development Lifecycle

Every phase must include:

1. Threat and permission review.
2. Input validation.
3. Authentication and authorization tests.
4. Unit and integration tests.
5. Dependency scanning.
6. Secret scanning.
7. Appropriate security testing.
8. Documentation of unresolved risks.

Use Trivy and Syft for container scanning and SBOM generation.

Before production:

- Perform security testing and an independent penetration test.
- Resolve critical findings.
- Fix high findings or formally document risk acceptance.
- Validate backups and recovery.
- Review production permissions.

## 13. Mandatory Engineering Rules

- Never bypass authentication for convenience.
- Never weaken authorization to make a test pass.
- Never expose credentials.
- Never use real production credentials in tests.
- Never perform destructive production operations without explicit approval.
- Never invent infrastructure addresses or credentials.
- Never silently remove existing security controls.
- Never mark security work complete without tests.
- Stop and ask when a security-sensitive requirement is unclear.

SEC.md is mandatory for every development phase.
