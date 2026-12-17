import { ArrowLeft, RefreshCw } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Link, useParams } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, Field, Input } from '@/components/ui/form'
import { Tabs } from '@/components/ui/tabs'
import { type ChEndpoint, type ChOneRow, type ChParams, useCh, useChEndpoints } from '@/features/clickhouse/api'
import {
  CancelQuery,
  CreateUserOrRole,
  GrantForm,
  RoleMembership,
  TtlEditor,
  UserActions,
} from '@/features/clickhouse/Changes'
import { ChangesBlocked } from '@/features/postgres/Changes'
import { UsersTab } from '@/features/clickhouse/Users'
import { EnvBadges } from '@/features/environments/badges'
import { formatBytes, type Row } from '@/features/postgres/api'
import { type Column, DataTable, QueryState } from '@/features/postgres/DataTable'

const bytes = (key: string) => (r: Row) => formatBytes(r[key])
const str = (v: unknown) => (typeof v === 'string' ? v : '')
const num = (v: unknown) => (typeof v === 'number' ? v : 0)
const query = (r: Row) => (
  <code className="block max-w-xl truncate text-xs" title={str(r.query)}>
    {str(r.query)}
  </code>
)
const ratio = (r: Row) => {
  const c = num(r.compressed_bytes)
  return c > 0 ? `${(num(r.uncompressed_bytes) / c).toFixed(1)}×` : '—'
}

// ------------------------------------------------------------------ explorer

function TableDetail({ ep, database, table }: { ep: ChEndpoint; database: string; table: string }) {
  const id = ep.id
  const [tab, setTab] = useState<'columns' | 'definition' | 'partitions' | 'parts'>('columns')
  const p = { database, table }
  const canTtl = ep.permissions.includes('clickhouse.ttl.manage')
  const columns = useCh(id, 'columns', p, { enabled: tab === 'columns' || (tab === 'definition' && canTtl) })
  const definition = useCh<ChOneRow>(id, 'table_definition', p, { enabled: tab === 'definition' })
  const partitions = useCh(id, 'partitions', p, { enabled: tab === 'partitions' })
  const parts = useCh(id, 'parts', p, { enabled: tab === 'parts' })
  const d = definition.data?.row

  return (
    <Card className="space-y-3">
      <CardTitle>
        {database}.{table}
      </CardTitle>
      <Tabs
        tabs={[
          ['columns', 'Columns'],
          ['definition', 'Definition & TTL'],
          ['partitions', 'Partitions'],
          ['parts', 'Parts'],
        ]}
        value={tab}
        onChange={setTab}
      />
      {tab === 'columns' && (
        <QueryState query={columns}>
          <DataTable
            rows={columns.data?.rows}
            columns={[
              { key: 'position', label: '#' },
              { key: 'name', label: 'Name', className: 'font-mono' },
              { key: 'type', label: 'Type', className: 'font-mono' },
              { key: 'default', label: 'Default', className: 'font-mono text-xs', render: (r) => [str(r.default_kind), str(r.default_expression)].filter(Boolean).join(' ') || '—' },
              { key: 'compression_codec', label: 'Codec', className: 'font-mono text-xs' },
              { key: 'keys', label: 'Key', render: (r) => [r.is_in_partition_key ? 'partition' : '', r.is_in_sorting_key ? 'sort' : ''].filter(Boolean).join(', ') || '—' },
              { key: 'compressed_bytes', label: 'On disk', render: bytes('compressed_bytes') },
              { key: 'ratio', label: 'Ratio', render: ratio },
              { key: 'comment', label: 'Comment' },
            ]}
          />
        </QueryState>
      )}
      {tab === 'definition' && (
        <QueryState query={definition}>
          {d && (
            <div className="space-y-3 text-sm">
              <dl className="grid gap-x-6 gap-y-1 sm:grid-cols-2">
                {(
                  [
                    ['Engine', d.engine_full],
                    ['Partition key', d.partition_key],
                    ['Sort key', d.sorting_key],
                    ['Primary key', d.primary_key],
                    ['Sampling key', d.sampling_key],
                    ['TTL', d.ttl],
                  ] as const
                ).map(([label, v]) => (
                  <div key={label} className="flex gap-2 border-b py-1">
                    <dt className="w-28 shrink-0 text-muted-foreground">{label}</dt>
                    <dd className="font-mono text-xs break-all">{str(v) || '—'}</dd>
                  </div>
                ))}
              </dl>
              <pre className="max-h-80 overflow-auto rounded-md bg-muted/50 p-3 text-xs whitespace-pre-wrap">
                {str(d.create_table_query)}
              </pre>
              {canTtl && str(d.engine).includes('MergeTree') && (
                <TtlEditor
                  key={str(d.ttl)}
                  endpointId={id}
                  database={database}
                  table={table}
                  columns={columns.data?.rows ?? []}
                  blocked={ep.is_production ? ep.changes_blocked : ep.has_manage_login ? null : ep.changes_blocked}
                />
              )}
            </div>
          )}
        </QueryState>
      )}
      {tab === 'partitions' && (
        <QueryState query={partitions}>
          <DataTable
            rows={partitions.data?.rows}
            empty="No active parts (not a MergeTree table, or empty)."
            columns={[
              { key: 'partition', label: 'Partition', className: 'font-mono' },
              { key: 'parts', label: 'Parts' },
              { key: 'rows', label: 'Rows' },
              { key: 'bytes_on_disk', label: 'On disk', render: bytes('bytes_on_disk') },
              { key: 'min_time', label: 'From' },
              { key: 'max_time', label: 'To' },
              { key: 'ttl_delete_max', label: 'Expires by (TTL)' },
            ]}
          />
        </QueryState>
      )}
      {tab === 'parts' && (
        <QueryState query={parts}>
          <DataTable
            rows={parts.data?.rows}
            empty="No active parts."
            columns={[
              { key: 'name', label: 'Part', className: 'font-mono text-xs' },
              { key: 'partition', label: 'Partition', className: 'font-mono' },
              { key: 'rows', label: 'Rows' },
              { key: 'bytes_on_disk', label: 'On disk', render: bytes('bytes_on_disk') },
              { key: 'level', label: 'Merge level' },
              { key: 'disk_name', label: 'Disk' },
              { key: 'modified', label: 'Modified' },
            ]}
          />
        </QueryState>
      )}
    </Card>
  )
}

function Explorer({ ep }: { ep: ChEndpoint }) {
  const id = ep.id
  const databases = useCh(id, 'databases')
  const [database, setDatabase] = useState<string>()
  const [table, setTable] = useState<string>()
  const tables = useCh(id, 'tables', { database }, { enabled: Boolean(database) })

  return (
    <div className="grid gap-4 lg:grid-cols-[18rem_1fr]">
      <Card className="space-y-2 self-start">
        <CardTitle>Databases</CardTitle>
        <QueryState query={databases}>
          <DataTable
            rows={databases.data?.rows}
            rowKey={(r) => str(r.name)}
            selectedKey={database}
            onRowClick={(r) => {
              setDatabase(str(r.name))
              setTable(undefined)
            }}
            columns={[
              { key: 'name', label: 'Name', className: 'font-mono' },
              { key: 'tables', label: 'Tables' },
              { key: 'total_bytes', label: 'Size', render: bytes('total_bytes') },
            ]}
          />
        </QueryState>
      </Card>
      <div className="space-y-4">
        {database ? (
          <Card className="space-y-2">
            <CardTitle>Tables in {database}</CardTitle>
            <QueryState query={tables}>
              <DataTable
                rows={tables.data?.rows}
                empty="No tables."
                rowKey={(r) => str(r.name)}
                selectedKey={table}
                onRowClick={(r) => setTable(str(r.name))}
                columns={[
                  { key: 'name', label: 'Name', className: 'font-mono' },
                  { key: 'engine', label: 'Engine' },
                  { key: 'total_rows', label: 'Rows' },
                  { key: 'total_bytes', label: 'Size', render: bytes('total_bytes') },
                  { key: 'ratio', label: 'Compression', render: ratio },
                  { key: 'parts', label: 'Parts' },
                  { key: 'sorting_key', label: 'Sort key', className: 'font-mono text-xs' },
                ]}
              />
            </QueryState>
          </Card>
        ) : (
          <p className="text-sm text-muted-foreground">Pick a database to browse its tables.</p>
        )}
        {database && table && <TableDetail key={`${database}.${table}`} ep={ep} database={database} table={table} />}
      </div>
    </div>
  )
}

// ------------------------------------------------------------------ access

function Access({ ep }: { ep: ChEndpoint }) {
  const id = ep.id
  const canManage = ep.permissions.includes('clickhouse.access.manage')
  const mayChange = canManage && !ep.changes_blocked
  const databases = useCh(id, 'databases', {}, { enabled: mayChange })
  const users = useCh(id, 'users')
  const roles = useCh(id, 'roles')
  const roleGrants = useCh(id, 'role_grants')
  const grants = useCh(id, 'grants')
  const storage = (r: Row) =>
    str(r.storage) === 'users_xml' ? <span title="Defined in a config file: change it there">config file</span> : str(r.storage)

  const userColumns: Column[] = [
    { key: 'name', label: 'Name', className: 'font-mono' },
    { key: 'storage', label: 'Defined in', render: storage },
    { key: 'auth_type', label: 'Auth' },
    { key: 'host_ip', label: 'Allowed hosts', render: (r) => (Array.isArray(r.host_ip) && r.host_ip.length === 0 && Array.isArray(r.host_names) && r.host_names.length === 0 ? <span className="text-destructive">blocked</span> : Array.isArray(r.host_ip) ? r.host_ip.join(', ') : '—') },
    { key: 'default_roles_list', label: 'Default roles' },
    { key: 'default_database', label: 'Default database' },
  ]
  if (mayChange) userColumns.push({ key: 'actions', label: '', render: (r) => <UserActions endpointId={id} row={r} /> })

  return (
    <div className="space-y-4">
      {canManage && ep.changes_blocked && <ChangesBlocked reason={ep.changes_blocked} />}
      {mayChange && <CreateUserOrRole endpointId={id} />}
      <div className="grid gap-4 lg:grid-cols-2">
        <Card className="space-y-2">
          <CardTitle>Users</CardTitle>
          <QueryState query={users}>
            <DataTable rows={users.data?.rows} rowKey={(r) => str(r.name)} columns={userColumns} />
          </QueryState>
        </Card>
        <Card className="space-y-2">
          <CardTitle>Roles</CardTitle>
          <QueryState query={roles}>
            <DataTable
              rows={roles.data?.rows}
              empty="No roles."
              columns={[
                { key: 'name', label: 'Name', className: 'font-mono' },
                { key: 'storage', label: 'Defined in', render: storage },
              ]}
            />
          </QueryState>
          <CardTitle>Role membership</CardTitle>
          <QueryState query={roleGrants}>
            <DataTable
              rows={roleGrants.data?.rows}
              empty="No role grants."
              columns={[
                { key: 'granted_role_name', label: 'Role', className: 'font-mono' },
                { key: 'holder', label: 'Granted to', render: (r) => str(r.user_name) || str(r.role_name) },
                { key: 'is_default', label: 'Default' },
                { key: 'with_admin_option', label: 'Admin option' },
              ]}
            />
          </QueryState>
        </Card>
      </div>
      <Card className="space-y-2">
        <CardTitle>Grants</CardTitle>
        <QueryState query={grants}>
          <DataTable
            rows={grants.data?.rows}
            columns={[
              { key: 'holder', label: 'User or role', className: 'font-mono', render: (r) => str(r.user_name) || str(r.role_name) },
              { key: 'access_type', label: 'Privilege' },
              { key: 'database', label: 'Database', render: (r) => str(r.database) || '*' },
              { key: 'table', label: 'Table', render: (r) => str(r.table) || '*' },
              { key: 'column', label: 'Column' },
              { key: 'is_partial_revoke', label: 'Revoke' },
              { key: 'grant_option', label: 'Grant option' },
            ]}
          />
        </QueryState>
      </Card>
      {mayChange && <RoleMembership endpointId={id} />}
      {mayChange && (
        <GrantForm
          endpointId={id}
          databases={(databases.data?.rows ?? []).map((r) => str(r.name)).filter((n) => !['system', 'INFORMATION_SCHEMA', 'information_schema'].includes(n))}
        />
      )}
    </div>
  )
}

// ------------------------------------------------------------------ queries

function Queries({ ep }: { ep: ChEndpoint }) {
  const id = ep.id
  const canCancel = ep.permissions.includes('clickhouse.query.cancel')
  const [auto, setAuto] = useState(false)
  const processes = useCh(id, 'processes', {}, { refetchInterval: auto ? 10_000 : false })
  const [filter, setFilter] = useState<ChParams>({ hours: '1' })
  const [draft, setDraft] = useState({ hours: '1', user: '', failed: false })
  const history = useCh(id, 'query_history', filter)

  function onFilter(e: FormEvent) {
    e.preventDefault()
    setFilter({ hours: draft.hours, user: draft.user.trim() || undefined, failed: draft.failed ? '1' : undefined })
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <Button variant="secondary" onClick={() => void processes.refetch()} disabled={processes.isFetching}>
          <RefreshCw className="size-4" aria-hidden />
          Refresh
        </Button>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />
          Auto-refresh every 10 s
        </label>
        <span className="text-xs text-muted-foreground">Viewing queries is recorded in the audit log.</span>
      </div>
      <Card className="space-y-2">
        <CardTitle>Running queries</CardTitle>
        <QueryState query={processes}>
          <DataTable
            rows={processes.data?.rows}
            empty="No queries running."
            columns={[
              { key: 'user', label: 'User' },
              { key: 'address', label: 'Client' },
              { key: 'elapsed', label: 'Running', render: (r) => `${num(r.elapsed).toFixed(1)} s` },
              { key: 'read_rows', label: 'Rows read' },
              { key: 'read_bytes', label: 'Read', render: bytes('read_bytes') },
              { key: 'memory_usage', label: 'Memory', render: bytes('memory_usage') },
              { key: 'is_cancelled', label: 'Cancelling' },
              { key: 'query', label: 'Query', render: query },
              ...(canCancel
                ? [
                    {
                      key: 'cancel',
                      label: '',
                      render: (r: Row) => (r.is_cancelled ? null : <CancelQuery key={str(r.query_id)} endpointId={id} queryId={str(r.query_id)} />),
                    },
                  ]
                : []),
            ]}
            rowKey={(r) => str(r.query_id)}
          />
        </QueryState>
      </Card>
      <Card className="space-y-3">
        <CardTitle>Query history</CardTitle>
        <form onSubmit={onFilter} className="flex flex-wrap items-end gap-3">
          <Field id="ch-hist-hours" label="Last">
            <select
              id="ch-hist-hours"
              className="rounded-md border border-border bg-card px-3 py-2 text-sm"
              value={draft.hours}
              onChange={(e) => setDraft({ ...draft, hours: e.target.value })}
            >
              <option value="1">1 hour</option>
              <option value="6">6 hours</option>
              <option value="24">24 hours</option>
            </select>
          </Field>
          <Field id="ch-hist-user" label="User">
            <Input id="ch-hist-user" value={draft.user} onChange={(e) => setDraft({ ...draft, user: e.target.value })} placeholder="any" />
          </Field>
          <label className="flex items-center gap-2 pb-2 text-sm">
            <input type="checkbox" checked={draft.failed} onChange={(e) => setDraft({ ...draft, failed: e.target.checked })} />
            Failed only
          </label>
          <Button type="submit">Show</Button>
        </form>
        <QueryState query={history}>
          <DataTable
            rows={history.data?.rows}
            empty="No queries in this window (or query logging is off)."
            columns={[
              { key: 'event_time', label: 'Finished' },
              { key: 'user', label: 'User' },
              { key: 'query_kind', label: 'Kind' },
              { key: 'duration_ms', label: 'Duration', render: (r) => `${num(r.duration_ms)} ms` },
              { key: 'read_rows', label: 'Rows read' },
              { key: 'memory_usage', label: 'Memory', render: bytes('memory_usage') },
              {
                key: 'exception',
                label: 'Error',
                render: (r) =>
                  r.exception_code ? (
                    <span className="block max-w-xs truncate text-destructive" title={str(r.exception)}>
                      {str(r.exception)}
                    </span>
                  ) : (
                    '—'
                  ),
              },
              { key: 'query', label: 'Query', render: query },
            ]}
          />
        </QueryState>
        <p className="text-xs text-muted-foreground">Up to 500 queries from the last 24 hours at most.</p>
      </Card>
    </div>
  )
}

// ------------------------------------------------------------------ storage & memory

function Storage({ id }: { id: string }) {
  const tables = useCh(id, 'table_storage')
  const disks = useCh(id, 'disks')
  const columns: Column[] = [
    { key: 'database', label: 'Database', className: 'font-mono' },
    { key: 'table', label: 'Table', className: 'font-mono' },
    { key: 'rows', label: 'Rows' },
    { key: 'bytes_on_disk', label: 'On disk', render: bytes('bytes_on_disk') },
    { key: 'uncompressed', label: 'Uncompressed', render: bytes('uncompressed') },
    { key: 'ratio', label: 'Compression', render: (r) => (num(r.compressed) > 0 ? `${(num(r.uncompressed) / num(r.compressed)).toFixed(1)}×` : '—') },
    { key: 'parts', label: 'Parts' },
  ]
  return (
    <div className="space-y-4">
      <Card className="space-y-2">
        <CardTitle>Disks</CardTitle>
        <QueryState query={disks}>
          <DataTable
            rows={disks.data?.rows}
            columns={[
              { key: 'name', label: 'Disk', className: 'font-mono' },
              { key: 'path', label: 'Path', className: 'font-mono text-xs' },
              { key: 'used', label: 'Used', render: (r) => formatBytes(num(r.total_space) - num(r.free_space)) },
              { key: 'free_space', label: 'Free', render: bytes('free_space') },
              { key: 'total_space', label: 'Total', render: bytes('total_space') },
              {
                key: 'pct',
                label: 'Used %',
                render: (r) => (num(r.total_space) > 0 ? `${((100 * (num(r.total_space) - num(r.free_space))) / num(r.total_space)).toFixed(1)}%` : '—'),
              },
            ]}
          />
        </QueryState>
      </Card>
      <Card className="space-y-2">
        <CardTitle>Largest tables</CardTitle>
        <QueryState query={tables}>
          <DataTable rows={tables.data?.rows} columns={columns} empty="No MergeTree data." />
        </QueryState>
      </Card>
    </div>
  )
}

const BYTE_METRICS = /Memory|jemalloc/

function MemoryAndMerges({ id }: { id: string }) {
  const memory = useCh(id, 'memory')
  const merges = useCh(id, 'merges')
  const mutations = useCh(id, 'mutations')
  return (
    <div className="space-y-4">
      <Card className="space-y-2">
        <CardTitle>Memory</CardTitle>
        <QueryState query={memory}>
          <dl className="grid gap-x-6 gap-y-1 text-sm sm:grid-cols-3">
            {(memory.data?.rows ?? []).map((r) => (
              <div key={str(r.metric)} className="flex justify-between gap-2 border-b py-1">
                <dt className="text-muted-foreground">{str(r.metric)}</dt>
                <dd className="font-mono">{BYTE_METRICS.test(str(r.metric)) ? formatBytes(r.value) : String(r.value)}</dd>
              </div>
            ))}
          </dl>
        </QueryState>
        <p className="text-xs text-muted-foreground">The Queries tab shows each running query&apos;s memory.</p>
      </Card>
      <Card className="space-y-2">
        <CardTitle>Merges in progress</CardTitle>
        <QueryState query={merges}>
          <DataTable
            rows={merges.data?.rows}
            empty="No merges running."
            columns={[
              { key: 'table', label: 'Table', className: 'font-mono', render: (r) => `${str(r.database)}.${str(r.table)}` },
              { key: 'elapsed', label: 'Running', render: (r) => `${num(r.elapsed).toFixed(1)} s` },
              { key: 'progress', label: 'Progress', render: (r) => `${(num(r.progress) * 100).toFixed(0)}%` },
              { key: 'num_parts', label: 'Parts' },
              { key: 'size_bytes', label: 'Size', render: bytes('size_bytes') },
              { key: 'memory_usage', label: 'Memory', render: bytes('memory_usage') },
              { key: 'is_mutation', label: 'Mutation' },
            ]}
          />
        </QueryState>
      </Card>
      <Card className="space-y-2">
        <CardTitle>Mutations</CardTitle>
        <QueryState query={mutations}>
          <DataTable
            rows={mutations.data?.rows}
            empty="No unfinished, failed or recent mutations."
            columns={[
              { key: 'table', label: 'Table', className: 'font-mono', render: (r) => `${str(r.database)}.${str(r.table)}` },
              { key: 'mutation_id', label: 'ID', className: 'font-mono text-xs' },
              { key: 'command', label: 'Command', className: 'font-mono text-xs' },
              { key: 'create_time', label: 'Created' },
              { key: 'parts_to_do', label: 'Parts left' },
              { key: 'is_done', label: 'Done' },
              { key: 'latest_fail_reason', label: 'Last error', className: 'text-destructive text-xs' },
            ]}
          />
        </QueryState>
      </Card>
    </div>
  )
}

// ------------------------------------------------------------------ page

type Tab = 'explorer' | 'users' | 'access' | 'queries' | 'storage' | 'memory'

export function ClickHouseEndpointPage() {
  const { id = '' } = useParams()
  const endpoints = useChEndpoints()
  const ep = endpoints.data?.find((e) => e.id === id)
  const server = useCh<ChOneRow>(id, 'server')
  const [tab, setTab] = useState<Tab>('explorer')
  const canMonitor = ep?.permissions.includes('clickhouse.monitor') ?? false

  if (endpoints.isSuccess && !ep) {
    return (
      <div className="space-y-2">
        <Link to="/clickhouse" className="text-sm underline">
          Back to ClickHouse
        </Link>
        <p className="text-sm">Endpoint not found.</p>
      </div>
    )
  }

  const tabs: [Tab, string][] = [
    ['explorer', 'Explorer'],
    ['users', 'Users'],
    ['access', 'Users & grants'],
    ...(canMonitor ? ([['queries', 'Queries']] as [Tab, string][]) : []),
    ['storage', 'Storage'],
    ['memory', 'Memory & merges'],
  ]

  return (
    <div className="space-y-4">
      <Link to="/clickhouse" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:underline">
        <ArrowLeft className="size-4" aria-hidden />
        ClickHouse
      </Link>
      {ep && (
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-semibold tracking-tight">
            {ep.environment_name} / {ep.cluster_name} / {ep.name}
          </h1>
          <EnvBadges production={ep.is_production} status="active" />
          <span className="text-sm text-muted-foreground">
            {ep.host}:{ep.port}
            {server.data?.row ? ` · ClickHouse ${str(server.data.row.version)} · up ${Math.floor(num(server.data.row.uptime_seconds) / 3600)} h` : ''}
          </span>
        </div>
      )}
      <Tabs<Tab> tabs={tabs} value={tab} onChange={setTab} />
      {tab === 'explorer' && ep && <Explorer ep={ep} />}
      {tab === 'users' && ep && <UsersTab ep={ep} />}
      {tab === 'access' && ep && <Access ep={ep} />}
      {tab === 'queries' && canMonitor && ep && <Queries ep={ep} />}
      {tab === 'storage' && <Storage id={id} />}
      {tab === 'memory' && <MemoryAndMerges id={id} />}
    </div>
  )
}
