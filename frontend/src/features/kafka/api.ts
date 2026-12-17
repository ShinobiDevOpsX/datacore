import { useQuery } from '@tanstack/react-query'
import { apiGet } from '@/services/api'
import type { Row } from '@/features/postgres/api'

export interface KafkaEndpoint {
  id: string
  name: string
  engine: 'kafka' | 'redpanda'
  host: string
  port: number
  role: string
  engine_version: string | null
  health_status: 'unknown' | 'healthy' | 'unhealthy'
  effective_status: 'active' | 'disabled' | 'archived'
  cluster_id: string
  cluster_name: string
  environment_id: string
  environment_name: string
  is_production: boolean
  permissions: string[]
  has_manage_login: boolean
  changes_allowed: boolean
  /** Why changes aren't possible here (production, or no login and not allowed). */
  changes_blocked: string | null
}

export interface KafkaRows {
  rows: Row[]
  truncated?: boolean
  enabled?: boolean
  engine: string
}
export interface KafkaOneRow {
  row: Row | null
  engine: string
}

export type KafkaParams = Partial<Record<'topic' | 'group' | 'internal', string>>

export const useKafkaEndpoints = () =>
  useQuery({ queryKey: ['kafka', 'endpoints'], queryFn: () => apiGet<KafkaEndpoint[]>('/kafka/endpoints') })

/** One read, run by a worker against the cluster. */
export function useKafka<T = KafkaRows>(
  endpointId: string | undefined,
  op: string,
  params: KafkaParams = {},
  opts: { enabled?: boolean; refetchInterval?: number | false } = {},
) {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v)
  const qs = q.toString()
  return useQuery({
    queryKey: ['kafka', endpointId, op, params],
    queryFn: () => apiGet<T>(`/endpoints/${endpointId}/kafka/${op}${qs ? `?${qs}` : ''}`),
    enabled: Boolean(endpointId) && (opts.enabled ?? true),
    refetchInterval: opts.refetchInterval,
    retry: false,
    staleTime: 15_000,
  })
}
