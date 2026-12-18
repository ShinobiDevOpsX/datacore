/** Simple Redis users (Phase 19a): the same pattern as the PostgreSQL and ClickHouse Users tabs.
 * An access level, which keys and which pub/sub channels; the server turns it into ACL rules
 * and always takes administrative and dangerous commands away. */
import { KeyRound, Pencil, Power, RefreshCw, Save, Trash2, UserPlus } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type Row, useEngineChange } from '@/features/postgres/api'
import { ChangesBlocked, PasswordOnce } from '@/features/postgres/Changes'
import { type RedisEndpoint, redisText, useRedis } from './api'

type Level = 'read_only' | 'read_write' | 'custom' | 'none' | 'admin'
type Scope = 'all' | 'prefixes' | 'patterns'
type Channels = 'none' | 'all' | 'prefixes'

interface Access {
  level: Level
  categories: string[]
  keys: string[]
  channels: string[]
  enabled: boolean
}
interface RedisUser {
  name: string
  protected: string | null
  needsSaferRules: boolean
  access: Access
}

// Must match LEVELS and CATEGORIES in backend/app/adapters/redis_admin.py.
const LEVELS: Record<'read_only' | 'read_write', string[]> = {
  read_only: ['read', 'connection'],
  read_write: ['read', 'write', 'transaction', 'connection'],
}
const CATEGORIES = ['read', 'write', 'keyspace', 'string', 'hash', 'list', 'set', 'sortedset', 'stream', 'bitmap', 'hyperloglog', 'geo', 'pubsub', 'transaction', 'connection', 'fast', 'slow']
const LEVEL_LABEL: Record<Level, string> = {
  read_only: 'Read-only',
  read_write: 'Read & write',
  custom: 'Custom',
  none: 'No access',
  admin: 'Administrator',
}
const LEVEL_HELP: Record<'read_only' | 'read_write' | 'custom', string> = {
  read_only: 'Read values and scan keys (GET, HGETALL, SCAN, …).',
  read_write: 'Read-only plus writing, deleting and expiring keys, and MULTI/EXEC.',
  custom: 'Pick the command categories yourself.',
}
const small = 'px-2 py-1 text-xs'
const words = (s: string) => s.split(/[\s,]+/).filter(Boolean)
const isPrefix = (p: string) => p.endsWith('*') && !/[*?[\]\\]/.test(p.slice(0, -1)) && p.length > 1

const useRedisChange = (endpointId: string) => useEngineChange('redis', endpointId)

function asUser(r: Row): RedisUser {
  const a = (r.access ?? {}) as Partial<Access>
  return {
    name: redisText(r.name),
    protected: r.protected ? String(r.protected) : null,
    needsSaferRules: Boolean(r.needs_safer_rules),
    access: {
      level: a.level ?? 'none',
      categories: a.categories ?? [],
      keys: a.keys ?? [],
      channels: a.channels ?? [],
      enabled: a.enabled ?? false,
    },
  }
}

function startScope(patterns: string[]): { scope: Scope; text: string } {
  if (patterns.length === 1 && patterns[0] === '*') return { scope: 'all', text: '' }
  if (patterns.length > 0 && patterns.every(isPrefix)) return { scope: 'prefixes', text: patterns.map((p) => p.slice(0, -1)).join(' ') }
  return { scope: 'patterns', text: patterns.join(' ') }
}

function patternsText(patterns: string[]) {
  if (patterns.length === 0) return <span className="text-muted-foreground">none</span>
  if (patterns.length === 1 && patterns[0] === '*') return 'All'
  return <span className="font-mono text-xs">{patterns.join(' ')}</span>
}

function AccessForm({ ep, user, onDone, onCancel }: { ep: RedisEndpoint; user?: RedisUser; onDone: (m?: string) => void; onCancel: () => void }) {
  const creating = !user
  const change = useRedisChange(ep.id)
  const a = user?.access
  const startLevel = a && (a.level === 'read_only' || a.level === 'read_write') ? a.level : creating ? 'read_only' : 'custom'
  const [name, setName] = useState('')
  const [level, setLevel] = useState<'read_only' | 'read_write' | 'custom'>(startLevel)
  const [cats, setCats] = useState<string[]>(a ? a.categories.filter((c) => c !== 'pubsub' && CATEGORIES.includes(c)) : [])
  const keys0 = startScope(a ? a.keys : ['*'])
  const [scope, setScope] = useState<Scope>(keys0.scope)
  const [keyText, setKeyText] = useState(keys0.text)
  const ch0 = a && a.channels.length ? startScope(a.channels) : { scope: 'none' as const, text: '' }
  const [channels, setChannels] = useState<Channels>(ch0.scope === 'patterns' ? 'prefixes' : ch0.scope)
  const [chText, setChText] = useState(ch0.scope === 'patterns' ? a?.channels.join(' ') ?? '' : ch0.text)
  const [created, setCreated] = useState<string>()

  const userName = creating ? name.trim() : user.name
  const keyPatterns = scope === 'all' ? ['*'] : scope === 'prefixes' ? words(keyText).map((p) => `${p}*`) : words(keyText)
  const chPatterns = channels === 'none' ? [] : channels === 'all' ? ['*'] : words(chText).map((p) => (p.includes('*') ? p : `${p}*`))
  const base = level === 'custom' ? cats : LEVELS[level]
  const categories = [...base.filter((c) => c !== 'pubsub'), ...(channels === 'none' ? [] : ['pubsub'])]
  const ready = Boolean(userName) && keyPatterns.length > 0 && (channels !== 'prefixes' || chPatterns.length > 0) && categories.length > 0

  function submit() {
    const params = { name: userName, categories, keys: keyPatterns, channels: chPatterns }
    if (creating) {
      change.mutate({ op: 'acl_create_user', params }, { onSuccess: (r) => (r.password ? setCreated(r.password) : onDone()) })
    } else if (window.confirm(`Replace the access of ${userName}?`)) {
      change.mutate({ op: 'acl_set_rules', params }, { onSuccess: () => onDone(`Access of ${userName} updated.`) })
    }
  }

  if (created) return <PasswordOnce user={userName} password={created} onDone={() => onDone(`User ${userName} created.`)} />

  return (
    <Card className="space-y-4">
      <CardTitle>{creating ? 'Create a user' : `Edit access of ${userName}`}</CardTitle>
      {creating && (
        <Field id="rdu-name" label="User name (lowercase, digits, _ or -)">
          <Input id="rdu-name" value={name} onChange={(e) => setName(e.target.value)} autoComplete="off" />
        </Field>
      )}
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Access</legend>
        {(['read_only', 'read_write', 'custom'] as const).map((l) => (
          <label key={l} className="flex items-start gap-2 text-sm">
            <input type="radio" name="rdu-level" className="mt-1" checked={level === l} onChange={() => setLevel(l)} />
            <span>
              <span className="font-medium">{LEVEL_LABEL[l]}</span>
              <span className="text-muted-foreground"> — {LEVEL_HELP[l]}</span>
            </span>
          </label>
        ))}
        {level === 'custom' && (
          <div className="flex flex-wrap gap-3 rounded-md border border-border p-3">
            {CATEGORIES.filter((c) => c !== 'pubsub').map((c) => (
              <label key={c} className="flex items-center gap-1.5 text-sm">
                <input type="checkbox" checked={cats.includes(c)} onChange={(e) => setCats(e.target.checked ? [...cats, c] : cats.filter((x) => x !== c))} />@{c}
              </label>
            ))}
          </div>
        )}
      </fieldset>
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Keys</legend>
        {(
          [
            ['all', 'All keys'],
            ['prefixes', 'Only keys starting with…'],
            ['patterns', 'Key patterns (advanced)'],
          ] as const
        ).map(([s, label]) => (
          <label key={s} className="flex items-center gap-2 text-sm">
            <input type="radio" name="rdu-scope" checked={scope === s} onChange={() => setScope(s)} />
            {label}
          </label>
        ))}
        {scope !== 'all' && (
          <Field id="rdu-keys" label={scope === 'prefixes' ? 'Prefixes (space-separated)' : 'Patterns (space-separated, glob style)'}>
            <Input id="rdu-keys" value={keyText} onChange={(e) => setKeyText(e.target.value)} placeholder={scope === 'prefixes' ? 'orders: cache:' : 'orders:* user:?:profile'} autoComplete="off" />
          </Field>
        )}
      </fieldset>
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Pub/sub channels</legend>
        {(
          [
            ['none', 'None'],
            ['all', 'All channels'],
            ['prefixes', 'Only channels starting with…'],
          ] as const
        ).map(([s, label]) => (
          <label key={s} className="flex items-center gap-2 text-sm">
            <input type="radio" name="rdu-channels" checked={channels === s} onChange={() => setChannels(s)} />
            {label}
          </label>
        ))}
        {channels === 'prefixes' && (
          <Field id="rdu-chan" label="Channel prefixes (space-separated)">
            <Input id="rdu-chan" value={chText} onChange={(e) => setChText(e.target.value)} placeholder="events." autoComplete="off" />
          </Field>
        )}
      </fieldset>
      <p className="text-xs text-muted-foreground">
        Rules sent to Redis: <code className="font-mono">{['-@all', ...categories.map((c) => `+@${c}`), '-@admin', '-@dangerous', ...keyPatterns.map((k) => `~${k}`), ...chPatterns.map((c) => `&${c}`)].join(' ')}</code>
      </p>
      <div className="flex flex-wrap gap-2">
        <Button disabled={!ready || change.isPending} onClick={submit}>
          {creating ? 'Create user' : 'Save access'}
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
      <p className="text-xs text-muted-foreground">
        DataCore generates the password, sends Redis only its SHA-256 hash and shows it once. Administrative and dangerous commands
        (CONFIG, ACL, FLUSHALL, KEYS and the like) are always taken away. Changes live in Redis&apos;s memory: use Save to ACL file
        on the Users tab so they survive a restart.
      </p>
    </Card>
  )
}

function DeleteUser({ ep, user, onDone, onCancel }: { ep: RedisEndpoint; user: RedisUser; onDone: () => void; onCancel: () => void }) {
  const drop = useRedisChange(ep.id)
  const [confirm, setConfirm] = useState('')
  return (
    <Card className="space-y-3">
      <CardTitle>Delete {user.name}</CardTitle>
      <p className="text-sm">The user is removed and its open connections are closed. Keys aren&apos;t touched.</p>
      <Field id="rdu-confirm" label={`Type ${user.name} to confirm`}>
        <Input id="rdu-confirm" value={confirm} onChange={(e) => setConfirm(e.target.value)} autoComplete="off" />
      </Field>
      <div className="flex flex-wrap gap-2">
        <Button
          variant="danger"
          disabled={confirm !== user.name || drop.isPending}
          onClick={() => drop.mutate({ op: 'acl_delete_user', params: { name: user.name, confirm } }, { onSuccess: onDone })}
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

function QuickActions({ ep, user, onDone }: { ep: RedisEndpoint; user: RedisUser; onDone: (m: string) => void }) {
  const change = useRedisChange(ep.id)
  const [rotated, setRotated] = useState<string>()
  const { name } = user
  const on = user.access.enabled
  return (
    <>
      <Button
        variant="secondary"
        className={small}
        disabled={change.isPending || (!on && user.needsSaferRules)}
        onClick={() =>
          window.confirm(on ? `Disable ${name}? Its open connections are closed.` : `Enable ${name}?`) &&
          change.mutate({ op: 'acl_set_enabled', params: { name, enabled: !on } }, { onSuccess: (r) => onDone(r.message) })
        }
      >
        <Power className="size-3.5" aria-hidden />
        {on ? 'Disable' : 'Enable'}
      </Button>
      <Button
        variant="secondary"
        className={small}
        disabled={change.isPending || user.needsSaferRules}
        onClick={() =>
          window.confirm(`Generate a new password for ${name}? The current one stops working for new connections.`) &&
          change.mutate(
            {
              op: 'acl_rotate_password',
              params: { name, disconnect: window.confirm(`Also close ${name}'s open connections now?\n\nOK: close them. Cancel: leave them open.`) },
            },
            {
              onSuccess: (r) => {
                if (r.password) setRotated(r.password)
                if (r.message) onDone(r.message)
              },
            },
          )
        }
      >
        <KeyRound className="size-3.5" aria-hidden />
        New password
      </Button>
      {rotated && (
        <div className="basis-full text-left">
          <PasswordOnce user={name} password={rotated} onDone={() => setRotated(undefined)} />
        </div>
      )}
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </>
  )
}

function SaveAcl({ ep, onDone }: { ep: RedisEndpoint; onDone: (m?: string) => void }) {
  const save = useRedisChange(ep.id)
  return (
    <span className="inline-flex flex-col items-end gap-1">
      <Button
        variant="secondary"
        disabled={save.isPending}
        title="Writes the users in Redis's memory to the server's ACL file (ACL SAVE), so changes survive a restart."
        onClick={() =>
          window.confirm("Save all users to the server's ACL file? The file's current contents are replaced by the users Redis has in memory.") &&
          save.mutate({ op: 'acl_save', params: {} }, { onSuccess: (r) => onDone(r.message) })
        }
      >
        <Save className="size-4" aria-hidden />
        Save to ACL file
      </Button>
      {save.isError && <ErrorText>{errorText(save.error)}</ErrorText>}
    </span>
  )
}

type Action = { kind: 'create' } | { kind: 'edit' | 'delete'; user: string }

export function UsersTab({ ep }: { ep: RedisEndpoint }) {
  const canManage = ep.permissions.includes('redis.acl.manage')
  const mayChange = canManage && !ep.changes_blocked
  const query = useRedis(ep.id, 'acl_users')
  const users = (query.data?.rows ?? []).map(asUser)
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
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>Users</CardTitle>
          <div className="flex flex-wrap items-center gap-3">
            <Button variant="secondary" onClick={() => void query.refetch()} disabled={query.isFetching}>
              <RefreshCw className="size-4" aria-hidden />
              Refresh
            </Button>
            {mayChange && query.data && <SaveAcl ep={ep} onDone={close} />}
            {mayChange && query.data && (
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
        {query.data && (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3">User</th>
                  <th className="py-1 pr-3">Login</th>
                  <th className="py-1 pr-3">Access</th>
                  <th className="py-1 pr-3">Keys</th>
                  <th className="py-1 pr-3">Pub/sub</th>
                  <th className="py-1" />
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <tr key={u.name} className="border-t border-border align-top">
                    <td className="py-2 pr-3 font-mono">{u.name}</td>
                    <td className="py-2 pr-3">
                      <Badge variant={u.access.enabled ? 'ok' : 'muted'}>{u.access.enabled ? 'enabled' : 'disabled'}</Badge>
                    </td>
                    <td className="py-2 pr-3">
                      {LEVEL_LABEL[u.access.level]}
                      {u.access.level === 'custom' && u.access.categories.length > 0 && (
                        <span className="block font-mono text-xs text-muted-foreground">{u.access.categories.map((c) => `@${c}`).join(' ')}</span>
                      )}
                    </td>
                    <td className="py-2 pr-3">{patternsText(u.access.keys)}</td>
                    <td className="py-2 pr-3">{patternsText(u.access.channels)}</td>
                    <td className="py-2 text-right">
                      {u.protected ? (
                        <span className="text-xs text-muted-foreground">Protected: {u.protected}</span>
                      ) : (
                        mayChange && (
                          <span className="inline-flex flex-wrap justify-end gap-1">
                            {u.needsSaferRules && (
                              <span
                                className="basis-full text-xs text-warning"
                                title="Made before DataCore removed administrative and dangerous commands from categories."
                              >
                                Save its access again to remove admin commands
                              </span>
                            )}
                            <Button variant="secondary" className={small} onClick={() => open({ kind: 'edit', user: u.name })}>
                              <Pencil className="size-3.5" aria-hidden />
                              Edit access
                            </Button>
                            <QuickActions ep={ep} user={u} onDone={(m) => close(m)} />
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
            {users.length === 0 && <p className="py-2 text-sm text-muted-foreground">No users visible to DataCore&apos;s login.</p>}
            {query.data.truncated && <p className="py-2 text-xs text-muted-foreground">Only the first users are shown.</p>}
          </div>
        )}
        <p className="text-xs text-muted-foreground">Password hashes are never shown.</p>
      </Card>
      <div ref={formRef} className="scroll-mt-4 space-y-4">
        {action?.kind === 'create' && <AccessForm ep={ep} onDone={close} onCancel={() => close()} />}
        {action?.kind === 'edit' && target && <AccessForm key={target.name} ep={ep} user={target} onDone={close} onCancel={() => close()} />}
        {action?.kind === 'delete' && target && (
          <DeleteUser key={target.name} ep={ep} user={target} onDone={() => close(`User ${target.name} deleted.`)} onCancel={() => close()} />
        )}
      </div>
    </div>
  )
}
