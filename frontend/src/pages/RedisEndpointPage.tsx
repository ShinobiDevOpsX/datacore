import { ArrowLeft, RefreshCw } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Link, useParams } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { Tabs } from '@/components/ui/tabs'
import { errorText } from '@/features/employees/errors'
import { EnvBadges } from '@/features/environments/badges'
import { formatBytes, type Row } from '@/features/postgres/api'
import { type Column, DataTable, QueryState } from '@/features/postgres/DataTable'
import {
  isHex,
  keyParam,
  type RedisEndpoint,
  type RedisOneRow,
  type RedisParams,
  redisText,
  useRedis,
  useRedisEndpoints,
  useRedisKeys,
  useRedisValue,
} from '@/features/redis/api'
import {
  AclUserActions,
  CreateAclUser,
  KeyActions,
  KillClient,
  NewKey,
  RemoveItem,
  ValueEditor,
} from '@/features/redis/Changes'
import { ChangesBlocked } from '@/features/postgres/Changes'

const num = (v: unknown) => (typeof v === 'number' ? v : 0)
const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const TYPES = ['string', 'hash', 'list', 'set', 'zset', 'stream']

function ttl(ms: unknown) {
  if (typeof ms !== 'number') return <span className="text-muted-foreground">none</span>
  const s = Math.round(ms / 1000)
  if (s < 120) return `${s} s`
  if (s < 7200) return `${Math.round(s / 60)} min`
  if (s < 172800) return `${Math.round(s / 3600)} h`
  return `${Math.round(s / 86400)} d`
}

/** A value as text; binary values marked. Rendered as text, never HTML. */
function Text({ v, className = '' }: { v: unknown; className?: string }) {
  return (
    <span className={`font-mono text-xs break-all ${className}`}>
      {isHex(v) && <span className="mr-1 rounded bg-muted px-1 text-[10px] text-muted-foreground">binary</span>}
      {redisText(v)}
    </span>
  )
}

const text = (key: string) => (r: Row) => <Text v={r[key]} />

// ------------------------------------------------------------------ keys

const canWrite = (ep: RedisEndpoint) => ep.permissions.includes('redis.data.write') && !ep.changes_blocked

function ValueView({ ep, db, k, type }: { ep: RedisEndpoint; db: string; k: unknown; type: string }) {
  const value = useRedisValue(ep.id, { db, ...keyParam(k) }, true)
  const pages = value.data?.pages ?? []
  const first = pages[0]
  const rows = pages.flatMap((p) => p.rows ?? [])
  const cut = pages.some((p) => p.cut)

  if (value.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>
  if (value.isError) return <ErrorText>{errorText(value.error)}</ErrorText>
  const write = canWrite(ep)
  const columns: Column[] =
    type === 'hash'
      ? [
          { key: 'field', label: 'Field', render: text('field') },
          { key: 'value', label: 'Value', render: text('value') },
        ]
      : type === 'list'
        ? [
            { key: 'index', label: 'Index' },
            { key: 'value', label: 'Value', render: text('value') },
          ]
        : type === 'set'
          ? [{ key: 'member', label: 'Member', render: text('member') }]
          : type === 'zset'
            ? [
                { key: 'rank', label: 'Rank' },
                { key: 'score', label: 'Score' },
                { key: 'member', label: 'Member', render: text('member') },
              ]
            : [
                { key: 'id', label: 'Entry ID', className: 'font-mono text-xs' },
                {
                  key: 'fields',
                  label: 'Fields',
                  render: (r) => (
                    <span className="font-mono text-xs break-all">
                      {Object.entries((r.fields as Record<string, unknown>) ?? {})
                        .map(([f, v]) => `${f}=${redisText(v)}`)
                        .join('  ')}
                    </span>
                  ),
                },
              ]
  if (write && ['hash', 'set', 'zset', 'stream'].includes(type))
    columns.push({ key: 'remove', label: '', render: (r) => <RemoveItem endpointId={ep.id} db={db} k={k} type={type} row={r} /> })

  return (
    <div className="space-y-2">
      {first?.type === 'string' ? (
        <pre className="max-h-96 overflow-auto rounded-md bg-muted/50 p-3 text-xs break-all whitespace-pre-wrap">
          {isHex(first.value) && <span className="mr-1 rounded bg-muted px-1 text-[10px]">binary (hex)</span>}
          {redisText(first.value)}
        </pre>
      ) : (
        <DataTable rows={rows} columns={columns} empty="Empty." />
      )}
      {cut && (
        <p className="text-xs text-muted-foreground">
          Long values are cut (strings at 64 KiB, other items at 4 KiB).
        </p>
      )}
      {type === 'stream' && first?.groups && first.groups.length > 0 && (
        <div className="space-y-1">
          <div className="text-sm font-medium">Consumer groups</div>
          <DataTable
            rows={first.groups}
            columns={[
              { key: 'name', label: 'Group', render: text('name') },
              { key: 'consumers', label: 'Consumers' },
              { key: 'pending', label: 'Pending' },
              { key: 'lag', label: 'Lag' },
              { key: 'last_delivered_id', label: 'Last delivered', render: text('last_delivered_id') },
            ]}
          />
        </div>
      )}
      {value.hasNextPage && (
        <Button variant="secondary" disabled={value.isFetchingNextPage} onClick={() => void value.fetchNextPage()}>
          {value.isFetchingNextPage ? 'Loading…' : `Load more (${rows.length} shown)`}
        </Button>
      )}
      {write && !(type === 'string' && cut) && (
        <ValueEditor key={JSON.stringify(first?.value ?? null)} endpointId={ep.id} db={db} k={k} type={type} current={first?.value} />
      )}
      {write && type === 'string' && cut && <p className="text-xs text-muted-foreground">Values over 64 KiB can&apos;t be edited here.</p>}
    </div>
  )
}

function KeyDetail({ ep, db, k, onGone }: { ep: RedisEndpoint; db: string; k: unknown; onGone: (renamedTo?: string) => void }) {
  const key = useRedis<RedisOneRow>(ep.id, 'key', { db, ...keyParam(k) })
  const canData = ep.permissions.includes('redis.data.read')
  const [show, setShow] = useState(false)
  const row = key.data?.row

  return (
    <Card className="space-y-3">
      <CardTitle>
        <Text v={k} className="text-sm" />
      </CardTitle>
      <QueryState query={key}>
        {row && (
          <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[8rem_1fr]">
            <dt className="text-muted-foreground">Type</dt>
            <dd>{String(row.type)}</dd>
            <dt className="text-muted-foreground">TTL</dt>
            <dd>{ttl(row.ttl_ms)}</dd>
            <dt className="text-muted-foreground">{row.type === 'string' ? 'Bytes' : 'Entries'}</dt>
            <dd>{num(row.length).toLocaleString()}</dd>
            <dt className="text-muted-foreground">Memory</dt>
            <dd>{row.memory_bytes == null ? '—' : formatBytes(row.memory_bytes)}</dd>
            <dt className="text-muted-foreground">Encoding</dt>
            <dd>{redisText(row.encoding) || '—'}</dd>
          </dl>
        )}
      </QueryState>
      {row && canWrite(ep) && <KeyActions endpointId={ep.id} db={db} k={k} onGone={onGone} />}
      {row &&
        (canData ? (
          show ? (
            <ValueView ep={ep} db={db} k={k} type={String(row.type)} />
          ) : (
            <div className="space-y-1">
              <Button variant="secondary" onClick={() => setShow(true)}>
                Show contents
              </Button>
              {ep.is_production && (
                <p className="text-xs text-muted-foreground">Viewing contents on production is recorded in the audit log.</p>
              )}
            </div>
          )
        ) : (
          <p className="text-xs text-muted-foreground">Viewing key contents needs the redis.data.read permission.</p>
        ))}
    </Card>
  )
}

function Keys({ ep, databases }: { ep: RedisEndpoint; databases: number[] }) {
  const [db, setDb] = useState('0')
  const [match, setMatch] = useState('*')
  const [type, setType] = useState('')
  const [search, setSearch] = useState<RedisParams>({ db: '0', match: '*' })
  const [selected, setSelected] = useState<unknown>()
  const keys = useRedisKeys(ep.id, search, true)
  // SCAN may return a key more than once across pages: show it once.
  const rows = [...new Map((keys.data?.pages.flatMap((p) => p.rows) ?? []).map((r) => [redisText(r.key), r])).values()]
  const dbs = [...new Set([0, ...databases])].sort((a, b) => a - b)
  const write = canWrite(ep)

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    setSelected(undefined)
    setSearch({ db, match: match.trim() || '*', ...(type ? { type } : {}) })
  }

  return (
    <div className="space-y-4">
      {ep.permissions.includes('redis.data.write') && ep.changes_blocked && <ChangesBlocked reason={ep.changes_blocked} />}
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
      <Card className="space-y-3">
        <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[6rem_1fr_8rem_auto] sm:items-end">
          <Field id="rd-db" label="Database">
            <select id="rd-db" className={select} value={db} onChange={(e) => setDb(e.target.value)}>
              {dbs.map((d) => (
                <option key={d} value={String(d)}>
                  db{d}
                </option>
              ))}
            </select>
          </Field>
          <Field id="rd-match" label="Pattern (glob)">
            <Input id="rd-match" value={match} onChange={(e) => setMatch(e.target.value)} placeholder="user:*" />
          </Field>
          <Field id="rd-type" label="Type">
            <select id="rd-type" className={select} value={type} onChange={(e) => setType(e.target.value)}>
              <option value="">Any</option>
              {TYPES.map((t) => (
                <option key={t} value={t}>
                  {t}
                </option>
              ))}
            </select>
          </Field>
          <Button type="submit">Search</Button>
        </form>
        {keys.isPending && <p className="text-sm text-muted-foreground">Scanning…</p>}
        {keys.isError && <ErrorText>{errorText(keys.error)}</ErrorText>}
        {keys.isSuccess && (
          <DataTable
            rows={rows}
            empty={keys.hasNextPage ? 'No matches in this part of the keyspace yet: load more.' : 'No matching keys.'}
            rowKey={(r) => redisText(r.key)}
            selectedKey={selected === undefined ? undefined : redisText(selected)}
            onRowClick={(r) => setSelected(r.key)}
            columns={[
              { key: 'key', label: 'Key', render: text('key') },
              { key: 'type', label: 'Type' },
              { key: 'ttl_ms', label: 'TTL', render: (r) => ttl(r.ttl_ms) },
            ]}
          />
        )}
        {keys.hasNextPage && (
          <Button variant="secondary" disabled={keys.isFetchingNextPage} onClick={() => void keys.fetchNextPage()}>
            {keys.isFetchingNextPage ? 'Scanning…' : `Scan further (${rows.length} found)`}
          </Button>
        )}
        <p className="text-xs text-muted-foreground">
          Keys come from SCAN, a bounded page at a time (never KEYS), so a page can hold few or no matches.
        </p>
      </Card>
      {selected !== undefined ? (
        <KeyDetail
          key={`${search.db}:${redisText(selected)}`}
          ep={ep}
          db={search.db ?? '0'}
          k={selected}
          onGone={(renamedTo) => {
            setSelected(renamedTo)
            void keys.refetch()
          }}
        />
      ) : (
        write && (
          <NewKey
            endpointId={ep.id}
            db={search.db ?? '0'}
            onCreated={(k) => {
              setSelected(k)
              void keys.refetch()
            }}
          />
        )
      )}
    </div>
    </div>
  )
}

// ------------------------------------------------------------------ server

function Pairs({ data, keys }: { data: Row | undefined | null; keys?: string[] }) {
  if (!data) return null
  const entries = Object.entries(data).filter(
    ([k, v]) => (keys ? keys.includes(k) : true) && (v === null || typeof v !== 'object'),
  )
  return (
    <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[minmax(10rem,auto)_1fr]">
      {entries.map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="font-mono text-xs text-muted-foreground">{k}</dt>
          <dd className="font-mono text-xs break-all">{v === null ? '—' : String(v)}</dd>
        </div>
      ))}
    </dl>
  )
}

function Server({ id, server }: { id: string; server: ReturnType<typeof useRedis<RedisOneRow>> }) {
  const memory = useRedis<RedisOneRow>(id, 'memory')
  const row = server.data?.row
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card className="space-y-2">
        <CardTitle>Server</CardTitle>
        <QueryState query={server}>
          <Pairs data={row} />
          {Array.isArray(row?.databases) && (
            <DataTable
              rows={row.databases as Row[]}
              columns={[
                { key: 'db', label: 'Database', render: (r) => `db${String(r.db)}` },
                { key: 'keys', label: 'Keys' },
                { key: 'expires', label: 'With TTL' },
                { key: 'avg_ttl', label: 'Avg TTL', render: (r) => (num(r.avg_ttl) ? ttl(r.avg_ttl) : '—') },
              ]}
            />
          )}
        </QueryState>
      </Card>
      <Card className="space-y-2">
        <CardTitle>Memory</CardTitle>
        <QueryState query={memory}>
          <Pairs
            data={memory.data?.row}
            keys={[
              'used_memory_human',
              'used_memory_peak_human',
              'used_memory_rss_human',
              'maxmemory_human',
              'maxmemory_policy',
              'mem_fragmentation_ratio',
              'used_memory_dataset_perc',
              'mem_clients_normal',
              'used_memory_scripts_human',
              'lazyfree_pending_objects',
            ]}
          />
          <Pairs data={memory.data?.row?.stats as Row | null | undefined} />
        </QueryState>
      </Card>
    </div>
  )
}

function Replication({ id }: { id: string }) {
  const rep = useRedis<RedisOneRow>(id, 'replication')
  const row = rep.data?.row
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card className="space-y-2">
        <CardTitle>Replication</CardTitle>
        <QueryState query={rep}>
          <Pairs data={row?.replication as Row | undefined} />
          {Array.isArray(row?.replicas) && row.replicas.length > 0 && (
            <DataTable
              rows={row.replicas as Row[]}
              columns={[
                { key: 'replica', label: 'Replica' },
                { key: 'ip', label: 'Address' },
                { key: 'port', label: 'Port' },
                { key: 'state', label: 'State' },
                { key: 'lag', label: 'Lag (s)' },
              ]}
            />
          )}
        </QueryState>
      </Card>
      <Card className="space-y-2">
        <CardTitle>Persistence</CardTitle>
        <QueryState query={rep}>
          <Pairs data={row?.persistence as Row | undefined} />
        </QueryState>
      </Card>
    </div>
  )
}

function AclUsers({ ep }: { ep: RedisEndpoint }) {
  const id = ep.id
  const users = useRedis(id, 'acl_users')
  const canManage = ep.permissions.includes('redis.acl.manage')
  const mayChange = canManage && !ep.changes_blocked
  const list = (key: string) => (r: Row) => (Array.isArray(r[key]) ? (r[key] as unknown[]).map(redisText).join(' ') : redisText(r[key]))
  return (
    <div className="space-y-4">
    {canManage && ep.changes_blocked && <ChangesBlocked reason={ep.changes_blocked} />}
    {mayChange && <CreateAclUser endpointId={id} />}
    <Card className="space-y-2">
      <CardTitle>ACL users</CardTitle>
      <QueryState query={users}>
        <DataTable
          rows={users.data?.rows}
          rowKey={(r) => redisText(r.name)}
          columns={[
            { key: 'name', label: 'User', className: 'font-mono' },
            { key: 'flags', label: 'Flags', render: list('flags') },
            { key: 'categories', label: 'Categories', render: list('categories') },
            { key: 'commands', label: 'Commands', render: list('commands') },
            { key: 'keys', label: 'Keys', render: list('keys') },
            { key: 'channels', label: 'Channels', render: list('channels') },
            ...(mayChange ? [{ key: 'actions', label: '', render: (r: Row) =>
                      r.protected ? (
                        <span className="text-xs text-muted-foreground" title={`Not changed from DataCore: ${String(r.protected)}`}>
                          Protected
                        </span>
                      ) : r.needs_safer_rules ? (
                        <span className="inline-flex flex-wrap items-center gap-2">
                          <span
                            className="text-xs text-warning"
                            title="Made before DataCore removed administrative and dangerous commands from categories. Edit its rules and save them again; until then its password can't be changed and it can't be enabled."
                          >
                            Re-save rules
                          </span>
                          <AclUserActions endpointId={id} row={r} />
                        </span>
                      ) : (
                        <AclUserActions endpointId={id} row={r} />
                      ),
                  },
                ]
              : []),
          ]}
        />
      </QueryState>
      <p className="text-xs text-muted-foreground">Password hashes are never shown.</p>
    </Card>
    </div>
  )
}

function Clients({ ep }: { ep: RedisEndpoint }) {
  const id = ep.id
  const canKill = ep.permissions.includes('redis.client.kill')
  const [live, setLive] = useState(false)
  const clients = useRedis(id, 'clients', {}, { refetchInterval: live ? 5000 : false })
  const slow = useRedis(id, 'slowlog')
  return (
    <div className="space-y-4">
      <Card className="space-y-2">
        <div className="flex items-center justify-between">
          <CardTitle>Clients</CardTitle>
          <div className="flex items-center gap-3">
            <label className="flex items-center gap-1.5 text-sm">
              <input type="checkbox" checked={live} onChange={(e) => setLive(e.target.checked)} />
              Refresh every 5 s
            </label>
            <Button variant="secondary" className="px-2 py-1" onClick={() => void clients.refetch()} aria-label="Refresh">
              <RefreshCw className="size-4" aria-hidden />
            </Button>
          </div>
        </div>
        <QueryState query={clients}>
          <DataTable
            rows={clients.data?.rows}
            rowKey={(r) => String(r.id)}
            columns={[
              { key: 'id', label: 'ID' },
              { key: 'addr', label: 'Address' },
              { key: 'name', label: 'Name' },
              { key: 'user', label: 'User' },
              { key: 'db', label: 'DB' },
              { key: 'cmd', label: 'Last command' },
              { key: 'age', label: 'Age (s)' },
              { key: 'idle', label: 'Idle (s)' },
              { key: 'flags', label: 'Flags' },
              { key: 'is_datacore', label: 'DataCore' },
              ...(canKill
                ? [{ key: 'kill', label: '', render: (r: Row) => (r.is_datacore ? null : <KillClient key={String(r.id)} endpointId={id} clientId={String(r.id)} />) }]
                : []),
            ]}
          />
        </QueryState>
      </Card>
      <Card className="space-y-2">
        <CardTitle>Slow log</CardTitle>
        <QueryState query={slow}>
          <DataTable
            rows={slow.data?.rows}
            rowKey={(r) => String(r.id)}
            columns={[
              { key: 'start_time', label: 'When', render: (r) => new Date(num(r.start_time) * 1000).toLocaleString() },
              { key: 'duration_us', label: 'Duration', render: (r) => `${(num(r.duration_us) / 1000).toFixed(1)} ms` },
              { key: 'command', label: 'Command', render: (r) => <span className="font-mono text-xs break-all">{Array.isArray(r.command) ? r.command.map(redisText).join(' ') : redisText(r.command)}</span> },
              { key: 'client_address', label: 'Client', render: text('client_address') },
            ]}
          />
        </QueryState>
      </Card>
      <p className="text-xs text-muted-foreground">Viewing clients and the slow log is recorded in the audit log.</p>
    </div>
  )
}

// ------------------------------------------------------------------ page

type Tab = 'keys' | 'server' | 'replication' | 'acl' | 'clients'

export function RedisEndpointPage() {
  const { id = '' } = useParams()
  const endpoints = useRedisEndpoints()
  const ep = endpoints.data?.find((e) => e.id === id)
  const server = useRedis<RedisOneRow>(id, 'server')
  const [tab, setTab] = useState<Tab>('keys')
  const canMonitor = ep?.permissions.includes('redis.monitor') ?? false
  const row = server.data?.row
  const databases = Array.isArray(row?.databases) ? (row.databases as Row[]).map((d) => num(d.db)) : []

  if (endpoints.isSuccess && !ep) {
    return (
      <div className="space-y-2">
        <Link to="/redis" className="text-sm underline">
          Back to Redis
        </Link>
        <p className="text-sm">Endpoint not found.</p>
      </div>
    )
  }

  const tabs: [Tab, string][] = [
    ['keys', 'Keys'],
    ['server', 'Server & memory'],
    ['replication', 'Replication & persistence'],
    ...(row?.acl_supported === false ? [] : ([['acl', 'ACL users']] as [Tab, string][])),
    ...(canMonitor ? ([['clients', 'Clients & slow log']] as [Tab, string][]) : []),
  ]

  return (
    <div className="space-y-4">
      <Link to="/redis" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:underline">
        <ArrowLeft className="size-4" aria-hidden />
        Redis
      </Link>
      {ep && (
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-semibold tracking-tight">
            {ep.environment_name} / {ep.cluster_name} / {ep.name}
          </h1>
          <EnvBadges production={ep.is_production} status="active" />
          <span className="text-sm text-muted-foreground">
            {ep.host}:{ep.port}
            {row ? ` · Redis ${String(row.redis_version)} · ${String(row.role)} · up ${Math.floor(num(row.uptime_in_seconds) / 3600)} h` : ''}
          </span>
        </div>
      )}
      {server.isError && <ErrorText>{errorText(server.error)}</ErrorText>}
      <Tabs<Tab> tabs={tabs} value={tab} onChange={setTab} />
      {tab === 'keys' && ep && <Keys ep={ep} databases={databases} />}
      {tab === 'server' && <Server id={id} server={server} />}
      {tab === 'replication' && <Replication id={id} />}
      {tab === 'acl' && ep && <AclUsers ep={ep} />}
      {tab === 'clients' && canMonitor && ep && <Clients ep={ep} />}
    </div>
  )
}
