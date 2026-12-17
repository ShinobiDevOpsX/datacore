# DataCore — Infrastructure Discovery

_SPEC §3: don't assume IPs, ports, credentials or capacity; discover them. Nothing below is filled in from assumption. "Unknown" means not yet discovered._

## Development host (discovered 2026-12-14)
| Item | Value |
|---|---|
| Python | 3.14.4 (containers will pin 3.12; see ARCHITECTURE OPEN-5) |
| Node / npm / pnpm | 20.20.0 / 10.8.2 / 10.34.5 |
| Docker / Compose | 28.3.3 / v2.39.1 |
| git | 2.53.0 |
| psql client | 18.7 |
| uv, poetry, trivy, syft, gitleaks | not installed |
| CPU / RAM / free disk | 8 cores / 14 GiB / 93 GiB |

## Fleet discovered from Komodo (read-only, 2026-12-14)
Source: Komodo Core v2.3.3 (`ListServers`, `ListTags`, `ListAllContainers`). Public IPs and agent keys are left out on purpose: DataCore must connect over NetBird, never public IPs. Komodo is the source if they're needed.

| Komodo server | Tag (environment) | CPU / RAM | Disk used | Likely provider |
|---|---|---|---|---|
| Local | Jenkins (shared tooling); **DataCore host** | 12c / 46 GB | **85%** ⚠ | SSD Nodes (owner confirmed) |
| Gear5 | Production | 4c / 15.6 GB | 46% | Hostinger |
| ghostnode | UAT | 4c / 15.6 GB | 63% | Hostinger |
| tsukuyomi | Pre-Production (runs `*-staging` containers) | 4c / 15.6 GB | 49% | Hostinger |
| srv1436839 | Data-Production | 8c / 31 GB | **82%** ⚠ | Hostinger |
| srv1780515 | Go-Green-Prod | 2c / 7.7 GB | 45% | Hostinger |
| kage-01 | Gateway | 4c / 15.6 GB | 17% | Hostinger |

### Shared services
| Service | Where | Version | Exposure |
|---|---|---|---|
| Infisical | Local (`infisical_app`) | `latest-postgres` | 127.0.0.1:8091 |
| Prometheus | Local (`central_monitoring` network) | v2.55.1 | 127.0.0.1:9090 |
| Grafana | Local | 13.2.1 | 127.0.0.1:3000 |
| Alertmanager, blackbox exporter | Local | v0.29.0 / v0.25.0 | internal |
| Metrics agents | Grafana Alloy v1.22.0 + cAdvisor on every Hostinger host | | internal |
| Traefik | **kage-01** (Gateway), not on Local | v3.0 | :80, :443 |
| NetBird management/signal + dashboard | srv1780515 (Go-Green-Prod; owner confirmed) | latest | 3478/udp; dashboard 127.0.0.1:8083 |
| Shared PostgreSQL 17 | Local (`shared-postgres`) | 17 | 127.0.0.1:5432 (candidate for DataCore metadata DB, OPEN-1) |

### Managed engines per environment
| Env (Komodo tag) | PostgreSQL | ClickHouse | Redis | Kafka / Redpanda |
|---|---|---|---|---|
| Production (Gear5) | `postgres17-prod` 17 :5432; `temporal-postgresql` 16 :5434 | `clickhouse` (latest) :9000/:8123 | `redis-server` 8.6 :6379 | `redpanda` v25.1.2 :9092/:19092, admin :9644 |
| UAT (ghostnode) | `postgres17-new-uat` 17 (PostGIS) :5432; `temporal-postgresql` 16 :5434 | `clickhouse` 26.5.1.882 :9000/:8123/:9009 | `redis-server` 7 :5379 | `kafka1` cp-kafka (KRaft) :9096 |
| Pre-Prod/Staging (tsukuyomi) | `postgres17-staging` 17 127.0.0.1:6432; `postgres17-replica` 17 :5432; temporal 16 :5434 | `clickhouse-staging` 26.5.1.882 :9000/:8123 | `redis-server` 8 :6379 | `redpanda` v25.1.2 :9092/:9093/:19092/:19093 |
| Data-Production (srv1436839) | none found | `clickhouse` (latest) :9000/:8123/:9009 | `redis-server` 7 :6379 | `broker` cp-kafka (SCRAM) :9093–9096 |
| Go-Green-Prod (srv1780515) | `postgres17-gogreen` 17 (PostGIS) :5432 | none | `redis-server` 8 :5379 | `redpanda` (latest) :19092, admin :9644 |

Ports are the published host ports. The NetBird address of each host is still **unknown** (Komodo doesn't report it). TLS: **no engine has TLS today** (owner confirmed 2026-12-14). It will be added later.

### Findings that affect DataCore
1. **No PostgreSQL 14 instance found.** The spec requires PG14 support, so PG14 testing will need a disposable container (KI-010).
2. **Many database ports are published on 0.0.0.0** (Docker bypasses ufw by default). This conflicts with SEC §5 ("avoid public database ports"). See KI-008. Whether a cloud firewall blocks them is unknown.
3. **Disk pressure:** Local at 85% and srv1436839 at 82% are above Komodo's 75% warning threshold. That matters for siting the DataCore host (KI-009).
4. **Traefik sits on kage-01, not on the DataCore host.** DataCore routing would go Gateway Traefik → DataCore host over NetBird, or need a local Traefik. To be decided in Phase 14.
5. An extra environment, Go-Green-Prod, exists beyond the four initial ones. It's handled as data (unlimited environments).
6. Several images use the `latest` tag (ClickHouse prod and data-prod, Kafka, Redpanda). The adapter must detect versions at connect time rather than assume them.

## Still unknown
| Item | Needed by |
|---|---|
| NetBird peer addresses and ACL groups for each host, including whether Local (DataCore host) is already a peer. Read from the NetBird dashboard on srv1780515. | Phase 3 |
| Whether service identities exist per engine | Phase 3 |
| Infisical project/environment layout and machine-identity method | Phase 3 |
| Entra ID tenant and app registration | Phase 2 |
| DNS name for DataCore | Phase 14 |

## How discovery can proceed (needs owner approval)
1. The owner runs the commands above on the servers and pastes the output, **or**
2. Discovery is **read-only**, through the connected ops tools. Komodo was used on 2026-12-14 at the owner's request. Infisical is listed by structure only; secret values are never read.

No credential values are ever recorded in this file. Record only Infisical secret paths.
