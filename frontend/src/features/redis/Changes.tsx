import { type FormEvent, useState } from 'react'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type Row, useEngineChange } from '@/features/postgres/api'
import { isHex, keyParam, redisText } from '@/features/redis/api'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const area = 'w-full rounded-md border border-border bg-card px-3 py-2 font-mono text-xs'
const small = 'px-2 py-1 text-xs'

/** `field=value` lines to an object (stream entries). */
const pairs = (s: string) =>
  Object.fromEntries(
    s
      .split('\n')
      .map((l) => l.trim())
      .filter(Boolean)
      .map((l) => {
        const i = l.indexOf('=')
        return i < 0 ? [l, ''] : [l.slice(0, i).trim(), l.slice(i + 1)]
      }),
  )

const useRedisChange = (endpointId: string) => useEngineChange('redis', endpointId)

function Result({ change }: { change: ReturnType<typeof useRedisChange> }) {
  if (change.isError) return <ErrorText>{errorText(change.error)}</ErrorText>
  if (change.isSuccess) return <p className="text-sm">{change.data.message}</p>
  return null
}

// ------------------------------------------------------------------ keys

export function NewKey({ endpointId, db, onCreated }: { endpointId: string; db: string; onCreated: (key: string) => void }) {
  const change = useRedisChange(endpointId)
  const [type, setType] = useState('string')
  const [key, setKey] = useState('')
  const [field, setField] = useState('')
  const [value, setValue] = useState('')
  const [score, setScore] = useState('0')
  const [ttl, setTtl] = useState('')

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    const k = key
    const content =
      type === 'stream'
        ? { fields: pairs(value) }
        : type === 'set'
          ? { field }
          : type === 'zset'
            ? { field, score: Number(score) }
            : type === 'hash'
              ? { field, value }
              : { value }
    change.mutate(
      { op: 'create_key', params: { db: Number(db), key: k, type, ...content, ...(ttl ? { ttl_seconds: Number(ttl) } : {}) } },
      {
        onSuccess: () => {
          onCreated(k)
          setKey('')
          setValue('')
          setField('')
        },
      },
    )
  }

  return (
    <Card className="space-y-3">
      <CardTitle>New key in db{db}</CardTitle>
      <form onSubmit={onSubmit} className="space-y-3">
        <div className="grid gap-3 sm:grid-cols-[8rem_1fr_8rem]">
          <Field id="rd-new-type" label="Type">
            <select id="rd-new-type" className={select} value={type} onChange={(e) => setType(e.target.value)}>
              {['string', 'hash', 'list', 'set', 'zset', 'stream'].map((t) => (
                <option key={t}>{t}</option>
              ))}
            </select>
          </Field>
          <Field id="rd-new-key" label="Key">
            <Input id="rd-new-key" value={key} onChange={(e) => setKey(e.target.value)} autoComplete="off" />
          </Field>
          <Field id="rd-new-ttl" label="TTL (seconds)">
            <Input id="rd-new-ttl" inputMode="numeric" value={ttl} onChange={(e) => setTtl(e.target.value)} placeholder="none" />
          </Field>
        </div>
        {['hash', 'set', 'zset'].includes(type) && (
          <div className="grid gap-3 sm:grid-cols-[1fr_8rem]">
            <Field id="rd-new-field" label={type === 'hash' ? 'Field' : 'Member'}>
              <Input id="rd-new-field" value={field} onChange={(e) => setField(e.target.value)} />
            </Field>
            {type === 'zset' && (
              <Field id="rd-new-score" label="Score">
                <Input id="rd-new-score" inputMode="decimal" value={score} onChange={(e) => setScore(e.target.value)} />
              </Field>
            )}
          </div>
        )}
        {!['set', 'zset'].includes(type) && (
          <Field id="rd-new-value" label={type === 'stream' ? 'Entry (one field=value per line)' : type === 'list' ? 'First item' : 'Value'}>
            <textarea id="rd-new-value" className={area} rows={3} value={value} onChange={(e) => setValue(e.target.value)} />
          </Field>
        )}
        <Button type="submit" disabled={!key || change.isPending}>
          Create
        </Button>
      </form>
      <p className="text-xs text-muted-foreground">Created only if the key doesn&apos;t exist; nothing is overwritten.</p>
      <Result change={change} />
    </Card>
  )
}

/** Rename, TTL and delete for one key. */
export function KeyActions({
  endpointId,
  db,
  k,
  onGone,
}: {
  endpointId: string
  db: string
  k: unknown
  onGone: (renamedTo?: string) => void
}) {
  const change = useRedisChange(endpointId)
  const [ttl, setTtl] = useState('')
  const [rename, setRename] = useState('')
  const base = { db: Number(db), ...keyParam(k) }
  const name = redisText(k)

  return (
    <div className="space-y-2 rounded-md border border-border p-3">
      <div className="flex flex-wrap items-end gap-2">
        <Field id="rd-ttl" label="TTL (seconds)">
          <Input id="rd-ttl" inputMode="numeric" value={ttl} onChange={(e) => setTtl(e.target.value)} className="w-32" />
        </Field>
        <Button
          variant="secondary"
          className={small}
          disabled={!Number(ttl) || change.isPending}
          onClick={() => window.confirm(`The key is deleted in ${ttl} s. Set this TTL?`) && change.mutate({ op: 'set_key_ttl', params: { ...base, seconds: Number(ttl) } })}
        >
          Set TTL
        </Button>
        <Button variant="secondary" className={small} disabled={change.isPending} onClick={() => change.mutate({ op: 'set_key_ttl', params: base })}>
          Remove TTL
        </Button>
        <Field id="rd-rename" label="Rename to">
          <Input id="rd-rename" value={rename} onChange={(e) => setRename(e.target.value)} autoComplete="off" />
        </Field>
        <Button
          variant="secondary"
          className={small}
          disabled={!rename || change.isPending}
          onClick={() => change.mutate({ op: 'rename_key', params: { ...base, new_key: rename } }, { onSuccess: () => onGone(rename) })}
        >
          Rename
        </Button>
        <Button
          variant="danger"
          className={small}
          disabled={change.isPending}
          onClick={() => {
            if (window.prompt(`Delete this key? This can't be undone. Type the key name to confirm:\n${name}`) === name)
              change.mutate({ op: 'delete_key', params: base }, { onSuccess: () => onGone() })
          }}
        >
          Delete key
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">Renaming never overwrites an existing key.</p>
      <Result change={change} />
    </div>
  )
}

/** Edit form for a key's contents, by type. */
export function ValueEditor({
  endpointId,
  db,
  k,
  type,
  current,
}: {
  endpointId: string
  db: string
  k: unknown
  type: string
  current?: unknown
}) {
  const change = useRedisChange(endpointId)
  const [a, setA] = useState(type === 'string' && typeof current === 'string' ? current : '')
  const [b, setB] = useState('')
  const [end, setEnd] = useState('tail')
  const base = { db: Number(db), ...keyParam(k) }
  const run = (op: string, params: Record<string, unknown>, after?: () => void) =>
    change.mutate({ op, params: { ...base, ...params } }, { onSuccess: after })
  const clear = () => {
    setA('')
    setB('')
  }

  if (type === 'string') {
    if (isHex(current)) return <p className="text-xs text-muted-foreground">Binary values can&apos;t be edited here.</p>
    return (
      <div className="space-y-2">
        <textarea className={area} rows={5} value={a} onChange={(e) => setA(e.target.value)} aria-label="New value" />
        <Button disabled={change.isPending} onClick={() => run('set_string', { value: a })}>
          Save value
        </Button>
        <p className="text-xs text-muted-foreground">The TTL is kept.</p>
        <Result change={change} />
      </div>
    )
  }
  const label = { hash: ['Field', 'Value'], list: ['Value', 'Index (to replace)'], set: ['Member'], zset: ['Member', 'Score'], stream: ['Entry (field=value per line)'] }[type] ?? []
  return (
    <div className="space-y-2 rounded-md border border-border p-3">
      <div className="text-sm font-medium">Edit</div>
      <div className="grid gap-2 sm:grid-cols-2">
        {type === 'stream' ? (
          <textarea className={area} rows={3} value={a} onChange={(e) => setA(e.target.value)} aria-label={label[0]} />
        ) : (
          <Input value={a} onChange={(e) => setA(e.target.value)} placeholder={label[0]} aria-label={label[0]} />
        )}
        {label[1] && <Input value={b} onChange={(e) => setB(e.target.value)} placeholder={label[1]} aria-label={label[1]} />}
      </div>
      <div className="flex flex-wrap gap-2">
        {type === 'hash' && (
          <Button className={small} disabled={!a || change.isPending} onClick={() => run('hash_set', { field: a, value: b }, clear)}>
            Set field
          </Button>
        )}
        {type === 'list' && (
          <>
            <select className={`${select} w-auto`} value={end} onChange={(e) => setEnd(e.target.value)} aria-label="End">
              <option value="tail">at the end</option>
              <option value="head">at the start</option>
            </select>
            <Button className={small} disabled={change.isPending} onClick={() => run('list_push', { value: a, end }, clear)}>
              Add item
            </Button>
            <Button className={small} variant="secondary" disabled={b === '' || change.isPending} onClick={() => run('list_set', { index: Number(b), value: a }, clear)}>
              Replace item at index
            </Button>
            <Button
              className={small}
              variant="danger"
              disabled={change.isPending}
              onClick={() => window.confirm(`Remove the first item equal to this value?`) && run('list_remove', { value: a }, clear)}
            >
              Remove item with this value
            </Button>
          </>
        )}
        {type === 'set' && (
          <Button className={small} disabled={!a || change.isPending} onClick={() => run('set_add', { member: a }, clear)}>
            Add member
          </Button>
        )}
        {type === 'zset' && (
          <Button className={small} disabled={!a || b === '' || change.isPending} onClick={() => run('zset_add', { member: a, score: Number(b) }, clear)}>
            Add or update member
          </Button>
        )}
        {type === 'stream' && (
          <Button className={small} disabled={!a.trim() || change.isPending} onClick={() => run('stream_add', { fields: pairs(a) }, clear)}>
            Add entry
          </Button>
        )}
      </div>
      <Result change={change} />
    </div>
  )
}

/** Remove one hash field, set/zset member or stream entry, from its row. */
export function RemoveItem({ endpointId, db, k, type, row }: { endpointId: string; db: string; k: unknown; type: string; row: Row }) {
  const change = useRedisChange(endpointId)
  const item = type === 'hash' ? row.field : type === 'stream' ? row.id : row.member
  if (isHex(item) || item == null) return null
  const op = { hash: 'hash_delete', set: 'set_remove', zset: 'zset_remove', stream: 'stream_delete' }[type]
  const name = { hash: 'field', set: 'member', zset: 'member', stream: 'id' }[type]
  if (!op || !name) return null
  if (change.isSuccess) return <span className="text-xs">removed</span>
  return (
    <span>
      <Button
        variant="danger"
        className={small}
        disabled={change.isPending}
        onClick={() =>
          window.confirm(`Remove ${String(item)}?`) &&
          change.mutate({ op, params: { db: Number(db), ...keyParam(k), [name]: String(item) } })
        }
      >
        Remove
      </Button>
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </span>
  )
}

// ------------------------------------------------------------------ clients

export function KillClient({ endpointId, clientId }: { endpointId: string; clientId: string }) {
  const change = useRedisChange(endpointId)
  if (change.isSuccess) return <span className="text-xs">Disconnected</span>
  return (
    <span>
      <Button
        variant="danger"
        className={small}
        disabled={change.isPending}
        onClick={() =>
          window.confirm(`Disconnect client ${clientId}? Its current command is aborted.`) &&
          change.mutate({ op: 'client_kill', params: { client_id: Number(clientId) } })
        }
      >
        Disconnect
      </Button>
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </span>
  )
}
