// Overview (Phase 18b; rebuilt in Phase 21, D-149): one environment at a time, with
// Grafana panels per engine, container performance, endpoint health, background jobs and
// services. It replaces the Monitoring page.
import { useQueryClient } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { useCallback, useState } from 'react'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/form'
import { useEnvironments } from '@/features/environments/api'
import { HealthCard } from '@/features/health/HealthCard'
import { useMonitoringConfig, useWatched } from '@/features/monitoring/api'
import { ServicesCard } from '@/features/monitoring/Services'
import { ContainerTable } from '@/features/overview/Containers'
import { Dashboard, SummaryTiles } from '@/features/overview/Dashboard'
import { GrafanaPanels } from '@/features/overview/Grafana'
import { JobsCard } from '@/features/overview/Jobs'

const ENV_KEY = 'datacore.overview.environment'
const RANGES: [string, string][] = [
  ['now-1h', 'Last 1 hour'],
  ['now-6h', 'Last 6 hours'],
  ['now-24h', 'Last 24 hours'],
  ['now-7d', 'Last 7 days'],
]
const select = 'rounded-md border border-border bg-card px-2 py-1.5 text-sm'

function storedEnv(): string | null {
  try {
    return localStorage.getItem(ENV_KEY)
  } catch {
    return null
  }
}

export function OverviewPage() {
  const qc = useQueryClient()
  const envs = useEnvironments()
  const watched = useWatched()
  const config = useMonitoringConfig()
  const [chosen, setChosen] = useState<string | null>(storedEnv)
  const [from, setFrom] = useState('now-6h')
  const [refreshKey, setRefreshKey] = useState(0)
  const [heavyIds, setHeavyIds] = useState<Set<string>>(new Set())

  const active = (envs.data ?? []).filter((e) => e.status === 'active')
  const env = active.find((e) => e.id === chosen) ?? active[0]
  const eps = (watched.data ?? []).filter((e) => e.environment_id === env?.id)

  const onHeavy = useCallback((id: string, heavy: boolean) => {
    setHeavyIds((prev) => {
      if (prev.has(id) === heavy) return prev
      const next = new Set(prev)
      if (heavy) next.add(id)
      else next.delete(id)
      return next
    })
  }, [])

  const choose = (id: string) => {
    setChosen(id)
    try {
      localStorage.setItem(ENV_KEY, id)
    } catch {
      /* private mode: the choice lasts for this page only */
    }
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Overview</h1>
          <p className="text-sm text-muted-foreground">Grafana panels, container load and health for one environment at a time.</p>
        </div>
        {env && (
          <div className="flex flex-wrap items-center gap-2">
            <label className="sr-only" htmlFor="ov-env">
              Environment
            </label>
            <select id="ov-env" className={select} value={env.id} onChange={(e) => choose(e.target.value)}>
              {active.map((e) => (
                <option key={e.id} value={e.id}>
                  {e.name}
                  {e.is_production ? ' (production)' : ''}
                </option>
              ))}
            </select>
            <label className="sr-only" htmlFor="ov-range">
              Time range
            </label>
            <select id="ov-range" className={select} value={from} onChange={(e) => setFrom(e.target.value)}>
              {RANGES.map(([v, label]) => (
                <option key={v} value={v}>
                  {label}
                </option>
              ))}
            </select>
            <Button
              variant="secondary"
              aria-label="Refresh"
              onClick={() => {
                setRefreshKey((k) => k + 1)
                void qc.invalidateQueries({ queryKey: ['monitoring'] })
              }}
            >
              <RefreshCw className="size-4" aria-hidden />
            </Button>
          </div>
        )}
      </div>

      {envs.isPending ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : !env ? (
        <Card className="p-4 text-sm text-muted-foreground">No environments you can see yet.</Card>
      ) : (
        <>
          <SummaryTiles
            environmentId={env.id}
            heavy={eps.filter((e) => heavyIds.has(e.id)).length}
            prometheus={Boolean(config.data?.prometheus)}
          />
          <GrafanaPanels
            environmentId={env.id}
            environmentName={env.name}
            slots={['postgresql', 'clickhouse', 'redis', 'kafka']}
            from={from}
            title="Grafana dashboards"
            refreshKey={refreshKey}
          />
          <section aria-labelledby="ov-containers" className="space-y-2">
            <h2 id="ov-containers" className="text-sm font-medium text-muted-foreground">
              Container performance · {env.name}
            </h2>
            <GrafanaPanels
              environmentId={env.id}
              environmentName={env.name}
              slots={['containers']}
              from={from}
              title="Container panels"
              refreshKey={refreshKey}
            />
            <ContainerTable endpoints={eps} onHeavy={onHeavy} />
          </section>
          <Dashboard environmentId={env.id} />
          <div className="grid gap-3 lg:grid-cols-2">
            <JobsCard />
            <ServicesCard environmentId={env.id} />
          </div>
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
            <HealthCard />
          </div>
        </>
      )}
    </div>
  )
}
