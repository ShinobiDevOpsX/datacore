/** Simple database users (Phase 17a): list, create with an access level, edit, delete.
 * Every change is previewed first; the server applies exactly the previewed plan. */
import { useQuery } from '@tanstack/react-query'
import { Pencil, RefreshCw, Trash2, UserPlus } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { apiPost } from '@/services/api'
import { type ChangeResult, type PgEndpoint, usePgChange } from './api'
import { ChangesBlocked, PasswordOnce } from './Changes'

type Kind = 'database' | 'schema' | 'table' | 'sequence' | 'function'
type Level = 'read_only' | 'read_write' | 'custom' | 'none'
type Privs = Record<Kind, string[]>

interface DbAccess {
  level: Level
  privileges: Privs
  partial: boolean
}
interface PgUser {
  name: string
  can_login: boolean
  connection_limit: number
  member_of: string[]
  protected: string | null
  superuser: boolean
  /** Can create databases: DataCore may delete it but not edit its access. */
  delete_only?: boolean
  access: Record<string, DbAccess>
}
interface Overview {
  databases: { name: string; reachable: boolean }[]
  users: PgUser[]
  management_login: string | null
  all_databases_note: string
  presets: Record<'read_only' | 'read_write' | 'none', Privs>
}
interface Statement {
  database: string | null
  sql: string
}
interface Plan {
  statements: Statement[]
  fingerprint: string
  notes: string[]
  skipped_databases: string[]
  blocked: string | null
  owned: { database: string | null; count: number; objects: string[] }[]
}

const KINDS: Kind[] = ['database', 'schema', 'table', 'sequence', 'function']
const KIND_LABEL: Record<Kind, string> = {
  database: 'Database',
  schema: 'Schemas',
  table: 'Tables',
  sequence: 'Sequences',
  function: 'Functions',
}
const PRIVILEGES: Privs = {
  database: ['CONNECT', 'CREATE', 'TEMPORARY'],
  schema: ['USAGE', 'CREATE'],
  table: ['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER'],
  sequence: ['USAGE', 'SELECT', 'UPDATE'],
  function: ['EXECUTE'],
}
const LEVEL_LABEL: Record<Level, string> = {
  read_only: 'Read-only',
  read_write: 'Read-write',
  custom: 'Custom',
  none: 'No access',
}
const LEVEL_HELP: Record<Level, string> = {
  read_only: 'Connect, use schemas, SELECT on tables and sequences.',
  read_write: 'Read-only plus INSERT, UPDATE, DELETE on tables and USAGE, UPDATE on sequences.',
  custom: 'Pick the privileges yourself.',
  none: 'Remove the access DataCore manages.',
}
const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const ALL = ''
const emptyPrivs = (): Privs => ({ database: [], schema: [], table: [], sequence: [], function: [] })

function useOverview(endpointId: string, enabled: boolean) {
  return useQuery({
    queryKey: ['postgres', endpointId, 'users_overview'],
    queryFn: () => apiPost<Overview>(`/endpoints/${endpointId}/postgres/changes/users_overview`, { params: {} }),
    enabled,
    retry: false,
    staleTime: 15_000,
  })
}

const reachable = (o: Overview) => o.databases.filter((d) => d.reachable).map((d) => d.name)

/** The user's access over the chosen scope: one database, or what every database has in common. */
function currentAccess(o: Overview, user: PgUser | undefined, database: string): { level: Level; privileges: Privs } {
  if (!user) return { level: 'read_only', privileges: emptyPrivs() }
  const dbs = database === ALL ? reachable(o) : [database]
  const found = dbs.flatMap((d) => (user.access[d] ? [user.access[d]] : []))
  const [first] = found
  if (!first) return { level: 'none', privileges: emptyPrivs() }
  const privileges = emptyPrivs()
  for (const k of KINDS)
    privileges[k] = found.reduce((acc, a) => acc.filter((p) => a.privileges[k].includes(p)), first.privileges[k])
  const levels = new Set(found.map((a) => a.level))
  return { level: levels.size === 1 ? first.level : 'custom', privileges }
}

function summary(o: Overview, u: PgUser) {
  if (u.superuser) return <Badge>Superuser: everything</Badge>
  const dbs = reachable(o)
  const withAccess = dbs.flatMap((d) => {
    const a = u.access[d]
    return a && a.level !== 'none' ? [{ db: d, ...a }] : []
  })
  const [first] = withAccess
  if (!first) return <span className="text-muted-foreground">No access</span>
  const levels = new Set(withAccess.map((a) => a.level))
  if (withAccess.length === dbs.length && levels.size === 1 && dbs.length > 1 && !first.partial)
    return <Badge>All databases: {LEVEL_LABEL[first.level]}</Badge>
  return (
    <span className="flex flex-wrap gap-1">
      {withAccess.map((a) => (
        <Badge key={a.db} title={a.partial ? 'Some privileges only on some objects' : undefined}>
          {a.db}: {LEVEL_LABEL[a.level]}
          {a.partial ? '*' : ''}
        </Badge>
      ))}
    </span>
  )
}

/** The exact statements a change will run, grouped by database (shared with ClickHouse, 17b). */
export function PlanView({ plan }: { plan: Pick<Plan, 'statements' | 'notes'> }) {
  const groups = useMemo(() => {
    const m = new Map<string, string[]>()
    for (const s of plan.statements) {
      const key = s.database ?? '(server-wide)'
      m.set(key, [...(m.get(key) ?? []), s.sql])
    }
    return [...m.entries()]
  }, [plan])
  return (
    <div className="space-y-2">
      {plan.statements.length === 0 ? (
        <p className="text-sm">Nothing to change: the user already has exactly this access.</p>
      ) : (
        <>
          <p className="text-sm font-medium">
            {plan.statements.length} statement{plan.statements.length === 1 ? '' : 's'} will run:
          </p>
          {groups.map(([db, sqls]) => (
            <div key={db}>
              <div className="text-xs font-medium text-muted-foreground">{db}</div>
              <pre className="max-h-64 overflow-auto rounded-md bg-muted/40 p-2 text-xs">{sqls.join(';\n')};</pre>
            </div>
          ))}
        </>
      )}
      {plan.notes.map((n) => (
        <p key={n} className="text-xs text-muted-foreground">
          {n}
        </p>
      ))}
    </div>
  )
}

function AccessForm({
  ep,
  overview,
  user,
  onDone,
  onCancel,
}: {
  ep: PgEndpoint
  overview: Overview
  user?: PgUser
  onDone: () => void
  onCancel: () => void
}) {
  const creating = !user
  const preview = usePgChange(ep.id)
  const apply = usePgChange(ep.id)
  const dbs = reachable(overview)
  const initialDb = () => {
    if (!user) return ALL
    const has = dbs.filter((d) => (user.access[d]?.level ?? 'none') !== 'none')
    return has.length === 1 && has[0] ? has[0] : ALL
  }
  const [name, setName] = useState('')
  const [database, setDatabase] = useState(initialDb)
  const start = currentAccess(overview, user, database)
  const [level, setLevel] = useState<Level>(creating ? 'read_only' : start.level)
  const [privs, setPrivs] = useState<Privs>(start.privileges)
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
    const now = currentAccess(overview, user, d) // what the user holds there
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
          <Field id="pgu-name" label="User name (lowercase, digits, _)">
            <Input id="pgu-name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />
          </Field>
        )}
        <Field id="pgu-db" label="Database">
          <select id="pgu-db" className={select} value={database} onChange={(e) => pickDatabase(e.target.value)}>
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
            <input type="radio" name="pgu-level" className="mt-1" checked={level === l} onChange={() => setLevel(l)} />
            <span>
              <span className="font-medium">{LEVEL_LABEL[l]}</span>
              <span className="text-muted-foreground"> — {LEVEL_HELP[l]}</span>
            </span>
          </label>
        ))}
      </fieldset>
      {level === 'custom' && (
        <div className="grid gap-2 rounded-md border border-border p-3 sm:grid-cols-2">
          {KINDS.map((k) => (
            <div key={k} className="space-y-1">
              <div className="text-xs font-medium text-muted-foreground">{KIND_LABEL[k]}</div>
              <div className="flex flex-wrap gap-3">
                {PRIVILEGES[k].map((p) => (
                  <label key={p} className="flex items-center gap-1.5 text-sm">
                    <input
                      type="checkbox"
                      checked={privs[k].includes(p)}
                      onChange={(e) =>
                        setPrivs({ ...privs, [k]: e.target.checked ? [...privs[k], p] : privs[k].filter((x) => x !== p) })
                      }
                    />
                    {p}
                  </label>
                ))}
              </div>
            </div>
          ))}
          <p className="text-xs text-muted-foreground sm:col-span-2">
            Applies to every schema and every table, sequence or function in it (owners keep their own rights).
          </p>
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
          DataCore generates the password and shows it once. It never creates superusers or roles that can create
          roles, databases, replicate or bypass row-level security.
        </p>
      )}
    </Card>
  )
}

function DeleteUser({
  ep,
  overview,
  user,
  onDone,
  onCancel,
}: {
  ep: PgEndpoint
  overview: Overview
  user: PgUser
  onDone: () => void
  onCancel: () => void
}) {
  const drop = usePgChange(ep.id)
  const [heir, setHeir] = useState('')
  const [confirm, setConfirm] = useState('')
  const others = overview.users.filter((u) => u.name !== user.name).map((u) => u.name)
  // Not under ['postgres', id]: it must not be refetched when the delete itself succeeds.
  const preview = useQuery({
    queryKey: ['pg-drop-preview', ep.id, user.name, heir],
    queryFn: () =>
      apiPost<Plan>(`/endpoints/${ep.id}/postgres/changes/drop_user_preview`, {
        params: { name: user.name, ...(heir ? { reassign_to: heir } : {}) },
      }),
    retry: false,
    gcTime: 0,
  })
  const plan = preview.isFetching ? undefined : preview.data

  const owns = (plan?.owned.length ?? 0) > 0
  return (
    <Card className="space-y-3 border-destructive/40">
      <CardTitle>Delete user {user.name}</CardTitle>
      {preview.isFetching && <p className="text-sm text-muted-foreground">Checking what {user.name} owns…</p>}
      {plan && owns && (
        <div className="space-y-1 text-sm">
          <p>{user.name} owns objects. They are handed to another role, never dropped:</p>
          <ul className="list-disc pl-5 text-xs">
            {plan.owned.map((o) => (
              <li key={o.database ?? '-'}>
                <span className="font-medium">{o.database ?? 'server-wide'}</span> ({o.count}): {o.objects.join(', ')}
                {o.count > o.objects.length ? ', …' : ''}
              </li>
            ))}
          </ul>
        </div>
      )}
      <Field id="pgu-heir" label={owns ? 'Reassign ownership to' : 'Reassign anything it owns to (optional)'}>
        <select id="pgu-heir" className={select} value={heir} onChange={(e) => setHeir(e.target.value)}>
          <option value="">{owns ? 'Pick a role…' : `${overview.management_login ?? 'DataCore'} (default)`}</option>
          {others.map((n) => (
            <option key={n} value={n}>
              {n}
            </option>
          ))}
        </select>
      </Field>
      {plan?.blocked && <ErrorText>{plan.blocked}</ErrorText>}
      {plan && !plan.blocked && <PlanView plan={plan} />}
      <Field id="pgu-confirm" label={`Type ${user.name} to confirm`}>
        <Input id="pgu-confirm" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" />
      </Field>
      <div className="flex gap-2">
        <Button
          variant="danger"
          disabled={!plan || Boolean(plan.blocked) || confirm !== user.name || drop.isPending}
          onClick={() =>
            plan &&
            drop.mutate(
              {
                op: 'drop_user',
                params: {
                  name: user.name,
                  confirm,
                  fingerprint: plan.fingerprint,
                  ...(heir ? { reassign_to: heir } : {}),
                },
              },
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

export function UsersTab({ ep }: { ep: PgEndpoint }) {
  const canRoles = ep.permissions.includes('postgres.role.manage')
  const canPrivs = ep.permissions.includes('postgres.privilege.manage')
  const mayChange = !ep.changes_blocked
  const overview = useOverview(ep.id, ep.permissions.includes('postgres.read'))
  const [action, setAction] = useState<Action>()
  const formRef = useRef<HTMLDivElement>(null)
  // The form opens below a possibly long user list: bring it into view.
  useEffect(() => {
    if (action) formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [action])
  const [showNoLogin, setShowNoLogin] = useState(false)
  const [done, setDone] = useState<string>()
  const o = overview.data
  const users = o?.users.filter((u) => showNoLogin || u.can_login) ?? []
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
      {(canRoles || canPrivs) && ep.changes_blocked && <ChangesBlocked reason={ep.changes_blocked} />}
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>Database users</CardTitle>
          <div className="flex flex-wrap items-center gap-3">
            <label className="flex items-center gap-2 text-xs text-muted-foreground">
              <input type="checkbox" checked={showNoLogin} onChange={(e) => setShowNoLogin(e.target.checked)} />
              Show roles that can&apos;t log in
            </label>
            <Button variant="secondary" onClick={() => void overview.refetch()} disabled={overview.isFetching}>
              <RefreshCw className="size-4" aria-hidden />
              Refresh
            </Button>
            {mayChange && canRoles && canPrivs && o && (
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
        {overview.isPending && <p className="text-sm text-muted-foreground">Reading users from every database…</p>}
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
                {users.map((u) => (
                  <tr key={u.name} className="border-t border-border align-top">
                    <td className="py-2 pr-3 font-mono">{u.name}</td>
                    <td className="py-2 pr-3">
                      <Badge variant={u.can_login ? 'ok' : 'muted'}>{u.can_login ? 'enabled' : 'disabled'}</Badge>
                    </td>
                    <td className="py-2 pr-3">{summary(o, u)}</td>
                    <td className="py-2 text-right whitespace-nowrap">
                      {u.protected ? (
                        <span className="text-xs text-muted-foreground">Protected: {u.protected}</span>
                      ) : (
                        mayChange && (
                          <span className="inline-flex items-center gap-1">
                            {u.delete_only && (
                              <Badge variant="fail" title="Deleting it also removes its right to create databases">
                                Can create databases
                              </Badge>
                            )}
                            {canPrivs && !u.delete_only && (
                              <Button
                                variant="secondary"
                                className="px-2 py-1 text-xs"
                                onClick={() => open({ kind: 'edit', user: u.name })}
                              >
                                <Pencil className="size-3.5" aria-hidden />
                                Edit access
                              </Button>
                            )}
                            {canRoles && canPrivs && (
                              <Button
                                variant="danger"
                                className="px-2 py-1 text-xs"
                                onClick={() => open({ kind: 'delete', user: u.name })}
                              >
                                <Trash2 className="size-3.5" aria-hidden />
                                Delete
                              </Button>
                            )}
                          </span>
                        )
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            {users.length === 0 && <p className="py-2 text-sm text-muted-foreground">No users.</p>}
          </div>
        )}
        {o && o.databases.some((d) => !d.reachable) && (
          <p className="text-xs text-muted-foreground">
            Not readable by DataCore&apos;s login:{' '}
            {o.databases
              .filter((d) => !d.reachable)
              .map((d) => d.name)
              .join(', ')}
            .
          </p>
        )}
        <p className="text-xs text-muted-foreground">
          Access shows what a user holds on every schema, table and sequence of a database (* means only on some
          objects). Group roles, memberships and single grants are under Roles &amp; privileges.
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
            overview={o}
            user={target}
            onDone={() => close(`User ${target.name} deleted.`)}
            onCancel={() => close()}
          />
        )}
      </div>
    </div>
  )
}
