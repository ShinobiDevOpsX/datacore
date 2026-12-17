import { Radio } from 'lucide-react'
import { Link } from 'react-router'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { ErrorText } from '@/components/ui/form'
import { type KafkaEndpoint, useKafkaEndpoints } from '@/features/kafka/api'
import { errorText } from '@/features/employees/errors'
import { EnvBadges, HealthBadge } from '@/features/environments/badges'

function EndpointRow({ ep }: { ep: KafkaEndpoint }) {
  const usable = ep.effective_status === 'active'
  const body = (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2">
      <Radio className="size-4 text-muted-foreground" aria-hidden />
      <span className="font-medium">{ep.name}</span>
      <span className="rounded bg-muted px-1.5 text-xs">{ep.engine === 'redpanda' ? 'Redpanda' : 'Kafka'}</span>
      <span className="text-xs text-muted-foreground">
        {ep.cluster_name} · {ep.host}:{ep.port} · {ep.role}
      </span>
      <HealthBadge health={ep.health_status} />
      {ep.engine_version && <span className="text-xs text-muted-foreground">{ep.engine_version}</span>}
      {!usable && <span className="text-xs text-muted-foreground">({ep.effective_status})</span>}
    </div>
  )
  return usable ? (
    <Link to={`/kafka/${ep.id}`} className="block rounded-md px-2 hover:bg-muted/50">
      {body}
    </Link>
  ) : (
    <div className="px-2 opacity-60">{body}</div>
  )
}

export function KafkaPage() {
  const endpoints = useKafkaEndpoints()
  const groups = new Map<string, KafkaEndpoint[]>()
  for (const ep of endpoints.data ?? []) {
    groups.set(ep.environment_id, [...(groups.get(ep.environment_id) ?? []), ep])
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Kafka / Redpanda</h1>
        <p className="text-sm text-muted-foreground">
          Brokers, topics, partitions, offsets, settings, consumer groups with lag, and ACLs for Kafka and Redpanda.
          Message contents are never shown. Changes need a management login (or, on clusters without logins, an Admin's permission) and are blocked on production.
        </p>
      </div>
      {endpoints.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {endpoints.isError && <ErrorText>{errorText(endpoints.error)}</ErrorText>}
      {endpoints.data?.length === 0 && (
        <Card>
          <CardDescription>
            No Kafka or Redpanda endpoints you can see. Add a Kafka or Redpanda cluster under{' '}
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
