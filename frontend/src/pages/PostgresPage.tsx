import { Database } from 'lucide-react'
import { Link } from 'react-router'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { ErrorText } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { EnvBadges, HealthBadge } from '@/features/environments/badges'
import { type PgEndpoint, usePgEndpoints } from '@/features/postgres/api'

function EndpointRow({ ep }: { ep: PgEndpoint }) {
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
    <Link to={`/postgresql/${ep.id}`} className="block rounded-md px-2 hover:bg-muted/50">
      {body}
    </Link>
  ) : (
    <div className="px-2 opacity-60">{body}</div>
  )
}

export function PostgresPage() {
  const endpoints = usePgEndpoints()
  const groups = new Map<string, PgEndpoint[]>()
  for (const ep of endpoints.data ?? []) {
    groups.set(ep.environment_id, [...(groups.get(ep.environment_id) ?? []), ep])
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">PostgreSQL</h1>
        <p className="text-sm text-muted-foreground">
          Browse databases, watch activity, and manage users and privileges. On production, changes go
          through approval (cancelling queries doesn't).
        </p>
      </div>
      {endpoints.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {endpoints.isError && <ErrorText>{errorText(endpoints.error)}</ErrorText>}
      {endpoints.data?.length === 0 && (
        <Card>
          <CardDescription>
            No PostgreSQL endpoints you can see. Add a PostgreSQL cluster under{' '}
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
