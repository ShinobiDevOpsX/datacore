// Overview dashboard (Phase 18b, D-131; per environment since Phase 21, D-149). It has no
// API of its own: it combines the monitoring, environments, jobs, approvals and audit lists,
// each filtered by the server for this person. A card whose source refuses (403) is left
// out, not shown empty.
import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, ArrowRight, CheckCircle2, Clock, Lock, UserCheck, XCircle } from 'lucide-react'
import type { ReactNode } from 'react'
import { Link } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Card, CardTitle } from '@/components/ui/card'
import type { ApprovalRow, AuditRow } from '@/features/audit/api'
import { useApprovals } from '@/features/audit/api'
import { useEnvironments } from '@/features/environments/api'
import { ENGINE, type Engine, useJobs, useWatched, type Watched } from '@/features/monitoring/api'
import { formatBytes } from '@/features/postgres/api'
import { cn } from '@/lib/utils'
import { ApiError, apiGet } from '@/services/api'

const shortVersion = (v: string | null) => {
  const m = v?.match(/\d+(?:\.\d+){0,2}/)
  return m ? ` ${m[0]}` : ''
}

/** Audit targets name things by id; show the endpoint's name when this person can see it. */
function targetLabel(target: string | null, names: Map<string, string>): string | null {
  if (!target) return null
  const m = target.match(/^endpoint:([0-9a-f-]{36})$/)
  if (m) return names.get(m[1] ?? '') ?? null
  return /[0-9a-f]{8}-[0-9a-f]{4}-/.test(target) ? null : target
}

const count = (v: number) => Math.round(v).toLocaleString()

/** The key figures from the last scheduled health check, in one line. */
function summary(w: Watched): string | null {
  const f = w.figures
  if (!f) return w.figures_error ? 'figures unavailable' : null
  const n = (k: string) => (typeof f[k] === 'number' ? (f[k] as number) : null)
  switch (w.engine) {
    case 'postgresql': {
      const parts = [`${n('active') ?? '?'} active of ${n('sessions') ?? '?'} sessions (max ${n('max_connections') ?? '?'})`]
      if (n('long_running')) parts.push(`${n('long_running')} over 5 min`)
      if (n('waiting_on_locks')) parts.push(`${n('waiting_on_locks')} waiting on locks`)
      return parts.join(' · ')
    }
    case 'clickhouse': {
      const total = n('memory_total_bytes')
      return `${n('running_queries') ?? '?'} running · memory ${formatBytes(n('memory_bytes'))}${total ? ` of ${formatBytes(total)}` : ''}`
    }
    case 'redis': {
      const max = n('maxmemory_bytes')
      return `memory ${formatBytes(n('memory_bytes'))}${max ? ` of ${formatBytes(max)}` : ''} · ${n('clients') ?? '?'} clients`
    }
    default:
      return `lag ${count(n('total_lag') ?? 0)} · ${n('groups_lagging') ?? 0} of ${n('groups') ?? 0} groups lagging`
  }
}

const refused = (e: unknown) => e instanceof ApiError && e.status === 403

function ago(iso: string | null): string {
  if (!iso) return '—'
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
  if (s < 60) return 'now'
  if (s < 3600) return `${Math.floor(s / 60)} min`
  if (s < 86400) return `${Math.floor(s / 3600)} h`
  return `${Math.floor(s / 86400)} d`
}

const useRecentActivity = () =>
  useQuery({
    queryKey: ['overview', 'audit'],
    // People's actions only: the scheduled health checks would fill the list.
    queryFn: async () => {
      const page = await apiGet<{ events: AuditRow[] }>('/audit/events?limit=100')
      return page.events.filter((e) => e.actor_kind !== 'system').slice(0, 10)
    },
    retry: (n, e) => !refused(e) && n < 1,
    refetchInterval: 60_000,
  })

/** One summary figure. `tone` colours the number only when it signals a problem. */
function Figure({ label, value, sub, tone, to }: { label: string; value: ReactNode; sub?: string; tone?: 'warn' | 'fail'; to?: string }) {
  const body = (
    <Card className={cn('p-4', to && 'transition-colors hover:bg-muted/40')}>
      <div className="text-xs text-muted-foreground">{label}</div>
      <div
        className={cn(
          'mt-1 text-2xl font-semibold tabular-nums',
          tone === 'warn' && 'text-warning',
          tone === 'fail' && 'text-destructive',
        )}
      >
        {value}
        {sub && <span className="ml-1 text-sm font-normal text-muted-foreground">{sub}</span>}
      </div>
    </Card>
  )
  return to ? <Link to={to}>{body}</Link> : body
}

const HEALTH: Record<string, { dot: string; label: string }> = {
  healthy: { dot: 'bg-success', label: 'healthy' },
  unhealthy: { dot: 'bg-destructive', label: 'unhealthy' },
}

/** A status dot always comes with its word: colour is never the only signal. */
function Health({ health }: { health: string }) {
  const h = HEALTH[health] ?? { dot: 'bg-muted-foreground/50', label: 'not checked' }
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className={cn('size-2 shrink-0 rounded-full', h.dot)} aria-hidden />
      <span className="text-xs text-muted-foreground">{h.label}</span>
    </span>
  )
}

function EnvironmentCard({
  id,
  name,
  production,
  endpoints,
}: {
  id: string
  name: string
  production: boolean
  endpoints: Watched[]
}) {
  const bad = endpoints.filter((e) => e.health === 'unhealthy').length
  const unchecked = endpoints.filter((e) => e.health !== 'healthy' && e.health !== 'unhealthy').length
  return (
    <Card className="p-4">
      <div className="flex items-center justify-between gap-2">
        <Link to={`/environments/${id}`} className="font-medium hover:underline">
          {name}
        </Link>
        {endpoints.length === 0 ? (
          production ? (
            <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
              <Lock className="size-3.5" aria-hidden /> Production
            </span>
          ) : null
        ) : bad ? (
          <Badge variant="fail">
            <XCircle className="size-3.5" aria-hidden /> {bad} unhealthy
          </Badge>
        ) : unchecked ? (
          <Badge variant="muted">{unchecked} not checked</Badge>
        ) : (
          <Badge variant="ok">
            <CheckCircle2 className="size-3.5" aria-hidden /> All healthy
          </Badge>
        )}
      </div>
      {endpoints.length === 0 ? (
        <div className="mt-3 text-sm text-muted-foreground">
          No endpoints yet.{' '}
          <Link to={`/environments/${id}`} className="inline-flex items-center gap-1 text-accent hover:underline">
            Add endpoint <ArrowRight className="size-3.5" aria-hidden />
          </Link>
        </div>
      ) : (
        <ul className="mt-3 space-y-1.5">
          {endpoints.map((e) => (
            <li key={e.id} className="flex items-center gap-3 text-sm">
              <span className="min-w-0 flex-1">
                <Link to={e.page} className="block truncate hover:underline" title={`${e.cluster} / ${e.name}`}>
                  {e.cluster} <span className="text-muted-foreground">/ {e.name}</span>
                </Link>
                {summary(e) && <span className="block truncate text-xs text-muted-foreground">{summary(e)}</span>}
              </span>
              <span className="hidden text-xs text-muted-foreground sm:inline">
                {ENGINE[e.engine as Engine] ?? e.engine}
                {shortVersion(e.version)}
              </span>
              <Health health={e.health} />
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}

interface Attention {
  key: string
  icon: ReactNode
  text: string
  when: string | null
  to: string
}

function attentionItems(watched: Watched[], problems: { id: string; kind: string; title: string; stuck: boolean; at: string | null; page: string }[], approvals: ApprovalRow[]): Attention[] {
  const warn = <AlertTriangle className="size-4 shrink-0 text-warning" aria-hidden />
  const fail = <XCircle className="size-4 shrink-0 text-destructive" aria-hidden />
  const out: Attention[] = []
  for (const e of watched) {
    const where = `${e.environment} / ${e.cluster} / ${e.name}`
    if (e.health === 'unhealthy') out.push({ key: `down:${e.id}`, icon: fail, text: `${where} is unhealthy`, when: e.checked_at, to: e.page })
    const f = e.figures ?? {}
    if ((f.long_running ?? 0) > 0)
      out.push({ key: `long:${e.id}`, icon: <Clock className="size-4 shrink-0 text-warning" aria-hidden />, text: `${f.long_running} quer${f.long_running === 1 ? 'y' : 'ies'} over 5 min on ${where}`, when: e.figures_at, to: e.page })
    if ((f.groups_lagging ?? 0) > 0)
      out.push({ key: `lag:${e.id}`, icon: warn, text: `${f.groups_lagging} consumer group${f.groups_lagging === 1 ? '' : 's'} lagging on ${where} (lag ${(f.total_lag ?? 0).toLocaleString()})`, when: e.figures_at, to: e.page })
  }
  for (const p of problems)
    out.push({ key: `job:${p.kind}:${p.id}`, icon: p.stuck ? warn : fail, text: `${p.title} ${p.stuck ? 'looks stuck' : 'failed'}`, when: p.at, to: p.page })
  const mine = approvals.filter((a) => a.can_decide && !a.decided)
  if (mine.length)
    out.push({
      key: 'approvals',
      icon: <UserCheck className="size-4 shrink-0 text-accent" aria-hidden />,
      text: `${mine.length} approval${mine.length === 1 ? '' : 's'} waiting for you`,
      when: mine[0]?.requested_at ?? null,
      to: '/audit',
    })
  return out
}

function ListRow({ icon, children, when, to }: { icon?: ReactNode; children: ReactNode; when: string | null; to?: string }) {
  const inner = (
    <>
      {icon}
      <span className="min-w-0 flex-1 truncate">{children}</span>
      <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{ago(when)}</span>
    </>
  )
  return (
    <li className="border-t border-border first:border-t-0">
      {to ? (
        <Link to={to} className="-mx-2 flex items-center gap-3 rounded-md px-2 py-2 text-sm hover:bg-muted/50">
          {inner}
        </Link>
      ) : (
        <div className="flex items-center gap-3 py-2 text-sm">{inner}</div>
      )}
    </li>
  )
}

/** Summary tiles for one environment (Phase 21). */
export function SummaryTiles({ environmentId, heavy, prometheus }: { environmentId: string; heavy: number; prometheus: boolean }) {
  const watched = useWatched()
  const jobs = useJobs()
  const eps = (watched.data ?? []).filter((e) => e.environment_id === environmentId)
  const healthy = eps.filter((e) => e.health === 'healthy').length
  const linked = eps.filter((e) => e.prom_host).length
  const problems = jobs.data?.problems ?? []
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <Figure
        label="Endpoints healthy"
        value={watched.isPending ? '…' : healthy}
        sub={watched.isPending ? undefined : `/ ${eps.length}`}
        tone={eps.length > 0 && healthy < eps.length ? 'fail' : undefined}
      />
      <Figure label="Containers watched" value={watched.isPending ? '…' : linked} sub={prometheus ? `of ${eps.length} endpoints` : 'needs Prometheus'} />
      <Figure label="Under heavy load" value={prometheus ? heavy : '—'} sub={prometheus ? undefined : 'needs Prometheus'} tone={heavy ? 'fail' : undefined} />
      <Figure label="Failed or stuck jobs" value={jobs.isPending ? '…' : problems.length} tone={problems.length ? 'fail' : undefined} />
    </div>
  )
}

/** Endpoint health, things needing attention and recent activity for one environment. */
export function Dashboard({ environmentId }: { environmentId: string }) {
  const watched = useWatched()
  const envs = useEnvironments()
  const jobs = useJobs()
  const approvals = useApprovals('open')
  const activity = useRecentActivity()

  const all = watched.data ?? []
  const eps = all.filter((e) => e.environment_id === environmentId)
  const open = approvals.data ?? []
  const problems = jobs.data?.problems ?? []
  const attention = attentionItems(eps, problems, open)
  const env = (envs.data ?? []).find((e) => e.id === environmentId)
  const names = new Map(all.map((e) => [e.id, `${e.environment} / ${e.cluster} / ${e.name}`]))

  return (
    <div className="space-y-4">
      {env && <EnvironmentCard id={env.id} name={`Endpoints · ${env.name}`} production={env.is_production} endpoints={eps} />}
      <div className="grid gap-3 lg:grid-cols-2">
        <Card className="p-4">
          <CardTitle>Needs attention</CardTitle>
          {attention.length === 0 ? (
            <p className="mt-3 flex items-center gap-2 text-sm text-muted-foreground">
              <CheckCircle2 className="size-4 text-success" aria-hidden /> Nothing needs attention.
            </p>
          ) : (
            <ul className="mt-2">
              {attention.slice(0, 8).map((a) => (
                <ListRow key={a.key} icon={a.icon} when={a.when} to={a.to}>
                  {a.text}
                </ListRow>
              ))}
            </ul>
          )}
        </Card>
        {!refused(activity.error) && (
          <Card className="p-4">
            <div className="flex items-center justify-between">
              <CardTitle>Recent activity</CardTitle>
              <Link to="/audit" className="text-xs text-accent hover:underline">
                Audit log
              </Link>
            </div>
            {activity.isPending ? (
              <p className="mt-3 text-sm text-muted-foreground">Loading…</p>
            ) : activity.isError ? (
              <p className="mt-3 text-sm text-destructive">Couldn't load recent activity.</p>
            ) : (
              <ul className="mt-2">
                {(activity.data ?? []).length === 0 && (
                  <li className="py-2 text-sm text-muted-foreground">No recent changes.</li>
                )}
                {(activity.data ?? []).map((ev) => (
                  <ListRow
                    key={ev.id}
                    when={ev.occurred_at}
                    icon={
                      ev.outcome === 'success' ? undefined : (
                        <AlertTriangle className="size-4 shrink-0 text-warning" aria-label={ev.outcome} />
                      )
                    }
                  >
                    <span className="text-muted-foreground">{ev.actor_name ?? ev.actor_kind}</span>{' '}
                    {ev.action.replace(/[._]/g, ' ')}
                    {targetLabel(ev.target, names) && (
                      <span className="ml-1 text-xs text-muted-foreground">{targetLabel(ev.target, names)}</span>
                    )}
                  </ListRow>
                ))}
              </ul>
            )}
          </Card>
        )}
      </div>
    </div>
  )
}
