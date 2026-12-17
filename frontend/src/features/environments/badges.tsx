import { Badge } from '@/components/ui/badge'
import type { Status } from '@/types/environments'

export function StatusBadge({ status }: { status: Status }) {
  if (status === 'active') return null
  return <Badge variant={status === 'disabled' ? 'fail' : 'muted'}>{status}</Badge>
}

export function EnvBadges({ production, status }: { production: boolean; status: Status }) {
  return (
    <span className="inline-flex gap-1">
      {production && <Badge variant="fail">production</Badge>}
      <StatusBadge status={status} />
    </span>
  )
}

export function HealthBadge({ health }: { health: 'unknown' | 'healthy' | 'unhealthy' }) {
  return <Badge variant={health === 'healthy' ? 'ok' : health === 'unhealthy' ? 'fail' : 'muted'}>{health}</Badge>
}
