import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiGet, apiPost } from '@/services/api'
import { withApproval } from '@/features/audit/request'

export interface PgEndpoint {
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

export type Row = Record<string, unknown>
export interface Rows {
  rows: Row[]
  truncated: boolean
  server_version: number
}
export interface OneRow {
  row: Row | null
  server_version: number
}

export interface PgParams {
  database?: string
  schema?: string
  table?: string
}

export const usePgEndpoints = () =>
  useQuery({ queryKey: ['postgres', 'endpoints'], queryFn: () => apiGet<PgEndpoint[]>('/postgres/endpoints') })

function path(endpointId: string, op: string, params: PgParams) {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v)
  const qs = q.toString()
  return `/endpoints/${endpointId}/postgres/${op}${qs ? `?${qs}` : ''}`
}

/** One read-only catalog/monitoring call, run by a worker against the endpoint. */
export function usePg<T = Rows>(
  endpointId: string | undefined,
  op: string,
  params: PgParams = {},
  opts: { enabled?: boolean; refetchInterval?: number | false } = {},
) {
  return useQuery({
    queryKey: ['postgres', endpointId, op, params],
    queryFn: () => apiGet<T>(path(endpointId ?? '', op, params)),
    enabled: Boolean(endpointId) && (opts.enabled ?? true),
    refetchInterval: opts.refetchInterval,
    retry: false,
    staleTime: 15_000,
  })
}

export function formatBytes(v: unknown): string {
  if (typeof v !== 'number') return '—'
  const units = ['B', 'kB', 'MB', 'GB', 'TB']
  let n = v
  let i = 0
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i++
  }
  return `${n.toFixed(i === 0 ? 0 : 1)} ${units[i]}`
}

export function formatVersion(num: number | undefined): string {
  if (!num) return ''
  return `${Math.floor(num / 10000)}.${num % 10000}`
}

export interface ChangeResult {
  message: string
  /** Generated password: show once, never keep. */
  password?: string
}

/** One change, applied by a worker. Afterwards the endpoint's cached reads are refreshed. */
export function useEngineChange<R extends ChangeResult = ChangeResult>(
  engine: 'postgres' | 'clickhouse' | 'redis' | 'kafka',
  endpointId: string,
) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ op, params }: { op: string; params: Record<string, unknown> }) =>
      withApproval((extra) => apiPost<R>(`/endpoints/${endpointId}/${engine}/changes/${op}`, { params, ...extra })),
    onSettled: (_d, _e, v) => {
      if (!v.op.endsWith('_preview')) void qc.invalidateQueries({ queryKey: [engine, endpointId] })
    },
  })
}

export const usePgChange = (endpointId: string) => useEngineChange('postgres', endpointId)
