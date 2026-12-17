import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiGet, apiPost } from '@/services/api'

export const when = (v: string | null) => (v ? new Date(v).toLocaleString() : '—')

export interface AuditRow {
  id: number
  occurred_at: string
  actor_id: string | null
  actor_kind: string
  actor_name: string | null
  actor_email: string | null
  action: string
  target: string | null
  environment_id: string | null
  environment: string | null
  request_id: string | null
  job_id: string | null
  approval_ref: string | null
  outcome: 'success' | 'denied' | 'failure'
  before: Record<string, unknown> | null
  after: Record<string, unknown> | null
  detail: Record<string, unknown> | null
}

export interface AuditFilters {
  action?: string
  target?: string
  outcome?: string
  since?: string
  until?: string
}

export function filterQuery(f: AuditFilters): string {
  const p = new URLSearchParams()
  for (const [k, v] of Object.entries(f)) if (v) p.set(k, k === 'since' || k === 'until' ? new Date(v).toISOString() : v)
  return p.toString()
}

export const useAuditEvents = (f: AuditFilters, enabled: boolean) =>
  useInfiniteQuery({
    queryKey: ['audit', 'events', f],
    enabled,
    initialPageParam: 0,
    queryFn: ({ pageParam }) => {
      const q = filterQuery(f)
      const before = pageParam ? `before_id=${pageParam}&` : ''
      return apiGet<{ events: AuditRow[]; next_before_id: number | null }>(`/audit/events?${before}${q}`)
    },
    getNextPageParam: (last) => last.next_before_id ?? undefined,
  })

export const useAuditActions = (enabled: boolean) =>
  useQuery({ queryKey: ['audit', 'actions'], enabled, queryFn: () => apiGet<string[]>('/audit/actions') })

export const useVerifyChain = () =>
  useMutation({ mutationFn: () => apiGet<{ intact: boolean; broken_at: number | null; checked: number }>('/audit/verify') })

export type ApprovalState = 'pending' | 'approved' | 'rejected' | 'cancelled' | 'expired' | 'used'

export interface ApprovalRow {
  id: string
  kind: string
  kind_label: string
  environment_id: string | null // null: whole organization (16c)
  environment: string
  endpoint_id: string | null
  target: string
  summary: string
  requested_by: string
  requester: string
  requested_at: string
  required: number
  approvals: number
  state: ApprovalState
  expires_at: string
  closed_at: string | null
  used_at: string | null
  mine: boolean
  can_decide: boolean
  decided: boolean
}

export interface ApprovalDetail extends ApprovalRow {
  reason: string
  plan: Record<string, unknown>
  plan_sha256: string
  used_job_id: string | null
  decisions: { approver: string; decision: 'approve' | 'reject'; comment: string; decided_at: string }[]
  can_cancel: boolean
}

export const useApprovals = (state: 'open' | 'closed') =>
  useQuery({ queryKey: ['approvals', 'list', state], queryFn: () => apiGet<ApprovalRow[]>(`/approvals?state=${state}`), refetchInterval: 30_000 })

export const useApproval = (id: string | null) =>
  useQuery({ queryKey: ['approvals', 'one', id], enabled: !!id, queryFn: () => apiGet<ApprovalDetail>(`/approvals/${id}`) })

export function useDecide(id: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ action, comment }: { action: 'approve' | 'reject' | 'cancel'; comment?: string }) =>
      apiPost<ApprovalDetail>(`/approvals/${id}/${action}`, action === 'cancel' ? undefined : { comment: comment ?? '' }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['approvals'] }),
  })
}

export type Mode = 'none' | 'single' | 'dual'
export interface Kind {
  key: string
  label: string
  production_default: Mode
}
export interface PolicyEnv {
  environment_id: string
  environment: string
  is_production: boolean
  modes: Record<string, Mode>
  overridden: string[]
}

export const useKinds = () => useQuery({ queryKey: ['approvals', 'kinds'], queryFn: () => apiGet<Kind[]>('/approvals/kinds'), staleTime: Infinity })

export const usePolicies = () =>
  useQuery({ queryKey: ['approvals', 'policies'], queryFn: () => apiGet<{ can_manage: boolean; environments: PolicyEnv[] }>('/approval-policies') })

export function useSetPolicy() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (b: { environment_id: string; kind: string; mode: Mode }) => apiPost('/approval-policies', b),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['approvals', 'policies'] }),
  })
}

export const MODE_LABEL: Record<Mode, string> = { none: 'No approval', single: 'Single approval', dual: 'Dual approval' }
export const MODE_RANK: Record<Mode, number> = { none: 0, single: 1, dual: 2 }
