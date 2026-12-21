import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiGet, apiPost, apiRequest } from '@/services/api'
import type { EndpointInput, EnvironmentDetail, EnvironmentSummary, JobInfo, SecretScope, Status } from '@/types/environments'

const KEY = ['environments'] as const

export const useEnvironments = (includeArchived = false, enabled = true) =>
  useQuery({
    queryKey: [...KEY, 'list', includeArchived],
    queryFn: () => apiGet<EnvironmentSummary[]>(`/environments${includeArchived ? '?include_archived=true' : ''}`),
    enabled,
  })

export const useEnvironment = (id: string | undefined) =>
  useQuery({
    queryKey: [...KEY, id],
    queryFn: () => apiGet<EnvironmentDetail>(`/environments/${id}`),
    enabled: Boolean(id),
  })

/** Every mutation answers with the refreshed environment, which seeds the cache. */
function useEnvMutation<V>(fn: (v: V) => Promise<EnvironmentDetail>) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: fn,
    onSuccess: (env) => {
      qc.setQueryData([...KEY, env.id], env)
      void qc.invalidateQueries({ queryKey: [...KEY, 'list'] })
    },
  })
}

export interface EnvironmentInput {
  name: string
  slug?: string
  description: string
  is_production: boolean
  secret_scope?: SecretScope
}

export const useCreateEnvironment = () =>
  useEnvMutation((v: EnvironmentInput) => apiPost<EnvironmentDetail>('/environments', v))

export const useUpdateEnvironment = (id: string) =>
  useEnvMutation((v: Partial<EnvironmentInput>) => apiRequest<EnvironmentDetail>('PATCH', `/environments/${id}`, v))

export type StatusTarget = { kind: 'environments' | 'clusters' | 'endpoints'; id: string }

export const useSetStatus = () =>
  useEnvMutation(({ kind, id, status }: StatusTarget & { status: Status }) =>
    apiPost<EnvironmentDetail>(`/${kind}/${id}/status`, { status }),
  )

export const useCreateCluster = (envId: string) =>
  useEnvMutation((v: { name: string; engine: string; description: string }) =>
    apiPost<EnvironmentDetail>(`/environments/${envId}/clusters`, v),
  )

/** Kafka and Redpanda clusters can switch engine (same protocol); others can't. */
export const useSwitchEngine = () =>
  useEnvMutation(({ clusterId, engine }: { clusterId: string; engine: 'kafka' | 'redpanda' }) =>
    apiRequest<EnvironmentDetail>('PATCH', `/clusters/${clusterId}`, { engine }),
  )

export const useSaveEndpoint = () =>
  useEnvMutation(({ clusterId, endpointId, input }: { clusterId: string; endpointId?: string; input: EndpointInput }) =>
    endpointId
      ? apiRequest<EnvironmentDetail>('PATCH', `/endpoints/${endpointId}`, input)
      : apiPost<EnvironmentDetail>(`/clusters/${clusterId}/endpoints`, input),
  )

/** Queues a worker-side connection test, then polls the job until it finishes and
 * refreshes the environment so the new health shows. */
export function useConnectionTest(envId: string) {
  const qc = useQueryClient()
  const start = useMutation({ mutationFn: (endpointId: string) => apiPost<JobInfo>(`/endpoints/${endpointId}/test`) })
  const jobId = start.data?.id
  const job = useQuery({
    queryKey: ['jobs', jobId],
    queryFn: async () => {
      const j = await apiGet<JobInfo>(`/jobs/${jobId}`)
      if (j.state !== 'queued' && j.state !== 'running') void qc.invalidateQueries({ queryKey: [...KEY, envId] })
      return j
    },
    enabled: Boolean(jobId),
    refetchInterval: (q) => (q.state.data && !['queued', 'running'].includes(q.state.data.state) ? false : 1000),
  })
  const running = start.isPending || (Boolean(jobId) && (!job.data || ['queued', 'running'].includes(job.data.state)))
  return { start, job: job.data, running }
}
