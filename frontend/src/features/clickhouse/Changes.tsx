import { type FormEvent, useState } from 'react'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type ChangeResult, type Row, useEngineChange } from '@/features/postgres/api'
import { PasswordOnce } from '@/features/postgres/Changes'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const str = (v: unknown) => (typeof v === 'string' ? v : '')
const list = (s: string) =>
  s
    .split(',')
    .map((x) => x.trim())
    .filter(Boolean)
const useChChange = <R extends ChangeResult = ChangeResult>(id: string) => useEngineChange<R>('clickhouse', id)

export function CreateUserOrRole({ endpointId }: { endpointId: string }) {
  const change = useChChange(endpointId)
  const [kind, setKind] = useState<'user' | 'role'>('user')
  const [name, setName] = useState('')
  const [roles, setRoles] = useState('')
  const [db, setDb] = useState('')
  const [created, setCreated] = useState<{ user: string; password: string }>()

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    const n = name.trim()
    const params =
      kind === 'role' ? { name: n } : { name: n, roles: list(roles), ...(db.trim() ? { default_database: db.trim() } : {}) }
    change.mutate(
      { op: kind === 'role' ? 'create_role' : 'create_user', params },
      {
        onSuccess: (r) => {
          if (r.password) setCreated({ user: n, password: r.password })
          setName('')
          setRoles('')
          setDb('')
        },
      },
    )
  }

  return (
    <Card className="space-y-3">
      <CardTitle>Create a user or role</CardTitle>
      {created ? (
        <PasswordOnce
          user={created.user}
          password={created.password}
          onDone={() => {
            setCreated(undefined)
            change.reset()
          }}
        />
      ) : (
        <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[auto_1fr_1fr_1fr_auto] sm:items-end">
          <Field id="ch-new-kind" label="Create">
            <select id="ch-new-kind" className={select} value={kind} onChange={(e) => setKind(e.target.value as 'user' | 'role')}>
              <option value="user">User</option>
              <option value="role">Role</option>
            </select>
          </Field>
          <Field id="ch-new-name" label="Name (lowercase, digits, _)">
            <Input id="ch-new-name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />
          </Field>
          {kind === 'user' && (
            <>
              <Field id="ch-new-roles" label="Roles (comma-separated)">
                <Input id="ch-new-roles" value={roles} onChange={(e) => setRoles(e.target.value)} />
              </Field>
              <Field id="ch-new-db" label="Default database">
                <Input id="ch-new-db" value={db} onChange={(e) => setDb(e.target.value)} placeholder="optional" />
              </Field>
            </>
          )}
          <Button type="submit" disabled={!name.trim() || change.isPending}>
            Create
          </Button>
        </form>
      )}
      <p className="text-xs text-muted-foreground">
        Users get a generated password (stored by ClickHouse as a SHA-256 hash). Roles with administrative rights
        can&apos;t be handed out.
      </p>
      {change.isSuccess && !created && <p className="text-sm">{change.data.message}</p>}
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </Card>
  )
}

/** Per-user actions: block/allow login and rotate password. Config-file users are skipped. */
export function UserActions({ endpointId, row }: { endpointId: string; row: Row }) {
  const change = useChChange(endpointId)
  const name = str(row.name)
  const [rotated, setRotated] = useState<string>()
  if (str(row.storage) === 'users_xml') return <span className="text-xs text-muted-foreground">config file</span>
  const hosts = row.host_ip
  const blocked = Array.isArray(hosts) && hosts.length === 0 && Array.isArray(row.host_names) && row.host_names.length === 0

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap gap-1">
        <Button
          variant={blocked ? 'secondary' : 'danger'}
          className="px-2 py-1 text-xs"
          disabled={change.isPending}
          onClick={() => {
            const msg = blocked
              ? `Allow ${name} to log in from any host?`
              : `Block logins for ${name}? Running queries continue; host restrictions are replaced.`
            if (window.confirm(msg)) change.mutate({ op: 'set_login', params: { name, enabled: blocked } })
          }}
        >
          {blocked ? 'Allow login' : 'Block login'}
        </Button>
        <Button
          variant="secondary"
          className="px-2 py-1 text-xs"
          disabled={change.isPending}
          onClick={() => {
            if (!window.confirm(`Generate a new password for ${name}? The current one stops working at once.`)) return
            change.mutate({ op: 'rotate_password', params: { name } }, { onSuccess: (r) => r.password && setRotated(r.password) })
          }}
        >
          Rotate password
        </Button>
      </div>
      {rotated && (
        <PasswordOnce
          user={name}
          password={rotated}
          onDone={() => {
            setRotated(undefined)
            change.reset()
          }}
        />
      )}
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </div>
  )
}

export function RoleMembership({ endpointId }: { endpointId: string }) {
  const change = useChChange(endpointId)
  const [member, setMember] = useState('')
  const [role, setRole] = useState('')
  const ready = member.trim() && role.trim() && !change.isPending
  const run = (op: 'grant_role' | 'revoke_role') => change.mutate({ op, params: { member: member.trim(), role: role.trim() } })

  return (
    <Card className="space-y-3">
      <CardTitle>Role membership</CardTitle>
      <div className="grid gap-3 sm:grid-cols-[1fr_1fr_auto_auto] sm:items-end">
        <Field id="ch-mem-member" label="User or role">
          <Input id="ch-mem-member" value={member} onChange={(e) => setMember(e.target.value)} autoComplete="off" />
        </Field>
        <Field id="ch-mem-role" label="Role">
          <Input id="ch-mem-role" value={role} onChange={(e) => setRole(e.target.value)} />
        </Field>
        <Button disabled={!ready} onClick={() => run('grant_role')}>
          Add
        </Button>
        <Button variant="danger" disabled={!ready} onClick={() => run('revoke_role')}>
          Remove
        </Button>
      </div>
      {change.isSuccess && <p className="text-sm">{change.data.message}</p>}
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </Card>
  )
}

const PRIVILEGES = ['SELECT', 'INSERT', 'ALTER', 'CREATE TABLE', 'DROP TABLE', 'TRUNCATE', 'OPTIMIZE', 'SHOW']

export function GrantForm({ endpointId, databases }: { endpointId: string; databases: string[] }) {
  const change = useChChange(endpointId)
  const [grantee, setGrantee] = useState('')
  const [database, setDatabase] = useState('')
  const [table, setTable] = useState('')
  const [privs, setPrivs] = useState<string[]>([])
  const ready = grantee.trim() && database && privs.length > 0 && !change.isPending

  function run(op: 'grant' | 'revoke') {
    const target = `${database}.${table.trim() || '*'}`
    if (op === 'revoke' && !window.confirm(`Revoke ${privs.join(', ')} on ${target} from ${grantee.trim()}?`)) return
    change.mutate({
      op,
      params: { grantee: grantee.trim(), database, ...(table.trim() ? { table: table.trim() } : {}), privileges: privs },
    })
  }

  return (
    <Card className="space-y-3">
      <CardTitle>Grant or revoke privileges</CardTitle>
      <div className="grid gap-3 sm:grid-cols-3">
        <Field id="ch-g-grantee" label="User or role">
          <Input id="ch-g-grantee" value={grantee} onChange={(e) => setGrantee(e.target.value)} autoComplete="off" />
        </Field>
        <Field id="ch-g-db" label="Database">
          <select id="ch-g-db" className={select} value={database} onChange={(e) => setDatabase(e.target.value)}>
            <option value="">Pick…</option>
            {databases.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        </Field>
        <Field id="ch-g-table" label="Table (empty = all tables)">
          <Input id="ch-g-table" value={table} onChange={(e) => setTable(e.target.value)} placeholder="*" />
        </Field>
      </div>
      <div className="flex flex-wrap gap-3">
        {PRIVILEGES.map((p) => (
          <label key={p} className="flex items-center gap-1.5 text-sm">
            <input type="checkbox" checked={privs.includes(p)} onChange={(e) => setPrivs(e.target.checked ? [...privs, p] : privs.filter((x) => x !== p))} />
            {p}
          </label>
        ))}
      </div>
      <div className="flex gap-2">
        <Button disabled={!ready} onClick={() => run('grant')}>
          Grant
        </Button>
        <Button variant="danger" disabled={!ready} onClick={() => run('revoke')}>
          Revoke
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">Never on all databases (*.*), never WITH GRANT OPTION.</p>
      {change.isSuccess && <p className="text-sm">{change.data.message}</p>}
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </Card>
  )
}

export function CancelQuery({ endpointId, queryId }: { endpointId: string; queryId: string }) {
  const change = useChChange(endpointId)
  if (change.isSuccess) return <span className="text-xs">Cancel sent</span>
  return (
    <span className="space-y-1">
      <Button
        variant="danger"
        className="px-2 py-1 text-xs"
        disabled={change.isPending}
        onClick={() => window.confirm('Cancel this query?') && change.mutate({ op: 'cancel_query', params: { query_id: queryId } })}
      >
        Cancel
      </Button>
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </span>
  )
}

interface TtlPlan extends ChangeResult {
  current: string | null
  proposed: string | null
  deletes_data: boolean
  rows_expiring_now: number
  statement: string
}

const DATE_TYPE = /^(Nullable\(|LowCardinality\()?(Date|Date32|DateTime|DateTime64)\b/

/** Preview, then apply, a table TTL. Shortening (or adding) a TTL needs explicit confirmation. */
export function TtlEditor({
  endpointId,
  database,
  table,
  columns,
  blocked,
}: {
  endpointId: string
  database: string
  table: string
  columns: Row[]
  blocked: string | null
}) {
  const preview = useChChange<TtlPlan>(endpointId)
  const apply = useChChange<TtlPlan>(endpointId)
  const dateCols = columns.filter((c) => DATE_TYPE.test(str(c.type))).map((c) => str(c.name))
  const [column, setColumn] = useState('')
  const [amount, setAmount] = useState('90')
  const [unit, setUnit] = useState('DAY')
  const [remove, setRemove] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const col = column || dateCols[0] || ''
  const params = { database, table, ...(remove ? { remove: true } : { column: col, amount: Number(amount), unit }) }
  const plan = preview.data
  const ready = remove || (col && Number(amount) > 0)

  return (
    <div className="space-y-3 rounded-md border border-border p-3">
      <div className="text-sm font-medium">Change TTL</div>
      <div className="flex flex-wrap items-end gap-3">
        <label className="flex items-center gap-2 pb-2 text-sm">
          <input
            type="checkbox"
            checked={remove}
            onChange={(e) => {
              setRemove(e.target.checked)
              preview.reset()
            }}
          />
          Remove TTL (keep all data)
        </label>
        {!remove && (
          <>
            <Field id="ch-ttl-col" label="Date column">
              <select id="ch-ttl-col" className={select} value={col} onChange={(e) => { setColumn(e.target.value); preview.reset() }}>
                {dateCols.length === 0 && <option value="">No Date/DateTime columns</option>}
                {dateCols.map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </Field>
            <Field id="ch-ttl-amount" label="Keep for">
              <Input id="ch-ttl-amount" inputMode="numeric" value={amount} onChange={(e) => { setAmount(e.target.value); preview.reset() }} />
            </Field>
            <Field id="ch-ttl-unit" label="Unit">
              <select id="ch-ttl-unit" className={select} value={unit} onChange={(e) => { setUnit(e.target.value); preview.reset() }}>
                {['HOUR', 'DAY', 'WEEK', 'MONTH', 'YEAR'].map((u) => (
                  <option key={u} value={u}>
                    {u.toLowerCase()}s
                  </option>
                ))}
              </select>
            </Field>
          </>
        )}
        <Button variant="secondary" disabled={!ready || preview.isPending} onClick={() => preview.mutate({ op: 'ttl_preview', params })}>
          Preview
        </Button>
      </div>
      {preview.isError && <ErrorText>{errorText(preview.error)}</ErrorText>}
      {plan && (
        <div className="space-y-2 text-sm">
          <dl className="grid gap-1 sm:grid-cols-[8rem_1fr]">
            <dt className="text-muted-foreground">Current</dt>
            <dd className="font-mono text-xs">{plan.current ?? 'none'}</dd>
            <dt className="text-muted-foreground">New</dt>
            <dd className="font-mono text-xs">{plan.proposed ?? 'none (TTL removed)'}</dd>
            <dt className="text-muted-foreground">Statement</dt>
            <dd className="font-mono text-xs">{plan.statement}</dd>
          </dl>
          {plan.deletes_data && (
            <div role="alert" className="space-y-1 rounded-md border border-destructive/40 bg-destructive/10 p-2">
              <p>
                This can delete data: <strong>{plan.rows_expiring_now.toLocaleString()}</strong> rows are already past
                the new TTL and will be removed when ClickHouse applies it. This can&apos;t be undone.
              </p>
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />I understand data
                will be deleted
              </label>
            </div>
          )}
          {blocked ? (
            <p className="text-xs text-muted-foreground">{blocked}</p>
          ) : (
            <Button
              variant={plan.deletes_data ? 'danger' : 'primary'}
              disabled={apply.isPending || (plan.deletes_data && !confirm)}
              onClick={() =>
                apply.mutate(
                  { op: 'set_ttl', params: { ...params, confirm_data_loss: plan.deletes_data && confirm } },
                  { onSuccess: () => preview.reset() },
                )
              }
            >
              Apply TTL
            </Button>
          )}
          <p className="text-xs text-muted-foreground">
            ClickHouse rewrites the table&apos;s parts in the background to apply a new TTL; large tables take time.
          </p>
        </div>
      )}
      {apply.isSuccess && <p className="text-sm">{apply.data.message}</p>}
      {apply.isError && <ErrorText>{errorText(apply.error)}</ErrorText>}
    </div>
  )
}
