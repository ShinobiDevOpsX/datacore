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

// ---------------------------------------------------------------- Prometheus and Grafana (12b)

export interface MonitoringConfig {
  prometheus: boolean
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

export interface GrafanaLink {
  id: string
  environment_id: string | null
  endpoint_id: string | null
  title: string
  url: string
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

export const useGrafanaLinks = () =>
  useQuery({ queryKey: ['monitoring', 'grafana'], queryFn: () => apiGet<GrafanaLink[]>('/monitoring/grafana-links') })
export const useAddGrafanaLink = () =>
  useMonitoringMutation((b: { title: string; url: string; environment_id?: string; endpoint_id?: string }) =>
    apiPost<{ id: string }>('/monitoring/grafana-links', b),
  )
export const useRemoveGrafanaLink = () => useMonitoringMutation((id: string) => apiPost(`/monitoring/grafana-links/${id}/delete`))
