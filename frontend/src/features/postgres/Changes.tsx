import { Copy, KeyRound } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type Row, usePgChange } from './api'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const str = (v: unknown) => (typeof v === 'string' ? v : '')
const list = (s: string) =>
  s
    .split(',')
    .map((x) => x.trim())
    .filter(Boolean)

/** A generated password, shown once. It is never stored; closing the panel forgets it. */
export function PasswordOnce({ user, password, onDone }: { user: string; password: string; onDone: () => void }) {
  const [copied, setCopied] = useState(false)
  return (
    <div role="alert" className="space-y-2 rounded-md border border-warning/50 bg-warning/10 p-3 text-sm">
      <div className="flex items-center gap-2 font-medium">
        <KeyRound className="size-4" aria-hidden />
        New password for {user}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <code className="rounded bg-card px-2 py-1 font-mono select-all">{password}</code>
        <Button
          variant="secondary"
          onClick={() => {
            void navigator.clipboard?.writeText(password).then(() => setCopied(true))
          }}
        >
          <Copy className="size-4" aria-hidden />
          {copied ? 'Copied' : 'Copy'}
        </Button>
      </div>
      <p className="text-xs">
        This is the only time it&apos;s shown. DataCore doesn&apos;t keep it. Give it to the user through a secure
        channel or store it in Infisical.
      </p>
      <Button onClick={onDone}>I&apos;ve saved it</Button>
    </div>
  )
}

/** Banner explaining why changes aren't available, for people who could otherwise make them. */
export function ChangesBlocked({ reason }: { reason: string }) {
  return <p className="rounded-md border border-border bg-muted/40 p-2 text-sm text-muted-foreground">{reason}</p>
}

export function CreateUser({ endpointId }: { endpointId: string }) {
  const change = usePgChange(endpointId)
  const [name, setName] = useState('')
  const [groups, setGroups] = useState('')
  const [limit, setLimit] = useState('')
  const [created, setCreated] = useState<{ user: string; password: string }>()

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    const user = name.trim()
    change.mutate(
      {
        op: 'create_user',
        params: { name: user, member_of: list(groups), connection_limit: limit ? Number(limit) : -1 },
      },
      {
        onSuccess: (r) => {
          if (r.password) setCreated({ user, password: r.password })
          setName('')
          setGroups('')
          setLimit('')
        },
      },
    )
  }

  return (
    <Card className="space-y-3">
      <CardTitle>Create a user</CardTitle>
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
        <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[1fr_2fr_auto_auto] sm:items-end">
          <Field id="pg-new-user" label="Name (lowercase, digits, _)">
            <Input id="pg-new-user" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />
          </Field>
          <Field id="pg-new-groups" label="Member of (comma-separated, optional)">
            <Input id="pg-new-groups" value={groups} onChange={(e) => setGroups(e.target.value)} placeholder="reporting_ro" />
          </Field>
          <Field id="pg-new-limit" label="Connection limit">
            <Input id="pg-new-limit" inputMode="numeric" value={limit} onChange={(e) => setLimit(e.target.value)} placeholder="none" />
          </Field>
          <Button type="submit" disabled={!name.trim() || change.isPending}>
            Create
          </Button>
        </form>
      )}
      <p className="text-xs text-muted-foreground">
        DataCore generates the password and creates a plain login: never superuser, CREATEROLE, CREATEDB, replication
        or RLS bypass.
      </p>
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </Card>
  )
}

/** Per-role actions in the users table: enable/disable login and rotate password. */
export function RoleActions({ endpointId, row }: { endpointId: string; row: Row }) {
  const change = usePgChange(endpointId)
  const name = str(row.name)
  const [rotated, setRotated] = useState<string>()
  if (row.builtin || row.superuser) return <span className="text-xs text-muted-foreground">protected</span>

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap gap-1">
        <Button
          variant={row.can_login ? 'danger' : 'secondary'}
          className="px-2 py-1 text-xs"
          disabled={change.isPending}
          onClick={() => {
            const enable = !row.can_login
            if (enable) return change.mutate({ op: 'set_login', params: { name, enabled: true } })
            if (!window.confirm(`Disable login for ${name}? It can't start new sessions.`)) return
            const end = window.confirm(`Also end ${name}'s open sessions now?\n\nOK: end them. Cancel: leave them connected until they finish.`)
            change.mutate({ op: 'set_login', params: { name, enabled: false, end_sessions: end } })
          }}
        >
          {row.can_login ? 'Disable login' : 'Enable login'}
        </Button>
        {row.can_login === true && (
          <Button
            variant="secondary"
            className="px-2 py-1 text-xs"
            disabled={change.isPending}
            onClick={() => {
              if (!window.confirm(`Generate a new password for ${name}? The current one stops working at once.`)) return
              change.mutate(
                { op: 'rotate_password', params: { name } },
                { onSuccess: (r) => r.password && setRotated(r.password) },
              )
            }}
          >
            Rotate password
          </Button>
        )}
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

export function MembershipForm({ endpointId }: { endpointId: string }) {
  const change = usePgChange(endpointId)
  const [member, setMember] = useState('')
  const [role, setRole] = useState('')

  function run(op: 'grant_membership' | 'revoke_membership') {
    change.mutate({ op, params: { member: member.trim(), role: role.trim() } })
  }

  return (
    <Card className="space-y-3">
      <CardTitle>Role membership</CardTitle>
      <div className="grid gap-3 sm:grid-cols-[1fr_1fr_auto_auto] sm:items-end">
        <Field id="pg-mem-user" label="User">
          <Input id="pg-mem-user" value={member} onChange={(e) => setMember(e.target.value)} autoComplete="off" />
        </Field>
        <Field id="pg-mem-role" label="Group role">
          <Input id="pg-mem-role" value={role} onChange={(e) => setRole(e.target.value)} placeholder="reporting_ro or pg_monitor" />
        </Field>
        <Button disabled={!member.trim() || !role.trim() || change.isPending} onClick={() => run('grant_membership')}>
          Add
        </Button>
        <Button variant="danger" disabled={!member.trim() || !role.trim() || change.isPending} onClick={() => run('revoke_membership')}>
          Remove
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        Group roles with administrative rights can&apos;t be handed out. Of the built-in roles only read and monitoring
        ones are allowed (pg_read_all_data, pg_write_all_data, pg_monitor, pg_read_all_stats, pg_read_all_settings,
        pg_stat_scan_tables).
      </p>
      {change.isSuccess && <p className="text-sm">{change.data.message}</p>}
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </Card>
  )
}

const PRIVILEGES: Record<string, string[]> = {
  database: ['CONNECT', 'CREATE', 'TEMPORARY'],
  schema: ['USAGE', 'CREATE'],
  table: ['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER'],
  sequence: ['USAGE', 'SELECT', 'UPDATE'],
  function: ['EXECUTE'],
}

export function PrivilegeForm({ endpointId, databases }: { endpointId: string; databases: string[] }) {
  const change = usePgChange(endpointId)
  const [grantee, setGrantee] = useState('')
  const [type, setType] = useState('table')
  const [database, setDatabase] = useState('')
  const [schema, setSchema] = useState('')
  const [objects, setObjects] = useState('')
  const [all, setAll] = useState(false)
  const [privs, setPrivs] = useState<string[]>([])
  const needsSchema = type !== 'database'
  const needsObjects = type === 'table' || type === 'sequence' || type === 'function'
  const allOnly = type === 'function'
  const allInSchema = needsObjects && (all || allOnly)
  const ready =
    grantee.trim() &&
    database &&
    privs.length > 0 &&
    (!needsSchema || schema.trim()) &&
    (!needsObjects || allInSchema || list(objects).length > 0)

  function run(op: 'grant' | 'revoke') {
    const params: Record<string, unknown> = { grantee: grantee.trim(), object_type: type, database, privileges: privs }
    if (needsSchema) params.schema = schema.trim()
    if (needsObjects) {
      if (allInSchema) params.all_in_schema = true
      else params.objects = list(objects)
    }
    if (op === 'revoke' && !window.confirm(`Revoke ${privs.join(', ')} from ${grantee.trim()}?`)) return
    change.mutate({ op, params })
  }

  return (
    <Card className="space-y-3">
      <CardTitle>Grant or revoke privileges</CardTitle>
      <div className="grid gap-3 sm:grid-cols-4">
        <Field id="pg-priv-grantee" label="User or role">
          <Input id="pg-priv-grantee" value={grantee} onChange={(e) => setGrantee(e.target.value)} autoComplete="off" />
        </Field>
        <Field id="pg-priv-type" label="On">
          <select
            id="pg-priv-type"
            className={select}
            value={type}
            onChange={(e) => {
              setType(e.target.value)
              setPrivs([])
            }}
          >
            <option value="database">Database</option>
            <option value="schema">Schema</option>
            <option value="table">Tables</option>
            <option value="sequence">Sequences</option>
            <option value="function">Functions</option>
          </select>
        </Field>
        <Field id="pg-priv-db" label="Database">
          <select id="pg-priv-db" className={select} value={database} onChange={(e) => setDatabase(e.target.value)}>
            <option value="">Pick…</option>
            {databases.map((d) => (
              <option key={d} value={d}>
                {d}
              </option>
            ))}
          </select>
        </Field>
        {needsSchema && (
          <Field id="pg-priv-schema" label="Schema">
            <Input id="pg-priv-schema" value={schema} onChange={(e) => setSchema(e.target.value)} placeholder="public" />
          </Field>
        )}
      </div>
      {needsObjects && (
        <div className="grid gap-3 sm:grid-cols-[2fr_auto] sm:items-end">
          {!allInSchema && (
            <Field id="pg-priv-objects" label="Names (comma-separated)">
              <Input id="pg-priv-objects" value={objects} onChange={(e) => setObjects(e.target.value)} placeholder="orders, customers" />
            </Field>
          )}
          <label className="flex items-center gap-2 pb-2 text-sm">
            <input type="checkbox" checked={allInSchema} disabled={allOnly} onChange={(e) => setAll(e.target.checked)} />
            All existing {type === 'table' ? 'tables' : type === 'sequence' ? 'sequences' : 'functions'} in the schema
          </label>
        </div>
      )}
      <div className="flex flex-wrap gap-3">
        {(PRIVILEGES[type] ?? []).map((p) => (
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
      <div className="flex gap-2">
        <Button disabled={!ready || change.isPending} onClick={() => run('grant')}>
          Grant
        </Button>
        <Button variant="danger" disabled={!ready || change.isPending} onClick={() => run('revoke')}>
          Revoke
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        Never to PUBLIC, never WITH GRANT OPTION, and revokes don&apos;t cascade. &ldquo;All in schema&rdquo; covers objects
        that exist now, not ones created later.
      </p>
      {change.isSuccess && <p className="text-sm">{change.data.message}</p>}
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </Card>
  )
}

/** Cancel a running query (the session stays connected). */
export function CancelButton({ endpointId, pid }: { endpointId: string; pid: number }) {
  const change = usePgChange(endpointId)
  if (change.isSuccess) return <span className="text-xs">Cancel sent</span>
  return (
    <span className="space-y-1">
      <Button
        variant="danger"
        className="px-2 py-1 text-xs"
        disabled={change.isPending}
        onClick={() => {
          if (window.confirm(`Cancel the running query in session ${pid}?`)) change.mutate({ op: 'cancel_query', params: { pid } })
        }}
      >
        Cancel query
      </Button>
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </span>
  )
}
