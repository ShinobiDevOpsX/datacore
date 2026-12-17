import { ChevronDown, ChevronRight } from 'lucide-react'
import { lazy, Suspense, useMemo, useState } from 'react'
import { Link } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { ENGINE, type Engine, type Watched, useFigures, useGrafanaLinks, useMonitoringConfig, useWatched, when } from '@/features/monitoring/api'
import { AddGrafanaLink, GrafanaList, ServerPanel } from '@/features/monitoring/Server'
import { formatBytes } from '@/features/postgres/api'

const TrendChart = lazy(() => import('@/features/monitoring/TrendChart'))

const select = 'rounded-md border border-border bg-card px-2 py-1.5 text-sm'
const count = (v: number) => Math.round(v).toLocaleString()

interface Measure {
  key: string
  label: string
  format: (v: number) => string
}

const MEASURES: Record<Engine, Measure[]> = {
  postgresql: [
    { key: 'sessions', label: 'Sessions', format: count },
    { key: 'active', label: 'Active sessions', format: count },
    { key: 'long_running', label: 'Queries running over 5 min', format: count },
    { key: 'waiting_on_locks', label: 'Sessions waiting on locks', format: count },
  ],
  clickhouse: [
    { key: 'running_queries', label: 'Running queries', format: count },
    { key: 'long_running', label: 'Queries running over 5 min', format: count },
    { key: 'memory_bytes', label: 'Memory in use', format: formatBytes },
  ],
  redis: [
    { key: 'memory_bytes', label: 'Memory in use', format: formatBytes },
    { key: 'clients', label: 'Connected clients', format: count },
    { key: 'blocked_clients', label: 'Blocked clients', format: count },
  ],
  kafka: [
    { key: 'total_lag', label: 'Total consumer lag', format: count },
    { key: 'groups_lagging', label: 'Groups with lag', format: count },
  ],
  redpanda: [],
}
MEASURES.redpanda = MEASURES.kafka

function summary(w: Watched): string {
  const f = w.figures
  if (!f) return w.figures_error ? 'Figures unavailable' : '—'
  const n = (k: string) => (typeof f[k] === 'number' ? (f[k] as number) : null)
  switch (w.engine) {
    case 'postgresql': {
      const parts = [`${n('active') ?? '?'} active of ${n('sessions') ?? '?'} sessions (max ${n('max_connections') ?? '?'})`]
      if (n('long_running')) parts.push(`${n('long_running')} over 5 min`)
      if (n('waiting_on_locks')) parts.push(`${n('waiting_on_locks')} waiting on locks`)
      if (n('hidden')) parts.push(`${n('hidden')} not visible to this login (needs pg_monitor)`)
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
    default: {
      const partial = (n('groups') ?? 0) > (n('groups_measured') ?? 0) ? ` (first ${n('groups_measured')} of ${n('groups')} groups)` : ''
      return `lag ${count(n('total_lag') ?? 0)} · ${n('groups_lagging') ?? 0} of ${n('groups') ?? 0} groups lagging${partial}`
    }
  }
}

export function HealthBadge({ health }: { health: string }) {
  const variant = health === 'healthy' ? 'ok' : health === 'unhealthy' ? 'fail' : 'muted'
  return <Badge variant={variant}>{health}</Badge>
}

function Trend({ w }: { w: Watched }) {
  const measures = MEASURES[w.engine]
  const [key, setKey] = useState(measures[0]?.key ?? '')
  const [hours, setHours] = useState(24)
  const [table, setTable] = useState(false)
  const figures = useFigures(w.id, hours)
  const m = measures.find((x) => x.key === key) ?? measures[0]
  const points = useMemo(
    () =>
      (figures.data ?? []).map((p) => ({
        at: p.at,
        value: typeof p.figures[key] === 'number' ? (p.figures[key] as number) : null,
      })),
    [figures.data, key],
  )
  if (!m) return null
  return (
    <div className="space-y-2 rounded-md border border-border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label="Measure" className={select} value={key} onChange={(e) => setKey(e.target.value)}>
          {measures.map((x) => (
            <option key={x.key} value={x.key}>
              {x.label}
            </option>
          ))}
        </select>
        <select aria-label="Period" className={select} value={hours} onChange={(e) => setHours(Number(e.target.value))}>
          <option value={6}>Last 6 hours</option>
          <option value={24}>Last 24 hours</option>
          <option value={48}>Last 48 hours</option>
        </select>
        <Button variant="secondary" onClick={() => setTable(!table)}>
          {table ? 'Show chart' : 'Show as table'}
        </Button>
      </div>
      {figures.isError && <ErrorText>{errorText(figures.error)}</ErrorText>}
      {figures.data && points.every((p) => p.value === null) && (
        <p className="text-sm text-muted-foreground">No figures in this period yet. They&apos;re read at each scheduled health check.</p>
      )}
      {figures.data &&
        points.some((p) => p.value !== null) &&
        (table ? (
          <div className="max-h-56 overflow-auto">
            <table className="w-full text-xs">
              <thead className="text-left text-muted-foreground">
                <tr>
                  <th className="py-1 pr-3 font-medium">Time</th>
                  <th className="py-1 font-medium">{m.label}</th>
                </tr>
              </thead>
              <tbody>
                {[...points].reverse().map((p) => (
                  <tr key={p.at} className="border-t border-border">
                    <td className="py-1 pr-3">{when(p.at)}</td>
                    <td className="py-1">{p.value === null ? '—' : m.format(p.value)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <Suspense fallback={<div className="h-40" />}>
            <TrendChart points={points} label={m.label} format={m.format} />
          </Suspense>
        ))}
    </div>
  )
}

function Row({ w }: { w: Watched }) {
  const [open, setOpen] = useState(false)
  return (
    <li className="border-t border-border py-2">
      <div className="flex flex-wrap items-start gap-x-3 gap-y-1">
        <button
          type="button"
          className="mt-0.5 text-muted-foreground hover:text-foreground"
          aria-expanded={open}
          aria-label={open ? `Hide trend for ${w.name}` : `Show trend for ${w.name}`}
          onClick={() => setOpen(!open)}
        >
          {open ? <ChevronDown className="size-4" /> : <ChevronRight className="size-4" />}
        </button>
        <div className="min-w-56 flex-1">
          <p className="text-sm">
            <Link className="font-medium hover:underline" to={w.page}>
              {w.cluster} / {w.name}
            </Link>{' '}
            <span className="text-xs text-muted-foreground">
              {ENGINE[w.engine]}
              {w.version ? ` · ${w.version}` : ''}
            </span>
          </p>
          <p className="text-xs">{summary(w)}</p>
          {w.health === 'unhealthy' && w.health_detail && <p className="text-xs text-destructive">{w.health_detail}</p>}
          {w.figures_error && w.health !== 'unhealthy' && <p className="text-xs text-muted-foreground">{w.figures_error}</p>}
        </div>
        <div className="ml-auto text-right text-xs text-muted-foreground">
          <HealthBadge health={w.status === 'active' ? w.health : w.status} />
          <p>checked {when(w.checked_at)}</p>
        </div>
      </div>
      {open && (
        <div className="mt-2 space-y-3 pl-7">
          <Trend w={w} />
          <ServerPanel w={w} />
        </div>
      )}
    </li>
  )
}

export function EndpointsTab() {
  const watched = useWatched()
  const config = useMonitoringConfig()
  const grafana = useGrafanaLinks()
  const cfg = config.data
  const [env, setEnv] = useState('')
  const [engine, setEngine] = useState('')
  const [problems, setProblems] = useState(false)
  const rows = useMemo(() => watched.data ?? [], [watched.data])
  const envs = useMemo(() => [...new Map(rows.map((r) => [r.environment_id, r.environment])).entries()], [rows])
  const shown = rows.filter(
    (r) =>
      (!env || r.environment_id === env) &&
      (!engine || r.engine === engine) &&
      (!problems || r.health !== 'healthy' || r.figures_error !== null),
  )
  const groups = new Map<string, Watched[]>()
  for (const r of shown) groups.set(r.environment_id, [...(groups.get(r.environment_id) ?? []), r])
  const active = rows.filter((r) => r.status === 'active')
  const tally = (h: string) => active.filter((r) => r.health === h).length
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-3">
        {(
          [
            ['healthy', 'Healthy'],
            ['unhealthy', 'Unhealthy'],
            ['unknown', 'Not checked yet'],
          ] as const
        ).map(([h, label]) => (
          <Card key={h} className="py-3">
            <p className="text-xs text-muted-foreground">{label}</p>
            <p className="text-2xl font-semibold">{watched.data ? tally(h) : '—'}</p>
          </Card>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label="Environment" className={select} value={env} onChange={(e) => setEnv(e.target.value)}>
          <option value="">All environments</option>
          {envs.map(([id, name]) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
        <select aria-label="Engine" className={select} value={engine} onChange={(e) => setEngine(e.target.value)}>
          <option value="">All engines</option>
          {(Object.keys(ENGINE) as Engine[]).map((k) => (
            <option key={k} value={k}>
              {ENGINE[k]}
            </option>
          ))}
        </select>
        <label className="flex items-center gap-1.5 text-sm">
          <input type="checkbox" checked={problems} onChange={(e) => setProblems(e.target.checked)} />
          Only problems
        </label>
      </div>
      {watched.isError && <ErrorText>{errorText(watched.error)}</ErrorText>}
      {watched.data && rows.length === 0 && (
        <p className="text-sm text-muted-foreground">No endpoints you can monitor. Ask an admin for access to an environment.</p>
      )}
      {watched.data && rows.length > 0 && shown.length === 0 && <p className="text-sm text-muted-foreground">Nothing matches these filters.</p>}
      {[...groups.entries()].map(([envId, list]) => (
        <Card key={envId} className="space-y-1">
          <CardTitle>
            {list[0]?.environment}
            {list[0]?.is_production && <span className="ml-2 align-middle text-xs font-normal text-amber-700 dark:text-amber-400">production</span>}
          </CardTitle>
          <GrafanaList links={(grafana.data ?? []).filter((l) => l.environment_id === envId)} canManage={Boolean(cfg?.can_manage)} />
          {cfg?.can_manage && cfg.grafana_url && <AddGrafanaLink target={{ environment_id: envId }} base={cfg.grafana_url} />}
          <ul>
            {list.map((w) => (
              <Row key={w.id} w={w} />
            ))}
          </ul>
        </Card>
      ))}
      <p className="text-xs text-muted-foreground">
        Figures are read with each endpoint&apos;s read-only login at every scheduled health check and kept for 48 hours. Query text and client details stay on each
        engine&apos;s own page, behind its monitoring permission.
      </p>
    </div>
  )
}
