import { ArrowLeft, RefreshCw } from 'lucide-react'
import { useState } from 'react'
import { Link, useParams } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText } from '@/components/ui/form'
import { Tabs } from '@/components/ui/tabs'
import { errorText } from '@/features/employees/errors'
import { EnvBadges } from '@/features/environments/badges'
import { type KafkaEndpoint, type KafkaOneRow, useKafka, useKafkaEndpoints } from '@/features/kafka/api'
import { CreateAcl, DeleteAcl, NewTopic, ResetOffsets, TopicActions } from '@/features/kafka/Changes'
import { KafkaUsersTab } from '@/features/kafka/Users'
import { ChangesBlocked } from '@/features/postgres/Changes'
import type { Row } from '@/features/postgres/api'
import { DataTable, QueryState } from '@/features/postgres/DataTable'

const num = (v: unknown) => (typeof v === 'number' ? v : 0)
const n = (v: unknown) => (typeof v === 'number' ? v.toLocaleString() : '—')
const ids = (v: unknown) => (Array.isArray(v) ? v.join(', ') : '—')
const warn = (bad: boolean, text: string) => (bad ? <span className="text-destructive">{text}</span> : text)

function Pairs({ data }: { data: Record<string, unknown> | null | undefined }) {
  if (!data) return null
  return (
    <dl className="grid gap-x-4 gap-y-1 text-sm sm:grid-cols-[minmax(10rem,auto)_1fr]">
      {Object.entries(data).map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="font-mono text-xs text-muted-foreground">{k}</dt>
          <dd className="font-mono text-xs break-all">{v === null || v === undefined ? '—' : Array.isArray(v) ? v.join(', ') : String(v)}</dd>
        </div>
      ))}
    </dl>
  )
}

// ------------------------------------------------------------------ cluster

function Cluster({ id, cluster }: { id: string; cluster: ReturnType<typeof useKafka<KafkaOneRow>> }) {
  const row = cluster.data?.row
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card className="space-y-2">
        <div className="flex items-center justify-between">
          <CardTitle>Cluster</CardTitle>
          <Button variant="secondary" className="px-2 py-1" onClick={() => void cluster.refetch()} aria-label="Refresh">
            <RefreshCw className="size-4" aria-hidden />
          </Button>
        </div>
        <QueryState query={cluster}>
          {row && (
            <>
              {row.redpanda_detected === true && (
                <ErrorText>
                  These brokers are Redpanda, but the cluster is registered as Kafka. An Admin can switch the cluster to Redpanda
                  on the Environments page and set the endpoint&apos;s Admin API port, so users and versions work.
                </ErrorText>
              )}
              <Pairs
                data={{
                  'Cluster ID': row.cluster_id,
                  Controller: row.controller_id,
                  Topics: row.topics,
                  ...(row.version ? { Version: row.version } : {}),
                }}
              />
              <DataTable
                rows={row.brokers as Row[]}
                rowKey={(r) => String(r.id)}
                columns={[
                  { key: 'id', label: 'Broker' },
                  { key: 'host', label: 'Host', className: 'font-mono text-xs' },
                  { key: 'port', label: 'Port' },
                  { key: 'rack', label: 'Rack' },
                  { key: 'controller', label: 'Controller' },
                ]}
              />
            </>
          )}
        </QueryState>
      </Card>
      <div className="space-y-4">
        {row?.health != null && (
          <Card className="space-y-2">
            <CardTitle>Health (Redpanda Admin API)</CardTitle>
            <Pairs data={row.health as Record<string, unknown>} />
          </Card>
        )}
        <Card className="space-y-2">
          <CardTitle>Broker settings</CardTitle>
          <QueryState query={cluster}>
            {row && Object.keys((row.broker_config as object) ?? {}).length > 0 ? (
              <Pairs data={row.broker_config as Record<string, unknown>} />
            ) : (
              <p className="text-sm text-muted-foreground">Not available to this login.</p>
            )}
          </QueryState>
        </Card>
        {id && row?.engine === 'redpanda' && row.version == null && (
          <p className="text-xs text-muted-foreground">Add the Admin API port to the endpoint to see the version and health.</p>
        )}
      </div>
    </div>
  )
}

const may = (ep: KafkaEndpoint | undefined, permission: string) => Boolean(ep?.permissions.includes(permission) && !ep.changes_blocked)
const blocked = (ep: KafkaEndpoint | undefined, permission: string) =>
  ep?.permissions.includes(permission) && ep.changes_blocked ? <ChangesBlocked reason={ep.changes_blocked} /> : null

// ------------------------------------------------------------------ topics

function TopicDetail({ id, ep, topic, onDeleted }: { id: string; ep?: KafkaEndpoint; topic: string; onDeleted: () => void }) {
  const detail = useKafka<KafkaOneRow>(id, 'topic', { topic })
  const [all, setAll] = useState(false)
  const row = detail.data?.row
  const configs = ((row?.configs as Row[]) ?? []).filter((c) => all || !c.is_default)
  return (
    <Card className="space-y-3">
      <CardTitle className="font-mono">{topic}</CardTitle>
      <QueryState query={detail}>
        {row && (
          <>
            <DataTable
              rows={row.partitions as Row[]}
              rowKey={(r) => String(r.partition)}
              columns={[
                { key: 'partition', label: 'Partition' },
                { key: 'leader', label: 'Leader', render: (r) => warn(num(r.leader) < 0, num(r.leader) < 0 ? 'offline' : String(r.leader)) },
                { key: 'replicas', label: 'Replicas', render: (r) => ids(r.replicas) },
                { key: 'isr', label: 'In sync', render: (r) => warn(r.under_replicated === true, ids(r.isr)) },
                { key: 'earliest_offset', label: 'Earliest', render: (r) => n(r.earliest_offset) },
                { key: 'latest_offset', label: 'Latest', render: (r) => n(r.latest_offset) },
                { key: 'messages', label: 'Messages', render: (r) => n(r.messages) },
              ]}
            />
            {row.truncated === true && <p className="text-xs text-muted-foreground">Showing the first 2000 partitions.</p>}
            <div className="flex items-center justify-between">
              <div className="text-sm font-medium">Settings</div>
              <label className="flex items-center gap-1.5 text-sm">
                <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
                Include defaults
              </label>
            </div>
            <DataTable
              rows={configs}
              empty="Every setting is at its default."
              rowKey={(r) => String(r.name)}
              columns={[
                { key: 'name', label: 'Setting', className: 'font-mono text-xs' },
                { key: 'value', label: 'Value', className: 'font-mono text-xs break-all' },
                { key: 'source', label: 'Source' },
              ]}
            />
            {may(ep, 'kafka.topic.manage') && (
              <TopicActions
                endpointId={id}
                topic={topic}
                partitions={(row.partitions as Row[]).length}
                current={Object.fromEntries(((row.configs as Row[]) ?? []).map((c) => [String(c.name), c.value == null ? '' : String(c.value)]))}
                onDeleted={onDeleted}
              />
            )}
          </>
        )}
      </QueryState>
    </Card>
  )
}

function Topics({ id, ep }: { id: string; ep?: KafkaEndpoint }) {
  const [internal, setInternal] = useState(false)
  const [filter, setFilter] = useState('')
  const [selected, setSelected] = useState<string>()
  const topics = useKafka(id, 'topics', internal ? { internal: '1' } : {})
  const rows = (topics.data?.rows ?? []).filter((r) => String(r.name).toLowerCase().includes(filter.toLowerCase()))
  return (
    <div className="space-y-4">
      {blocked(ep, 'kafka.topic.manage')}
      {may(ep, 'kafka.topic.manage') && <NewTopic endpointId={id} onCreated={setSelected} />}
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]">
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <input
            className="flex-1 rounded-md border border-border bg-card px-3 py-2 text-sm"
            placeholder="Filter topics"
            aria-label="Filter topics"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
          <label className="flex items-center gap-1.5 text-sm">
            <input type="checkbox" checked={internal} onChange={(e) => setInternal(e.target.checked)} />
            Internal topics
          </label>
        </div>
        <QueryState query={topics}>
          <DataTable
            rows={topics.data ? rows : undefined}
            rowKey={(r) => String(r.name)}
            selectedKey={selected}
            onRowClick={(r) => setSelected(String(r.name))}
            empty="No topics."
            columns={[
              { key: 'name', label: 'Topic', className: 'font-mono text-xs' },
              { key: 'partitions', label: 'Partitions' },
              { key: 'replication_factor', label: 'RF' },
              { key: 'under_replicated', label: 'Under-replicated', render: (r) => warn(num(r.under_replicated) > 0, String(r.under_replicated)) },
              { key: 'offline', label: 'Offline', render: (r) => warn(num(r.offline) > 0, String(r.offline)) },
            ]}
          />
        </QueryState>
      </Card>
      {selected && <TopicDetail key={selected} id={id} ep={ep} topic={selected} onDeleted={() => setSelected(undefined)} />}
    </div>
    </div>
  )
}

// ------------------------------------------------------------------ consumer groups

function GroupDetail({ id, ep, group }: { id: string; ep?: KafkaEndpoint; group: string }) {
  const [live, setLive] = useState(false)
  const detail = useKafka<KafkaOneRow>(id, 'group', { group }, { refetchInterval: live ? 5000 : false })
  const row = detail.data?.row
  return (
    <Card className="space-y-3">
      <div className="flex items-center justify-between">
        <CardTitle className="font-mono">{group}</CardTitle>
        <label className="flex items-center gap-1.5 text-sm">
          <input type="checkbox" checked={live} onChange={(e) => setLive(e.target.checked)} />
          Refresh every 5 s
        </label>
      </div>
      <QueryState query={detail}>
        {row && (
          <>
            <Pairs data={{ State: row.state, Assignor: row.assignor || '—', Coordinator: row.coordinator, 'Total lag': n(row.total_lag) }} />
            <div className="text-sm font-medium">Members</div>
            <DataTable
              rows={row.members as Row[]}
              empty="No active members."
              rowKey={(r) => String(r.member_id)}
              columns={[
                { key: 'client_id', label: 'Client' },
                { key: 'host', label: 'Host', className: 'font-mono text-xs' },
                { key: 'assignment', label: 'Partitions', className: 'font-mono text-xs' },
              ]}
            />
            <div className="text-sm font-medium">Offsets and lag</div>
            <DataTable
              rows={row.offsets as Row[]}
              empty="No committed offsets."
              rowKey={(r) => `${String(r.topic)}-${String(r.partition)}`}
              columns={[
                { key: 'topic', label: 'Topic', className: 'font-mono text-xs' },
                { key: 'partition', label: 'Partition' },
                { key: 'committed', label: 'Committed', render: (r) => n(r.committed) },
                { key: 'latest_offset', label: 'Latest', render: (r) => n(r.latest_offset) },
                { key: 'lag', label: 'Lag', render: (r) => n(r.lag) },
              ]}
            />
            {may(ep, 'kafka.group.manage') && (
              <ResetOffsets
                endpointId={id}
                group={group}
                topics={[...new Set((row.offsets as Row[]).map((o) => String(o.topic)))]}
                active={(row.members as Row[]).length > 0}
              />
            )}
          </>
        )}
      </QueryState>
    </Card>
  )
}

function Groups({ id, ep }: { id: string; ep?: KafkaEndpoint }) {
  const groups = useKafka(id, 'groups')
  const [selected, setSelected] = useState<string>()
  return (
    <div className="space-y-4">
      {blocked(ep, 'kafka.group.manage')}
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)]">
      <Card className="space-y-2">
        <CardTitle>Consumer groups</CardTitle>
        <QueryState query={groups}>
          <DataTable
            rows={groups.data?.rows}
            rowKey={(r) => String(r.group)}
            selectedKey={selected}
            onRowClick={(r) => setSelected(String(r.group))}
            empty="No consumer groups."
            columns={[
              { key: 'group', label: 'Group', className: 'font-mono text-xs' },
              { key: 'state', label: 'State' },
              { key: 'type', label: 'Type' },
            ]}
          />
        </QueryState>
      </Card>
      {selected && <GroupDetail key={selected} id={id} ep={ep} group={selected} />}
    </div>
    </div>
  )
}

const ACL_OPS = ['READ', 'WRITE', 'DESCRIBE', 'DESCRIBE_CONFIGS', 'CREATE']

function Acls({ id, ep }: { id: string; ep?: KafkaEndpoint }) {
  const acls = useKafka(id, 'acls')
  const manage = may(ep, 'kafka.acl.manage')
  return (
    <div className="space-y-4">
      {blocked(ep, 'kafka.acl.manage')}
      {manage && acls.data?.enabled !== false && <CreateAcl endpointId={id} />}
    <Card className="space-y-2">
      <CardTitle>ACLs</CardTitle>
      <QueryState query={acls}>
        {acls.data?.enabled === false ? (
          <p className="text-sm text-muted-foreground">ACLs aren&apos;t enabled on this cluster (no authorizer).</p>
        ) : (
          <DataTable
            rows={acls.data?.rows}
            empty="No ACLs (or no authorizer on this cluster)."
            columns={[
              { key: 'principal', label: 'Principal', className: 'font-mono text-xs' },
              { key: 'permission', label: 'Effect' },
              { key: 'operation', label: 'Operation' },
              { key: 'resource_type', label: 'Resource' },
              { key: 'resource', label: 'Name', className: 'font-mono text-xs' },
              { key: 'pattern', label: 'Pattern' },
              { key: 'host', label: 'Host' },
              ...(manage
                ? [
                    {
                      key: '_remove',
                      label: '',
                      render: (r: Row) =>
                        ACL_OPS.includes(String(r.operation)) && ['TOPIC', 'GROUP'].includes(String(r.resource_type)) ? (
                          <DeleteAcl endpointId={id} acl={r} />
                        ) : null,
                    },
                  ]
                : []),
            ]}
          />
        )}
      </QueryState>
    </Card>
    </div>
  )
}

// ------------------------------------------------------------------ page

type Tab = 'cluster' | 'topics' | 'groups' | 'users' | 'acls'

export function KafkaEndpointPage() {
  const { id = '' } = useParams()
  const endpoints = useKafkaEndpoints()
  const ep: KafkaEndpoint | undefined = endpoints.data?.find((e) => e.id === id)
  const cluster = useKafka<KafkaOneRow>(id, 'cluster')
  const [tab, setTab] = useState<Tab>('topics')

  if (endpoints.isSuccess && !ep) {
    return (
      <div className="space-y-2">
        <Link to="/kafka" className="text-sm underline">
          Back to Kafka / Redpanda
        </Link>
        <p className="text-sm">Endpoint not found.</p>
      </div>
    )
  }

  const row = cluster.data?.row
  return (
    <div className="space-y-4">
      <Link to="/kafka" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:underline">
        <ArrowLeft className="size-4" aria-hidden />
        Kafka / Redpanda
      </Link>
      {ep && (
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-semibold tracking-tight">
            {ep.environment_name} / {ep.cluster_name} / {ep.name}
          </h1>
          <EnvBadges production={ep.is_production} status="active" />
          <span className="text-sm text-muted-foreground">
            {ep.engine === 'redpanda' ? 'Redpanda' : 'Kafka'} · {ep.host}:{ep.port}
            {row ? ` · ${Array.isArray(row.brokers) ? row.brokers.length : 0} broker(s)${row.version ? ` · ${String(row.version)}` : ''}` : ''}
          </span>
        </div>
      )}
      {cluster.isError && <ErrorText>{errorText(cluster.error)}</ErrorText>}
      <Tabs<Tab>
        tabs={[
          ['topics', 'Topics'],
          ['groups', 'Consumer groups'],
          ['cluster', 'Cluster & brokers'],
          ['users', 'Users'],
          ['acls', 'ACLs'],
        ]}
        value={tab}
        onChange={setTab}
      />
      {tab === 'cluster' && <Cluster id={id} cluster={cluster} />}
      {tab === 'topics' && <Topics id={id} ep={ep} />}
      {tab === 'groups' && <Groups id={id} ep={ep} />}
      {tab === 'users' && ep && <KafkaUsersTab ep={ep} />}
      {tab === 'acls' && <Acls id={id} ep={ep} />}
    </div>
  )
}
