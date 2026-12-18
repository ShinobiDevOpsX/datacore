/** Kafka / Redpanda users (Phase 19b, D-143): SCRAM logins plus simple access presets that
 * the server turns into topic and consumer-group ACLs. Apache Kafka uses
 * AlterUserScramCredentials; Redpanda its admin API on the endpoint's admin port. */
import { KeyRound, Plus, RefreshCw, Trash2, UserPlus } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { useEngineChange } from '@/features/postgres/api'
import { ChangesBlocked, PasswordOnce } from '@/features/postgres/Changes'
import { type KafkaEndpoint, useKafka } from './api'

type Role = 'consumer' | 'producer' | 'both'
type Pattern = 'LITERAL' | 'PREFIXED'
interface Acl {
  permission: string
  operation: string
  resource_type: string
  resource: string
  pattern: string
}
interface KafkaUser {
  name: string
  login: boolean
  mechanisms: string[]
  protected: string | null
  acls: Acl[]
}
interface UsersData {
  rows: KafkaUser[]
  truncated: boolean
  acls_enabled: boolean
  superusers_known: boolean
}

// Must match ROLES in backend/app/adapters/kafka_admin.py.
const ROLE_LABEL: Record<Role, string> = { consumer: 'Consumer', producer: 'Producer', both: 'Consumer & producer' }
const ROLE_HELP: Record<Role, string> = {
  consumer: 'Read and describe the topics, and join the consumer groups.',
  producer: 'Write to and describe the topics.',
  both: 'Both of the above.',
}
const ROLE_OPS: Record<Role, string[]> = {
  consumer: ['READ topic', 'DESCRIBE topic', 'READ group'],
  producer: ['WRITE topic', 'DESCRIBE topic'],
  both: ['READ topic', 'DESCRIBE topic', 'WRITE topic', 'READ group'],
}
const small = 'px-2 py-1 text-xs'
const select = 'h-9 rounded-md border border-input bg-background px-2 text-sm'
const useKafkaChange = (id: string) => useEngineChange('kafka', id)

function aclText(a: Acl) {
  const name = `${a.resource}${a.pattern === 'PREFIXED' ? '*' : ''}`
  return `${a.permission === 'DENY' ? 'DENY ' : ''}${a.operation} ${a.resource_type.toLowerCase()} ${name}`
}

function AccessFields({ prefix, v, set }: { prefix: string; v: AccessState; set: (v: AccessState) => void }) {
  return (
    <>
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Access</legend>
        {(['consumer', 'producer', 'both'] as const).map((r) => (
          <label key={r} className="flex items-start gap-2 text-sm">
            <input type="radio" name={`${prefix}-role`} className="mt-1" checked={v.role === r} onChange={() => set({ ...v, role: r })} />
            <span>
              <span className="font-medium">{ROLE_LABEL[r]}</span>
              <span className="text-muted-foreground"> — {ROLE_HELP[r]}</span>
            </span>
          </label>
        ))}
      </fieldset>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field id={`${prefix}-tp`} label="Topics">
          <select id={`${prefix}-tp`} className={select} value={v.topicPattern} onChange={(e) => set({ ...v, topicPattern: e.target.value as Pattern })}>
            <option value="LITERAL">This topic</option>
            <option value="PREFIXED">Topics starting with…</option>
          </select>
        </Field>
        <Field id={`${prefix}-topic`} label={v.topicPattern === 'PREFIXED' ? 'Topic prefix (3+ characters)' : 'Topic name'}>
          <Input id={`${prefix}-topic`} className="font-mono text-xs" value={v.topic} onChange={(e) => set({ ...v, topic: e.target.value })} placeholder="orders." autoComplete="off" />
        </Field>
        {v.role !== 'producer' && (
          <>
            <Field id={`${prefix}-gp`} label="Consumer groups">
              <select id={`${prefix}-gp`} className={select} value={v.groupPattern} onChange={(e) => set({ ...v, groupPattern: e.target.value as Pattern })}>
                <option value="PREFIXED">Groups starting with…</option>
                <option value="LITERAL">This group</option>
              </select>
            </Field>
            <Field id={`${prefix}-group`} label={v.groupPattern === 'PREFIXED' ? 'Group prefix (3+ characters)' : 'Group name'}>
              <Input id={`${prefix}-group`} className="font-mono text-xs" value={v.group} onChange={(e) => set({ ...v, group: e.target.value })} placeholder="orders-" autoComplete="off" />
            </Field>
          </>
        )}
      </div>
      <p className="text-xs text-muted-foreground">
        ACLs added: {ROLE_OPS[v.role].map((o) => `${o.replace(' topic', ` topic ${v.topic || '…'}${v.topicPattern === 'PREFIXED' ? '*' : ''}`).replace(' group', ` group ${v.group || '…'}${v.groupPattern === 'PREFIXED' ? '*' : ''}`)}`).join(', ')}
      </p>
    </>
  )
}

interface AccessState {
  role: Role
  topic: string
  topicPattern: Pattern
  group: string
  groupPattern: Pattern
}
const startAccess: AccessState = { role: 'consumer', topic: '', topicPattern: 'PREFIXED', group: '', groupPattern: 'PREFIXED' }
const accessReady = (a: AccessState) => a.topic.trim() !== '' && (a.role === 'producer' || a.group.trim() !== '')
const accessParams = (a: AccessState) => ({
  role: a.role,
  topic: a.topic.trim(),
  topic_pattern: a.topicPattern,
  ...(a.role === 'producer' ? {} : { group: a.group.trim(), group_pattern: a.groupPattern }),
})

function CreateUser({ ep, onDone, onCancel }: { ep: KafkaEndpoint; onDone: (m?: string) => void; onCancel: () => void }) {
  const change = useKafkaChange(ep.id)
  const [name, setName] = useState('')
  const [mechanism, setMechanism] = useState('SCRAM-SHA-256')
  const [withAccess, setWithAccess] = useState(true)
  const [access, setAccess] = useState(startAccess)
  const [created, setCreated] = useState<{ password: string; message: string }>()
  const ready = name.trim() !== '' && (!withAccess || accessReady(access))
  if (created) return <PasswordOnce user={name.trim()} password={created.password} onDone={() => onDone(created.message)} />
  return (
    <Card className="space-y-4">
      <CardTitle>Create a user</CardTitle>
      <div className="grid gap-3 sm:grid-cols-2">
        <Field id="kfu-name" label="User name (letters, digits, . _ @ = -)">
          <Input id="kfu-name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />
        </Field>
        <Field id="kfu-mech" label="Login mechanism">
          <select id="kfu-mech" className={select} value={mechanism} onChange={(e) => setMechanism(e.target.value)}>
            <option value="SCRAM-SHA-256">SCRAM-SHA-256</option>
            <option value="SCRAM-SHA-512">SCRAM-SHA-512</option>
          </select>
        </Field>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={withAccess} onChange={(e) => setWithAccess(e.target.checked)} />
        Give it access now
      </label>
      {withAccess && <AccessFields prefix="kfu" v={access} set={setAccess} />}
      <div className="flex flex-wrap gap-2">
        <Button
          disabled={!ready || change.isPending}
          onClick={() =>
            change.mutate(
              { op: 'create_user', params: { name: name.trim(), mechanism, ...(withAccess ? { access: accessParams(access) } : {}) } },
              { onSuccess: (r) => r.password && setCreated({ password: r.password, message: r.message ?? '' }) },
            )
          }
        >
          Create user
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
      <p className="text-xs text-muted-foreground">
        DataCore generates the password and shows it once. It won&apos;t create a user that already exists, a superuser, or one of its own logins, and it
        removes a new user again if it turns out to have cluster-wide rights.
      </p>
    </Card>
  )
}

function GrantAccess({ ep, user, onDone, onCancel }: { ep: KafkaEndpoint; user: KafkaUser; onDone: (m?: string) => void; onCancel: () => void }) {
  const change = useKafkaChange(ep.id)
  const [access, setAccess] = useState(startAccess)
  return (
    <Card className="space-y-4">
      <CardTitle>Add access for {user.name}</CardTitle>
      <AccessFields prefix="kfg" v={access} set={setAccess} />
      <div className="flex flex-wrap gap-2">
        <Button
          disabled={!accessReady(access) || change.isPending}
          onClick={() => change.mutate({ op: 'grant_user_access', params: { name: user.name, access: accessParams(access) } }, { onSuccess: (r) => onDone(r.message) })}
        >
          Add access
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
      <p className="text-xs text-muted-foreground">To take single ACLs away, use the ACLs tab.</p>
    </Card>
  )
}

function DeleteUser({ ep, user, onDone, onCancel }: { ep: KafkaEndpoint; user: KafkaUser; onDone: (m?: string) => void; onCancel: () => void }) {
  const drop = useKafkaChange(ep.id)
  const [confirm, setConfirm] = useState('')
  return (
    <Card className="space-y-3">
      <CardTitle>Delete {user.name}</CardTitle>
      <p className="text-sm">
        The login is removed together with its {user.acls.length} ACL(s). Clients using it fail at their next login. Topics and data aren&apos;t touched.
      </p>
      <Field id="kfu-confirm" label={`Type ${user.name} to confirm`}>
        <Input id="kfu-confirm" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" />
      </Field>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="danger"
          disabled={confirm !== user.name || drop.isPending}
          onClick={() => drop.mutate({ op: 'delete_user', params: { name: user.name, confirm } }, { onSuccess: (r) => onDone(r.message) })}
        >
          <Trash2 className="size-4" aria-hidden />
          Delete user
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {drop.isError && <ErrorText>{errorText(drop.error)}</ErrorText>}
    </Card>
  )
}

function NewPassword({ ep, user }: { ep: KafkaEndpoint; user: KafkaUser }) {
  const change = useKafkaChange(ep.id)
  const [rotated, setRotated] = useState<string>()
  return (
    <>
      <Button
        variant="secondary"
        className={small}
        disabled={change.isPending}
        onClick={() =>
          window.confirm(`Generate a new password for ${user.name}? Clients using the current one fail at their next login.`) &&
          change.mutate({ op: 'rotate_user_password', params: { name: user.name } }, { onSuccess: (r) => r.password && setRotated(r.password) })
        }
      >
        <KeyRound className="size-3.5" aria-hidden />
        New password
      </Button>
      {rotated && (
        <div className="basis-full text-left">
          <PasswordOnce user={user.name} password={rotated} onDone={() => setRotated(undefined)} />
        </div>
      )}
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </>
  )
}

type Action = { kind: 'create' } | { kind: 'grant' | 'delete'; user: string }

export function KafkaUsersTab({ ep }: { ep: KafkaEndpoint }) {
  const canManage = ep.permissions.includes('kafka.acl.manage')
  const query = useKafka<UsersData>(ep.id, 'users')
  const data = query.data
  const mayChange = canManage && !ep.changes_blocked && Boolean(data?.superusers_known)
  const users = data?.rows ?? []
  const [action, setAction] = useState<Action>()
  const [done, setDone] = useState<string>()
  const formRef = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (action) formRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }, [action])
  const target = action && action.kind !== 'create' ? users.find((u) => u.name === action.user) : undefined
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
      {canManage && !ep.changes_blocked && data && !data.superusers_known && (
        <p role="note" className="rounded-md border border-warning/50 bg-warning/10 p-3 text-sm">
          Apache Kafka doesn&apos;t say which users are superusers, so DataCore won&apos;t change users here until an Admin lists them in this
          endpoint&apos;s settings (Environments → endpoint → Superusers). An empty list means there are none.
        </p>
      )}
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>Users</CardTitle>
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="secondary" onClick={() => void query.refetch()} disabled={query.isFetching}>
              <RefreshCw className="size-4" aria-hidden />
              Refresh
            </Button>
            {mayChange && (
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
        {query.isPending && <p className="text-sm text-muted-foreground">Reading users…</p>}
        {query.isError && <ErrorText>{errorText(query.error)}</ErrorText>}
        {data && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3">User</th>
                  <th className="py-1 pr-3">Login</th>
                  <th className="py-1 pr-3">Access (ACLs)</th>
                  <th className="py-1" />
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <tr key={u.name} className="border-t border-border align-top">
                    <td className="py-2 pr-3 font-mono">{u.name}</td>
                    <td className="py-2 pr-3">
                      {u.login ? (
                        <Badge variant="ok">{u.mechanisms.length ? u.mechanisms.join(', ') : 'SCRAM'}</Badge>
                      ) : (
                        <Badge variant="muted" title="ACLs exist for this name, but it has no SCRAM login (it may log in another way).">
                          no SCRAM login
                        </Badge>
                      )}
                    </td>
                    <td className="py-2 pr-3">
                      {u.acls.length ? (
                        <span className="font-mono text-xs">{u.acls.map(aclText).join(' · ')}</span>
                      ) : (
                        <span className="text-muted-foreground">{u.protected === 'a superuser' ? 'everything (superuser)' : 'none'}</span>
                      )}
                    </td>
                    <td className="py-2 text-right">
                      {u.protected ? (
                        <span className="text-xs text-muted-foreground">Protected: {u.protected}</span>
                      ) : (
                        mayChange &&
                        u.login && (
                          <span className="inline-flex flex-wrap justify-end gap-1">
                            <Button variant="secondary" className={small} onClick={() => open({ kind: 'grant', user: u.name })}>
                              <Plus className="size-3.5" aria-hidden />
                              Add access
                            </Button>
                            <NewPassword ep={ep} user={u} />
                            <Button variant="danger" className={small} onClick={() => open({ kind: 'delete', user: u.name })}>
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
            {users.length === 0 && <p className="py-2 text-sm text-muted-foreground">No users yet.</p>}
            {data.truncated && <p className="py-2 text-xs text-muted-foreground">Only the first users are shown.</p>}
            {!data.acls_enabled && <p className="py-2 text-xs text-muted-foreground">ACLs aren&apos;t enabled on this cluster, so every login can do everything.</p>}
          </div>
        )}
        <p className="text-xs text-muted-foreground">Passwords are never shown again after they are created.</p>
      </Card>
      <div ref={formRef} className="scroll-mt-4 space-y-4">
        {action?.kind === 'create' && <CreateUser ep={ep} onDone={close} onCancel={() => close()} />}
        {action?.kind === 'grant' && target && <GrantAccess key={target.name} ep={ep} user={target} onDone={close} onCancel={() => close()} />}
        {action?.kind === 'delete' && target && <DeleteUser key={target.name} ep={ep} user={target} onDone={close} onCancel={() => close()} />}
      </div>
    </div>
  )
}
