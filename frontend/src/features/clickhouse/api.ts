import { useQuery } from '@tanstack/react-query'
import { apiGet } from '@/services/api'
import type { Row } from '@/features/postgres/api'

export interface ChEndpoint {
  id: string
  name: string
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
  changes_blocked: string | null
}

export interface ChRows {
  rows: Row[]
  truncated: boolean
  server_version: string
}
export interface ChOneRow {
  row: Row | null
  server_version: string
}

export type ChParams = Partial<Record<'database' | 'table' | 'hours' | 'user' | 'failed', string>>

export const useChEndpoints = () =>
  useQuery({ queryKey: ['clickhouse', 'endpoints'], queryFn: () => apiGet<ChEndpoint[]>('/clickhouse/endpoints') })

/** One read-only system-table query, run by a worker against the endpoint. */
export function useCh<T = ChRows>(
  endpointId: string | undefined,
  op: string,
  params: ChParams = {},
  opts: { enabled?: boolean; refetchInterval?: number | false } = {},
) {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v)
  const qs = q.toString()
  return useQuery({
    queryKey: ['clickhouse', endpointId, op, params],
    queryFn: () => apiGet<T>(`/endpoints/${endpointId}/clickhouse/${op}${qs ? `?${qs}` : ''}`),
    enabled: Boolean(endpointId) && (opts.enabled ?? true),
    refetchInterval: opts.refetchInterval,
    retry: false,
    staleTime: 15_000,
  })
}
