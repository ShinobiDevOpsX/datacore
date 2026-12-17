import { ArrowLeft } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Link, useParams } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Button, ErrorText } from '@/components/ui/form'
import { useSession } from '@/features/auth/useSession'
import {
  type EmployeeAction,
  useAddGrant,
  useEmployee,
  useEmployeeAction,
  useEmployeeActivity,
  useEmployeeSessions,
  useGrants,
  usePermissions,
  useRevokeGrant,
  useRoles,
} from '@/features/employees/api'
import { errorText } from '@/features/employees/errors'
import { ActivityList, LinkNotice, SessionList, StatusBadge } from '@/features/employees/shared'
import { useEnvironment, useEnvironments } from '@/features/environments/api'
import type { LinkResult, ScopeInput } from '@/types/employees'

const select = 'rounded-md border border-border bg-background px-3 py-2 text-sm'

interface ActionDef {
  action: EmployeeAction
  label: string
  permission: string
  confirm?: string
  danger?: boolean
  show: (s: { status: string; locked: boolean }) => boolean
}

const ACTIONS: ActionDef[] = [
  { action: 'invite/resend', label: 'Resend invitation', permission: 'employee.invite', show: (s) => s.status === 'invited' },
  { action: 'password-reset', label: 'Send password reset', permission: 'employee.password_reset', show: (s) => s.status === 'active' },
  { action: 'unlock', label: 'Unlock sign-in', permission: 'employee.unlock', show: (s) => s.locked },
  {
    action: 'sessions/revoke',
    label: 'Sign out everywhere',
    permission: 'employee.session.revoke',
    confirm: 'Sign this employee out of every session?',
    show: () => true,
  },
  {
    action: 'mfa/reset',
    label: 'Reset MFA',
    permission: 'employee.mfa_reset',
    confirm: "Remove all of this employee's MFA factors? They'll have to set one up again at next sign-in.",
    danger: true,
    show: (s) => s.status !== 'disabled',
  },
  { action: 'enable', label: 'Reactivate', permission: 'employee.disable', show: (s) => s.status === 'disabled' },
  {
    action: 'disable',
    label: 'Deactivate',
    permission: 'employee.disable',
    confirm: 'Deactivate this employee? They will be signed out immediately.',
    danger: true,
    show: (s) => s.status !== 'disabled',
  },
]

function GrantsCard({ id, canGrant }: { id: string; canGrant: boolean }) {
  const grants = useGrants(id)
  const roles = useRoles()
  const perms = usePermissions()
  const add = useAddGrant(id)
  const revoke = useRevokeGrant(id)
  const [kind, setKind] = useState<'role' | 'permission'>('role')
  const [value, setValue] = useState('')
  const [effect, setEffect] = useState<'allow' | 'deny'>('allow')
  const [envId, setEnvId] = useState('') // '' = organization-wide
  const [subScope, setSubScope] = useState('') // '' = whole environment, else "cluster:<id>" / "endpoint:<id>"
  const envs = useEnvironments(false, canGrant)
  const env = useEnvironment(envId || undefined)

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    const [level, sid = ''] = subScope ? subScope.split(':') : ['environment', envId]
    const scope: ScopeInput | null = envId ? { level: level as ScopeInput['level'], id: sid } : null
    add.mutate(kind === 'role' ? { role: value, effect, scope } : { permission: value, effect, scope }, {
      onSuccess: () => setValue(''),
    })
  }

  return (
    <Card className="space-y-3">
      <CardTitle>Roles and permissions</CardTitle>
      <CardDescription>
        Access applies to everything beneath the chosen scope, and a deny always wins. Employee, access and audit
        permissions can only be granted organization-wide.
      </CardDescription>
      <ul className="divide-y divide-border text-sm">
        {(grants.data ?? []).map((g) => (
          <li key={g.id} className="flex items-center justify-between gap-3 py-2">
            <span className="flex items-center gap-2">
              <Badge variant={g.effect === 'deny' ? 'fail' : 'ok'}>{g.effect}</Badge>
              {g.role_name ? <span className="font-medium">{g.role_name} role</span> : <code className="text-xs">{g.permission}</code>}
              <span className="text-xs text-muted-foreground">on {g.scope_label}</span>
            </span>
            {canGrant && (
              <Button variant="danger" disabled={revoke.isPending} onClick={() => revoke.mutate(g.id)}>
                Revoke
              </Button>
            )}
          </li>
        ))}
        {grants.data?.length === 0 && <li className="py-2 text-muted-foreground">No access granted.</li>}
      </ul>
      {revoke.isError && <ErrorText>{errorText(revoke.error)}</ErrorText>}
      {canGrant && (
        <form onSubmit={onSubmit} className="flex flex-wrap items-center gap-2">
          <select aria-label="Grant type" className={select} value={kind} onChange={(e) => { setKind(e.target.value as 'role' | 'permission'); setValue('') }}>
            <option value="role">Role</option>
            <option value="permission">Permission</option>
          </select>
          <select aria-label="Grant value" className={select} value={value} onChange={(e) => setValue(e.target.value)}>
            <option value="">Choose…</option>
            {kind === 'role'
              ? (roles.data ?? []).filter((r) => !r.archived).map((r) => <option key={r.key} value={r.key}>{r.name}</option>)
              : (perms.data ?? []).map((p) => <option key={p.key} value={p.key} title={p.description}>{p.key}</option>)}
          </select>
          <select aria-label="Scope" className={select} value={envId} onChange={(e) => { setEnvId(e.target.value); setSubScope('') }}>
            <option value="">Organization-wide</option>
            {(envs.data ?? []).map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}
          </select>
          {envId && env.data && (
            <select aria-label="Part of environment" className={select} value={subScope} onChange={(e) => setSubScope(e.target.value)}>
              <option value="">Whole environment</option>
              {env.data.clusters.flatMap((c) => [
                <option key={c.id} value={`cluster:${c.id}`}>Cluster {c.name}</option>,
                ...c.endpoints.map((ep) => (
                  <option key={ep.id} value={`endpoint:${ep.id}`}>{`  ${c.name} / ${ep.name}`}</option>
                )),
              ])}
            </select>
          )}
          <select aria-label="Effect" className={select} value={effect} onChange={(e) => setEffect(e.target.value as 'allow' | 'deny')}>
            <option value="allow">Allow</option>
            <option value="deny">Deny</option>
          </select>
          <Button type="submit" disabled={!value || add.isPending}>Add</Button>
        </form>
      )}
      {add.isError && <ErrorText>{errorText(add.error)}</ErrorText>}
    </Card>
  )
}

export function EmployeeDetailPage() {
  const { id = '' } = useParams()
  const { data: session } = useSession()
  const employee = useEmployee(id)
  const sessions = useEmployeeSessions(id)
  const has = (p: string) => session?.permissions.includes(p) ?? false
  const activity = useEmployeeActivity(id, has('audit.read'))
  const act = useEmployeeAction(id)
  const [link, setLink] = useState<{ result: LinkResult; what: string } | null>(null)

  if (employee.isError) return <ErrorText>{errorText(employee.error)}</ErrorText>
  if (!employee.data) return null
  const e = employee.data
  const isSelf = session?.employee.id === e.id
  const locked = e.locked

  function run(def: ActionDef) {
    if (def.confirm && !window.confirm(def.confirm)) return
    setLink(null)
    act.mutate(def.action, {
      onSuccess: (r) => {
        if (r && 'link' in r) setLink({ result: r, what: def.action === 'password-reset' ? 'password reset' : 'invitation' })
        void sessions.refetch()
        void employee.refetch()
      },
    })
  }

  return (
    <div className="max-w-3xl space-y-4">
      <Link to="/employees" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:underline">
        <ArrowLeft className="size-4" aria-hidden /> Employees
      </Link>
      <div>
        <h1 className="flex items-center gap-3 text-xl font-semibold tracking-tight">
          {e.display_name} <StatusBadge status={e.status} locked={locked} />
        </h1>
        <p className="text-sm text-muted-foreground">
          {e.email} · last sign-in {e.last_login_at ? new Date(e.last_login_at).toLocaleString() : 'never'}
        </p>
      </div>

      {isSelf ? (
        <Card>
          <CardDescription>
            This is your account. Manage it from <Link to="/account/security" className="underline">Account security</Link>; other
            administrators manage your access.
          </CardDescription>
        </Card>
      ) : (
        <Card className="space-y-3">
          <CardTitle>Actions</CardTitle>
          <div className="flex flex-wrap gap-2">
            {ACTIONS.filter((a) => has(a.permission) && a.show({ status: e.status, locked })).map((a) => (
              <Button key={a.action} variant={a.danger ? 'danger' : 'secondary'} disabled={act.isPending} onClick={() => run(a)}>
                {a.label}
              </Button>
            ))}
          </div>
          {act.isError && <ErrorText>{errorText(act.error)}</ErrorText>}
          {link && <LinkNotice result={link.result} what={link.what} />}
        </Card>
      )}

      {!isSelf && <GrantsCard id={id} canGrant={has('access.grant')} />}

      <Card className="space-y-3">
        <CardTitle>Active sessions</CardTitle>
        <SessionList sessions={sessions.data ?? []} />
      </Card>

      {has('audit.read') && (
        <Card className="space-y-3">
          <CardTitle>Account activity</CardTitle>
          <ActivityList events={activity.data ?? []} />
        </Card>
      )}
    </div>
  )
}
