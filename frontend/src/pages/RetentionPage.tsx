import { AlertTriangle } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { formatBytes } from '@/features/postgres/api'
import { PoliciesCard, PolicyForm } from '@/features/retention/Policies'
import { RedisExpiry } from '@/features/retention/RedisExpiry'
import {
  type ChTable,
  type ChangeResult,
  type PgTable,
  type Preview,
  type RetentionEndpoint,
  type TableRef,
  useApply,
  useCreatePartitions,
  useKafkaRetention,
  usePreview,
  useRetentionEndpoints,
  useTables,
  useUpcoming,
} from '@/features/retention/api'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const ENGINE: Record<RetentionEndpoint['engine'], string> = {
  postgresql: 'PostgreSQL',
  clickhouse: 'ClickHouse',
  kafka: 'Kafka',
  redpanda: 'Redpanda',
  redis: 'Redis',
}
const today = () => new Date().toISOString().slice(0, 10)

function changeBlock(ep: RetentionEndpoint): string | null {
  if (!ep.can_manage) return 'You can view retention here but not change it.'
  if (!ep.has_manage_login) return 'This endpoint has no management login, which changes need.'
  return null
}

function Results({ r }: { r: ChangeResult }) {
  return (
    <div className="space-y-1 rounded-md border border-border p-2 text-xs">
      <p className={r.error ? 'text-destructive' : 'text-emerald-600 dark:text-emerald-400'}>
        {r.done} of {r.results.length} done{r.error ? ` · ${r.error}` : ''}
      </p>
      <ul className="text-muted-foreground">
        {r.results.map((x) => (
          <li key={x.name}>
            <span className="font-mono">{x.name}</span>: {x.status}
            {x.error ? ` (${x.error})` : ''}
          </li>
        ))}
      </ul>
    </div>
  )
}

// ---------------------------------------------------------------- partitions

function PartitionPanel({ ep, refTable, onChanged }: { ep: RetentionEndpoint; refTable: TableRef; onChanged: () => void }) {
  const [cutoff, setCutoff] = useState('')
  const [picked, setPicked] = useState<string[]>([])
  const [action, setAction] = useState<'archive' | 'drop'>('archive')
  const [confirm, setConfirm] = useState('')
  const preview = usePreview(ep.id)
  const apply = useApply(ep.id)
  const blocked = changeBlock(ep)
  const p: Preview | undefined = preview.data
  const load = (c: string) =>
    preview.mutate(
      { ...refTable, cutoff: c || null },
      {
        onSuccess: (d) => {
          setPicked(d.partitions.filter((x) => x.eligible).map((x) => x.name).slice(0, d.max_partitions))
          setConfirm('')
        },
      },
    )
  const chosen = (p?.partitions ?? []).filter((x) => picked.includes(x.name))
  const phrase = p ? (action === 'drop' ? p.confirm_drop : p.confirm) : ''
  const label = refTable.schema_name ? `${refTable.schema_name}.${refTable.table}` : refTable.table
  return (
    <Card className="space-y-3">
      <CardTitle>Partitions of {label}</CardTitle>
      <p className="text-sm text-muted-foreground">
        Choose a cutoff to see which partitions hold only older data. Archiving detaches them (the data stays on the server as its own table);
        dropping deletes them. The default partition and the newest partition are never touched.
      </p>
      <div className="flex flex-wrap items-end gap-2">
        <Field id="cutoff" label="Cutoff (older than)">
          <Input id="cutoff" type="date" max={today()} value={cutoff} onChange={(e) => setCutoff(e.target.value)} className="w-44" />
        </Field>
        <Button variant="secondary" disabled={preview.isPending} onClick={() => load(cutoff)}>
          {preview.isPending ? 'Loading…' : cutoff ? 'Preview' : 'Show partitions'}
        </Button>
      </div>
      {preview.isError && <ErrorText>{errorText(preview.error)}</ErrorText>}
      {p && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[40rem] text-sm">
            <thead>
              <tr className="text-left text-xs text-muted-foreground">
                <th className="py-1 pr-2" />
                <th className="py-1 pr-3">Partition</th>
                <th className="py-1 pr-3">Data from</th>
                <th className="py-1 pr-3">Until</th>
                <th className="py-1 pr-3">Rows</th>
                <th className="py-1 pr-3">Size</th>
                <th className="py-1">Note</th>
              </tr>
            </thead>
            <tbody>
              {p.partitions.map((x) => (
                <tr key={x.name} className="border-t border-border align-top">
                  <td className="py-1.5 pr-2">
                    <input
                      type="checkbox"
                      aria-label={`Select ${x.name}`}
                      disabled={!x.eligible || !!blocked}
                      checked={picked.includes(x.name)}
                      onChange={(e) => setPicked(e.target.checked ? [...picked, x.name] : picked.filter((n) => n !== x.name))}
                    />
                  </td>
                  <td className="py-1.5 pr-3 font-mono text-xs">
                    {x.name}
                    {x.partition && x.partition !== x.name ? <span className="text-muted-foreground"> ({x.partition})</span> : null}
                  </td>
                  <td className="py-1.5 pr-3 text-xs">{x.is_default ? 'default' : (x.from ?? '—')}</td>
                  <td className="py-1.5 pr-3 text-xs">{x.to ?? '—'}</td>
                  <td className="py-1.5 pr-3 text-xs">{x.rows.toLocaleString()}</td>
                  <td className="py-1.5 pr-3 text-xs">{formatBytes(x.bytes)}</td>
                  <td className="py-1.5 text-xs text-muted-foreground">{x.eligible ? 'older than the cutoff' : x.reason}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {p && cutoff && !blocked && (
        <div className="space-y-2 border-t border-border pt-3">
          <p className="text-sm">
            Selected: {chosen.length} partition{chosen.length === 1 ? '' : 's'} · {chosen.reduce((a, x) => a + x.rows, 0).toLocaleString()} rows ·{' '}
            {formatBytes(chosen.reduce((a, x) => a + x.bytes, 0))}
            {chosen.length > p.max_partitions && <span className="text-destructive"> · at most {p.max_partitions} at a time</span>}
          </p>
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <label className="inline-flex items-center gap-1">
              <input type="radio" name="action" checked={action === 'archive'} onChange={() => setAction('archive')} /> Archive (detach)
            </label>
            <label className="inline-flex items-center gap-1">
              <input type="radio" name="action" checked={action === 'drop'} onChange={() => setAction('drop')} /> Drop (delete the data)
            </label>
          </div>
          {action === 'drop' && (
            <p className="inline-flex items-center gap-1 text-sm text-destructive">
              <AlertTriangle className="size-4" aria-hidden /> Dropped partitions can't be recovered from DataCore.
            </p>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Input aria-label="Confirmation" className="max-w-64" placeholder={`Type ${phrase} to confirm`} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
            <Button
              variant={action === 'drop' ? 'danger' : 'primary'}
              disabled={apply.isPending || chosen.length === 0 || chosen.length > p.max_partitions || confirm.trim() !== phrase}
              onClick={() =>
                apply.mutate(
                  { ...refTable, cutoff, action, partitions: chosen.map((x) => x.name), confirm: confirm.trim() },
                  {
                    onSuccess: () => {
                      load(cutoff)
                      onChanged()
                    },
                  },
                )
              }
            >
              {apply.isPending ? 'Working…' : action === 'drop' ? 'Drop selected' : 'Archive selected'}
            </Button>
          </div>
          {apply.isError && <ErrorText>{errorText(apply.error)}</ErrorText>}
          {apply.data && <Results r={apply.data} />}
        </div>
      )}
      {p && blocked && <p className="text-xs text-muted-foreground">{blocked}</p>}
    </Card>
  )
}

function UpcomingPanel({ ep, refTable, onChanged }: { ep: RetentionEndpoint; refTable: TableRef; onChanged: () => void }) {
  const [interval, setInterval] = useState('month')
  const [count, setCount] = useState(3)
  const upcoming = useUpcoming(ep.id)
  const create = useCreatePartitions(ep.id)
  const blocked = changeBlock(ep)
  const body = { ...refTable, interval, count }
  return (
    <Card className="space-y-3">
      <CardTitle>Upcoming partitions</CardTitle>
      <p className="text-sm text-muted-foreground">Create the next range partitions after the newest one, so new rows don't land in the default partition.</p>
      <div className="flex flex-wrap items-end gap-2">
        <Field id="interval" label="Each covers">
          <select
            id="interval"
            className={`${select} w-32`}
            value={interval}
            onChange={(e) => {
              setInterval(e.target.value)
              upcoming.reset()
            }}
          >
            <option value="day">a day</option>
            <option value="week">a week</option>
            <option value="month">a month</option>
          </select>
        </Field>
        <Field id="count" label="How many">
          <Input
            id="count"
            type="number"
            min={1}
            max={24}
            className="w-24"
            value={count}
            onChange={(e) => {
              setCount(Math.max(1, Math.min(24, Number(e.target.value) || 1)))
              upcoming.reset()
            }}
          />
        </Field>
        <Button variant="secondary" disabled={upcoming.isPending} onClick={() => upcoming.mutate(body)}>
          Preview
        </Button>
      </div>
      {upcoming.isError && <ErrorText>{errorText(upcoming.error)}</ErrorText>}
      {upcoming.data && (
        <ul className="text-xs">
          {upcoming.data.planned.map((x) => (
            <li key={x.name}>
              <span className="font-mono">{x.name}</span>: {x.from} → {x.to}
            </li>
          ))}
        </ul>
      )}
      {upcoming.data && !blocked && (
        <Button disabled={create.isPending} onClick={() => create.mutate(body, { onSuccess: () => { upcoming.reset(); onChanged() } })}>
          {create.isPending ? 'Creating…' : `Create ${upcoming.data.planned.length} partition${upcoming.data.planned.length === 1 ? '' : 's'}`}
        </Button>
      )}
      {upcoming.data && blocked && <p className="text-xs text-muted-foreground">{blocked}</p>}
      {create.isError && <ErrorText>{errorText(create.error)}</ErrorText>}
      {create.data && <Results r={create.data} />}
    </Card>
  )
}

// ---------------------------------------------------------------- per engine

function SqlEngine({ ep }: { ep: RetentionEndpoint }) {
  const pg = ep.engine === 'postgresql'
  const [dbInput, setDbInput] = useState('')
  const [database, setDatabase] = useState<string | null>(null)
  const [loaded, setLoaded] = useState(false)
  const [table, setTable] = useState<TableRef>()
  const tables = useTables(ep.id, database, loaded)
  const rows = tables.data?.tables ?? []
  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <div className="flex flex-wrap items-end gap-2">
          <Field id="database" label="Database">
            <Input
              id="database"
              className="w-56"
              placeholder={ep.database ?? (pg ? 'postgres' : 'default')}
              value={dbInput}
              maxLength={128}
              onChange={(e) => setDbInput(e.target.value)}
            />
          </Field>
          <Button
            variant="secondary"
            onClick={() => {
              setDatabase(dbInput.trim() || null)
              setLoaded(true)
              setTable(undefined)
            }}
          >
            Load tables
          </Button>
          {!pg && (
            <Link className="text-sm text-primary underline-offset-2 hover:underline" to={`/clickhouse/${ep.id}`}>
              Change table TTLs on the ClickHouse page
            </Link>
          )}
        </div>
        {tables.isFetching && <p className="text-sm text-muted-foreground">Loading…</p>}
        {tables.isError && <ErrorText>{errorText(tables.error)}</ErrorText>}
        {tables.data && rows.length === 0 && (
          <p className="text-sm text-muted-foreground">{pg ? 'No partitioned tables in this database.' : 'No MergeTree tables in this database.'}</p>
        )}
        {rows.length > 0 && (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[40rem] text-sm">
              <thead>
                <tr className="text-left text-xs text-muted-foreground">
                  <th className="py-1 pr-3">Table</th>
                  <th className="py-1 pr-3">Partition key</th>
                  <th className="py-1 pr-3">{pg ? 'Partitions' : 'TTL'}</th>
                  {!pg && <th className="py-1 pr-3">Size</th>}
                  <th className="py-1">Lifecycle</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const ref: TableRef = pg
                    ? { database, schema_name: (r as PgTable).schema, table: r.name }
                    : { database, table: r.name }
                  const key = pg ? `${(r as PgTable).schema}.${r.name}` : r.name
                  const active = table?.table === r.name && (table?.schema_name ?? null) === (ref.schema_name ?? null)
                  return (
                    <tr key={key} className={`border-t border-border align-top ${active ? 'bg-muted' : ''}`}>
                      <td className="py-1.5 pr-3 font-mono text-xs">{key}</td>
                      <td className="py-1.5 pr-3 font-mono text-xs">{pg ? (r as PgTable).key : ((r as ChTable).partition_key ?? '—')}</td>
                      <td className="py-1.5 pr-3 text-xs">
                        {pg ? (
                          <>
                            {(r as PgTable).partitions}
                            {(r as PgTable).has_default ? ' (with default)' : ''}
                          </>
                        ) : (
                          <span className="font-mono">{(r as ChTable).ttl ?? 'none'}</span>
                        )}
                      </td>
                      {!pg && <td className="py-1.5 pr-3 text-xs">{formatBytes((r as ChTable).bytes)}</td>}
                      <td className="py-1.5 text-xs">
                        {r.supported ? (
                          <button type="button" className="text-primary underline-offset-2 hover:underline" onClick={() => setTable(ref)}>
                            Manage partitions
                          </button>
                        ) : (
                          <span className="text-muted-foreground">{r.why_not}</span>
                        )}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </Card>
      {table && <PartitionPanel key={`${table.schema_name}.${table.table}`} ep={ep} refTable={table} onChanged={() => void tables.refetch()} />}
      {table && <PolicyForm key={`p-${table.schema_name}.${table.table}`} ep={ep} refTable={table} blocked={changeBlock(ep)} />}
      {table && pg && <UpcomingPanel key={`u-${table.schema_name}.${table.table}`} ep={ep} refTable={table} onChanged={() => void tables.refetch()} />}
    </div>
  )
}

function msText(v: string | null | undefined): string {
  if (v == null) return '—'
  const n = Number(v)
  if (n < 0) return 'forever'
  if (!Number.isFinite(n)) return v
  const days = n / 86_400_000
  return days >= 1 ? `${+days.toFixed(1)} days` : `${+(n / 3_600_000).toFixed(1)} hours`
}

function bytesText(v: string | null | undefined): string {
  if (v == null) return '—'
  const n = Number(v)
  return n < 0 ? 'no limit' : formatBytes(n)
}

function KafkaEngine({ ep }: { ep: RetentionEndpoint }) {
  const data = useKafkaRetention(ep.id, ep.can_read_kafka)
  if (!ep.can_read_kafka) return <p className="text-sm text-muted-foreground">You need Kafka read access on this endpoint to see topic retention.</p>
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CardTitle>Topic retention</CardTitle>
        <Link className="text-sm text-primary underline-offset-2 hover:underline" to={`/kafka/${ep.id}`}>
          Change retention on the Kafka page
        </Link>
      </div>
      {data.isFetching && <p className="text-sm text-muted-foreground">Loading…</p>}
      {data.isError && <ErrorText>{errorText(data.error)}</ErrorText>}
      {data.data && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[36rem] text-sm">
            <thead>
              <tr className="text-left text-xs text-muted-foreground">
                <th className="py-1 pr-3">Topic</th>
                <th className="py-1 pr-3">Kept for</th>
                <th className="py-1 pr-3">Size limit</th>
                <th className="py-1">Cleanup</th>
              </tr>
            </thead>
            <tbody>
              {data.data.rows.map((r) => (
                <tr key={r.name} className="border-t border-border align-top">
                  <td className="py-1.5 pr-3 font-mono text-xs">{r.name}</td>
                  {r.error ? (
                    <td colSpan={3} className="py-1.5 text-xs text-destructive">
                      {r.error}
                    </td>
                  ) : (
                    <>
                      <td className="py-1.5 pr-3 text-xs">
                        {msText(r['retention.ms'])}
                        {r['retention.ms.default'] ? <span className="text-muted-foreground"> (default)</span> : null}
                      </td>
                      <td className="py-1.5 pr-3 text-xs">
                        {bytesText(r['retention.bytes'])}
                        {r['retention.bytes.default'] ? <span className="text-muted-foreground"> (default)</span> : null}
                      </td>
                      <td className="py-1.5 text-xs">{r['cleanup.policy'] ?? '—'}</td>
                    </>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
          {data.data.rows.length === 0 && <p className="text-sm text-muted-foreground">No topics.</p>}
          {data.data.truncated && <p className="text-xs text-muted-foreground">Showing the first 500 topics.</p>}
        </div>
      )}
    </Card>
  )
}

export function RetentionPage() {
  const endpoints = useRetentionEndpoints()
  const [id, setId] = useState('')
  const eps = useMemo(() => endpoints.data ?? [], [endpoints.data])
  const ep = eps.find((e) => e.id === id)
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Retention</h1>
        <p className="text-sm text-muted-foreground">
          How long each engine keeps data, and partition lifecycle for PostgreSQL and ClickHouse: archive or drop partitions older than a cutoff, and create
          upcoming PostgreSQL partitions, daily policies, and Redis key expiry by prefix.
        </p>
      </div>
      {endpoints.isError && <ErrorText>{errorText(endpoints.error)}</ErrorText>}
      <PoliciesCard />
      <Card className="space-y-2">
        <Field id="endpoint" label="Endpoint">
          <select id="endpoint" className={select} value={id} onChange={(e) => setId(e.target.value)}>
            <option value="">Choose an endpoint…</option>
            {eps.map((e) => (
              <option key={e.id} value={e.id} disabled={!e.active}>
                {ENGINE[e.engine]} · {e.label}
                {e.is_production ? ' (production)' : ''}
                {e.active ? '' : ' (disabled)'}
              </option>
            ))}
          </select>
        </Field>
        {endpoints.data && eps.length === 0 && <p className="text-sm text-muted-foreground">No endpoints you can see retention for.</p>}
        {ep && changeBlock(ep) && <p className="text-xs text-muted-foreground">{changeBlock(ep)}</p>}
      </Card>
      {ep && (ep.engine === 'postgresql' || ep.engine === 'clickhouse') && <SqlEngine key={ep.id} ep={ep} />}
      {ep && (ep.engine === 'kafka' || ep.engine === 'redpanda') && <KafkaEngine key={ep.id} ep={ep} />}
      {ep && ep.engine === 'redis' && <RedisExpiry key={ep.id} ep={ep} blocked={changeBlock(ep)} />}
    </div>
  )
}
