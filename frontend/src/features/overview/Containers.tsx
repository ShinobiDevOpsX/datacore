// Container performance on the Overview (Phase 21, D-149): current CPU and memory from
// Prometheus for each endpoint of the environment. Heavy load is shown, never acted on:
// DataCore doesn't restart containers.
import { AlertTriangle, CheckCircle2 } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Card } from '@/components/ui/card'
import { Button } from '@/components/ui/form'
import { ENGINE, type Engine, type PromNow, type Watched, useMonitoringConfig, usePromNow } from '@/features/monitoring/api'
import { Mapping } from '@/features/monitoring/PromMapping'
import { formatBytes } from '@/features/postgres/api'

/** Server CPU or memory at or above these counts as heavy load. */
const HEAVY = { cpu: 85, memory: 90 }

function heavyLoad(now: PromNow | undefined): string[] {
  const f = now?.figures ?? {}
  const out: string[] = []
  if (typeof f.cpu_percent === 'number' && f.cpu_percent >= HEAVY.cpu) out.push(`CPU ${f.cpu_percent.toFixed(0)}%`)
  if (typeof f.memory_percent === 'number' && f.memory_percent >= HEAVY.memory) out.push(`memory ${f.memory_percent.toFixed(0)}%`)
  return out
}

function Meter({ value }: { value: number | null | undefined }) {
  if (typeof value !== 'number') return <span className="text-muted-foreground">—</span>
  const v = Math.max(0, Math.min(100, value))
  const tone = v >= HEAVY.cpu ? 'bg-destructive' : v >= 70 ? 'bg-warning' : 'bg-success'
  return (
    <span className="inline-flex items-center gap-2">
      <span className="h-1.5 w-16 overflow-hidden rounded-full bg-muted" aria-hidden>
        <span className={`block h-full rounded-full ${tone}`} style={{ width: `${v}%` }} />
      </span>
      <span className="tabular-nums">{value.toFixed(0)}%</span>
    </span>
  )
}

function Row({ w, canManage, onHeavy }: { w: Watched; canManage: boolean; onHeavy: (id: string, heavy: boolean) => void }) {
  const mapped = Boolean(w.prom_host)
  const now = usePromNow(w.id, mapped)
  const [editing, setEditing] = useState(false)
  const heavy = heavyLoad(now.data)
  const f = now.data?.figures ?? {}
  const isHeavy = heavy.length > 0
  // Report upward so the summary tile can count endpoints under heavy load.
  useEffect(() => onHeavy(w.id, isHeavy), [w.id, isHeavy, onHeavy])
  return (
    <>
      <tr className="border-t border-border align-middle">
        <td className="py-2 pr-3">
          <Link to={w.page} className="hover:underline">
            {w.cluster} <span className="text-muted-foreground">/ {w.name}</span>
          </Link>
          <span className="block text-xs text-muted-foreground">{ENGINE[w.engine as Engine] ?? w.engine}</span>
        </td>
        <td className="py-2 pr-3 font-mono text-xs">{w.prom_container ?? (mapped ? '—' : '')}</td>
        <td className="py-2 pr-3 tabular-nums">{typeof f.container_cpu_cores === 'number' ? f.container_cpu_cores.toFixed(2) : '—'}</td>
        <td className="py-2 pr-3 tabular-nums">{typeof f.container_memory_bytes === 'number' ? formatBytes(f.container_memory_bytes) : '—'}</td>
        <td className="py-2 pr-3">
          <Meter value={f.cpu_percent} />
        </td>
        <td className="py-2 pr-3">
          <Meter value={f.memory_percent} />
        </td>
        <td className="py-2 pr-3">
          {!mapped ? (
            <span className="text-xs text-muted-foreground">Not linked</span>
          ) : now.isError ? (
            <Badge variant="muted">No data</Badge>
          ) : heavy.length ? (
            <Badge variant="fail" title={heavy.join(', ')}>
              <AlertTriangle className="size-3.5" aria-hidden /> Heavy load
            </Badge>
          ) : now.data ? (
            <Badge variant="ok">
              <CheckCircle2 className="size-3.5" aria-hidden /> Normal
            </Badge>
          ) : (
            <span className="text-xs text-muted-foreground">…</span>
          )}
        </td>
        <td className="py-2 text-right">
          {canManage && !editing && (
            <Button variant="secondary" className="px-2 py-1 text-xs" onClick={() => setEditing(true)}>
              {mapped ? 'Change' : 'Link'}
            </Button>
          )}
        </td>
      </tr>
      {editing && (
        <tr>
          <td colSpan={8} className="pb-3">
            <Mapping w={w} onDone={() => setEditing(false)} />
          </td>
        </tr>
      )}
    </>
  )
}

export function ContainerTable({ endpoints, onHeavy }: { endpoints: Watched[]; onHeavy: (id: string, heavy: boolean) => void }) {
  const config = useMonitoringConfig()
  const cfg = config.data
  if (!cfg) return null
  if (!cfg.prometheus)
    return (
      <Card className="p-4 text-sm text-muted-foreground">
        Prometheus isn&apos;t configured for DataCore, so container CPU and memory can&apos;t be shown here. Set{' '}
        <span className="font-mono">DATACORE_PROMETHEUS_URL</span>, or add container panels from Grafana above.
      </Card>
    )
  if (endpoints.length === 0) return <Card className="p-4 text-sm text-muted-foreground">No endpoints in this environment.</Card>
  return (
    <Card className="overflow-x-auto p-4">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr>
            <th className="py-1 pr-3 font-medium">Endpoint</th>
            <th className="py-1 pr-3 font-medium">Container</th>
            <th className="py-1 pr-3 font-medium">CPU (cores)</th>
            <th className="py-1 pr-3 font-medium">Memory</th>
            <th className="py-1 pr-3 font-medium">Server CPU</th>
            <th className="py-1 pr-3 font-medium">Server memory</th>
            <th className="py-1 pr-3 font-medium">Status</th>
            <th className="py-1" />
          </tr>
        </thead>
        <tbody>
          {endpoints.map((w) => (
            <Row key={w.id} w={w} canManage={cfg.can_manage} onHeavy={onHeavy} />
          ))}
        </tbody>
      </table>
      <p className="mt-2 text-xs text-muted-foreground">
        Heavy load means server CPU at {HEAVY.cpu}% or more, or memory at {HEAVY.memory}% or more. It&apos;s shown only: DataCore never restarts
        containers.
      </p>
    </Card>
  )
}
