import { useState } from 'react'
import { Link } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import {
  type Engine,
  type LinkAccess,
  type LinkKind,
  type Service,
  type ServiceBody,
  useAddLink,
  useCreateService,
  useDeleteService,
  useRemoveLink,
  useServices,
  useUpdateService,
  useWatched,
  ENGINE,
} from '@/features/monitoring/api'
import { Badge } from '@/components/ui/badge'

function HealthBadge({ health }: { health: string }) {
  const variant = health === 'healthy' ? 'ok' : health === 'unhealthy' ? 'fail' : 'muted'
  return <Badge variant={variant}>{health}</Badge>
}

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const KINDS: Record<LinkKind, { label: string; engines: Engine[]; placeholder?: string }> = {
  endpoint: { label: 'Whole endpoint', engines: ['postgresql', 'clickhouse', 'redis', 'kafka', 'redpanda'] },
  database: { label: 'Database', engines: ['postgresql', 'clickhouse'], placeholder: 'billing' },
  topic: { label: 'Topic', engines: ['kafka', 'redpanda'], placeholder: 'orders.v1' },
  consumer_group: { label: 'Consumer group', engines: ['kafka', 'redpanda'], placeholder: 'billing-consumer' },
  redis_db: { label: 'Redis database', engines: ['redis'], placeholder: '0' },
}
const ACCESS: Record<LinkAccess, string> = { read: 'reads', write: 'writes', read_write: 'reads and writes' }

function ServiceForm({ initial, onSave, onCancel, pending, error }: {
  initial?: ServiceBody
  onSave: (b: ServiceBody) => void
  onCancel?: () => void
  pending: boolean
  error: unknown
}) {
  const [name, setName] = useState(initial?.name ?? '')
  const [team, setTeam] = useState(initial?.team ?? '')
  const [description, setDescription] = useState(initial?.description ?? '')
  const id = initial ? 'edit' : 'new'
  return (
    <form
      className="grid gap-2 sm:grid-cols-3"
      onSubmit={(e) => {
        e.preventDefault()
        onSave({ name: name.trim(), team: team.trim() || null, description: description.trim() || null })
      }}
    >
      <Field id={`${id}-svc-name`} label="Service name">
        <Input id={`${id}-svc-name`} value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Field id={`${id}-svc-team`} label="Team (optional)">
        <Input id={`${id}-svc-team`} value={team} maxLength={100} onChange={(e) => setTeam(e.target.value)} />
      </Field>
      <Field id={`${id}-svc-desc`} label="Description (optional)">
        <Input id={`${id}-svc-desc`} value={description} maxLength={500} onChange={(e) => setDescription(e.target.value)} />
      </Field>
      <div className="flex gap-2 sm:col-span-3">
        <Button type="submit" disabled={pending || !name.trim()}>
          {initial ? 'Save' : 'Add service'}
        </Button>
        {onCancel && (
          <Button variant="secondary" onClick={onCancel}>
            Cancel
          </Button>
        )}
      </div>
      {error ? <ErrorText>{errorText(error)}</ErrorText> : null}
    </form>
  )
}

function AddLink({ s }: { s: Service }) {
  const watched = useWatched()
  const add = useAddLink(s.id)
  const [endpoint, setEndpoint] = useState('')
  const [kind, setKind] = useState<LinkKind>('database')
  const [name, setName] = useState('')
  const [access, setAccess] = useState<LinkAccess>('read_write')
  const eps = watched.data ?? []
  const ep = eps.find((e) => e.id === endpoint)
  const kinds = (Object.keys(KINDS) as LinkKind[]).filter((k) => !ep || KINDS[k].engines.includes(ep.engine))
  const kindOk = kinds.includes(kind)
  const needsName = kind !== 'endpoint'
  return (
    <form
      className="grid gap-2 rounded-md border border-border p-3 sm:grid-cols-4"
      onSubmit={(e) => {
        e.preventDefault()
        add.mutate(
          { endpoint_id: endpoint, kind, name: needsName ? name.trim() : '', access },
          { onSuccess: () => setName('') },
        )
      }}
    >
      <Field id={`lk-ep-${s.id}`} label="Endpoint">
        <select id={`lk-ep-${s.id}`} className={select} value={endpoint} onChange={(e) => setEndpoint(e.target.value)}>
          <option value="">Choose…</option>
          {eps.map((e) => (
            <option key={e.id} value={e.id}>
              {e.label} ({ENGINE[e.engine]})
            </option>
          ))}
        </select>
      </Field>
      <Field id={`lk-kind-${s.id}`} label="Uses">
        <select id={`lk-kind-${s.id}`} className={select} value={kindOk ? kind : ''} onChange={(e) => setKind(e.target.value as LinkKind)}>
          {!kindOk && <option value="">Choose…</option>}
          {kinds.map((k) => (
            <option key={k} value={k}>
              {KINDS[k].label}
            </option>
          ))}
        </select>
      </Field>
      <Field id={`lk-name-${s.id}`} label="Name">
        <Input
          id={`lk-name-${s.id}`}
          value={needsName ? name : ''}
          disabled={!needsName}
          maxLength={256}
          placeholder={KINDS[kind].placeholder}
          onChange={(e) => setName(e.target.value)}
        />
      </Field>
      <Field id={`lk-access-${s.id}`} label="Access">
        <select id={`lk-access-${s.id}`} className={select} value={access} onChange={(e) => setAccess(e.target.value as LinkAccess)}>
          <option value="read_write">Reads and writes</option>
          <option value="read">Reads only</option>
          <option value="write">Writes only</option>
        </select>
      </Field>
      <div className="sm:col-span-4">
        <Button type="submit" disabled={add.isPending || !endpoint || !kindOk || (needsName && !name.trim())}>
          Add link
        </Button>
      </div>
      {add.isError && <ErrorText>{errorText(add.error)}</ErrorText>}
    </form>
  )
}

function ServiceCard({ s }: { s: Service }) {
  const [editing, setEditing] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const update = useUpdateService(s.id)
  const remove = useRemoveLink(s.id)
  const del = useDeleteService(s.id)
  return (
    <Card className="space-y-2">
      {editing ? (
        <ServiceForm
          initial={s}
          pending={update.isPending}
          error={update.error}
          onCancel={() => setEditing(false)}
          onSave={(b) => update.mutate(b, { onSuccess: () => setEditing(false) })}
        />
      ) : (
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <CardTitle>{s.name}</CardTitle>
            <p className="text-xs text-muted-foreground">
              {s.team ?? 'No team recorded'}
              {s.description ? ` · ${s.description}` : ''}
            </p>
          </div>
          {s.can_manage && (
            <div className="flex gap-1">
              <Button variant="secondary" onClick={() => setEditing(true)}>
                Edit
              </Button>
              {confirmDelete ? (
                <>
                  <Button variant="danger" disabled={del.isPending} onClick={() => del.mutate(undefined)}>
                    Delete {s.name}
                  </Button>
                  <Button variant="secondary" onClick={() => setConfirmDelete(false)}>
                    Keep
                  </Button>
                </>
              ) : (
                <Button variant="danger" onClick={() => setConfirmDelete(true)}>
                  Delete
                </Button>
              )}
            </div>
          )}
        </div>
      )}
      {del.isError && <ErrorText>{errorText(del.error)}</ErrorText>}
      {s.links.length === 0 && <p className="text-sm text-muted-foreground">No databases recorded{s.hidden_links ? ' that you can see' : ''}.</p>}
      <ul>
        {s.links.map((lk) => (
          <li key={lk.id} className="flex flex-wrap items-center justify-between gap-2 border-t border-border py-1.5 text-sm">
            <span className="min-w-0">
              {ACCESS[lk.access]} {lk.kind === 'endpoint' ? 'the whole endpoint' : <>{KINDS[lk.kind].label.toLowerCase()} <span className="font-mono">{lk.name}</span></>} on{' '}
              <Link className="hover:underline" to={lk.page}>
                {lk.endpoint}
              </Link>
              {lk.is_production && <span className="ml-1 text-xs text-warning">production</span>}
            </span>
            <span className="flex items-center gap-2">
              <HealthBadge health={lk.health} />
              {s.can_manage && (
                <Button variant="secondary" disabled={remove.isPending} onClick={() => remove.mutate(lk.id)} aria-label={`Remove link to ${lk.endpoint}`}>
                  Remove
                </Button>
              )}
            </span>
          </li>
        ))}
      </ul>
      {remove.isError && <ErrorText>{errorText(remove.error)}</ErrorText>}
      {s.hidden_links ? <p className="text-xs text-muted-foreground">{s.hidden_links} more on endpoints you can&apos;t monitor.</p> : null}
      {s.can_manage && <AddLink s={s} />}
    </Card>
  )
}

/** Overview card (Phase 21): services that use the environment's databases; expands to the full list. */
export function ServicesCard({ environmentId }: { environmentId: string }) {
  const services = useServices()
  const [open, setOpen] = useState(false)
  const d = services.data
  const here = (d?.services ?? [])
    .map((s) => ({ s, links: s.links.filter((l) => l.environment_id === environmentId) }))
    .filter((x) => x.links.length > 0)
  return (
    <Card className="space-y-2 p-4">
      <div className="flex items-center justify-between gap-2">
        <CardTitle>Services</CardTitle>
        <Button variant="secondary" className="px-2 py-1 text-xs" onClick={() => setOpen(!open)}>
          {open ? 'Hide all services' : d?.can_create ? 'All services and editing' : 'All services'}
        </Button>
      </div>
      {services.isError && <ErrorText>{errorText(services.error)}</ErrorText>}
      {d && here.length === 0 && <p className="text-sm text-muted-foreground">No services recorded on this environment&apos;s databases.</p>}
      <ul>
        {here.map(({ s, links }) => (
          <li key={s.id} className="flex flex-wrap items-center justify-between gap-2 border-t border-border py-1.5 text-sm first:border-t-0">
            <span className="min-w-0 truncate">
              <span className="font-medium">{s.name}</span>
              {s.team && <span className="text-xs text-muted-foreground"> · {s.team}</span>}
            </span>
            <span className="text-xs text-muted-foreground">
              {links.map((l) => l.endpoint.split(' / ').slice(-1)[0]).join(', ')}
            </span>
          </li>
        ))}
      </ul>
      {open && (
        <div className="border-t border-border pt-3">
          <ServicesTab />
        </div>
      )}
    </Card>
  )
}

export function ServicesTab() {
  const services = useServices()
  const create = useCreateService()
  const [key, setKey] = useState(0)
  const d = services.data
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">Which applications use which databases, topics and consumer groups. Admins record these by hand.</p>
      {d?.can_create && (
        <Card className="space-y-2">
          <CardTitle>Add a service</CardTitle>
          <ServiceForm
            key={key}
            pending={create.isPending}
            error={create.error}
            onSave={(b) => create.mutate(b, { onSuccess: () => setKey(key + 1) })}
          />
        </Card>
      )}
      {services.isError && <ErrorText>{errorText(services.error)}</ErrorText>}
      {d && d.services.length === 0 && <p className="text-sm">No services recorded yet.</p>}
      {(d?.services ?? []).map((s) => (
        <ServiceCard key={s.id} s={s} />
      ))}
    </div>
  )
}
