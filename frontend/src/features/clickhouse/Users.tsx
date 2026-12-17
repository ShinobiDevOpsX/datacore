/** Simple database users for ClickHouse (Phase 17b): the same pattern as PostgreSQL's Users tab.
 * List, create with an access level, edit, delete. Every change is previewed first and the
 * server applies exactly the previewed statements. */
import { useQuery } from '@tanstack/react-query'
import { Pencil, RefreshCw, Trash2, UserPlus } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type ChangeResult, useEngineChange } from '@/features/postgres/api'
import { ChangesBlocked, PasswordOnce } from '@/features/postgres/Changes'
import { PlanView } from '@/features/postgres/Users'
import { apiPost } from '@/services/api'
import type { ChEndpoint } from './api'

type Level = 'read_only' | 'read_write' | 'custom' | 'none'

interface DbAccess {
  level: Level
  privileges: string[]
  partial: string[]
  other: string[]
}
interface ChUser {
  name: string
  can_login: boolean
  storage: string
  protected: string | null
  admin: boolean
  roles: string[]
  access: Record<string, DbAccess>
}
interface Overview {
  databases: { name: string }[]
  users: ChUser[]
  management_login: string | null
  all_databases_note: string
  presets: Record<'read_only' | 'read_write' | 'none', string[]>
  privileges: string[]
}
interface Plan {
  statements: { database: string | null; sql: string }[]
  fingerprint: string
  notes: string[]
  current: Record<string, unknown>
}

const LEVEL_LABEL: Record<Level, string> = {
  read_only: 'Read-only',
  read_write: 'Read-write',
  custom: 'Custom',
  none: 'No access',
}
const LEVEL_HELP: Record<Level, string> = {
  read_only: 'SELECT on every table of the database, including tables created later.',
  read_write: 'Read-only plus INSERT, ALTER UPDATE and ALTER DELETE.',
  custom: 'Pick the privileges yourself.',
  none: 'Remove the privileges DataCore manages.',
}
const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const ALL = ''

const useChChange = (id: string) => useEngineChange('clickhouse', id)
const dbNames = (o: Overview) => o.databases.map((d) => d.name)

function useOverview(endpointId: string, enabled: boolean) {
  return useQuery({
    queryKey: ['clickhouse', endpointId, 'users_overview'],
    queryFn: () => apiPost<Overview>(`/endpoints/${endpointId}/clickhouse/changes/users_overview`, { params: {} }),
    enabled,
    retry: false,
    staleTime: 15_000,
  })
}

/** The user's access over the chosen scope: one database, or what every database has in common. */
function currentAccess(o: Overview, user: ChUser | undefined, database: string): { level: Level; privileges: string[] } {
  if (!user) return { level: 'read_only', privileges: [] }
  const found = (database === ALL ? dbNames(o) : [database]).flatMap((d) => (user.access[d] ? [user.access[d]] : []))
  const [first] = found
  if (!first) return { level: 'none', privileges: [] }
  const privileges = found.reduce((acc, a) => acc.filter((p) => a.privileges.includes(p)), first.privileges)
  const levels = new Set(found.map((a) => a.level))
  return { level: levels.size === 1 ? first.level : 'custom', privileges }
}

function summary(o: Overview, u: ChUser) {
  if (u.admin) return <Badge>Administrator</Badge>
  const dbs = dbNames(o)
  const withAccess = dbs.flatMap((d) => {
    const a = u.access[d]
    return a && a.level !== 'none' ? [{ db: d, ...a }] : []
  })
  const [first] = withAccess
  const roles = u.roles.length > 0 && <Badge variant="muted">roles: {u.roles.join(', ')}</Badge>
  if (!first) return <span className="flex flex-wrap gap-1">{roles || <span className="text-muted-foreground">No access</span>}</span>
  const levels = new Set(withAccess.map((a) => a.level))
  const partial = withAccess.some((a) => a.partial.length > 0)
  return (
    <span className="flex flex-wrap gap-1">
      {withAccess.length === dbs.length && levels.size === 1 && dbs.length > 1 && !partial ? (
        <Badge>All databases: {LEVEL_LABEL[first.level]}</Badge>
      ) : (
        withAccess.map((a) => (
          <Badge
            key={a.db}
            title={
              [
                a.privileges.length ? `On every table: ${a.privileges.join(', ')}` : '',
                a.partial.length ? `On some tables only: ${a.partial.join(', ')}` : '',
                a.other.length ? `Other: ${a.other.join(', ')}` : '',
              ]
                .filter(Boolean)
                .join('\n') || undefined
            }
          >
            {a.db}: {LEVEL_LABEL[a.level]}
            {a.partial.length ? '*' : ''}
          </Badge>
        ))
      )}
      {roles}
    </span>
  )
}

function AccessForm({
  ep,
  overview,
  user,
  onDone,
  onCancel,
}: {
  ep: ChEndpoint
  overview: Overview
  user?: ChUser
  onDone: () => void
  onCancel: () => void
}) {
  const creating = !user
  const preview = useChChange(ep.id)
  const apply = useChChange(ep.id)
  const dbs = dbNames(overview)
  const initialDb = () => {
    if (!user) return ALL
    const has = dbs.filter((d) => (user.access[d]?.level ?? 'none') !== 'none')
    return has.length === 1 && has[0] ? has[0] : ALL
  }
  const [name, setName] = useState('')
  const [database, setDatabase] = useState(initialDb)
  const start = currentAccess(overview, user, database)
  const [level, setLevel] = useState<Level>(creating ? 'read_only' : start.level)
  const [privs, setPrivs] = useState<string[]>(start.privileges)
  const [planned, setPlanned] = useState<{ key: string; plan: Plan }>()
  const [created, setCreated] = useState<string>()
  const userName = user?.name ?? name.trim()

  const spec = () => ({
    name: userName,
    database: database === ALL ? null : database,
    level,
    ...(level === 'custom' ? { privileges: privs } : {}),
  })
  // A preview is only good for the form as it was when it was made.
  const key = JSON.stringify(spec())
  const plan = planned?.key === key ? planned.plan : undefined

  function pickDatabase(d: string) {
    setDatabase(d)
    if (creating) return
    const now = currentAccess(overview, user, d)
    setLevel(now.level)
    setPrivs(now.privileges)
  }

  function runPreview() {
    apply.reset()
    preview.mutate(
      { op: 'access_preview', params: { ...spec(), new: creating } },
      { onSuccess: (r) => setPlanned({ key, plan: r as unknown as Plan }) },
    )
  }

  function runApply() {
    if (!plan) return
    apply.mutate(
      {
        op: creating ? 'create_user_with_access' : 'set_user_access',
        params: { ...spec(), fingerprint: plan.fingerprint },
      },
      {
        onSuccess: (r: ChangeResult) => {
          if (r.password) setCreated(r.password)
          else onDone()
        },
      },
    )
  }

  if (created)
    return (
      <Card className="space-y-3">
        <CardTitle>User {userName} created</CardTitle>
        {apply.data?.message && <p className="text-sm">{apply.data.message}</p>}
        <PasswordOnce user={userName} password={created} onDone={onDone} />
      </Card>
    )

  const levels: Level[] = creating ? ['read_only', 'read_write', 'custom'] : ['read_only', 'read_write', 'custom', 'none']
  return (
    <Card className="space-y-4">
      <CardTitle>{creating ? 'Create a user' : `Edit access of ${userName}`}</CardTitle>
      <div className="grid gap-3 sm:grid-cols-2">
        {creating && (
          <Field id="chu-name" label="User name (lowercase, digits, _)">
            <Input id="chu-name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />
          </Field>
        )}
        <Field id="chu-db" label="Database">
          <select id="chu-db" className={select} value={database} onChange={(e) => pickDatabase(e.target.value)}>
            <option value={ALL}>All databases</option>
            {dbs.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        </Field>
      </div>
      {database === ALL && <p className="text-xs text-muted-foreground">{overview.all_databases_note}</p>}
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Access</legend>
        {levels.map((l) => (
          <label key={l} className="flex items-start gap-2 text-sm">
            <input type="radio" name="chu-level" className="mt-1" checked={level === l} onChange={() => setLevel(l)} />
            <span>
              <span className="font-medium">{LEVEL_LABEL[l]}</span>
              <span className="text-muted-foreground"> — {LEVEL_HELP[l]}</span>
            </span>
          </label>
        ))}
      </fieldset>
      {level === 'custom' && (
        <div className="space-y-2 rounded-md border border-border p-3">
          <div className="flex flex-wrap gap-3">
            {overview.privileges.map((p) => (
              <label key={p} className="flex items-center gap-1.5 text-sm">
                <input
                  type="checkbox"
                  checked={privs.includes(p)}
                  onChange={(e) => setPrivs(e.target.checked ? [...privs, p] : privs.filter((x) => x !== p))}
                />
                {p}
              </label>
            ))}
          </div>
          <p className="text-xs text-muted-foreground">Granted on the whole database (database.*).</p>
        </div>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" disabled={!userName || preview.isPending} onClick={runPreview}>
          Preview changes
        </Button>
        <Button
          disabled={!plan || apply.isPending || (!creating && plan.statements.length === 0)}
          onClick={runApply}
        >
          {creating ? 'Create user' : 'Apply changes'}
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {plan && <PlanView plan={plan} />}
      {preview.isError && <ErrorText>{errorText(preview.error)}</ErrorText>}
      {apply.isError && <ErrorText>{errorText(apply.error)}</ErrorText>}
      {creating && (
        <p className="text-xs text-muted-foreground">
          DataCore generates the password, sends ClickHouse only its SHA-256 hash and shows it once. It never grants on
          *.*, with grant option, or administrative rights.
        </p>
      )}
    </Card>
  )
}

function DeleteUser({ ep, user, onDone, onCancel }: { ep: ChEndpoint; user: ChUser; onDone: () => void; onCancel: () => void }) {
  const drop = useChChange(ep.id)
  const [confirm, setConfirm] = useState('')
  // Not under ['clickhouse', id]: it must not be refetched when the delete itself succeeds.
  const preview = useQuery({
    queryKey: ['ch-drop-preview', ep.id, user.name],
    queryFn: () => apiPost<Plan>(`/endpoints/${ep.id}/clickhouse/changes/drop_user_preview`, { params: { name: user.name } }),
    retry: false,
    gcTime: 0,
  })
  const plan = preview.data
  const grants = (plan?.current.grants as string[] | undefined) ?? []
  return (
    <Card className="space-y-3 border-destructive/40">
      <CardTitle>Delete user {user.name}</CardTitle>
      {preview.isFetching && <p className="text-sm text-muted-foreground">Reading {user.name}&apos;s grants…</p>}
      {grants.length > 0 && (
        <div className="space-y-1 text-sm">
          <p>It loses these grants:</p>
          <pre className="max-h-40 overflow-auto rounded-md bg-muted/40 p-2 text-xs">{grants.join('\n')}</pre>
        </div>
      )}
      {plan && <PlanView plan={plan} />}
      <Field id="chu-confirm" label={`Type ${user.name} to confirm`}>
        <Input id="chu-confirm" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" />
      </Field>
      <div className="flex gap-2">
        <Button
          variant="danger"
          disabled={!plan || confirm !== user.name || drop.isPending}
          onClick={() =>
            plan &&
            drop.mutate(
              { op: 'drop_user', params: { name: user.name, confirm, fingerprint: plan.fingerprint } },
              { onSuccess: onDone },
            )
          }
        >
          <Trash2 className="size-4" aria-hidden />
          Delete user
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {preview.isError && <ErrorText>{errorText(preview.error)}</ErrorText>}
      {drop.isError && <ErrorText>{errorText(drop.error)}</ErrorText>}
    </Card>
  )
}

type Action = { kind: 'create' } | { kind: 'edit' | 'delete'; user: string }

export function UsersTab({ ep }: { ep: ChEndpoint }) {
  const canManage = ep.permissions.includes('clickhouse.access.manage')
  const mayChange = canManage && !ep.changes_blocked
  const overview = useOverview(ep.id, ep.permissions.includes('clickhouse.read'))
  const [action, setAction] = useState<Action>()
  const formRef = useRef<HTMLDivElement>(null)
  // The form opens below a possibly long user list: bring it into view.
  useEffect(() => {
    if (action) formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [action])
  const [done, setDone] = useState<string>()
  const o = overview.data
  const target = action && action.kind !== 'create' ? o?.users.find((u) => u.name === action.user) : undefined
  const close = (message?: string) => {
    setAction(undefined)
    setDone(message)
  }
  const open = (a: Action) => {
    setDone(undefined)
    setAction(a)
  }

  return (
    <div className="space-y-4">
      {canManage && ep.changes_blocked && <ChangesBlocked reason={ep.changes_blocked} />}
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>Database users</CardTitle>
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="secondary" onClick={() => void overview.refetch()} disabled={overview.isFetching}>
              <RefreshCw className="size-4" aria-hidden />
              Refresh
            </Button>
            {mayChange && o && (
              <Button onClick={() => open({ kind: 'create' })}>
                <UserPlus className="size-4" aria-hidden />
                Create user
              </Button>
            )}
          </div>
        </div>
        {done && (
          <p role="status" className="text-sm text-success">
            {done}
          </p>
        )}
        {overview.isPending && <p className="text-sm text-muted-foreground">Reading users and grants…</p>}
        {overview.isError && <ErrorText>{errorText(overview.error)}</ErrorText>}
        {o && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3">User</th>
                  <th className="py-1 pr-3">Login</th>
                  <th className="py-1 pr-3">Access</th>
                  <th className="py-1" />
                </tr>
              </thead>
              <tbody>
                {o.users.map((u) => (
                  <tr key={u.name} className="border-t border-border align-top">
                    <td className="py-2 pr-3 font-mono">{u.name}</td>
                    <td className="py-2 pr-3">
                      <Badge variant={u.can_login ? 'ok' : 'muted'}>{u.can_login ? 'enabled' : 'blocked'}</Badge>
                    </td>
                    <td className="py-2 pr-3">{summary(o, u)}</td>
                    <td className="py-2 text-right whitespace-nowrap">
                      {u.protected ? (
                        <span className="text-xs text-muted-foreground">Protected: {u.protected}</span>
                      ) : (
                        mayChange && (
                          <span className="inline-flex gap-1">
                            <Button
                              variant="secondary"
                              className="px-2 py-1 text-xs"
                              onClick={() => open({ kind: 'edit', user: u.name })}
                            >
                              <Pencil className="size-3.5" aria-hidden />
                              Edit access
                            </Button>
                            <Button
                              variant="danger"
                              className="px-2 py-1 text-xs"
                              onClick={() => open({ kind: 'delete', user: u.name })}
                            >
                              <Trash2 className="size-3.5" aria-hidden />
                              Delete
                            </Button>
                          </span>
                        )
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {o.users.length === 0 && <p className="py-2 text-sm text-muted-foreground">No users visible to DataCore&apos;s login.</p>}
          </div>
        )}
        <p className="text-xs text-muted-foreground">
          Access shows the privileges a user holds directly on each database (* means only on some tables). Roles,
          single-table grants and blocking a login are under Users &amp; grants.
        </p>
      </Card>
      <div ref={formRef} className="scroll-mt-4 space-y-4">
        {o && action?.kind === 'create' && <AccessForm ep={ep} overview={o} onDone={() => close()} onCancel={() => close()} />}
        {o && action?.kind === 'edit' && target && (
          <AccessForm
            key={target.name}
            ep={ep}
            overview={o}
            user={target}
            onDone={() => close(`Access of ${target.name} updated.`)}
            onCancel={() => close()}
          />
        )}
        {o && action?.kind === 'delete' && target && (
          <DeleteUser
            key={target.name}
            ep={ep}
            user={target}
            onDone={() => close(`User ${target.name} deleted.`)}
            onCancel={() => close()}
          />
        )}
      </div>
    </div>
  )
}
