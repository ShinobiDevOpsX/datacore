import { type FormEvent, useState } from 'react'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type ChangeResult, type Row, useEngineChange } from '@/features/postgres/api'
import { DataTable } from '@/features/postgres/DataTable'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const small = 'px-2 py-1 text-xs'

/** Settings DataCore may write (the backend enforces the same list). */
const TOPIC_SETTINGS = [
  ['retention.ms', 'Retention time (ms, -1 = unlimited)'],
  ['retention.bytes', 'Retention size per partition (bytes, -1 = unlimited)'],
  ['cleanup.policy', 'Cleanup policy (delete, compact, compact,delete)'],
  ['min.insync.replicas', 'Min in-sync replicas'],
  ['max.message.bytes', 'Max message size (bytes)'],
  ['segment.ms', 'Segment time (ms, at least 60000)'],
  ['compression.type', 'Compression (producer, uncompressed, gzip, snappy, lz4, zstd)'],
] as const

interface Plan extends ChangeResult {
  changes?: Row[]
  deletes_data?: boolean
  partitions?: number
  messages?: number
  active_groups?: string[]
  groups_with_offsets?: string[] | null
  can_delete?: boolean
  offsets?: Row[]
}

const useKafkaChange = (endpointId: string) => useEngineChange<Plan>('kafka', endpointId)

function Result({ change }: { change: ReturnType<typeof useKafkaChange> }) {
  if (change.isError) return <ErrorText>{errorText(change.error)}</ErrorText>
  if (change.isSuccess && !change.variables.op.endsWith('_preview')) return <p className="text-sm">{change.data.message}</p>
  return null
}

const n = (v: unknown) => (typeof v === 'number' ? v.toLocaleString() : v == null ? '—' : String(v))

// ------------------------------------------------------------------ topics

export function NewTopic({ endpointId, onCreated }: { endpointId: string; onCreated: (topic: string) => void }) {
  const change = useKafkaChange(endpointId)
  const [topic, setTopic] = useState('')
  const [partitions, setPartitions] = useState('3')
  const [rf, setRf] = useState('1')
  const [retention, setRetention] = useState('')
  const [cleanup, setCleanup] = useState('')

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    const configs: Record<string, string> = {}
    if (retention.trim()) configs['retention.ms'] = retention.trim()
    if (cleanup) configs['cleanup.policy'] = cleanup
    const name = topic.trim()
    change.mutate(
      { op: 'create_topic', params: { topic: name, partitions: Number(partitions), replication_factor: Number(rf), configs } },
      {
        onSuccess: () => {
          onCreated(name)
          setTopic('')
        },
      },
    )
  }

  return (
    <Card className="space-y-3">
      <CardTitle>New topic</CardTitle>
      <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[1fr_6rem_6rem] sm:items-end">
        <Field id="kt-name" label="Name">
          <Input id="kt-name" value={topic} onChange={(e) => setTopic(e.target.value)} placeholder="orders.v1" />
        </Field>
        <Field id="kt-parts" label="Partitions">
          <Input id="kt-parts" inputMode="numeric" value={partitions} onChange={(e) => setPartitions(e.target.value)} />
        </Field>
        <Field id="kt-rf" label="Replicas">
          <Input id="kt-rf" inputMode="numeric" value={rf} onChange={(e) => setRf(e.target.value)} />
        </Field>
        <Field id="kt-ret" label="Retention (ms, optional)">
          <Input id="kt-ret" inputMode="numeric" value={retention} onChange={(e) => setRetention(e.target.value)} placeholder="cluster default" />
        </Field>
        <Field id="kt-clean" label="Cleanup">
          <select id="kt-clean" className={select} value={cleanup} onChange={(e) => setCleanup(e.target.value)}>
            <option value="">Default</option>
            <option value="delete">delete</option>
            <option value="compact">compact</option>
            <option value="compact,delete">compact,delete</option>
          </select>
        </Field>
        <Button type="submit" disabled={!topic.trim() || change.isPending}>
          Create
        </Button>
      </form>
      <Result change={change} />
    </Card>
  )
}

/** Change settings with a preview: data-losing changes need an explicit confirmation. */
function TopicSettings({ endpointId, topic, current }: { endpointId: string; topic: string; current: Record<string, string> }) {
  const change = useKafkaChange(endpointId)
  const [values, setValues] = useState<Record<string, string>>({})
  const [confirm, setConfirm] = useState(false)
  const edited = Object.fromEntries(
    Object.entries(values).filter(([k, v]) => v.trim() !== '' && v.trim() !== (current[k] ?? '')),
  )
  const plan = change.data?.changes && change.variables?.op === 'topic_config_preview' ? change.data : undefined

  const preview = () => change.mutate({ op: 'topic_config_preview', params: { topic, configs: edited } })
  const apply = () =>
    change.mutate(
      { op: 'set_topic_config', params: { topic, configs: edited, confirm_data_loss: confirm } },
      {
        onSuccess: () => {
          setValues({})
          setConfirm(false)
        },
      },
    )

  return (
    <div className="space-y-2 rounded-md border border-border p-3">
      <div className="text-sm font-medium">Change settings</div>
      <div className="grid gap-2 sm:grid-cols-2">
        {TOPIC_SETTINGS.map(([key, label]) => (
          <Field key={key} id={`ks-${key}`} label={label}>
            <Input
              id={`ks-${key}`}
              className="font-mono text-xs"
              value={values[key] ?? ''}
              placeholder={current[key] ?? ''}
              onChange={(e) => {
                setValues({ ...values, [key]: e.target.value })
                change.reset()
              }}
            />
          </Field>
        ))}
      </div>
      {plan && (
        <div className="space-y-2">
          <DataTable
            rows={plan.changes}
            rowKey={(r) => String(r.name)}
            columns={[
              { key: 'name', label: 'Setting', className: 'font-mono text-xs' },
              { key: 'current', label: 'Now', className: 'font-mono text-xs', render: (r) => n(r.current) },
              { key: 'new', label: 'New', className: 'font-mono text-xs', render: (r) => n(r.new) },
              { key: 'deletes_data', label: 'Can delete data', render: (r) => (r.deletes_data ? <span className="text-destructive">yes</span> : 'no') },
            ]}
          />
          {plan.deletes_data && (
            <label className="flex items-start gap-2 text-sm text-destructive">
              <input type="checkbox" className="mt-1" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} />
              I understand that messages older or larger than the new limits are deleted and can&apos;t be recovered.
            </label>
          )}
        </div>
      )}
      <div className="flex gap-2">
        <Button type="button" variant="secondary" className={small} disabled={!Object.keys(edited).length || change.isPending} onClick={preview}>
          Preview
        </Button>
        <Button type="button" className={small} disabled={!plan || (plan.deletes_data && !confirm) || change.isPending} onClick={apply}>
          Apply
        </Button>
      </div>
      <Result change={change} />
    </div>
  )
}

function AddPartitions({ endpointId, topic, partitions }: { endpointId: string; topic: string; partitions: number }) {
  const change = useKafkaChange(endpointId)
  const [total, setTotal] = useState('')
  return (
    <div className="space-y-2 rounded-md border border-border p-3">
      <div className="text-sm font-medium">Add partitions</div>
      <p className="text-xs text-muted-foreground">
        Partitions can only be added, never removed. Messages with the same key may then go to a different partition, so
        per-key ordering isn&apos;t kept across the change.
      </p>
      <div className="flex items-end gap-2">
        <Field id="kp-total" label={`New total (now ${partitions})`}>
          <Input id="kp-total" inputMode="numeric" value={total} onChange={(e) => setTotal(e.target.value)} />
        </Field>
        <Button
          type="button"
          className={small}
          disabled={!(Number(total) > partitions) || change.isPending}
          onClick={() => change.mutate({ op: 'add_partitions', params: { topic, total: Number(total) } }, { onSuccess: () => setTotal('') })}
        >
          Add
        </Button>
      </div>
      <Result change={change} />
    </div>
  )
}

function DeleteTopic({ endpointId, topic, onDeleted }: { endpointId: string; topic: string; onDeleted: () => void }) {
  const change = useKafkaChange(endpointId)
  const [typed, setTyped] = useState('')
  const plan = change.variables?.op === 'delete_topic_preview' && change.isSuccess ? change.data : undefined
  return (
    <div className="space-y-2 rounded-md border border-destructive/40 p-3">
      <div className="text-sm font-medium text-destructive">Delete topic</div>
      {!plan ? (
        <Button type="button" variant="secondary" className={small} disabled={change.isPending} onClick={() => change.mutate({ op: 'delete_topic_preview', params: { topic } })}>
          Check what would be deleted
        </Button>
      ) : (
        <div className="space-y-2 text-sm">
          <p>
            {n(plan.partitions)} partition(s) and about {n(plan.messages)} message(s) would be deleted permanently.
            {plan.groups_with_offsets?.length ? ` Groups with saved offsets: ${plan.groups_with_offsets.join(', ')}.` : ''}
          </p>
          {plan.can_delete === false ? (
            <ErrorText>
              Consumer group(s) {plan.active_groups?.join(', ')} are reading this topic. Stop them before deleting it.
            </ErrorText>
          ) : (
            <div className="flex items-end gap-2">
              <Field id="kd-confirm" label={`Type ${topic} to confirm`}>
                <Input id="kd-confirm" className="font-mono text-xs" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
              </Field>
              <Button
                type="button"
                className={small}
                disabled={typed !== topic || change.isPending}
                onClick={() => change.mutate({ op: 'delete_topic', params: { topic, confirm_name: typed } }, { onSuccess: onDeleted })}
              >
                Delete permanently
              </Button>
            </div>
          )}
        </div>
      )}
      <Result change={change} />
    </div>
  )
}

export function TopicActions({
  endpointId,
  topic,
  partitions,
  current,
  onDeleted,
}: {
  endpointId: string
  topic: string
  partitions: number
  current: Record<string, string>
  onDeleted: () => void
}) {
  if (topic.startsWith('_')) return <p className="text-xs text-muted-foreground">Internal topics can&apos;t be changed in DataCore.</p>
  return (
    <div className="space-y-3">
      <TopicSettings endpointId={endpointId} topic={topic} current={current} />
      <AddPartitions endpointId={endpointId} topic={topic} partitions={partitions} />
      <DeleteTopic endpointId={endpointId} topic={topic} onDeleted={onDeleted} />
    </div>
  )
}

// ------------------------------------------------------------------ consumer groups

export function ResetOffsets({ endpointId, group, topics, active }: { endpointId: string; group: string; topics: string[]; active: boolean }) {
  const change = useKafkaChange(endpointId)
  const [topic, setTopic] = useState(topics[0] ?? '')
  const [to, setTo] = useState('earliest')
  const [when, setWhen] = useState('')
  const [offset, setOffset] = useState('')
  const plan = change.variables?.op === 'reset_offsets_preview' && change.isSuccess ? change.data : undefined

  const params = () => ({
    topic,
    group,
    to,
    ...(to === 'timestamp' ? { timestamp_ms: new Date(when).getTime() } : {}),
    ...(to === 'offset' ? { offset: Number(offset) } : {}),
  })
  const ready = topic && (to !== 'timestamp' || !Number.isNaN(new Date(when).getTime())) && (to !== 'offset' || offset.trim() !== '')

  if (active) {
    return <p className="text-xs text-muted-foreground">Offsets can be reset only while the group has no active members.</p>
  }
  return (
    <div className="space-y-2 rounded-md border border-border p-3">
      <div className="text-sm font-medium">Reset offsets</div>
      <div className="grid gap-2 sm:grid-cols-[1fr_9rem_1fr] sm:items-end">
        <Field id="ko-topic" label="Topic">
          <Input id="ko-topic" className="font-mono text-xs" list="ko-topics" value={topic} onChange={(e) => { setTopic(e.target.value); change.reset() }} />
          <datalist id="ko-topics">
            {topics.map((t) => (
              <option key={t} value={t} />
            ))}
          </datalist>
        </Field>
        <Field id="ko-to" label="To">
          <select id="ko-to" className={select} value={to} onChange={(e) => { setTo(e.target.value); change.reset() }}>
            <option value="earliest">Earliest</option>
            <option value="latest">Latest</option>
            <option value="timestamp">A time</option>
            <option value="offset">An offset</option>
          </select>
        </Field>
        {to === 'timestamp' && (
          <Field id="ko-when" label="Time (your local time)">
            <Input id="ko-when" type="datetime-local" value={when} onChange={(e) => { setWhen(e.target.value); change.reset() }} />
          </Field>
        )}
        {to === 'offset' && (
          <Field id="ko-offset" label="Offset (every partition)">
            <Input id="ko-offset" inputMode="numeric" value={offset} onChange={(e) => { setOffset(e.target.value); change.reset() }} />
          </Field>
        )}
      </div>
      {plan?.offsets && (
        <DataTable
          rows={plan.offsets}
          rowKey={(r) => String(r.partition)}
          columns={[
            { key: 'partition', label: 'Partition' },
            { key: 'current', label: 'Now', render: (r) => n(r.current) },
            { key: 'new', label: 'New', render: (r) => n(r.new) },
            { key: 'earliest_offset', label: 'Earliest', render: (r) => n(r.earliest_offset) },
            { key: 'latest_offset', label: 'Latest', render: (r) => n(r.latest_offset) },
          ]}
        />
      )}
      <div className="flex gap-2">
        <Button type="button" variant="secondary" className={small} disabled={!ready || change.isPending} onClick={() => change.mutate({ op: 'reset_offsets_preview', params: params() })}>
          Preview
        </Button>
        <Button type="button" className={small} disabled={!plan || change.isPending} onClick={() => change.mutate({ op: 'reset_offsets', params: params() })}>
          Reset
        </Button>
      </div>
      <Result change={change} />
    </div>
  )
}

// ------------------------------------------------------------------ ACLs

export function CreateAcl({ endpointId }: { endpointId: string }) {
  const change = useKafkaChange(endpointId)
  const [f, setF] = useState({ principal: 'User:', resource_type: 'TOPIC', resource_name: '', pattern_type: 'LITERAL', operation: 'READ', permission: 'ALLOW', host: '*' })
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value })

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    change.mutate({ op: 'create_acl', params: f }, { onSuccess: () => setF({ ...f, resource_name: '' }) })
  }

  return (
    <Card className="space-y-3">
      <CardTitle>New ACL</CardTitle>
      <p className="text-xs text-muted-foreground">
        For topics and consumer groups only. Cluster-wide ACLs, the All operation, wildcard names, internal topics (names starting with _) and prefixes shorter than 3 characters aren&apos;t offered.
      </p>
      <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-4 sm:items-end">
        <Field id="ka-principal" label="Principal">
          <Input id="ka-principal" className="font-mono text-xs" value={f.principal} onChange={set('principal')} />
        </Field>
        <Field id="ka-perm" label="Effect">
          <select id="ka-perm" className={select} value={f.permission} onChange={set('permission')}>
            <option value="ALLOW">Allow</option>
            <option value="DENY">Deny</option>
          </select>
        </Field>
        <Field id="ka-op" label="Operation">
          <select id="ka-op" className={select} value={f.operation} onChange={set('operation')}>
            {['READ', 'WRITE', 'DESCRIBE', 'DESCRIBE_CONFIGS', 'CREATE'].map((o) => (
              <option key={o} value={o}>
                {o}
              </option>
            ))}
          </select>
        </Field>
        <Field id="ka-type" label="Resource">
          <select id="ka-type" className={select} value={f.resource_type} onChange={set('resource_type')}>
            <option value="TOPIC">Topic</option>
            <option value="GROUP">Consumer group</option>
          </select>
        </Field>
        <Field id="ka-name" label="Name">
          <Input id="ka-name" className="font-mono text-xs" value={f.resource_name} onChange={set('resource_name')} />
        </Field>
        <Field id="ka-pattern" label="Match">
          <select id="ka-pattern" className={select} value={f.pattern_type} onChange={set('pattern_type')}>
            <option value="LITERAL">Exact name</option>
            <option value="PREFIXED">Names starting with</option>
          </select>
        </Field>
        <Field id="ka-host" label="Host">
          <Input id="ka-host" className="font-mono text-xs" value={f.host} onChange={set('host')} />
        </Field>
        <Button type="submit" disabled={!f.resource_name.trim() || f.principal.length < 6 || change.isPending}>
          Add ACL
        </Button>
      </form>
      <Result change={change} />
    </Card>
  )
}

export function DeleteAcl({ endpointId, acl }: { endpointId: string; acl: Row }) {
  const change = useKafkaChange(endpointId)
  const [sure, setSure] = useState(false)
  const params = {
    principal: acl.principal,
    resource_type: acl.resource_type,
    resource_name: acl.resource,
    pattern_type: acl.pattern,
    operation: acl.operation,
    permission: acl.permission,
    host: acl.host,
  }
  if (change.isSuccess) return <span className="text-xs">Removed</span>
  return (
    <span className="inline-flex items-center gap-1">
      {sure ? (
        <>
          <Button type="button" className={small} disabled={change.isPending} onClick={() => change.mutate({ op: 'delete_acl', params })}>
            Confirm
          </Button>
          <Button type="button" variant="secondary" className={small} onClick={() => setSure(false)}>
            Cancel
          </Button>
        </>
      ) : (
        <Button type="button" variant="secondary" className={small} onClick={() => setSure(true)}>
          Remove
        </Button>
      )}
      {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
    </span>
  )
}
