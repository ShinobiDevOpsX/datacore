import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { withApproval } from '@/features/audit/request'
import { apiGet, apiPost, apiRequest } from '@/services/api'

export type Engine = 'postgresql' | 'clickhouse'

export interface MigrationEndpoint {
  id: string
  label: string
  engine: Engine
  database: string | null
  is_production: boolean
  has_manage_login: boolean
  active: boolean
  permissions: string[]
}

export interface Stage {
  id: string
  position: number
  endpoint_id: string
  database: string
  label: string
  is_production: boolean
  has_manage_login: boolean
  active: boolean
  can_run: boolean
}

export interface Track {
  id: string
  name: string
  engine: Engine
  description: string
  status: 'active' | 'archived'
  stages: Stage[]
  can_manage: boolean
  can_write: boolean
  migrations?: number
}

export interface StatementCheck {
  index: number
  preview: string
  kind: string
  destructive: string[]
  transactional: boolean
  error: string | null
}

export interface Analysis {
  ok: boolean
  errors: string[]
  destructive: boolean
  transactional: boolean
  statements: StatementCheck[]
}

export interface DryRun {
  checksum: string
  ok: boolean
  at: string
  actor_id: string
  results: { index: number; status: 'passed' | 'failed' | 'not checked'; error: string | null }[]
  error: string | null
  current: boolean
}

export interface MigrationSummary {
  id: string
  version: number
  name: string
  status: 'draft' | 'locked'
  checksum: string
  depends_on: number[]
  updated_at: string
  dry_runs: Record<string, DryRun | null>
  ok: boolean
  destructive: boolean
  transactional: boolean
  stage_status: Record<string, StageStatus | 'queued' | 'running'>
}

export type StageStatus = 'pending' | 'applied' | 'recovered' | 'partial' | 'unknown'

export interface RunCheck {
  ok: boolean
  problems: string[]
  confirm: string | null
}

export interface Run {
  id: string
  migration_id: string
  stage_id: string
  kind: 'apply' | 'recovery'
  state: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted'
  changed: 'none' | 'partial' | 'all' | 'unknown' | null
  checksum: string
  transactional: boolean
  results: { index: number; status: 'passed' | 'failed' | 'not run'; ms: number | null; error: string | null }[]
  error: string | null
  actor_id: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
  can_mark_interrupted: boolean
  version?: number
  stage?: string
}

export interface Migration extends Omit<MigrationSummary, 'ok' | 'destructive' | 'transactional' | 'stage_status'> {
  track_id: string
  script: string
  recovery_script: string
  recovery_notes: string
  analysis: Analysis
  recovery_needed: boolean
  stages: Record<string, { status: StageStatus; active_run: string | null; apply: RunCheck; recovery: RunCheck }>
  runs: Run[]
}

export interface MigrationInput {
  name: string
  script: string
  recovery_script: string
  recovery_notes: string
  depends_on: number[]
}

export interface TrackInput {
  name: string
  engine: Engine
  description: string
  stages: { endpoint_id: string; database: string | null }[]
}

export interface Comparison {
  a: { label: string; database: string }
  b: { label: string; database: string }
  same: boolean
  only_in_a: string[]
  only_in_b: string[]
  changed: { table: string; changes: string[] }[]
  tables_a: number
  tables_b: number
}

const KEY = ['migrations']

export const useMigrationEndpoints = () =>
  useQuery({ queryKey: [...KEY, 'endpoints'], queryFn: () => apiGet<MigrationEndpoint[]>('/migrations/endpoints') })
export const useTracks = () => useQuery({ queryKey: [...KEY, 'tracks'], queryFn: () => apiGet<Track[]>('/migrations/tracks') })
export const useTrack = (id: string | undefined) =>
  useQuery({
    queryKey: [...KEY, 'track', id],
    queryFn: () => apiGet<Track & { migrations: MigrationSummary[] }>(`/migrations/tracks/${id}`),
    enabled: !!id,
  })
export const useMigration = (id: string | undefined) =>
  useQuery({
    queryKey: [...KEY, 'migration', id],
    queryFn: () => apiGet<Migration>(`/migrations/${id}`),
    enabled: !!id,
    refetchInterval: (q) => (Object.values(q.state.data?.stages ?? {}).some((s) => s.active_run) ? 2000 : false),
  })
export const useTrackRuns = (id: string | undefined) =>
  useQuery({
    queryKey: [...KEY, 'track-runs', id],
    queryFn: () => apiGet<Run[]>(`/migrations/tracks/${id}/runs`),
    enabled: !!id,
    refetchInterval: (q) => ((q.state.data ?? []).some((r) => r.state === 'queued' || r.state === 'running') ? 3000 : false),
  })

function useChange<I, O>(fn: (input: I) => Promise<O>) {
  const qc = useQueryClient()
  return useMutation({ mutationFn: fn, onSuccess: () => qc.invalidateQueries({ queryKey: KEY }) })
}

export const useSaveTrack = () =>
  useChange(({ id, body }: { id?: string; body: TrackInput }) =>
    id ? apiRequest<Track>('PATCH', `/migrations/tracks/${id}`, body) : apiPost<Track>('/migrations/tracks', body),
  )
export const useArchiveTrack = () => useChange((id: string) => apiPost<Track>(`/migrations/tracks/${id}/archive`, {}))
export const useSaveMigration = () =>
  useChange(({ trackId, id, body }: { trackId: string; id?: string; body: MigrationInput }) =>
    id ? apiRequest<Migration>('PATCH', `/migrations/${id}`, body) : apiPost<Migration>(`/migrations/tracks/${trackId}/migrations`, body),
  )
export const useDeleteMigration = () => useChange((id: string) => apiPost<null>(`/migrations/${id}/delete`, {}))
export const useDryRun = () =>
  useChange(({ id, stage_id }: { id: string; stage_id: string }) => apiPost<DryRun>(`/migrations/${id}/dry-run`, { stage_id }))

export const useStartRun = () =>
  useChange(({ id, ...body }: { id: string; stage_id: string; kind: 'apply' | 'recovery'; confirm?: string }) =>
    withApproval((extra) => apiPost<Run>(`/migrations/${id}/runs`, { ...body, ...extra })),
  )
export const useCancelRun = () => useChange((id: string) => apiPost<Run>(`/migrations/runs/${id}/cancel`, {}))
export const useMarkInterrupted = () => useChange((id: string) => apiPost<Run>(`/migrations/runs/${id}/mark-interrupted`, {}))

export const useAnalyze = () =>
  useMutation({ mutationFn: (body: { engine: Engine; script: string }) => apiPost<Analysis & { checksum: string }>('/migrations/analyze', body) })
export const useCompare = () =>
  useMutation({
    mutationFn: (body: { a: { endpoint_id: string; database: string | null }; b: { endpoint_id: string; database: string | null } }) =>
      apiPost<Comparison>('/migrations/compare', body),
  })
