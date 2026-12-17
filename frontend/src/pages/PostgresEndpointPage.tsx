import { ArrowLeft, RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { Link, useParams } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Tabs } from '@/components/ui/tabs'
import { Button } from '@/components/ui/form'
import { EnvBadges } from '@/features/environments/badges'
import {
  formatBytes,
  formatVersion,
  type OneRow,
  type PgEndpoint,
  type Row,
  type Rows,
  usePg,
  usePgEndpoints,
} from '@/features/postgres/api'
import {
  CancelButton,
  ChangesBlocked,
  CreateUser,
  MembershipForm,
  PrivilegeForm,
  RoleActions,
} from '@/features/postgres/Changes'
import { type Column, DataTable, QueryState } from '@/features/postgres/DataTable'
import { UsersTab } from '@/features/postgres/Users'

const bytes = (key: string) => (r: Row) => formatBytes(r[key])
const str = (v: unknown) => (typeof v === 'string' ? v : '')

// ------------------------------------------------------------------ explorer

function TableDetail({ id, database, schema, table }: { id: string; database: string; schema: string; table: string }) {
  const [tab, setTab] = useState<'columns' | 'indexes' | 'constraints' | 'stats' | 'privileges'>('columns')
  const p = { database, schema, table }
  const columns = usePg(id, 'columns', p, { enabled: tab === 'columns' })
  const indexes = usePg(id, 'indexes', p, { enabled: tab === 'indexes' })
  const constraints = usePg(id, 'constraints', p, { enabled: tab === 'constraints' })
  const stats = usePg<OneRow>(id, 'table_stats', p, { enabled: tab === 'stats' })
  const privileges = usePg(id, 'table_privileges', p, { enabled: tab === 'privileges' })

  return (
    <Card className="space-y-3">
      <CardTitle>
        {schema}.{table}
      </CardTitle>
      <Tabs
        tabs={[
          ['columns', 'Columns'],
          ['indexes', 'Indexes'],
          ['constraints', 'Constraints'],
          ['stats', 'Statistics'],
          ['privileges', 'Privileges'],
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
              { key: 'not_null', label: 'Not null' },
              { key: 'default', label: 'Default', className: 'font-mono text-xs' },
              { key: 'identity', label: 'Identity' },
              { key: 'comment', label: 'Comment' },
            ]}
          />
        </QueryState>
      )}
      {tab === 'indexes' && (
        <QueryState query={indexes}>
          <DataTable
            rows={indexes.data?.rows}
            empty="No indexes."
            columns={[
              { key: 'name', label: 'Name', className: 'font-mono' },
              { key: 'primary', label: 'Primary' },
              { key: 'unique', label: 'Unique' },
              { key: 'valid', label: 'Valid' },
              { key: 'size_bytes', label: 'Size', render: bytes('size_bytes') },
              { key: 'scans', label: 'Scans' },
              { key: 'definition', label: 'Definition', className: 'font-mono text-xs' },
            ]}
          />
        </QueryState>
      )}
      {tab === 'constraints' && (
        <QueryState query={constraints}>
          <DataTable
            rows={constraints.data?.rows}
            empty="No constraints."
            columns={[
              { key: 'name', label: 'Name', className: 'font-mono' },
              { key: 'type', label: 'Type' },
              { key: 'definition', label: 'Definition', className: 'font-mono text-xs' },
            ]}
          />
        </QueryState>
      )}
      {tab === 'stats' && (
        <QueryState query={stats}>
          {stats.data?.row ? (
            <dl className="grid grid-cols-2 gap-x-6 gap-y-1 text-sm sm:grid-cols-3">
              {Object.entries(stats.data.row).map(([k, v]) => (
                <div key={k} className="flex justify-between gap-2 border-b py-1">
                  <dt className="text-muted-foreground">{k.replaceAll('_', ' ')}</dt>
                  <dd className="font-mono">{k.endsWith('_bytes') ? formatBytes(v) : v === null ? '—' : String(v)}</dd>
                </div>
              ))}
            </dl>
          ) : (
            <p className="text-sm text-muted-foreground">No statistics (views have none).</p>
          )}
        </QueryState>
      )}
      {tab === 'privileges' && (
        <QueryState query={privileges}>
          <DataTable
            rows={privileges.data?.rows}
            columns={[
              { key: 'grantee', label: 'Grantee' },
              { key: 'privilege', label: 'Privilege' },
              { key: 'grantable', label: 'With grant option' },
              { key: 'grantor', label: 'Granted by' },
            ]}
          />
        </QueryState>
      )}
    </Card>
  )
}

function SchemaView({ id, database, schema }: { id: string; database: string; schema: string }) {
  const [tab, setTab] = useState<'tables' | 'sequences' | 'functions' | 'privileges'>('tables')
  const [table, setTable] = useState<string>()
  const p = { database, schema }
  const tables = usePg(id, 'tables', p, { enabled: tab === 'tables' })
  const sequences = usePg(id, 'sequences', p, { enabled: tab === 'sequences' })
  const functions = usePg(id, 'functions', p, { enabled: tab === 'functions' })
  const privileges = usePg(id, 'schema_privileges', p, { enabled: tab === 'privileges' })

  return (
    <div className="space-y-3">
      <Tabs
        tabs={[
          ['tables', 'Tables'],
          ['sequences', 'Sequences'],
          ['functions', 'Functions'],
          ['privileges', 'Privileges'],
        ]}
        value={tab}
        onChange={setTab}
      />
      {tab === 'tables' && (
        <QueryState query={tables}>
          <DataTable
            rows={tables.data?.rows}
            empty="No tables in this schema."
            rowKey={(r) => str(r.name)}
            selectedKey={table}
            onRowClick={(r) => setTable(str(r.name))}
            columns={[
              { key: 'name', label: 'Name', className: 'font-mono' },
              { key: 'kind', label: 'Kind' },
              { key: 'owner', label: 'Owner' },
              { key: 'estimated_rows', label: 'Rows (est.)' },
              { key: 'total_bytes', label: 'Total size', render: bytes('total_bytes') },
              { key: 'index_bytes', label: 'Index size', render: bytes('index_bytes') },
            ]}
          />
        </QueryState>
      )}
      {tab === 'tables' && table && <TableDetail key={table} id={id} database={database} schema={schema} table={table} />}
      {tab === 'sequences' && (
        <QueryState query={sequences}>
          <DataTable
            rows={sequences.data?.rows}
            empty="No sequences."
            columns={[
              { key: 'name', label: 'Name', className: 'font-mono' },
              { key: 'data_type', label: 'Type' },
              { key: 'last_value', label: 'Last value' },
              { key: 'increment', label: 'Increment' },
              { key: 'max_value', label: 'Max' },
              { key: 'cycle', label: 'Cycles' },
              { key: 'owner', label: 'Owner' },
            ]}
          />
        </QueryState>
      )}
      {tab === 'functions' && (
        <QueryState query={functions}>
          <DataTable
            rows={functions.data?.rows}
            empty="No functions."
            columns={[
              { key: 'name', label: 'Name', className: 'font-mono' },
              { key: 'arguments', label: 'Arguments', className: 'font-mono text-xs' },
              { key: 'result', label: 'Returns', className: 'font-mono text-xs' },
              { key: 'kind', label: 'Kind' },
              { key: 'language', label: 'Language' },
              { key: 'security_definer', label: 'Security definer' },
              { key: 'owner', label: 'Owner' },
            ]}
          />
        </QueryState>
      )}
      {tab === 'privileges' && (
        <QueryState query={privileges}>
          <DataTable
            rows={privileges.data?.rows}
            columns={[
              { key: 'object_type', label: 'Type' },
              { key: 'object', label: 'Object', className: 'font-mono' },
              { key: 'grantee', label: 'Grantee' },
              { key: 'privilege', label: 'Privilege' },
              { key: 'grantable', label: 'With grant option' },
            ]}
          />
        </QueryState>
      )}
    </div>
  )
}

function Explorer({ id }: { id: string }) {
  const databases = usePg(id, 'databases')
  const [database, setDatabase] = useState<string>()
  const [schema, setSchema] = useState<string>()
  const schemas = usePg(id, 'schemas', { database }, { enabled: Boolean(database) })

  return (
    <div className="grid gap-4 lg:grid-cols-[18rem_1fr]">
      <div className="space-y-4">
        <Card className="space-y-2">
          <CardTitle>Databases</CardTitle>
          <QueryState query={databases}>
            <DataTable
              rows={databases.data?.rows}
              rowKey={(r) => str(r.name)}
              selectedKey={database}
              onRowClick={(r) => {
                if (r.can_connect === false) return
                setDatabase(str(r.name))
                setSchema(undefined)
              }}
              columns={[
                {
                  key: 'name',
                  label: 'Name',
                  render: (r) => (
                    <span className={r.can_connect === false ? 'text-muted-foreground' : 'font-mono'}>{str(r.name)}</span>
                  ),
                },
                { key: 'size_bytes', label: 'Size', render: bytes('size_bytes') },
              ]}
            />
          </QueryState>
        </Card>
        {database && (
          <Card className="space-y-2">
            <CardTitle>Schemas</CardTitle>
            <QueryState query={schemas}>
              <DataTable
                rows={schemas.data?.rows}
                rowKey={(r) => str(r.name)}
                selectedKey={schema}
                onRowClick={(r) => setSchema(str(r.name))}
                columns={[
                  {
                    key: 'name',
                    label: 'Name',
                    render: (r) => (
                      <span className={`font-mono ${r.system ? 'text-muted-foreground' : ''}`}>{str(r.name)}</span>
                    ),
                  },
                  { key: 'relations', label: 'Objects' },
                ]}
              />
            </QueryState>
          </Card>
        )}
      </div>
      <div>
        {database && schema ? (
          <SchemaView key={`${database}/${schema}`} id={id} database={database} schema={schema} />
        ) : (
          <p className="text-sm text-muted-foreground">
            {database ? 'Pick a schema.' : 'Pick a database to browse its schemas.'}
          </p>
        )}
      </div>
    </div>
  )
}

// ------------------------------------------------------------------ roles

function Roles({ ep }: { ep: PgEndpoint }) {
  const id = ep.id
  const roles = usePg(id, 'roles')
  const databases = usePg(id, 'databases')
  const canRoles = ep.permissions.includes('postgres.role.manage')
  const canPrivs = ep.permissions.includes('postgres.privilege.manage')
  const mayChange = (canRoles || canPrivs) && !ep.changes_blocked
  const dbPrivs = usePg(id, 'database_privileges')
  const [showBuiltin, setShowBuiltin] = useState(false)
  const flags = (r: Row) =>
    (
      [
        ['superuser', 'superuser'],
        ['create_role', 'create role'],
        ['create_db', 'create db'],
        ['replication', 'replication'],
        ['bypass_rls', 'bypass RLS'],
      ] as const
    )
      .filter(([k]) => r[k])
      .map(([, label]) => label)
      .join(', ') || '—'
  const roleRows = roles.data?.rows.filter((r) => showBuiltin || !r.builtin)

  const roleColumns: Column[] = [
    { key: 'name', label: 'Name', className: 'font-mono' },
    { key: 'can_login', label: 'Can log in' },
    { key: 'flags', label: 'Attributes', render: flags },
    { key: 'member_of', label: 'Member of' },
    {
      key: 'connection_limit',
      label: 'Conn. limit',
      render: (r) => (r.connection_limit === -1 ? 'none' : String(r.connection_limit)),
    },
    { key: 'valid_until', label: 'Password expires' },
  ]
  if (mayChange && canRoles) {
    roleColumns.push({ key: 'actions', label: '', render: (r) => <RoleActions endpointId={id} row={r} /> })
  }

  return (
    <div className="space-y-4">
      {(canRoles || canPrivs) && ep.changes_blocked && <ChangesBlocked reason={ep.changes_blocked} />}
      {mayChange && canRoles && <CreateUser endpointId={id} />}
      <Card className="space-y-2">
        <div className="flex items-center justify-between">
          <CardTitle>Users and roles</CardTitle>
          <label className="flex items-center gap-2 text-xs text-muted-foreground">
            <input type="checkbox" checked={showBuiltin} onChange={(e) => setShowBuiltin(e.target.checked)} />
            Show built-in pg_ roles
          </label>
        </div>
        <QueryState query={roles}>
          <DataTable rows={roleRows} rowKey={(r) => str(r.name)} columns={roleColumns} />
        </QueryState>
      </Card>
      <Card className="space-y-2">
        <CardTitle>Database privileges</CardTitle>
        <QueryState query={dbPrivs}>
          <DataTable
            rows={dbPrivs.data?.rows}
            columns={[
              { key: 'database', label: 'Database', className: 'font-mono' },
              { key: 'grantee', label: 'Grantee' },
              { key: 'privilege', label: 'Privilege' },
              { key: 'grantable', label: 'With grant option' },
            ]}
          />
        </QueryState>
        <p className="text-xs text-muted-foreground">Schema, table and sequence privileges are in the Explorer, per schema.</p>
      </Card>
      {mayChange && canRoles && <MembershipForm endpointId={id} />}
      {mayChange && canPrivs && (
        <PrivilegeForm
          endpointId={id}
          databases={(databases.data?.rows ?? []).filter((r) => r.can_connect !== false).map((r) => str(r.name))}
        />
      )}
    </div>
  )
}

// ------------------------------------------------------------------ activity

const AUTO_REFRESH_MS = 10_000

function Activity({ ep }: { ep: PgEndpoint }) {
  const id = ep.id
  const canCancel = ep.permissions.includes('postgres.query.cancel')
  const [auto, setAuto] = useState(false)
  const [idle, setIdle] = useState(false)
  const opts = { refetchInterval: auto ? AUTO_REFRESH_MS : (false as const) }
  const sessions = usePg(id, 'sessions', {}, opts)
  const locks = usePg(id, 'locks', {}, opts)
  const rows = sessions.data?.rows.filter((r) => idle || (r.state !== 'idle' && r.backend_type === 'client backend'))
  const blockedBy = (r: Row) => {
    const b = r.blocked_by
    return Array.isArray(b) && b.length ? <span className="font-medium text-destructive">{b.join(', ')}</span> : '—'
  }
  const seconds = (r: Row) => (typeof r.query_seconds === 'number' ? `${r.query_seconds.toFixed(1)} s` : '—')
  const query = (r: Row) => (
    <code className="block max-w-xl truncate text-xs" title={str(r.query)}>
      {str(r.query)}
    </code>
  )

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3">
        <Button
          variant="secondary"
          onClick={() => {
            void sessions.refetch()
            void locks.refetch()
          }}
          disabled={sessions.isFetching || locks.isFetching}
        >
          <RefreshCw className="size-4" aria-hidden />
          Refresh
        </Button>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={auto} onChange={(e) => setAuto(e.target.checked)} />
          Auto-refresh every 10 s
        </label>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={idle} onChange={(e) => setIdle(e.target.checked)} />
          Show idle and background sessions
        </label>
        <span className="text-xs text-muted-foreground">Viewing activity is recorded in the audit log.</span>
      </div>
      <Card className="space-y-2">
        <CardTitle>Sessions</CardTitle>
        <QueryState query={sessions}>
          <DataTable
            rows={rows}
            empty="No active sessions."
            columns={[
              { key: 'pid', label: 'PID' },
              { key: 'username', label: 'User' },
              { key: 'database', label: 'Database' },
              { key: 'application_name', label: 'Application' },
              { key: 'client_addr', label: 'Client' },
              { key: 'state', label: 'State' },
              { key: 'wait', label: 'Waiting on', render: (r) => [r.wait_event_type, r.wait_event].filter(Boolean).join(': ') || '—' },
              { key: 'query_seconds', label: 'Running', render: seconds },
              { key: 'blocked_by', label: 'Blocked by', render: blockedBy },
              { key: 'query', label: 'Query', render: query },
              ...(canCancel
                ? [
                    {
                      key: 'cancel',
                      label: '',
                      render: (r: Row) =>
                        r.state === 'active' && typeof r.pid === 'number' ? (
                          <CancelButton key={r.pid} endpointId={id} pid={r.pid} />
                        ) : null,
                    },
                  ]
                : []),
            ]}
            rowKey={(r) => String(r.pid)}
          />
        </QueryState>
      </Card>
      <Card className="space-y-2">
        <CardTitle>Lock waits</CardTitle>
        <QueryState query={locks}>
          <DataTable
            rows={locks.data?.rows}
            empty="No sessions are waiting on locks."
            columns={[
              { key: 'pid', label: 'PID' },
              { key: 'username', label: 'User' },
              { key: 'granted', label: 'Holds', render: (r) => (r.granted ? 'holds' : <span className="text-destructive">waits</span>) },
              { key: 'mode', label: 'Mode' },
              { key: 'locktype', label: 'Type' },
              { key: 'relation', label: 'Relation', className: 'font-mono' },
              { key: 'blocked_by', label: 'Blocked by', render: blockedBy },
              { key: 'query_seconds', label: 'Running', render: seconds },
              { key: 'query', label: 'Query', render: query },
            ]}
          />
        </QueryState>
      </Card>
    </div>
  )
}

// ------------------------------------------------------------------ statistics

function Statistics({ id }: { id: string }) {
  const stats = usePg(id, 'database_stats')
  const [database, setDatabase] = useState<string>()
  const sizes = usePg(id, 'table_sizes', { database }, { enabled: Boolean(database) })
  const sizeColumns: Column[] = [
    { key: 'schema', label: 'Schema', className: 'font-mono' },
    { key: 'name', label: 'Table', className: 'font-mono' },
    { key: 'total_bytes', label: 'Total', render: bytes('total_bytes') },
    { key: 'table_bytes', label: 'Table', render: bytes('table_bytes') },
    { key: 'index_bytes', label: 'Indexes', render: bytes('index_bytes') },
    { key: 'estimated_rows', label: 'Rows (est.)' },
  ]

  return (
    <div className="space-y-4">
      <Card className="space-y-2">
        <CardTitle>Databases</CardTitle>
        <QueryState query={stats}>
          <DataTable
            rows={stats.data?.rows}
            rowKey={(r) => str(r.database)}
            selectedKey={database}
            onRowClick={(r) => r.size_bytes !== null && setDatabase(str(r.database))}
            columns={[
              { key: 'database', label: 'Database', className: 'font-mono' },
              { key: 'size_bytes', label: 'Size', render: bytes('size_bytes') },
              { key: 'connections', label: 'Connections' },
              { key: 'cache_hit_percent', label: 'Cache hit %' },
              { key: 'commits', label: 'Commits' },
              { key: 'rollbacks', label: 'Rollbacks' },
              { key: 'deadlocks', label: 'Deadlocks' },
              { key: 'temp_bytes', label: 'Temp files', render: bytes('temp_bytes') },
              { key: 'stats_reset', label: 'Since' },
            ]}
          />
        </QueryState>
        <p className="text-xs text-muted-foreground">Counters are cumulative since the last statistics reset. Click a database for its largest tables.</p>
      </Card>
      {database && (
        <Card className="space-y-2">
          <CardTitle>Largest tables in {database}</CardTitle>
          <QueryState query={sizes}>
            <DataTable rows={sizes.data?.rows} columns={sizeColumns} empty="No tables." />
          </QueryState>
        </Card>
      )}
    </div>
  )
}

// ------------------------------------------------------------------ page

type Tab = 'explorer' | 'users' | 'roles' | 'activity' | 'stats'

export function PostgresEndpointPage() {
  const { id = '' } = useParams()
  const endpoints = usePgEndpoints()
  const ep = endpoints.data?.find((e) => e.id === id)
  const version = usePg<Rows>(id, 'databases').data?.server_version
  const [tab, setTab] = useState<Tab>('explorer')

  if (endpoints.isSuccess && !ep) {
    return (
      <div className="space-y-2">
        <Link to="/postgresql" className="text-sm underline">
          Back to PostgreSQL
        </Link>
        <p className="text-sm">Endpoint not found.</p>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      <Link to="/postgresql" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:underline">
        <ArrowLeft className="size-4" aria-hidden />
        PostgreSQL
      </Link>
      {ep && (
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-semibold tracking-tight">
            {ep.environment_name} / {ep.cluster_name} / {ep.name}
          </h1>
          <EnvBadges production={ep.is_production} status="active" />
          <span className="text-sm text-muted-foreground">
            {ep.host}:{ep.port}
            {version ? ` · PostgreSQL ${formatVersion(version)}` : ''}
          </span>
        </div>
      )}
      <Tabs<Tab>
        tabs={[
          ['explorer', 'Explorer'],
          ['users', 'Users'],
          ['roles', 'Roles & privileges'],
          ['activity', 'Activity'],
          ['stats', 'Statistics'],
        ]}
        value={tab}
        onChange={setTab}
      />
      {tab === 'explorer' && <Explorer id={id} />}
      {tab === 'users' && ep && <UsersTab ep={ep} />}
      {tab === 'roles' && ep && <Roles ep={ep} />}
      {tab === 'activity' && ep && <Activity ep={ep} />}
      {tab === 'stats' && <Statistics id={id} />}
    </div>
  )
}
