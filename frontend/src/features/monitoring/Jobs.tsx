import { AlertTriangle } from 'lucide-react'
import { Link } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { ErrorText } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { useJobs, when } from '@/features/monitoring/api'

const KIND = { transfer: 'Transfer', migration: 'Migration', retention: 'Retention' } as const

export function JobsTab() {
  const jobs = useJobs()
  const d = jobs.data
  return (
    <div className="space-y-4">
      {jobs.isError && <ErrorText>{errorText(jobs.error)}</ErrorText>}
      {d?.system && (
        <div className="grid gap-4 md:grid-cols-2">
          <Card className="space-y-2">
            <CardTitle>Queues</CardTitle>
            <table className="w-full text-sm">
              <thead className="text-left text-xs text-muted-foreground">
                <tr>
                  <th className="py-1 font-medium">Queue</th>
                  <th className="py-1 text-right font-medium">Waiting</th>
                </tr>
              </thead>
              <tbody>
                {(d.queues ?? []).map((q) => (
                  <tr key={q.name} className="border-t border-border">
                    <td className="py-1.5 font-mono text-xs">{q.name}</td>
                    <td className="py-1.5 text-right">{q.waiting ?? '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="text-xs text-muted-foreground">Last scheduled health check: {when(d.last_health_check)}</p>
          </Card>
          <Card className="space-y-2">
            <CardTitle>Workers</CardTitle>
            {(d.workers ?? []).length === 0 ? (
              <p className="flex items-center gap-1.5 text-sm text-destructive">
                <AlertTriangle className="size-4" /> No worker answered within a second.
              </p>
            ) : (
              <ul className="space-y-1 text-sm">
                {(d.workers ?? []).map((w) => (
                  <li key={w.name}>
                    <span className="font-mono text-xs">{w.name}</span>
                    <span className="block text-xs text-muted-foreground">queues: {w.queues.join(', ') || '—'}</span>
                  </li>
                ))}
              </ul>
            )}
            {(d.queues ?? [])
              .filter((q) => !(d.workers ?? []).some((w) => w.queues.includes(q.name)))
              .map((q) => (
                <p key={q.name} className="text-xs text-destructive">
                  No responding worker takes the <span className="font-mono">{q.name}</span> queue.
                </p>
              ))}
          </Card>
        </div>
      )}
      <Card className="space-y-2">
        <CardTitle>Failed or stuck runs</CardTitle>
        <p className="text-sm text-muted-foreground">
          Transfers, migrations and retention runs that failed in the last 24 hours, or are still running much longer than expected, on endpoints you can monitor.
        </p>
        {d && d.problems.length === 0 && <p className="text-sm">Nothing failed or stuck.</p>}
        <ul>
          {(d?.problems ?? []).map((p) => (
            <li key={`${p.kind}-${p.id}`} className="border-t border-border py-2 text-sm">
              <p>
                <span className="text-xs text-muted-foreground">{KIND[p.kind]} · </span>
                <Link className="hover:underline" to={p.page}>
                  {p.title}
                </Link>{' '}
                <span className="text-xs text-destructive">{p.stuck ? 'running much longer than expected' : p.state}</span>
              </p>
              <p className="text-xs text-muted-foreground">
                {p.stuck ? 'last activity' : 'finished'} {when(p.at)}
              </p>
              {p.error && <p className="text-xs text-muted-foreground">{p.error}</p>}
            </li>
          ))}
        </ul>
      </Card>
    </div>
  )
}
