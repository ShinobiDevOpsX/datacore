export type Status = 'active' | 'disabled' | 'archived'
export type SaslMechanism = 'PLAIN' | 'SCRAM-SHA-256' | 'SCRAM-SHA-512'
export type Engine = 'postgresql' | 'clickhouse' | 'redis' | 'kafka' | 'redpanda'

export const ENGINES: { value: Engine; label: string }[] = [
  { value: 'postgresql', label: 'PostgreSQL' },
  { value: 'clickhouse', label: 'ClickHouse' },
  { value: 'redis', label: 'Redis' },
  { value: 'kafka', label: 'Kafka' },
  { value: 'redpanda', label: 'Redpanda' },
]

export const engineLabel = (e: string) => ENGINES.find((x) => x.value === e)?.label ?? e

export interface SecretRef {
  project: string
  environment: string
  path: string
  key: string
}

export interface EndpointInfo {
  id: string
  cluster_id: string
  name: string
  host: string
  port: number
  role: 'primary' | 'replica'
  tls_mode: 'disable' | 'require' | 'verify-full'
  database: string | null
  username: string | null
  admin_port: number | null
  /** Kafka/Redpanda superusers an Admin listed (D-143); null when not set. */
  superusers: string[] | null
  sasl_mechanism: SaslMechanism | null
  status: Status
  effective_status: Status
  engine_version: string | null
  health_status: 'unknown' | 'healthy' | 'unhealthy'
  health_detail: string | null
  health_checked_at: string | null
  can_manage: boolean
  can_test: boolean
  has_secret: boolean
  secret_ref: SecretRef | null
  manage_username: string | null
  manage_secret_ref: SecretRef | null
  changes_allowed: boolean
}

export interface ClusterInfo {
  id: string
  environment_id: string
  name: string
  engine: Engine
  description: string
  status: Status
  effective_status: Status
  can_manage: boolean
  endpoints: EndpointInfo[]
}

/** Where an environment's endpoint secrets must live in Infisical (KI-139). A location, never a value. */
export interface SecretScope {
  project: string
  environment: string
  path: string
}

export interface EnvironmentSummary {
  id: string
  name: string
  slug: string
  description: string
  is_production: boolean
  status: Status
  sort_order: number
  /** Only for people who manage the environment or its connections. */
  secret_scope: SecretScope | null
  can_set_secret_scope: boolean
  can_manage: boolean
  can_add_clusters: boolean
  cluster_count: number
  endpoint_count: number
  created_at: string
}

export interface EnvironmentDetail extends EnvironmentSummary {
  clusters: ClusterInfo[]
}

export interface EndpointInput {
  name: string
  host: string
  port: number
  role: 'primary' | 'replica'
  tls_mode: 'disable' | 'require' | 'verify-full'
  database: string | null
  username: string | null
  secret_ref: SecretRef | null
  manage_username: string | null
  manage_secret_ref: SecretRef | null
  admin_port: number | null
  /** Kafka/Redpanda superusers an Admin listed (D-143); null when not set. */
  superusers: string[] | null
  sasl_mechanism: SaslMechanism | null
  changes_allowed: boolean
}

export interface JobInfo {
  id: string
  type: string
  state: 'queued' | 'running' | 'paused' | 'succeeded' | 'failed' | 'cancelled'
  error: string | null
  created_at: string
  finished_at: string | null
}
