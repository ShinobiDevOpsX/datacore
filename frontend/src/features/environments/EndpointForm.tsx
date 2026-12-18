import { type FormEvent, useState } from 'react'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { useSaveEndpoint } from '@/features/environments/api'
import type { EndpointInfo, EndpointInput, Engine } from '@/types/environments'

const select = 'block w-full rounded-md border border-border bg-background px-3 py-2 text-sm'

// Common defaults, shown as hints only; never filled in for you (SPEC §3).
const PORT_HINT: Record<Engine, string> = {
  postgresql: 'e.g. 5432',
  clickhouse: 'e.g. 8123 (HTTP)',
  redis: 'e.g. 6379',
  kafka: 'e.g. 9092',
  redpanda: 'e.g. 9092',
}

const blank = (v: string) => (v.trim() ? v.trim() : null)

export function EndpointForm({
  clusterId,
  engine,
  endpoint,
  onDone,
}: {
  clusterId: string
  engine: Engine
  endpoint?: EndpointInfo
  onDone: () => void
}) {
  const save = useSaveEndpoint()
  const ref = endpoint?.secret_ref
  const [f, setF] = useState({
    name: endpoint?.name ?? '',
    host: endpoint?.host ?? '',
    port: endpoint ? String(endpoint.port) : '',
    role: endpoint?.role ?? 'primary',
    tls_mode: endpoint?.tls_mode ?? 'disable',
    database: endpoint?.database ?? '',
    username: endpoint?.username ?? '',
    admin_port: endpoint?.admin_port ? String(endpoint.admin_port) : '',
    superusers: (endpoint?.superusers ?? []).join(' '),
    sasl: endpoint?.sasl_mechanism ?? '',
    ref_project: ref?.project ?? '',
    ref_env: ref?.environment ?? '',
    ref_path: ref?.path ?? '',
    ref_key: ref?.key ?? '',
    m_user: endpoint?.manage_username ?? '',
    m_project: endpoint?.manage_secret_ref?.project ?? '',
    m_env: endpoint?.manage_secret_ref?.environment ?? '',
    m_path: endpoint?.manage_secret_ref?.path ?? '',
    m_key: endpoint?.manage_secret_ref?.key ?? '',
  })
  const [allow, setAllow] = useState(endpoint?.changes_allowed ?? false)
  const [supersSet, setSupersSet] = useState(endpoint?.superusers != null)
  const set = (k: keyof typeof f) => (e: { target: { value: string } }) => setF({ ...f, [k]: e.target.value })
  const hasDb = engine === 'postgresql' || engine === 'clickhouse'
  const isKafka = engine === 'kafka' || engine === 'redpanda'
  const ref_ = {
    project: f.ref_project.trim(),
    environment: f.ref_env.trim(),
    path: f.ref_path.trim(),
    key: f.ref_key.trim(),
  }
  const refParts = Object.values(ref_)
  const refPartial = refParts.some(Boolean) && !refParts.every(Boolean)
  const loginManaged = engine !== 'kafka' && engine !== 'redpanda' ? true : Boolean(f.username.trim())
  const mRef = { project: f.m_project.trim(), environment: f.m_env.trim(), path: f.m_path.trim(), key: f.m_key.trim() }
  const mParts = [f.m_user.trim(), ...Object.values(mRef)]
  const mPartial = loginManaged && mParts.some(Boolean) && !mParts.every(Boolean)
  const mSet = loginManaged && mParts.every(Boolean)

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    const input: EndpointInput = {
      name: f.name.trim(),
      host: f.host.trim(),
      port: Number(f.port),
      role: f.role as EndpointInput['role'],
      tls_mode: f.tls_mode as EndpointInput['tls_mode'],
      database: hasDb ? blank(f.database) : null,
      username: blank(f.username),
      admin_port: engine === 'redpanda' && f.admin_port ? Number(f.admin_port) : null,
      superusers: isKafka && supersSet ? f.superusers.split(/[\s,;]+/).filter(Boolean) : null,
      sasl_mechanism: isKafka && f.sasl ? (f.sasl as EndpointInput['sasl_mechanism']) : null,
      secret_ref: refParts.every(Boolean) ? ref_ : null,
      manage_username: mSet ? f.m_user.trim() : null,
      manage_secret_ref: mSet ? mRef : null,
      changes_allowed: isKafka && !f.username.trim() && allow,
    }
    save.mutate({ clusterId, endpointId: endpoint?.id, input }, { onSuccess: onDone })
  }

  return (
    <form onSubmit={onSubmit} className="space-y-3 rounded-md border border-border p-3" noValidate>
      <div className="grid gap-3 sm:grid-cols-4">
        <Field id={`ep-name-${clusterId}`} label="Name">
          <Input id={`ep-name-${clusterId}`} value={f.name} onChange={set('name')} placeholder="primary" />
        </Field>
        <Field id={`ep-host-${clusterId}`} label="Host (NetBird address or name)">
          <Input id={`ep-host-${clusterId}`} value={f.host} onChange={set('host')} />
        </Field>
        <Field id={`ep-port-${clusterId}`} label="Port">
          <Input id={`ep-port-${clusterId}`} inputMode="numeric" value={f.port} onChange={set('port')} placeholder={PORT_HINT[engine]} />
        </Field>
        <Field id={`ep-role-${clusterId}`} label="Role">
          <select id={`ep-role-${clusterId}`} className={select} value={f.role} onChange={set('role')}>
            <option value="primary">Primary</option>
            <option value="replica">Replica</option>
          </select>
        </Field>
        <Field id={`ep-tls-${clusterId}`} label="TLS">
          <select id={`ep-tls-${clusterId}`} className={select} value={f.tls_mode} onChange={set('tls_mode')}>
            <option value="disable">Off</option>
            <option value="require">Required</option>
            <option value="verify-full">Required + verify certificate</option>
          </select>
        </Field>
        <Field id={`ep-user-${clusterId}`} label="Username (optional)">
          <Input id={`ep-user-${clusterId}`} value={f.username} onChange={set('username')} autoComplete="off" />
        </Field>
        {hasDb && (
          <Field id={`ep-db-${clusterId}`} label="Default database (optional)">
            <Input id={`ep-db-${clusterId}`} value={f.database} onChange={set('database')} />
          </Field>
        )}
        {isKafka && (
          <Field id={`ep-sasl-${clusterId}`} label="SASL mechanism (with a username)">
            <select id={`ep-sasl-${clusterId}`} className={select} value={f.sasl} onChange={set('sasl')}>
              <option value="">Default (PLAIN)</option>
              <option value="PLAIN">PLAIN</option>
              <option value="SCRAM-SHA-256">SCRAM-SHA-256</option>
              <option value="SCRAM-SHA-512">SCRAM-SHA-512</option>
            </select>
          </Field>
        )}
        {engine === 'redpanda' && (
          <Field id={`ep-admin-${clusterId}`} label="Admin API port (optional)">
            <Input id={`ep-admin-${clusterId}`} inputMode="numeric" value={f.admin_port} onChange={set('admin_port')} placeholder="e.g. 9644" />
          </Field>
        )}
      </div>
      {isKafka && (
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Superusers</legend>
          <p className="text-xs text-muted-foreground">
            The cluster&apos;s superusers (its <code className="font-mono">super.users</code> setting), names only. Apache Kafka doesn&apos;t report them, so DataCore
            won&apos;t create, change or delete Kafka users until they are listed here.{engine === 'redpanda' ? ' Redpanda reports its own; anything listed here is added.' : ''}
          </p>
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={supersSet} onChange={(e) => setSupersSet(e.target.checked)} />
            I&apos;ve listed this cluster&apos;s superusers (leave the list empty if it has none)
          </label>
          {supersSet && (
            <Input id={`ep-supers-${clusterId}`} aria-label="Superuser names" className="font-mono text-xs" value={f.superusers} onChange={set('superusers')} placeholder="admin ops-admin" autoComplete="off" />
          )}
        </fieldset>
      )}
      <fieldset className="space-y-2">
        <legend className="text-sm font-medium">Password location in Infisical (optional)</legend>
        <p className="text-xs text-muted-foreground">
          Where the password is stored, not the password itself. DataCore never stores or shows it.
        </p>
        <div className="grid gap-3 sm:grid-cols-4">
          <Input aria-label="Infisical project" placeholder="Project" value={f.ref_project} onChange={set('ref_project')} />
          <Input aria-label="Infisical environment" placeholder="Environment (e.g. prod)" value={f.ref_env} onChange={set('ref_env')} />
          <Input aria-label="Secret folder path" placeholder="Folder path (e.g. /postgres)" value={f.ref_path} onChange={set('ref_path')} />
          <Input aria-label="Secret key" placeholder="Secret name" value={f.ref_key} onChange={set('ref_key')} />
        </div>
        {refPartial && <ErrorText>Fill in all four parts, or leave them all empty.</ErrorText>}
      </fieldset>
      {loginManaged && (
        <fieldset className="space-y-2">
          <legend className="text-sm font-medium">Management login (optional)</legend>
          <p className="text-xs text-muted-foreground">
            A separate login used only for changes (
            {engine === 'redis'
              ? 'keys, ACL users, passwords'
              : isKafka
                ? 'topics, settings, offsets, ACLs'
                : `users, grants, passwords${engine === 'clickhouse' ? ', TTL' : ''}`}
            ). It needs the rights for those changes (
            {engine === 'clickhouse'
              ? 'ACCESS MANAGEMENT'
              : engine === 'redis'
                ? '+@write and ACL SETUSER'
                : isKafka
                  ? 'Create/Alter/Delete on topics, consumer groups and ACLs'
                  : 'CREATEROLE'}
            );
            it shouldn&apos;t be
            a full administrator. Without one, this endpoint stays read-only. On production, changes go through approval.
          </p>
          <div className="grid gap-3 sm:grid-cols-5">
            <Input aria-label="Management username" placeholder="Username" value={f.m_user} onChange={set('m_user')} autoComplete="off" />
            <Input aria-label="Management password Infisical project" placeholder="Project" value={f.m_project} onChange={set('m_project')} />
            <Input aria-label="Management password Infisical environment" placeholder="Environment" value={f.m_env} onChange={set('m_env')} />
            <Input aria-label="Management password folder path" placeholder="Folder path" value={f.m_path} onChange={set('m_path')} />
            <Input aria-label="Management password secret name" placeholder="Secret name" value={f.m_key} onChange={set('m_key')} />
          </div>
          {mPartial && <ErrorText>Fill in the username and all four parts, or leave them all empty.</ErrorText>}
        </fieldset>
      )}
      {isKafka && !f.username.trim() && (
        <label className="flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1" checked={allow} onChange={(e) => setAllow(e.target.checked)} />
          <span>
            Allow changes without a login
            <span className="block text-xs text-muted-foreground">
              This cluster has no logins, so DataCore can&apos;t use a separate management login. Tick this to let
              people with the Kafka change permissions create, change and delete topics, reset offsets and manage
              ACLs here. Production stays read-only. The switch is recorded in the audit log.
            </span>
          </span>
        </label>
      )}
      {save.isError && <ErrorText>{errorText(save.error)}</ErrorText>}
      <div className="flex gap-2">
        <Button type="submit" disabled={!f.name.trim() || !f.host.trim() || !f.port || refPartial || mPartial || save.isPending}>
          {endpoint ? 'Save endpoint' : 'Add endpoint'}
        </Button>
        <Button type="button" variant="secondary" onClick={onDone}>
          Cancel
        </Button>
      </div>
    </form>
  )
}
