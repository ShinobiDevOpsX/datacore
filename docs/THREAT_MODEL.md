# DataCore — Threat and Permission Review (Phase 0 baseline)

_SEC §12.1. Each phase revisits the rows it touches and adds its own._

## Assets
1. Credentials for managed databases (Infisical secret refs, plus values in memory)
2. Production data: query results, transfer streams, checkpoints, temp files
3. Employee identities, sessions and MFA secrets
4. RBAC grants and approval records
5. Audit trail
6. DataCore's own Infisical machine identity and metadata DB credentials

## Trust boundaries
- B1: Browser ↔ Traefik ↔ API (internet or VPN facing)
- B2: API ↔ Celery broker/workers (internal network, payloads are untrusted until validated)
- B3: API/worker ↔ managed engines over NetBird
- B4: API/worker ↔ Infisical
- B5: Entra ID (external IdP) ↔ API

## Threats and planned mitigations
| # | Threat (STRIDE) | Boundary | Mitigation | Phase | SEC ref |
|---|---|---|---|---|---|
| T1 | Session theft or fixation (S) | B1 | Opaque server-side sessions, `__Host-` HttpOnly Secure cookie, rotation on login and privilege change | 1–2 | §2, §9 |
| T2 | CSRF on state-changing APIs (T) | B1 | Synchronizer token, SameSite, strict CORS | 1 | §9 |
| T3 | Brute force or credential stuffing (S) | B1 | Rate limiting, Argon2id, MFA, lockout signals | 2 | §2 |
| T4 | Account takeover by SSO/local email linking (S, E) | B5 | No automatic linking; verified claims and admin action only | 2 | §2 |
| T5 | IDOR or cross-environment access (I, E) | B1 | Central `authorize()` on every route; scope resolved server-side from IDs, never from client-sent scope | 1–3 | §3 |
| T6 | Privilege escalation through role management (E) | B1 | Granting needs a permission at ≥ the target scope; users can't grant above their own rights; audited | 2 | §3 |
| T7 | Queued job runs after access is revoked (E) | B2 | Worker revalidates actor, permissions and approval at start and at each checkpoint | 1 (framework), 9+ | §8 |
| T8 | Forged or tampered job payload (T) | B2 | Payload carries IDs only and is validated with Pydantic; broker sits on the private network | 1 | §8 |
| T9 | Secret leakage in logs, errors or frontend (I) | all | Redacting log filter, generic error responses, secret_ref-only models, tests asserting no secrets appear | 1 | §4 |
| T10 | SQL injection in the admin UI (T) | B3 | Parameterized identifiers and values in adapters; the SQL workspace is raw by design but gated by permission, timeout, limits and audit | 4, 8 | §5, §9 |
| T11 | SSRF through the endpoint "test connection" feature (I) | B3 | Endpoint hosts restricted by admin-configured allowlist and CIDR rules; no redirects to arbitrary hosts | 3 | §9 |
| T12 | Destructive production operation without approval (T) | B3 | Approval bound to `plan_sha256`, dual approval by policy, read-only production identities by default | 9–13 | §6 |
| T13 | Approval reused for a changed plan (T) | B1/B2 | Hash binding; any change invalidates the approval | 13 | §6 |
| T14 | Unmasked production data in lower environments (I) | B3 | Masking required in the production→lower transfer plan; validation blocks unmasked sensitive columns | 9 | §7 |
| T15 | Audit tampering (R) | metadata DB | Append-only grants and hash chain; admin UI has no delete path | 1 (table), 13 | §10 |
| T16 | Docker socket or container escape (E) | host | No socket mounts, non-root containers, resource limits | 1, 14 | §11 |
| T17 | Vulnerable dependencies or leaked secrets in the repo (T, I) | supply chain | Trivy, Syft SBOM and gitleaks in CI and pre-commit | 1 | §12 |
| T18 | Redis `KEYS` or unbounded ops blocking production (D) | B3 | Adapter exposes only bounded SCAN, with limits and timeouts | 6 | SPEC M6 |
| T19 | Unauthenticated WebSocket (I) | B1 | Session cookie and origin checked at handshake; per-message authorization | 1 (if used) | §9 |

## Unresolved risks (Phase 0)
- R1: Infrastructure facts are unknown (see INFRA_DISCOVERY.md). NetBird reachability and TLS support on each engine are unverified.
- R2: Trivy, Syft and gitleaks aren't installed on the dev host. The plan is to run them as containers, which needs approval to pull their images.
