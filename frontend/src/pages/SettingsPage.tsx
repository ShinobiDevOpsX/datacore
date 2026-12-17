import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type ReactNode, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { apiGet, apiPost, apiRequest } from '@/services/api'

type Integration = 'secrets' | 'smtp' | 'prometheus' | 'grafana'

interface Policy {
  key: string
  label: string
  value: string
  group: string
  source: 'config' | 'ui'
  env_var: string
  editable: boolean
  raw: number | boolean | null
  minimum: number | null
  maximum: number | null
  unit: string | null
  needs_approval: boolean
  updated_at: string | null
}

interface MfaRequest {
  id: string
  required: boolean
  state: 'pending' | 'approved'
  approvals: number
  needed: number
}

interface SettingsInfo {
  environment: string
  public_base_url: string
  api: {
    smtp_host: string | null
    smtp_port: number | null
    smtp_starttls: boolean
    smtp_login_set: boolean
    mail_from: string
    metrics_enabled: boolean
    metrics_token_set: boolean
    prometheus_url: string | null
    grafana_url: string | null
    entra_sso: 'not_built'
  }
  worker: {
    secret_provider: 'none' | 'dev_file' | 'infisical'
    infisical_url: string | null
    infisical_client_id_set: boolean
    infisical_client_secret_set: boolean
    secret_cache_seconds: number
    allowed_networks: string[]
    connect_timeout_seconds: number
    health_interval_seconds: number
    prometheus_url: string | null
    prometheus_auth: 'none' | 'basic' | 'bearer'
    grafana_url: string | null
  } | null
  worker_error: string | null
  policies: Policy[]
  audit: { events: number; bytes: number; oldest: string | null }
  can_manage: boolean
  mfa_requests: MfaRequest[]
}

interface TestResult {
  integration: Integration
  passed: boolean
  message: string
}

const SET = (v: boolean) => (v ? 'set' : 'not set')

function bytes(n: number): string {
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = n
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024
    i += 1
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`
}

function TestButton({ integration, label }: { integration: Integration; label?: string }) {
  const run = useMutation({
    mutationFn: () => apiPost<TestResult>(`/settings/test/${integration}`),
  })
  return (
    <div className="space-y-2">
      <Button variant="secondary" onClick={() => run.mutate()} disabled={run.isPending}>
        {run.isPending ? 'Testing…' : (label ?? 'Test')}
      </Button>
      {run.data && (
        <p role="status" className={run.data.passed ? 'text-sm text-success' : 'text-sm text-destructive'}>
          {run.data.passed ? 'Passed: ' : 'Failed: '}
          {run.data.message}
        </p>
      )}
      {run.isError && <ErrorText>{errorText(run.error)}</ErrorText>}
    </div>
  )
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex justify-between gap-4 text-sm">
      <span className="text-muted-foreground">{label}</span>
      <span className="break-all text-right font-mono text-xs">{value}</span>
    </div>
  )
}

function IntegrationCard({
  title,
  configured,
  description,
  rows,
  test,
  where,
}: {
  title: string
  configured: boolean | null
  description: string
  rows: [string, string][]
  test?: ReactNode
  where: string
}) {
  return (
    <Card className="space-y-3">
      <div className="flex items-start justify-between gap-2">
        <div>
          <CardTitle>{title}</CardTitle>
          <CardDescription className="mt-1">{description}</CardDescription>
        </div>
        {configured === null ? (
          <Badge className="whitespace-nowrap">Unknown</Badge>
        ) : (
          <Badge className="whitespace-nowrap" variant={configured ? 'ok' : 'muted'}>{configured ? 'Set up' : 'Not set up'}</Badge>
        )}
      </div>
      <div className="space-y-1">
        {rows.map(([k, v]) => (
          <Row key={k} label={k} value={v} />
        ))}
      </div>
      <p className="text-xs text-muted-foreground">Changed in: {where}</p>
      {test}
    </Card>
  )
}

export function SettingsPage() {
  const q = useQuery({ queryKey: ['settings'], queryFn: () => apiGet<SettingsInfo>('/settings') })

  if (q.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>
  if (q.isError) return <ErrorText>{errorText(q.error)}</ErrorText>
  const s = q.data
  const w = s.worker
  const prometheusUrl = w?.prometheus_url ?? s.api.prometheus_url
  const grafanaUrl = w?.grafana_url ?? s.api.grafana_url
  const groups = [...new Set(s.policies.map((p) => p.group))]
  const providerLabel = { none: 'None', dev_file: 'Development secrets file', infisical: 'Infisical' }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Settings</h1>
        <p className="text-sm text-muted-foreground">
          How this DataCore is connected and which policies apply. Integration addresses and credentials come from the
          server's configuration and can't be changed here; secret values are never shown, only whether they are set.
          {s.can_manage && ' Policies marked Change apply at once to everyone; the two-factor requirement needs another admin\'s approval.'}
        </p>
        <p className="mt-1 text-xs text-muted-foreground">
          Environment <span className="font-mono">{s.environment}</span> · Address{' '}
          <span className="font-mono">{s.public_base_url}</span>
        </p>
      </div>

      {s.worker_error && (
        <Card>
          <ErrorText>
            {s.worker_error} The secret provider, database networks and monitoring details come from a worker, so
            they show as unknown. Check that the workers are running.
          </ErrorText>
        </Card>
      )}

      <section className="space-y-3">
        <h2 className="text-base font-semibold">Integrations</h2>
        <div className="grid gap-4 lg:grid-cols-2">
          <IntegrationCard
            title="Secret store"
            configured={w ? w.secret_provider !== 'none' : null}
            description="Where the workers read database passwords from."
            rows={
              w
                ? [
                    ['Provider', providerLabel[w.secret_provider]],
                    ...(w.secret_provider === 'infisical'
                      ? ([
                          ['Address', w.infisical_url ?? 'not set'],
                          ['Machine identity ID', SET(w.infisical_client_id_set)],
                          ['Machine identity secret', SET(w.infisical_client_secret_set)],
                        ] as [string, string][])
                      : []),
                    ['Secrets cached for', `${w.secret_cache_seconds} seconds`],
                  ]
                : []
            }
            where="DATACORE_SECRET_PROVIDER and DATACORE_INFISICAL_* (workers)"
            test={<TestButton integration="secrets" label={w?.secret_provider === 'infisical' ? 'Test sign-in' : 'Test'} />}
          />
          <IntegrationCard
            title="Mail (SMTP)"
            configured={Boolean(s.api.smtp_host)}
            description="Sends invitations and password reset links."
            rows={[
              ['Server', s.api.smtp_host ? `${s.api.smtp_host}:${s.api.smtp_port}` : 'not set'],
              ['STARTTLS', s.api.smtp_starttls ? 'on' : 'off'],
              ['Login', SET(s.api.smtp_login_set)],
              ['From', s.api.mail_from],
            ]}
            where="DATACORE_SMTP_* and DATACORE_MAIL_FROM"
            test={<TestButton integration="smtp" label="Send me a test email" />}
          />
          <IntegrationCard
            title="Database networks"
            configured={w ? w.allowed_networks.length > 0 : null}
            description="Address ranges managed databases may be in. Empty refuses every connection."
            rows={
              w
                ? [
                    ['Allowed', w.allowed_networks.length ? w.allowed_networks.join(', ') : 'none'],
                    ['Connect timeout', `${w.connect_timeout_seconds} seconds`],
                    ['Health check every', `${w.health_interval_seconds} seconds`],
                  ]
                : []
            }
            where="DATACORE_ENDPOINT_ALLOWED_NETWORKS (workers)"
          />
          <IntegrationCard
            title="Prometheus"
            configured={Boolean(prometheusUrl)}
            description="Host and container figures on the Monitoring page."
            rows={[
              ['Address', prometheusUrl ?? 'not set'],
              ...(w ? ([['Login', w.prometheus_auth === 'none' ? 'none' : w.prometheus_auth]] as [string, string][]) : []),
            ]}
            where="DATACORE_PROMETHEUS_*"
            test={<TestButton integration="prometheus" />}
          />
          <IntegrationCard
            title="Grafana"
            configured={Boolean(grafanaUrl)}
            description="Dashboard links must start with this address."
            rows={[['Address', grafanaUrl ?? 'not set']]}
            where="DATACORE_GRAFANA_URL"
            test={<TestButton integration="grafana" />}
          />
          <IntegrationCard
            title="DataCore metrics"
            configured={s.api.metrics_enabled}
            description="DataCore's own /metrics for your Prometheus to scrape."
            rows={[
              ['Enabled', s.api.metrics_enabled ? 'yes' : 'no'],
              ['Token', SET(s.api.metrics_token_set)],
            ]}
            where="DATACORE_METRICS_ENABLED and DATACORE_METRICS_TOKEN"
          />
          <IntegrationCard
            title="Microsoft Entra ID sign-in"
            configured={false}
            description="Single sign-on isn't built yet; it's planned for when an Entra tenant is available."
            rows={[]}
            where="—"
          />
        </div>
      </section>

      <section className="space-y-3">
        <h2 className="text-base font-semibold">Policies</h2>
        <Card className="overflow-x-auto p-0">
          <table className="w-full text-sm">
            <thead className="border-b border-border text-left text-xs text-muted-foreground">
              <tr>
                <th className="px-4 py-2 font-medium">Policy</th>
                <th className="px-4 py-2 font-medium">Value</th>
                <th className="px-4 py-2 font-medium">Set by</th>
                <th className="px-4 py-2" />
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => (
                <PolicyGroup
                  key={g}
                  group={g}
                  rows={s.policies.filter((p) => p.group === g)}
                  canManage={s.can_manage}
                />
              ))}
            </tbody>
          </table>
        </Card>
        {s.mfa_requests.length > 0 && <MfaRequests requests={s.mfa_requests} />}
      </section>

      <section className="space-y-3">
        <h2 className="text-base font-semibold">Audit log</h2>
        <Card className="space-y-1">
          <Row label="Events" value={s.audit.events.toLocaleString()} />
          <Row label="Size on disk" value={bytes(s.audit.bytes)} />
          <Row label="Oldest event" value={s.audit.oldest ? new Date(s.audit.oldest).toLocaleString() : '—'} />
          <p className="pt-2 text-xs text-muted-foreground">
            The audit log is append-only and kept forever, so it can't be altered or trimmed from the app.
          </p>
        </Card>
      </section>
    </div>
  )
}

function useRefresh() {
  const qc = useQueryClient()
  return () => void qc.invalidateQueries({ queryKey: ['settings'] })
}

function PolicyGroup({ group, rows, canManage }: { group: string; rows: Policy[]; canManage: boolean }) {
  return (
    <>
      <tr className="bg-muted/40">
        <td colSpan={4} className="px-4 py-1.5 text-xs font-semibold">
          {group}
        </td>
      </tr>
      {rows.map((p) => (
        <PolicyRow key={p.key} p={p} canManage={canManage} />
      ))}
    </>
  )
}

function PolicyRow({ p, canManage }: { p: Policy; canManage: boolean }) {
  const [editing, setEditing] = useState(false)
  const [value, setValue] = useState(String(p.raw ?? ''))
  const [reason, setReason] = useState('')
  const refresh = useRefresh()
  const save = useMutation({
    mutationFn: (v: number | null) => apiRequest<Policy>('PUT', `/settings/policies/${p.key}`, { value: v }),
    onSuccess: () => {
      setEditing(false)
      refresh()
    },
  })
  const ask = useMutation({
    mutationFn: () => apiPost<MfaRequest>('/settings/two-factor/request', { required: !p.raw, reason }),
    onSuccess: () => {
      setEditing(false)
      setReason('')
      refresh()
    },
  })
  const error = save.error ?? ask.error

  return (
    <tr className="border-b border-border align-top last:border-0">
      <td className="px-4 py-2">{p.label}</td>
      <td className="px-4 py-2">
        {editing && p.editable ? (
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              save.mutate(Number(value))
            }}
          >
            <Input
              aria-label={p.label}
              type="number"
              className="w-28"
              min={p.minimum ?? undefined}
              max={p.maximum ?? undefined}
              value={value}
              onChange={(e) => setValue(e.target.value)}
            />
            <span className="text-xs text-muted-foreground">
              {p.unit} ({p.minimum}–{p.maximum})
            </span>
            <Button type="submit" disabled={save.isPending || value === ''}>
              Save
            </Button>
            <Button type="button" variant="secondary" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </form>
        ) : editing && p.needs_approval ? (
          <form
            className="space-y-2"
            onSubmit={(e) => {
              e.preventDefault()
              ask.mutate()
            }}
          >
            <p className="text-xs">
              Ask another admin to approve {p.raw ? 'no longer requiring' : 'requiring'} two-factor sign-in for
              everyone.
            </p>
            <Input
              aria-label="Reason"
              placeholder="Why (5 to 1000 characters)"
              maxLength={1000}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
            <div className="flex gap-2">
              <Button type="submit" disabled={ask.isPending || reason.trim().length < 5}>
                Request approval
              </Button>
              <Button type="button" variant="secondary" onClick={() => setEditing(false)}>
                Cancel
              </Button>
            </div>
          </form>
        ) : (
          <span className="font-mono text-xs">{p.value}</span>
        )}
        {error ? <ErrorText>{errorText(error)}</ErrorText> : null}
      </td>
      <td className="px-4 py-2 text-xs text-muted-foreground">
        {p.source === 'ui' ? (
          <>
            Changed here{p.updated_at ? ` on ${new Date(p.updated_at).toLocaleString()}` : ''}. Default from{' '}
            <span className="font-mono">{p.env_var}</span>
          </>
        ) : (
          <>
            Config file <span className="font-mono">{p.env_var}</span>
          </>
        )}
      </td>
      <td className="whitespace-nowrap px-4 py-2 text-right">
        {canManage && !editing && (p.editable || p.needs_approval) && (
          <div className="flex justify-end gap-2">
            <Button
              variant="secondary"
              onClick={() => {
                setValue(String(p.raw ?? ''))
                save.reset()
                ask.reset()
                setEditing(true)
              }}
            >
              {p.needs_approval ? 'Request change' : 'Change'}
            </Button>
            {p.editable && p.source === 'ui' && (
              <Button variant="secondary" disabled={save.isPending} onClick={() => save.mutate(null)}>
                Reset
              </Button>
            )}
          </div>
        )}
      </td>
    </tr>
  )
}

function MfaRequests({ requests }: { requests: MfaRequest[] }) {
  const refresh = useRefresh()
  const apply = useMutation({
    mutationFn: (r: MfaRequest) => apiPost('/settings/two-factor/apply', { request_id: r.id, required: r.required }),
    onSuccess: refresh,
  })
  return (
    <Card className="space-y-2">
      <CardTitle>Your two-factor change requests</CardTitle>
      {requests.map((r) => (
        <div key={r.id} className="flex flex-wrap items-center justify-between gap-2 text-sm">
          <span>
            {r.required ? 'Require' : 'Stop requiring'} two-factor for everyone ·{' '}
            {r.state === 'approved' ? (
              <Badge variant="ok">Approved</Badge>
            ) : (
              <span className="text-muted-foreground">
                waiting for approval ({r.approvals} of {r.needed}) in{' '}
                <a className="underline" href={`/audit?request=${r.id}`}>
                  Audit &amp; Approvals
                </a>
              </span>
            )}
          </span>
          {r.state === 'approved' && (
            <Button disabled={apply.isPending} onClick={() => apply.mutate(r)}>
              Apply now
            </Button>
          )}
        </div>
      ))}
      {apply.error ? <ErrorText>{errorText(apply.error)}</ErrorText> : null}
    </Card>
  )
}
