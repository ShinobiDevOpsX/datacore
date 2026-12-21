import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiGet, apiPost, apiRequest } from '@/services/api'

export type Engine = 'postgresql' | 'clickhouse' | 'redis' | 'kafka' | 'redpanda'

export const ENGINE: Record<Engine, string> = {
  postgresql: 'PostgreSQL',
  clickhouse: 'ClickHouse',
  redis: 'Redis',
  kafka: 'Kafka',
  redpanda: 'Redpanda',
}

export const when = (v: string | null) => (v ? new Date(v).toLocaleString() : '—')

export interface Watched {
  id: string
  environment_id: string
  environment: string
  is_production: boolean
  cluster: string
  name: string
  label: string
  engine: Engine
  page: string
  status: string
  health: 'healthy' | 'unhealthy' | 'unknown' | string
  health_detail: string | null
  checked_at: string | null
  version: string | null
  figures: Record<string, number | null> | null
  figures_at: string | null
  figures_error: string | null
  prom_host: string | null
  prom_container: string | null
}

export interface FigurePoint {
  at: string
  figures: Record<string, number | null>
  error: string | null
}

export interface Problem {
  kind: 'transfer' | 'migration' | 'retention'
  id: string
  title: string
  state: string
  stuck: boolean
  error: string | null
  at: string | null
  page: string
}

export interface Jobs {
  system: boolean
  queues: { name: string; waiting: number | null }[] | null
  workers: { name: string; queues: string[] }[] | null
  last_health_check: string | null
  problems: Problem[]
}

export type LinkKind = 'endpoint' | 'database' | 'topic' | 'consumer_group' | 'redis_db'
export type LinkAccess = 'read' | 'write' | 'read_write'

export interface ServiceLink {
  id: string
  endpoint_id: string
  endpoint: string
  engine: Engine
  environment_id: string
  environment: string
  is_production: boolean
  page: string
  health: string
  kind: LinkKind
  name: string
  access: LinkAccess
}

export interface Service {
  id: string
  name: string
  team: string | null
  description: string | null
  links: ServiceLink[]
  hidden_links: number | null
  can_manage: boolean
}

const REFRESH = 60_000

export const useWatched = () =>
  useQuery({ queryKey: ['monitoring', 'endpoints'], queryFn: () => apiGet<Watched[]>('/monitoring/endpoints'), refetchInterval: REFRESH })

export const useFigures = (id: string, hours: number) =>
  useQuery({
    queryKey: ['monitoring', 'figures', id, hours],
    queryFn: () => apiGet<FigurePoint[]>(`/monitoring/endpoints/${id}/figures?hours=${hours}`),
    refetchInterval: REFRESH,
  })

export const useJobs = () =>
  useQuery({ queryKey: ['monitoring', 'jobs'], queryFn: () => apiGet<Jobs>('/monitoring/jobs'), refetchInterval: 30_000 })

export const useServices = () =>
  useQuery({
    queryKey: ['monitoring', 'services'],
    queryFn: () => apiGet<{ can_create: boolean; services: Service[] }>('/monitoring/services'),
  })

function useServiceMutation<T>(fn: (body: T) => Promise<unknown>) {
  const qc = useQueryClient()
  return useMutation({ mutationFn: fn, onSuccess: () => qc.invalidateQueries({ queryKey: ['monitoring', 'services'] }) })
}

export interface ServiceBody {
  name: string
  team: string | null
  description: string | null
}

export const useCreateService = () => useServiceMutation((b: ServiceBody) => apiPost<{ id: string }>('/monitoring/services', b))
export const useUpdateService = (id: string) => useServiceMutation((b: ServiceBody) => apiRequest('PATCH', `/monitoring/services/${id}`, b))
export const useDeleteService = (id: string) => useServiceMutation(() => apiPost(`/monitoring/services/${id}/delete`))
export const useAddLink = (id: string) =>
  useServiceMutation((b: { endpoint_id: string; kind: LinkKind; name: string; access: LinkAccess }) =>
    apiPost(`/monitoring/services/${id}/links`, b),
  )
export const useRemoveLink = (id: string) => useServiceMutation((lid: string) => apiPost(`/monitoring/services/${id}/links/${lid}/delete`))

// ---------------------------------------------------------------- Prometheus (12b)

export interface MonitoringConfig {
  prometheus: boolean
  /** The address browsers open Grafana at; null when not set up (D-149). */
  grafana_url: string | null
  can_manage: boolean
}

export type PromMeasure =
  | 'cpu_percent'
  | 'memory_percent'
  | 'disk_percent'
  | 'load1'
  | 'container_cpu_cores'
  | 'container_memory_bytes'
  | 'exporter_up'

export interface PromNow {
  host: string
  container: string | null
  figures: Partial<Record<PromMeasure, number | null>>
  exporter_up: boolean | null
}

export const useMonitoringConfig = () =>
  useQuery({ queryKey: ['monitoring', 'config'], queryFn: () => apiGet<MonitoringConfig>('/monitoring/config'), staleTime: 300_000 })

export const usePromNow = (id: string, enabled: boolean) =>
  useQuery({
    queryKey: ['monitoring', 'prom', id],
    queryFn: () => apiGet<PromNow>(`/monitoring/endpoints/${id}/prometheus`),
    enabled,
    refetchInterval: REFRESH,
    retry: false,
  })

export const usePromRange = (id: string, measure: PromMeasure, hours: number, enabled: boolean) =>
  useQuery({
    queryKey: ['monitoring', 'prom-range', id, measure, hours],
    queryFn: () => apiGet<{ points: { at: number; value: number | null }[] }>(`/monitoring/endpoints/${id}/prometheus/range?measure=${measure}&hours=${hours}`),
    enabled,
    retry: false,
  })

export const usePromLabels = (host: string | null, enabled: boolean) =>
  useQuery({
    queryKey: ['monitoring', 'labels', host],
    queryFn: () =>
      apiGet<{ hosts?: string[]; containers?: string[] }>(`/monitoring/prometheus/labels${host ? `?host=${encodeURIComponent(host)}` : ''}`),
    enabled,
    retry: false,
  })

function useMonitoringMutation<T>(fn: (body: T) => Promise<unknown>) {
  const qc = useQueryClient()
  return useMutation({ mutationFn: fn, onSuccess: () => qc.invalidateQueries({ queryKey: ['monitoring'] }) })
}

export const useSetTarget = (id: string) =>
  useMonitoringMutation((b: { host: string; container: string | null }) => apiPost(`/monitoring/endpoints/${id}/target`, b))
export const useClearTarget = (id: string) => useMonitoringMutation(() => apiPost(`/monitoring/endpoints/${id}/target/delete`))


// ---------------------------------------------------------------- Grafana panels (21)

export type PanelSlot = 'postgresql' | 'clickhouse' | 'redis' | 'kafka' | 'containers'

export const SLOT: Record<PanelSlot, string> = {
  postgresql: 'PostgreSQL',
  clickhouse: 'ClickHouse',
  redis: 'Redis',
  kafka: 'Kafka / Redpanda',
  containers: 'Containers',
}

export interface GrafanaPanel {
  id: string
  slot: PanelSlot
  title: string
  dashboard_uid: string
  dashboard_slug: string
  panel_id: number
  org_id: number | null
  variables: Record<string, string[]>
}

export const usePanels = (environmentId: string | null) =>
  useQuery({
    queryKey: ['monitoring', 'panels', environmentId],
    queryFn: () =>
      apiGet<{ can_manage: boolean; panels: GrafanaPanel[] }>(
        `/monitoring/grafana/panels?environment_id=${encodeURIComponent(environmentId ?? '')}`,
      ),
    enabled: Boolean(environmentId),
    retry: false,
  })

export const useAddPanel = () =>
  useMonitoringMutation((b: { environment_id: string; slot: PanelSlot; title: string; url: string }) =>
    apiPost<GrafanaPanel>('/monitoring/grafana/panels', b),
  )
export const useRemovePanel = () => useMonitoringMutation((id: string) => apiPost(`/monitoring/grafana/panels/${id}/delete`))

/** Builds a Grafana address from the configured base and stored panel parts only. */
export function panelUrl(
  base: string,
  p: GrafanaPanel,
  opts: { solo: boolean; from?: string; theme?: 'light' | 'dark' },
): string {
  const root = base.replace(/\/+$/, '')
  const u = new URL(`${root}/${opts.solo ? 'd-solo' : 'd'}/${encodeURIComponent(p.dashboard_uid)}/${encodeURIComponent(p.dashboard_slug)}`)
  if (p.org_id !== null) u.searchParams.set('orgId', String(p.org_id))
  u.searchParams.set(opts.solo ? 'panelId' : 'viewPanel', String(p.panel_id))
  for (const [name, values] of Object.entries(p.variables)) for (const v of values) u.searchParams.append(`var-${name}`, v)
  if (opts.from) {
    u.searchParams.set('from', opts.from)
    u.searchParams.set('to', 'now')
  }
  if (opts.theme) u.searchParams.set('theme', opts.theme)
  if (opts.solo) u.searchParams.set('refresh', '1m')
  return u.toString()
}
