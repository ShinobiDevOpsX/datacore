import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiGet, apiPost, setCsrfToken } from '@/services/api'
import type { SessionInfo } from '@/types/auth'

export const SESSION_KEY = ['auth', 'session'] as const

interface Unauthenticated {
  error: unknown
}

/** Current session, or null when signed out. */
export function useSession() {
  return useQuery({
    queryKey: SESSION_KEY,
    queryFn: async (): Promise<SessionInfo | null> => {
      const body = await apiGet<SessionInfo | Unauthenticated>('/auth/me', { allowStatus: [401] })
      const session = 'employee' in body ? body : null
      setCsrfToken(session?.csrf_token ?? null)
      return session
    },
    staleTime: 60_000,
    retry: false,
  })
}

export function useLogin() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (input: { email: string; password: string }) =>
      apiPost<SessionInfo>('/auth/login', input),
    onSuccess: (session) => {
      setCsrfToken(session.csrf_token)
      // Nothing cached from an earlier session (perhaps someone else's) may show (KI-153).
      qc.clear()
      qc.setQueryData(SESSION_KEY, session)
    },
  })
}

export function useLogout() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => apiPost<null>('/auth/logout'),
    onSettled: () => {
      setCsrfToken(null)
      qc.clear()
      qc.setQueryData(SESSION_KEY, null)
    },
  })
}
