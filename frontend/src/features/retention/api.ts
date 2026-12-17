import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { withApproval } from '@/features/audit/request'
import { apiGet, apiPost, apiRequest } from '@/services/api'

export interface RetentionEndpoint {
  id: string
  label: string
  engine: 'postgresql' | 'clickhouse' | 'redis' | 'kafka' | 'redpanda'
  database: string | null
  is_production: boolean
  has_manage_login: boolean
  active: boolean
  can_manage: boolean
  can_read_kafka: boolean
}

export interface PgTable {
  schema: string
  name: string
  key: string
  column: string | null
  column_type: string | null
  partitions: number
  has_default: boolean
  supported: boolean
  why_not: string | null
}

export interface ChTable {
  name: string
  engine: string
  partition_key: string | null
  sorting_key: string | null
  ttl: string | null
  rows: number
  bytes: number
  supported: boolean
  why_not: string | null
}

export interface Partition {
  name: string
  partition?: string
  bound?: string
  from: string | null
  to: string | null
  is_default?: boolean
  rows: number
  bytes: number
  parts?: number
  eligible: boolean
  reason: string | null
}

export interface Preview {
  partitions: Partition[]
  max_partitions: number
  confirm: string
  confirm_drop: string
}

export interface ChangeResult {
  action: string
  done: number
  error: string | null
  results: { name: string; status: 'done' | 'failed' | 'not run'; error: string | null; ms?: number; from?: string; to?: string }[]
}

export interface KafkaRetentionRow {
  name: string
  'retention.ms'?: string | null
  'retention.bytes'?: string | null
  'cleanup.policy'?: string | null
  'retention.ms.default'?: boolean | null
  'retention.bytes.default'?: boolean | null
  'cleanup.policy.default'?: boolean | null
  error?: string
}

export interface TableRef {
  database: string | null
  schema_name?: string | null
  table: string
}

export const useRetentionEndpoints = () =>
  useQuery({ queryKey: ['retention', 'endpoints'], queryFn: () => apiGet<RetentionEndpoint[]>('/retention/endpoints') })

export const useTables = (id: string | undefined, database: string | null, enabled: boolean) =>
  useQuery({
    queryKey: ['retention', 'tables', id, database],
    queryFn: () => apiPost<{ tables: (PgTable | ChTable)[] }>(`/retention/endpoints/${id}/tables`, { database }),
    enabled: !!id && enabled,
    retry: false,
  })

export const useKafkaRetention = (id: string | undefined, enabled: boolean) =>
  useQuery({
    queryKey: ['retention', 'kafka', id],
    queryFn: () => apiGet<{ rows: KafkaRetentionRow[]; truncated: boolean }>(`/endpoints/${id}/kafka/retention`),
    enabled: !!id && enabled,
    retry: false,
  })

export const usePreview = (id: string) =>
  useMutation({ mutationFn: (body: TableRef & { cutoff: string | null }) => apiPost<Preview>(`/retention/endpoints/${id}/preview`, body) })

export const useApply = (id: string) =>
  useMutation({
    mutationFn: (body: TableRef & { cutoff: string; action: 'archive' | 'drop'; partitions: string[]; confirm: string }) =>
      withApproval((extra) => apiPost<ChangeResult>(`/retention/endpoints/${id}/apply`, { ...body, ...extra })),
  })

export const useUpcoming = (id: string) =>
  useMutation({
    mutationFn: (body: TableRef & { interval: string; count: number }) =>
      apiPost<{ planned: { name: string; from: string; to: string }[] }>(`/retention/endpoints/${id}/upcoming`, body),
  })

export const useCreatePartitions = (id: string) =>
  useMutation({
    mutationFn: (body: TableRef & { interval: string; count: number }) =>
      withApproval((extra) => apiPost<ChangeResult>(`/retention/endpoints/${id}/create`, { ...body, ...extra })),
  })

// ---------------------------------------------------------------- Phase 11b

export interface PolicyRun {
  id: string
  trigger: 'schedule' | 'manual'
  state: 'running' | 'succeeded' | 'failed' | 'held' | 'refused' | 'nothing' | 'interrupted'
  cutoff: string | null
  planned: number
  done: number
  results: ChangeResult['results']
  error: string | null
  started_at: string
  finished_at: string | null
}

export interface Policy {
  id: string
  name: string
  endpoint_id: string
  endpoint_label: string
  engine: 'postgresql' | 'clickhouse'
  database: string
  schema_name: string | null
  table: string
  keep_days: number
  action: 'archive' | 'drop'
  max_partitions: number
  status: 'active' | 'paused'
  paused_reason: string | null
  owner: string | null
  cutoff_today: string
  last_run_at: string | null
  last_run: PolicyRun | null
  can_manage: boolean
  /** Phase 13c: the approval the current definition still needs here. */
  needs_approval: 'single' | 'dual' | null
}

export interface PolicyInput {
  name: string
  endpoint_id: string
  database: string | null
  schema_name: string | null
  table: string
  keep_days: number
  action: 'archive' | 'drop'
  max_partitions: number
  confirm: string
}

export const usePolicies = () => useQuery({ queryKey: ['retention', 'policies'], queryFn: () => apiGet<Policy[]>('/retention/policies') })

export const usePolicyRuns = (id: string, enabled: boolean) =>
  useQuery({ queryKey: ['retention', 'runs', id], queryFn: () => apiGet<PolicyRun[]>(`/retention/policies/${id}/runs`), enabled })

function useRefresh() {
  const qc = useQueryClient()
  return () => void qc.invalidateQueries({ queryKey: ['retention', 'policies'] })
}

export function useCreatePolicy() {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: (body: PolicyInput) => withApproval((extra) => apiPost<Policy & { due_now: number }>('/retention/policies', { ...body, ...extra })),
    onSettled: refresh, // a policy sent for approval is saved too (paused)
  })
}

export function useUpdatePolicy(id: string) {
  const refresh = useRefresh()
  return useMutation({
    mutationFn: (body: Partial<Pick<Policy, 'name' | 'keep_days' | 'action' | 'max_partitions'>> & { confirm?: string }) =>
      withApproval((extra) => apiRequest<Policy>('PATCH', `/retention/policies/${id}`, { ...body, ...extra })),
    onSettled: refresh,
  })
}

export function usePolicyAction(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (action: 'pause' | 'resume' | 'delete' | 'run') =>
      apiPost<Record<string, unknown>>(`/retention/policies/${id}/${action}`, {}),
    onSettled: () => void qc.invalidateQueries({ queryKey: ['retention'] }),
  })
}

export interface RedisGroup {
  prefix: string | { hex: string } | null
  keys: number
  with_ttl: number
  without_ttl: number
  min_ttl_s: number | null
  max_ttl_s: number | null
  samples_without: (string | { hex: string })[]
}

export const useRedisCoverage = (id: string) =>
  useMutation({
    mutationFn: (body: { db: number; match: string; separator: string }) =>
      apiPost<{ groups: RedisGroup[]; scanned: number; truncated: boolean; dbsize: number; key_cap: number }>(
        `/retention/endpoints/${id}/redis/coverage`,
        body,
      ),
  })

export interface RedisTtlResult {
  matched: number
  without_ttl: number
  truncated: boolean
  key_cap: number
  samples: (string | { hex: string })[]
  applied: number
  skipped: number
  dry_run: boolean
}

export const useRedisTtl = (id: string) =>
  useMutation({
    mutationFn: (body: { db: number; match: string; ttl_seconds: number; dry_run: boolean; confirm?: string }) =>
      withApproval((extra) => apiPost<RedisTtlResult>(`/retention/endpoints/${id}/redis/ttl`, { ...body, ...extra })),
  })

export interface RedisDeleteResult {
  matched: number
  truncated: boolean
  key_cap: number
  samples: (string | { hex: string })[]
  deleted: number
  dry_run: boolean
  confirm?: string
}

export const useRedisDelete = (id: string) =>
  useMutation({
    mutationFn: (body: { db: number; match: string; max_keys?: number; dry_run: boolean; confirm?: string }) =>
      withApproval((extra) => apiPost<RedisDeleteResult>(`/retention/endpoints/${id}/redis/delete`, { ...body, ...extra })),
  })
