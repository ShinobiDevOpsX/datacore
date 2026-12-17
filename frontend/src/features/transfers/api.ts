import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { withApproval } from '@/features/audit/request'
import { apiGet, apiPost } from '@/services/api'

export type Mode = 'empty_only' | 'append' | 'upsert' | 'replace'
export type Content = 'schema' | 'data' | 'both'

export interface TransferEndpoint {
  id: string
  name: string
  engine: 'postgresql' | 'clickhouse'
  host: string
  port: number
  database: string | null
  cluster_name: string
  environment_id: string
  environment_name: string
  is_production: boolean
  can_source: boolean
  can_target: boolean
  blocked: string | null
}

export type MaskKind = 'none' | 'null' | 'fixed' | 'hash' | 'email' | 'partial' | 'date_shift'

export interface ColumnRule {
  column: string
  target?: string | null
  mask: MaskKind
  value?: string | null
  keep_start?: number
  keep_end?: number
  shift_days?: number
  cast?: string | null
}

export interface TableSpec {
  schema_name?: string | null
  name: string
  columns?: string[] | null
  where?: string | null
  mode: Mode
  rules?: ColumnRule[]
  watermark?: string | null
  since?: string | null
}

export interface SourceColumn {
  name: string
  type: string
  copied: boolean
  sensitive: string | null
  suggested_mask: MaskKind | null
  target_type: string | null
}

export interface TransferPlan {
  source_endpoint_id: string
  target_endpoint_id: string
  source_database?: string
  target_database?: string
  content: Content
  include_indexes: boolean
  batch_size: number
  tables: TableSpec[]
  all_tables?: boolean
  schemas?: string[] | null
  all_mode?: Mode
  target_schema?: string | null
  previous_transfer_id?: string | null
}

export interface PreviewTable {
  table: string
  action: string
  columns: string[]
  key: string[] | null
  resumable: boolean
  source_rows: number | null
  target_rows: number | null
  estimate?: number | null
  issues: string[]
  warnings: string[]
  targets: string[]
  source_columns: SourceColumn[]
}

export interface Preview {
  tables: PreviewTable[]
  plan: TransferPlan
  plan_sha256: string
  startable: boolean
  plan_token: string | null
  confirm_phrase: string | null
  target_environment_name: string
}

export interface Transfer {
  id: string
  engine: string
  source_endpoint_id: string
  target_endpoint_id: string
  source_database: string | null
  target_database: string | null
  content: Content
  state: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled'
  stalled: boolean
  cancel_requested: boolean
  attempts: number
  tables_total: number
  tables_done: number
  rows_copied: number
  current_table: string | null
  validation: 'passed' | 'differences' | null
  error: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  mine: boolean
  can_act: boolean
  source_label: string
  target_label: string
}

export interface TableStatus {
  table: string
  mode: Mode
  columns: string[] | null
  where: string | null
  status: 'pending' | 'started' | 'done'
  created: boolean
  rows: number
  validation: { status: string; source: number | null; target: number | null; target_before?: number; note?: string } | null
  notes: string[]
  watermark: string | null
  since: string | null
  high_water: string | null
}

export interface TransferDetail extends Transfer {
  previous_transfer_id: string | null
  plan: TransferPlan
  plan_sha256: string
  tables: TableStatus[]
}

export interface SourceTable {
  schema: string | null
  name: string
  rows: number | null
  engine?: string
}

const KEY = ['transfers']
const active = (s?: string) => s === 'queued' || s === 'running'

export const useTransferEndpoints = () =>
  useQuery({ queryKey: [...KEY, 'endpoints'], queryFn: () => apiGet<TransferEndpoint[]>('/transfers/endpoints') })

export const useSourceTables = (endpointId: string, database: string, enabled: boolean) =>
  useQuery({
    queryKey: [...KEY, 'tables', endpointId, database],
    queryFn: () =>
      apiGet<{ database: string; tables: SourceTable[] }>(
        `/transfers/source-tables?endpoint_id=${encodeURIComponent(endpointId)}${database ? `&database=${encodeURIComponent(database)}` : ''}`,
      ),
    enabled,
    retry: false,
  })

export const useTransfers = () =>
  useQuery({
    queryKey: [...KEY, 'list'],
    queryFn: () => apiGet<Transfer[]>('/transfers'),
    refetchInterval: (q) => (q.state.data?.some((t) => active(t.state)) ? 3000 : false),
  })

export const useTransfer = (id: string | undefined) =>
  useQuery({
    queryKey: [...KEY, 'detail', id],
    queryFn: () => apiGet<TransferDetail>(`/transfers/${id}`),
    enabled: Boolean(id),
    refetchInterval: (q) => (active(q.state.data?.state) ? 2000 : false),
  })

export const useIncrementalPlan = () =>
  useMutation({ mutationFn: (id: string) => apiGet<{ plan: TransferPlan; left_out: string[] }>(`/transfers/${id}/incremental-plan`) })

export const usePreviewTransfer = () => useMutation({ mutationFn: (plan: TransferPlan) => apiPost<Preview>('/transfers/preview', plan) })

function useTransferAction<I>(fn: (input: I) => Promise<Transfer>) {
  const qc = useQueryClient()
  return useMutation({ mutationFn: fn, onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) })
}

export const useStartTransfer = () =>
  useTransferAction((input: { plan: TransferPlan; plan_token: string; confirm?: string }) =>
    withApproval((extra) => apiPost<Transfer>('/transfers', { ...input, ...extra })),
  )
export const useCancelTransfer = () => useTransferAction((id: string) => apiPost<Transfer>(`/transfers/${id}/cancel`, {}))
export const useResumeTransfer = () => useTransferAction((id: string) => apiPost<Transfer>(`/transfers/${id}/resume`, {}))
