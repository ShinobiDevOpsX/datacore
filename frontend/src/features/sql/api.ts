import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiGet, apiPost } from '@/services/api'

export interface SqlEndpoint {
  id: string
  name: string
  engine: 'postgresql' | 'clickhouse'
  host: string
  port: number
  database: string | null
  effective_status: string
  cluster_name: string
  environment_id: string
  environment_name: string
  is_production: boolean
  can_query: boolean
  can_write: boolean
  /** Set only for people who may write: why writes can't run here. */
  write_blocked: string | null
  write_approval: 'none' | 'single' | 'dual'
}

export interface QueryResult {
  query_id: string
  columns: { name: string; type: string }[]
  rows: unknown[][]
  row_count: number
  truncated: boolean
  truncated_reason: string | null
  duration_ms: number
  /** Writes only. */
  affected_rows?: number | null
  statement?: string
}

export interface WritePreview {
  statement: string
  destructive: boolean
  reasons: string[]
  database: string | null
  environment_name: string
  confirm_phrase: string
  plan_token: string
  expires_in: number
  transactional: boolean
  approval: { kind: string; mode: 'none' | 'single' | 'dual' }
}

export interface HistoryItem {
  id: string
  endpoint_id: string
  engine: string
  mode: 'read' | 'write'
  database: string | null
  query_text: string
  state: 'running' | 'succeeded' | 'failed' | 'cancelled'
  row_count: number | null
  truncated: boolean
  duration_ms: number | null
  error: string | null
  started_at: string
  finished_at: string | null
}

export interface QueryInput {
  endpoint_id: string
  sql: string
  database?: string
  row_limit: number
  timeout_seconds: number
  query_id: string
  mode?: 'read' | 'write'
  plan_token?: string
  confirm?: string
  approval_id?: string
}

export interface SqlDefaults {
  row_limit: number
  timeout_seconds: number
  max_rows: number
  max_timeout_seconds: number
}

// Starting row limit and timeout, set on the Settings page (16c).
export const useSqlDefaults = () =>
  useQuery({ queryKey: ['sql', 'defaults'], queryFn: () => apiGet<SqlDefaults>('/sql/defaults') })

export const useSqlEndpoints = () =>
  useQuery({ queryKey: ['sql', 'endpoints'], queryFn: () => apiGet<SqlEndpoint[]>('/sql/endpoints') })

export const useSqlHistory = (endpointId?: string) =>
  useQuery({
    queryKey: ['sql', 'history', endpointId],
    queryFn: () => apiGet<HistoryItem[]>(`/sql/history${endpointId ? `?endpoint_id=${endpointId}` : ''}`),
    staleTime: 5_000,
  })

export function useRunQuery() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (input: QueryInput) => apiPost<QueryResult>('/sql/queries', input),
    onSettled: () => void qc.invalidateQueries({ queryKey: ['sql', 'history'] }),
  })
}

export const useCancelQuery = () =>
  useMutation({ mutationFn: (queryId: string) => apiPost<{ message: string }>(`/sql/queries/${queryId}/cancel`) })

export const usePreviewWrite = () =>
  useMutation({
    mutationFn: (input: { endpoint_id: string; sql: string; database?: string }) => apiPost<WritePreview>('/sql/write/preview', input),
  })

export function useRequestWrite() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (b: { endpoint_id: string; sql: string; database?: string; reason: string }) =>
      apiPost<{ approval: { id: string; required: number } }>('/sql/write/request', b),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['approvals'] }),
  })
}
