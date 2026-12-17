import { useQuery } from '@tanstack/react-query'
import { apiGet } from '@/services/api'
import type { ReadyResponse } from '@/types/health'

export function useReadiness() {
  return useQuery({
    queryKey: ['health', 'ready'],
    // 503 still carries a valid body describing which check failed.
    queryFn: () => apiGet<ReadyResponse>('/health/ready', { allowStatus: [503] }),
    refetchInterval: 15_000,
  })
}
