// Background jobs on the Overview (Phase 21): queues, workers and failed or stuck runs,
// compact. The same data the Monitoring page's Background jobs tab showed.
import { AlertTriangle, CheckCircle2 } from 'lucide-react'
import { Link } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { ErrorText } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { useJobs, when } from '@/features/monitoring/api'

const KIND = { transfer: 'Transfer', migration: 'Migration', retention: 'Retention' } as const

export function JobsCard() {
  const jobs = useJobs()
  const d = jobs.data
  const waiting = d?.queues?.reduce((n, q) => n + (q.waiting ?? 0), 0)
  const orphan = d?.system ? (d.queues ?? []).filter((q) => !(d.workers ?? []).some((w) => w.queues.includes(q.name))) : []
  return (
    <Card className="space-y-2 p-4">
      <CardTitle>Background jobs</CardTitle>
      {jobs.isError && <ErrorText>{errorText(jobs.error)}</ErrorText>}
      {d?.system && (
        <div className="grid grid-cols-3 gap-2 text-sm">
          <div className="rounded-md bg-muted/50 px-2 py-1.5">
            <p className="text-xs text-muted-foreground">Workers</p>
            <p className={`font-medium tabular-nums ${(d.workers ?? []).length === 0 ? 'text-destructive' : ''}`}>{(d.workers ?? []).length}</p>
          </div>
          <div className="rounded-md bg-muted/50 px-2 py-1.5">
            <p className="text-xs text-muted-foreground">Waiting in queues</p>
            <p className="font-medium tabular-nums">{waiting ?? '—'}</p>
          </div>
          <div className="rounded-md bg-muted/50 px-2 py-1.5">
            <p className="text-xs text-muted-foreground">Last health check</p>
            <p className="truncate text-xs font-medium" title={when(d.last_health_check)}>
              {when(d.last_health_check)}
            </p>
          </div>
        </div>
      )}
      {(d?.system && (d.workers ?? []).length === 0) && (
        <p className="flex items-center gap-1.5 text-sm text-destructive">
          <AlertTriangle className="size-4" aria-hidden /> No worker answered within a second.
        </p>
      )}
      {orphan.map((q) => (
        <p key={q.name} className="text-xs text-destructive">
          No responding worker takes the <span className="font-mono">{q.name}</span> queue.
        </p>
      ))}
      {d && d.problems.length === 0 && (
        <p className="flex items-center gap-2 text-sm text-muted-foreground">
          <CheckCircle2 className="size-4 text-success" aria-hidden /> No failed or stuck runs in the last 24 hours.
        </p>
      )}
      <ul>
        {(d?.problems ?? []).slice(0, 6).map((p) => (
          <li key={`${p.kind}-${p.id}`} className="border-t border-border py-1.5 text-sm first:border-t-0">
            <span className="text-xs text-muted-foreground">{KIND[p.kind]} · </span>
            <Link className="hover:underline" to={p.page}>
              {p.title}
            </Link>{' '}
            <span className="text-xs text-destructive">{p.stuck ? 'running much longer than expected' : p.state}</span>
            {p.error && <span className="block truncate text-xs text-muted-foreground">{p.error}</span>}
          </li>
        ))}
      </ul>
      {(d?.problems.length ?? 0) > 6 && <p className="text-xs text-muted-foreground">{(d?.problems.length ?? 0) - 6} more not shown.</p>}
    </Card>
  )
}
