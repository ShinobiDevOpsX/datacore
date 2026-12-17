import { Database } from 'lucide-react'
import { Link } from 'react-router'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { ErrorText } from '@/components/ui/form'
import { type ChEndpoint, useChEndpoints } from '@/features/clickhouse/api'
import { errorText } from '@/features/employees/errors'
import { EnvBadges, HealthBadge } from '@/features/environments/badges'

function EndpointRow({ ep }: { ep: ChEndpoint }) {
  const usable = ep.effective_status === 'active'
  const body = (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2">
      <Database className="size-4 text-muted-foreground" aria-hidden />
      <span className="font-medium">{ep.name}</span>
      <span className="text-xs text-muted-foreground">
        {ep.cluster_name} · {ep.host}:{ep.port} · {ep.role}
      </span>
      <HealthBadge health={ep.health_status} />
      {ep.engine_version && <span className="text-xs text-muted-foreground">{ep.engine_version}</span>}
      {!usable && <span className="text-xs text-muted-foreground">({ep.effective_status})</span>}
    </div>
  )
  return usable ? (
    <Link to={`/clickhouse/${ep.id}`} className="block rounded-md px-2 hover:bg-muted/50">
      {body}
    </Link>
  ) : (
    <div className="px-2 opacity-60">{body}</div>
  )
}

export function ClickHousePage() {
  const endpoints = useChEndpoints()
  const groups = new Map<string, ChEndpoint[]>()
  for (const ep of endpoints.data ?? []) {
    groups.set(ep.environment_id, [...(groups.get(ep.environment_id) ?? []), ep])
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">ClickHouse</h1>
        <p className="text-sm text-muted-foreground">
          Browse databases and tables, watch queries, storage, memory, parts and merges, and manage users, grants and
          TTL. On production, changes go through approval (cancelling queries and previews don't).
        </p>
      </div>
      {endpoints.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {endpoints.isError && <ErrorText>{errorText(endpoints.error)}</ErrorText>}
      {endpoints.data?.length === 0 && (
        <Card>
          <CardDescription>
            No ClickHouse endpoints you can see. Add a ClickHouse cluster under{' '}
            <Link to="/environments" className="underline">
              Environments
            </Link>
            .
          </CardDescription>
        </Card>
      )}
      {[...groups.entries()].map(([envId, eps]) => (
        <Card key={envId} className="space-y-1">
          <div className="flex items-center gap-2">
            <CardTitle>{eps[0]?.environment_name}</CardTitle>
            <EnvBadges production={eps[0]?.is_production ?? false} status="active" />
          </div>
          {eps.map((ep) => (
            <EndpointRow key={ep.id} ep={ep} />
          ))}
        </Card>
      ))}
    </div>
  )
}
