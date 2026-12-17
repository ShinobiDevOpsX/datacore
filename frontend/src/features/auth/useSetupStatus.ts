import { useQuery } from '@tanstack/react-query'
import { apiGet } from '@/services/api'

/** Whether first-run setup is open (no accounts exist yet). */
export function useSetupStatus() {
  return useQuery({
    queryKey: ['setup', 'status'],
    queryFn: () => apiGet<{ required: boolean }>('/setup/status'),
    staleTime: 60_000,
    retry: false,
  })
}
