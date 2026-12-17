import { Badge } from '@/components/ui/badge'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { useReadiness } from './useReadiness'

const LABELS: Record<string, string> = { database: 'Metadata database', redis: 'Job broker' }

export function HealthCard() {
  const { data, isPending, isError } = useReadiness()

  return (
    <Card>
      <div className="flex items-center justify-between">
        <CardTitle>DataCore services</CardTitle>
        {isPending ? (
          <Badge>Checking…</Badge>
        ) : isError ? (
          <Badge variant="fail">API unreachable</Badge>
        ) : (
          <Badge variant={data.status}>{data.status === 'ok' ? 'Healthy' : 'Degraded'}</Badge>
        )}
      </div>
      <CardDescription className="mt-1">Readiness of DataCore's own components.</CardDescription>
      {data && (
        <ul className="mt-4 space-y-2" aria-label="Service checks">
          {Object.entries(data.checks).map(([name, status]) => (
            <li key={name} className="flex items-center justify-between text-sm">
              <span>{LABELS[name] ?? name}</span>
              <Badge variant={status}>{status === 'ok' ? 'OK' : 'Failing'}</Badge>
            </li>
          ))}
        </ul>
      )}
    </Card>
  )
}
