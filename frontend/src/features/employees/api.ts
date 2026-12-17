import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { apiGet, apiPost, apiRequest } from '@/services/api'
import type {
  ActivityRow,
  ScopeInput,
  EmployeeDetail,
  EmployeeRow,
  Grant,
  LinkResult,
  PermissionDef,
  Role,
  RoleInput,
  SessionRow,
} from '@/types/employees'

const KEY = ['employees'] as const

export const useEmployees = () => useQuery({ queryKey: KEY, queryFn: () => apiGet<EmployeeRow[]>('/employees') })
export const useRoles = () => useQuery({ queryKey: ['roles'], queryFn: () => apiGet<Role[]>('/roles') })
export const usePermissions = () =>
  useQuery({ queryKey: ['permissions'], queryFn: () => apiGet<PermissionDef[]>('/permissions') })

export const useEmployee = (id: string) =>
  useQuery({ queryKey: [...KEY, id], queryFn: () => apiGet<EmployeeDetail>(`/employees/${id}`) })
export const useGrants = (id: string) =>
  useQuery({ queryKey: [...KEY, id, 'grants'], queryFn: () => apiGet<Grant[]>(`/employees/${id}/grants`) })
export const useEmployeeSessions = (id: string) =>
  useQuery({ queryKey: [...KEY, id, 'sessions'], queryFn: () => apiGet<SessionRow[]>(`/employees/${id}/sessions`) })
export const useEmployeeActivity = (id: string, enabled: boolean) =>
  useQuery({
    queryKey: [...KEY, id, 'activity'],
    queryFn: () => apiGet<ActivityRow[]>(`/employees/${id}/activity`),
    enabled,
  })

function useInvalidate() {
  const qc = useQueryClient()
  return () => void qc.invalidateQueries({ queryKey: KEY })
}

export function useInvite() {
  const done = useInvalidate()
  return useMutation({
    mutationFn: (input: { email: string; display_name: string; role: string | null }) =>
      apiPost<LinkResult>('/employees', input),
    onSuccess: done,
  })
}

export type EmployeeAction =
  | 'disable'
  | 'enable'
  | 'unlock'
  | 'mfa/reset'
  | 'invite/resend'
  | 'password-reset'
  | 'sessions/revoke'

export function useEmployeeAction(id: string) {
  const done = useInvalidate()
  return useMutation({
    mutationFn: (action: EmployeeAction) => apiPost<LinkResult | EmployeeDetail | { revoked: number }>(`/employees/${id}/${action}`),
    onSuccess: done,
  })
}

export function useRename(id: string) {
  const done = useInvalidate()
  return useMutation({
    mutationFn: (display_name: string) => apiRequest<EmployeeDetail>('PATCH', `/employees/${id}`, { display_name }),
    onSuccess: done,
  })
}

export function useAddGrant(id: string) {
  const done = useInvalidate()
  return useMutation({
    mutationFn: (input: { role?: string; permission?: string; effect: 'allow' | 'deny'; scope: ScopeInput | null }) =>
      apiPost<Grant>(`/employees/${id}/grants`, input),
    onSuccess: done,
  })
}

export function useRevokeGrant(id: string) {
  const done = useInvalidate()
  return useMutation({
    mutationFn: (grantId: string) => apiPost<null>(`/employees/${id}/grants/${grantId}/revoke`),
    onSuccess: done,
  })
}

// Custom roles (16b). Changes alter what holders can do, so employee views refresh too.
function useRoleMutation<V>(fn: (v: V) => Promise<unknown>) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: fn,
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['roles'] })
      void qc.invalidateQueries({ queryKey: KEY })
    },
  })
}

export const useCreateRole = () => useRoleMutation((v: RoleInput) => apiPost<Role>('/roles', v))
export const useUpdateRole = () =>
  useRoleMutation(({ id, ...v }: Partial<RoleInput> & { id: string }) => apiRequest<Role>('PATCH', `/roles/${id}`, v))
export const useArchiveRole = () =>
  useRoleMutation(({ id, archived }: { id: string; archived: boolean }) =>
    apiPost<Role>(`/roles/${id}/${archived ? 'archive' : 'restore'}`),
  )
export const useDeleteRole = () => useRoleMutation((id: string) => apiRequest<null>('DELETE', `/roles/${id}`))
