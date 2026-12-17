export type EmployeeStatus = 'invited' | 'active' | 'disabled'

export interface EmployeeRow {
  id: string
  email: string
  display_name: string
  status: EmployeeStatus
  roles: string[]
  mfa_enabled: boolean
  locked: boolean
  last_login_at: string | null
  created_at: string
}

export interface EmployeeDetail {
  id: string
  email: string
  display_name: string
  status: EmployeeStatus
  locked_until: string | null
  locked: boolean
  last_login_at: string | null
  created_at: string
}

export interface LinkResult {
  employee_id: string
  delivered: boolean
  link: string | null
}

export interface Grant {
  id: string
  role_key: string | null
  role_name: string | null
  permission: string | null
  effect: 'allow' | 'deny'
  scope_path: string
  scope_label: string
}

export interface Role {
  id: string
  key: string
  name: string
  description: string
  built_in: boolean
  mfa_required: boolean
  permissions: string[]
  archived: boolean
  holders: number
}

export interface RoleInput {
  name: string
  description: string
  permissions: string[]
  mfa_required: boolean
}

export interface PermissionDef {
  key: string
  description: string
}

export interface SessionRow {
  id: string
  created_at: string
  last_seen_at: string
  expires_at: string
  ip: string | null
  user_agent: string | null
  mfa_state: string
  current: boolean
}

export interface ActivityRow {
  id: number
  occurred_at: string
  action: string
  outcome: string
  actor_id: string | null
  actor_kind: string
  detail: Record<string, unknown> | null
}

export interface ScopeInput {
  level: 'environment' | 'cluster' | 'endpoint'
  id: string
}
