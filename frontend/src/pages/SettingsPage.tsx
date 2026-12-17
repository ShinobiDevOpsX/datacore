import { useMutation, useQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Button, ErrorText } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { apiGet, apiPost } from '@/services/api'

type Integration = 'secrets' | 'smtp' | 'prometheus' | 'grafana'

interface Policy {
  key: string
  label: string
  value: string
  group: string
  source: 'config'
  env_var: string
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
        <h1 className="text-xl font-semibold">Settings</h1>
        <p className="text-sm text-muted-foreground">
          How this DataCore is connected and which policies apply. Read-only here: these come from the server's
          configuration. Secret values are never shown, only whether they are set.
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
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => (
                <PolicyGroup key={g} group={g} rows={s.policies.filter((p) => p.group === g)} />
              ))}
            </tbody>
          </table>
        </Card>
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

function PolicyGroup({ group, rows }: { group: string; rows: Policy[] }) {
  return (
    <>
      <tr className="bg-muted/40">
        <td colSpan={3} className="px-4 py-1.5 text-xs font-semibold">
          {group}
        </td>
      </tr>
      {rows.map((p) => (
        <tr key={p.key} className="border-b border-border last:border-0">
          <td className="px-4 py-2">{p.label}</td>
          <td className="px-4 py-2 font-mono text-xs">{p.value}</td>
          <td className="px-4 py-2 text-xs text-muted-foreground">
            Config file <span className="font-mono">{p.env_var}</span>
          </td>
        </tr>
      ))}
    </>
  )
}
