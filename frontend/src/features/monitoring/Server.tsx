import { lazy, Suspense, useMemo, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button, ErrorText, Field } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import {
  type PromMeasure,
  type Watched,
  useClearTarget,
  useMonitoringConfig,
  usePromLabels,
  usePromNow,
  usePromRange,
  useSetTarget,
} from '@/features/monitoring/api'
import { formatBytes } from '@/features/postgres/api'

const TrendChart = lazy(() => import('@/features/monitoring/TrendChart'))
const select = 'rounded-md border border-border bg-card px-2 py-1.5 text-sm'
const pct = (v: number) => `${v.toFixed(1)}%`
const num = (v: number) => v.toFixed(2)

const PROM: { key: PromMeasure; label: string; format: (v: number) => string; container?: boolean }[] = [
  { key: 'cpu_percent', label: 'Server CPU', format: pct },
  { key: 'memory_percent', label: 'Server memory used', format: pct },
  { key: 'disk_percent', label: 'Fullest disk', format: pct },
  { key: 'load1', label: 'Load (1 min)', format: num },
  { key: 'container_cpu_cores', label: 'Container CPU (cores)', format: num, container: true },
  { key: 'container_memory_bytes', label: 'Container memory', format: formatBytes, container: true },
]

function Mapping({ w, onDone }: { w: Watched; onDone?: () => void }) {
  const [host, setHost] = useState(w.prom_host ?? '')
  const [container, setContainer] = useState(w.prom_container ?? '')
  const hosts = usePromLabels(null, true)
  const containers = usePromLabels(host || null, Boolean(host))
  const save = useSetTarget(w.id)
  const hostList = hosts.data?.hosts ?? []
  const containerList = containers.data?.containers ?? []
  return (
    <form
      className="grid gap-2 rounded-md border border-border p-3 sm:grid-cols-3"
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate({ host, container: container || null }, { onSuccess: () => onDone?.() })
      }}
    >
      <Field id={`ph-${w.id}`} label="Prometheus host">
        <select
          id={`ph-${w.id}`}
          className={`w-full ${select}`}
          value={host}
          onChange={(e) => {
            setHost(e.target.value)
            setContainer('')
          }}
        >
          <option value="">Choose…</option>
          {[...new Set([...(w.prom_host ? [w.prom_host] : []), ...hostList])].map((h) => (
            <option key={h} value={h}>
              {h}
            </option>
          ))}
        </select>
      </Field>
      <Field id={`pc-${w.id}`} label="Container (optional)">
        <select id={`pc-${w.id}`} className={`w-full ${select}`} value={container} disabled={!host} onChange={(e) => setContainer(e.target.value)}>
          <option value="">None</option>
          {[...new Set([...(w.prom_container && host === w.prom_host ? [w.prom_container] : []), ...containerList])].map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
      </Field>
      <div className="flex items-end gap-2">
        <Button type="submit" disabled={!host || save.isPending}>
          Save mapping
        </Button>
        {onDone && (
          <Button variant="secondary" onClick={onDone}>
            Cancel
          </Button>
        )}
      </div>
      {(hosts.isError || containers.isError) && <ErrorText>{errorText(hosts.error ?? containers.error)}</ErrorText>}
      {save.isError && <ErrorText>{errorText(save.error)}</ErrorText>}
    </form>
  )
}

function PromTrend({ w }: { w: Watched }) {
  const measures = PROM.filter((m) => !m.container || w.prom_container)
  const [key, setKey] = useState<PromMeasure>('cpu_percent')
  const [hours, setHours] = useState(24)
  const range = usePromRange(w.id, key, hours, true)
  const m = measures.find((x) => x.key === key) ?? measures[0]
  const points = useMemo(
    () => (range.data?.points ?? []).map((p) => ({ at: new Date(p.at * 1000).toISOString(), value: p.value })),
    [range.data],
  )
  if (!m) return null
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-2">
        <select aria-label="Server measure" className={select} value={key} onChange={(e) => setKey(e.target.value as PromMeasure)}>
          {measures.map((x) => (
            <option key={x.key} value={x.key}>
              {x.label}
            </option>
          ))}
        </select>
        <select aria-label="Server period" className={select} value={hours} onChange={(e) => setHours(Number(e.target.value))}>
          <option value={6}>Last 6 hours</option>
          <option value={24}>Last 24 hours</option>
          <option value={48}>Last 48 hours</option>
        </select>
      </div>
      {range.isError && <ErrorText>{errorText(range.error)}</ErrorText>}
      {range.data && points.length === 0 && <p className="text-sm text-muted-foreground">Prometheus has no data for this in that period.</p>}
      {points.length > 0 && (
        <Suspense fallback={<div className="h-40" />}>
          <TrendChart points={points} label={m.label} format={m.format} />
        </Suspense>
      )}
    </div>
  )
}

export function ServerPanel({ w }: { w: Watched }) {
  const config = useMonitoringConfig()
  const clear = useClearTarget(w.id)
  const [editing, setEditing] = useState(false)
  const cfg = config.data
  const mapped = Boolean(w.prom_host)
  const now = usePromNow(w.id, Boolean(cfg?.prometheus && mapped))
  if (!cfg) return null
  return (
    <div className="space-y-3 rounded-md border border-border p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium">Server and container (Prometheus)</p>
        {mapped && (
          <p className="text-xs text-muted-foreground">
            host <span className="font-mono">{w.prom_host}</span>
            {w.prom_container ? (
              <>
                {' '}
                · container <span className="font-mono">{w.prom_container}</span>
              </>
            ) : null}
          </p>
        )}
      </div>
      {!cfg.prometheus && <p className="text-sm text-muted-foreground">Prometheus isn&apos;t configured for DataCore.</p>}
      {cfg.prometheus && !mapped && !editing && (
        <p className="text-sm text-muted-foreground">Not linked to a Prometheus host yet{cfg.can_manage ? '' : '; an admin can link it'}.</p>
      )}
      {cfg.prometheus && cfg.can_manage && (!mapped || editing) && <Mapping w={w} onDone={mapped ? () => setEditing(false) : undefined} />}
      {cfg.prometheus && mapped && !editing && (
        <>
          {now.isError && <ErrorText>{errorText(now.error)}</ErrorText>}
          {now.data && (
            <>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                {PROM.filter((m) => !m.container || now.data.container).map((m) => {
                  const v = now.data.figures[m.key]
                  return (
                    <div key={m.key} className="rounded-md bg-muted/50 px-2 py-1.5">
                      <p className="text-xs text-muted-foreground">{m.label}</p>
                      <p className="text-sm font-medium">{typeof v === 'number' ? m.format(v) : '—'}</p>
                    </div>
                  )
                })}
              </div>
              <p className="text-xs">
                Engine exporter:{' '}
                {now.data.exporter_up === null ? (
                  <Badge>not found</Badge>
                ) : now.data.exporter_up ? (
                  <Badge variant="ok">up</Badge>
                ) : (
                  <Badge variant="fail">down</Badge>
                )}
              </p>
            </>
          )}
          <PromTrend w={w} />
          {cfg.can_manage && (
            <div className="flex gap-2">
              <Button variant="secondary" onClick={() => setEditing(true)}>
                Change mapping
              </Button>
              <Button variant="danger" disabled={clear.isPending} onClick={() => clear.mutate(undefined)}>
                Remove mapping
              </Button>
            </div>
          )}
          {clear.isError && <ErrorText>{errorText(clear.error)}</ErrorText>}
        </>
      )}
    </div>
  )
}
