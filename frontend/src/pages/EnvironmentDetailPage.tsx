import { ArrowLeft, Plus } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Link, useParams } from 'react-router'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import {
  type StatusTarget,
  useConnectionTest,
  useCreateCluster,
  useEnvironment,
  useSetStatus,
  useSwitchEngine,
  useUpdateEnvironment,
} from '@/features/environments/api'
import { EnvBadges, HealthBadge, StatusBadge } from '@/features/environments/badges'
import { SecretLocation } from '@/features/environments/SecretLocation'
import { DeleteButton, DeletePanel } from '@/features/environments/DeleteEnvironment'
import { EndpointForm } from '@/features/environments/EndpointForm'
import { type ClusterInfo, type EndpointInfo, type EnvironmentDetail, ENGINES, engineLabel, type Status } from '@/types/environments'

const select = 'block w-full rounded-md border border-border bg-background px-3 py-2 text-sm'

function StatusActions({ target, status, label }: { target: StatusTarget; status: Status; label: string }) {
  const set = useSetStatus()
  const go = (next: Status, confirm?: string) => {
    if (confirm && !window.confirm(confirm)) return
    set.mutate({ ...target, status: next })
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-2">
      {status === 'active' && (
        <Button variant="secondary" disabled={set.isPending} onClick={() => go('disabled', `Disable this ${label}? Nothing can use it until it's re-enabled.`)}>
          Disable
        </Button>
      )}
      {status === 'disabled' && (
        <Button variant="secondary" disabled={set.isPending} onClick={() => go('active')}>
          Enable
        </Button>
      )}
      {status !== 'archived' ? (
        <Button variant="danger" disabled={set.isPending} onClick={() => go('archived', `Archive this ${label}? It becomes hidden and read-only; you can restore it later.`)}>
          Archive
        </Button>
      ) : (
        <Button variant="secondary" disabled={set.isPending} onClick={() => go('disabled')}>
          Restore (disabled)
        </Button>
      )}
      {set.isError && <ErrorText>{errorText(set.error)}</ErrorText>}
    </span>
  )
}

function EditEnvironment({ env, onDone }: { env: EnvironmentDetail; onDone: () => void }) {
  const update = useUpdateEnvironment(env.id)
  const [name, setName] = useState(env.name)
  const [description, setDescription] = useState(env.description)
  const [prod, setProd] = useState(env.is_production)
  function onSubmit(e: FormEvent) {
    e.preventDefault()
    const changes = {
      ...(name !== env.name && { name }),
      ...(description !== env.description && { description }),
      ...(prod !== env.is_production && { is_production: prod }),
    }
    update.mutate(changes, { onSuccess: onDone })
  }
  return (
    <form onSubmit={onSubmit} className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field id="edit-env-name" label="Name">
          <Input id="edit-env-name" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field id="edit-env-desc" label="Description">
          <Input id="edit-env-desc" value={description} onChange={(e) => setDescription(e.target.value)} />
        </Field>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={prod} onChange={(e) => setProd(e.target.checked)} />
        Production environment (stricter protection; changing this needs organization-wide rights)
      </label>
      {update.isError && <ErrorText>{errorText(update.error)}</ErrorText>}
      <div className="flex gap-2">
        <Button type="submit" disabled={!name.trim() || update.isPending}>
          Save
        </Button>
        <Button type="button" variant="secondary" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  )
}

function AddCluster({ envId }: { envId: string }) {
  const create = useCreateCluster(envId)
  const [name, setName] = useState('')
  const [engine, setEngine] = useState('postgresql')
  function onSubmit(e: FormEvent) {
    e.preventDefault()
    create.mutate({ name, engine, description: '' }, { onSuccess: () => setName('') })
  }
  return (
    <Card className="space-y-3">
      <CardTitle>Add a cluster</CardTitle>
      <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[2fr_1fr_auto] sm:items-end">
        <Field id="cl-name" label="Name">
          <Input id="cl-name" value={name} onChange={(e) => setName(e.target.value)} placeholder="e.g. main-postgres" />
        </Field>
        <Field id="cl-engine" label="Engine">
          <select id="cl-engine" className={select} value={engine} onChange={(e) => setEngine(e.target.value)}>
            {ENGINES.map((x) => (
              <option key={x.value} value={x.value}>
                {x.label}
              </option>
            ))}
          </select>
        </Field>
        <Button type="submit" disabled={!name.trim() || create.isPending}>
          <Plus className="size-4" aria-hidden />
          Add
        </Button>
      </form>
      {create.isError && <ErrorText>{errorText(create.error)}</ErrorText>}
    </Card>
  )
}

function TestButton({ envId, endpoint }: { envId: string; endpoint: EndpointInfo }) {
  const { start, job, running } = useConnectionTest(envId)
  return (
    <span className="inline-flex items-center gap-2">
      <Button variant="secondary" disabled={running || endpoint.effective_status !== 'active'} onClick={() => start.mutate(endpoint.id)}>
        {running ? 'Testing…' : 'Test connection'}
      </Button>
      {start.isError && <ErrorText>{errorText(start.error)}</ErrorText>}
      {job?.state === 'failed' && <ErrorText>{job.error ?? 'The test could not run.'}</ErrorText>}
    </span>
  )
}

function SwitchEngine({ cluster }: { cluster: ClusterInfo }) {
  const sw = useSwitchEngine()
  const to = cluster.engine === 'kafka' ? 'redpanda' : 'kafka'
  const note =
    to === 'redpanda'
      ? 'Set each endpoint\'s Admin API port afterwards (normally 9644) so users and versions work.'
      : 'Each endpoint\'s Admin API port is removed (Redpanda only).'
  return (
    <span className="inline-flex flex-col items-end gap-1">
      <Button
        variant="secondary"
        className="px-2 py-1 text-xs"
        disabled={sw.isPending}
        title="Kafka and Redpanda use the same protocol: endpoints, logins and history stay."
        onClick={() =>
          window.confirm(`Switch ${cluster.name} to ${engineLabel(to)}? ${note}`) &&
          sw.mutate({ clusterId: cluster.id, engine: to })
        }
      >
        Switch to {engineLabel(to)}
      </Button>
      {sw.isError && <ErrorText>{errorText(sw.error)}</ErrorText>}
    </span>
  )
}

function ClusterCard({ envId, cluster, readOnly }: { envId: string; cluster: ClusterInfo; readOnly: boolean }) {
  const [editing, setEditing] = useState<string | null>(null) // endpoint id, or 'new'
  const canManage = cluster.can_manage && !readOnly && cluster.status !== 'archived'
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <CardTitle>{cluster.name}</CardTitle>
          <span className="text-sm text-muted-foreground">{engineLabel(cluster.engine)}</span>
          <StatusBadge status={cluster.status} />
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {canManage && (cluster.engine === 'kafka' || cluster.engine === 'redpanda') && <SwitchEngine cluster={cluster} />}
          {cluster.can_manage && !readOnly && <StatusActions target={{ kind: 'clusters', id: cluster.id }} status={cluster.status} label="cluster" />}
        </div>
      </div>
      {cluster.endpoints.length === 0 && editing !== 'new' && (
        <p className="text-sm text-muted-foreground">No endpoints {canManage ? 'yet' : 'visible to you'}.</p>
      )}
      <ul className="divide-y divide-border text-sm">
        {cluster.endpoints.map((ep) =>
          editing === ep.id ? (
            <li key={ep.id} className="py-2">
              <EndpointForm clusterId={cluster.id} engine={cluster.engine} endpoint={ep} onDone={() => setEditing(null)} />
            </li>
          ) : (
            <li key={ep.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <div className="min-w-0">
                <div className="flex items-center gap-2 font-medium">
                  {ep.name} <span className="text-xs font-normal text-muted-foreground">{ep.role}</span>
                  <HealthBadge health={ep.health_status} />
                  <StatusBadge status={ep.effective_status} />
                </div>
                <div className="font-mono text-xs text-muted-foreground">
                  {ep.host}:{ep.port}
                  {ep.username && ` · user ${ep.username}`}
                  {ep.database && ` · db ${ep.database}`}
                  {ep.admin_port && ` · admin :${ep.admin_port}`}
                  {` · TLS ${ep.tls_mode === 'disable' ? 'off' : ep.tls_mode}`}
                  {ep.sasl_mechanism && ` · SASL ${ep.sasl_mechanism}`}
                  {ep.engine_version && ` · ${ep.engine_version}`}
                </div>
                {ep.health_checked_at && (
                  <div className={`text-xs ${ep.health_status === 'unhealthy' ? 'text-destructive' : 'text-muted-foreground'}`}>
                    {ep.health_detail} (checked {new Date(ep.health_checked_at).toLocaleString()})
                  </div>
                )}
                <div className="text-xs text-muted-foreground">
                  {ep.secret_ref
                    ? `Password: Infisical ${ep.secret_ref.project}/${ep.secret_ref.environment}${ep.secret_ref.path}#${ep.secret_ref.key}`
                    : ep.has_secret
                      ? 'Password: stored in Infisical'
                      : 'No password reference'}
                </div>
                {ep.manage_username && ep.manage_secret_ref && (
                  <div className="text-xs text-muted-foreground">
                    Management login: {ep.manage_username}, password in Infisical {ep.manage_secret_ref.project}/
                    {ep.manage_secret_ref.environment}
                    {ep.manage_secret_ref.path}#{ep.manage_secret_ref.key}
                  </div>
                )}
              </div>
              {(ep.can_manage || ep.can_test) && !readOnly && (
                <span className="inline-flex flex-wrap gap-2">
                  {ep.can_test && <TestButton envId={envId} endpoint={ep} />}
                  {ep.can_manage && ep.status !== 'archived' && canManage && (
                    <Button variant="secondary" onClick={() => setEditing(ep.id)}>
                      Edit
                    </Button>
                  )}
                  {ep.can_manage && <StatusActions target={{ kind: 'endpoints', id: ep.id }} status={ep.status} label="endpoint" />}
                </span>
              )}
            </li>
          ),
        )}
      </ul>
      {canManage &&
        (editing === 'new' ? (
          <EndpointForm clusterId={cluster.id} engine={cluster.engine} onDone={() => setEditing(null)} />
        ) : (
          <Button variant="secondary" onClick={() => setEditing('new')}>
            <Plus className="size-4" aria-hidden />
            Add endpoint
          </Button>
        ))}
    </Card>
  )
}

export function EnvironmentDetailPage() {
  const { id } = useParams()
  const env = useEnvironment(id)
  const [editing, setEditing] = useState(false)
  const [deleting, setDeleting] = useState(false)

  if (env.isError) return <ErrorText>{errorText(env.error)}</ErrorText>
  if (!env.data) return null
  const e = env.data
  const archived = e.status === 'archived'

  return (
    <div className="max-w-5xl space-y-4">
      <Link to="/environments" className="inline-flex items-center gap-1 text-sm text-muted-foreground hover:underline">
        <ArrowLeft className="size-4" aria-hidden /> Environments
      </Link>
      <Card className="space-y-3">
        {editing ? (
          <EditEnvironment env={e} onDone={() => setEditing(false)} />
        ) : (
          <>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h1 className="flex items-center gap-3 text-xl font-semibold tracking-tight">
                {e.name} <EnvBadges production={e.is_production} status={e.status} />
              </h1>
              {e.can_manage && (
                <span className="inline-flex flex-wrap gap-2">
                  {!archived && (
                    <Button variant="secondary" onClick={() => setEditing(true)}>
                      Edit
                    </Button>
                  )}
                  <StatusActions target={{ kind: 'environments', id: e.id }} status={e.status} label="environment" />
                  {e.can_set_secret_scope && !deleting && <DeleteButton onClick={() => setDeleting(true)} />}
                </span>
              )}
            </div>
            <CardDescription>
              {e.description || 'No description.'} <span className="font-mono">({e.slug})</span>
            </CardDescription>
            {deleting && <DeletePanel env={e} onClose={() => setDeleting(false)} />}
            {archived && <CardDescription>This environment is archived and read-only.</CardDescription>}
            <SecretLocation env={e} />
          </>
        )}
      </Card>

      {e.can_add_clusters && !archived && <AddCluster envId={e.id} />}
      {e.clusters.length === 0 && (
        <Card>
          <CardDescription>No clusters yet.</CardDescription>
        </Card>
      )}
      {e.clusters.map((c) => (
        <ClusterCard key={c.id} envId={e.id} cluster={c} readOnly={archived} />
      ))}
    </div>
  )
}
