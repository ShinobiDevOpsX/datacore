import { Plus } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Link } from 'react-router'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { useSession } from '@/features/auth/useSession'
import { errorText } from '@/features/employees/errors'
import { useCreateEnvironment, useEnvironments } from '@/features/environments/api'
import { EnvBadges } from '@/features/environments/badges'
import { SecretScopeFields } from '@/features/environments/SecretLocation'
import { emptyScope, scopeFilled } from '@/features/environments/secretScope'

function CreateEnvironment() {
  const create = useCreateEnvironment()
  const [name, setName] = useState('')
  const [description, setDescription] = useState('')
  const [prod, setProd] = useState(false)
  const [scope, setScope] = useState(emptyScope)

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    create.mutate(
      { name, description, is_production: prod, ...(scopeFilled(scope) && { secret_scope: scope }) },
      {
        onSuccess: () => {
          setName('')
          setDescription('')
          setProd(false)
          setScope(emptyScope())
        },
      },
    )
  }

  return (
    <Card className="space-y-3">
      <CardTitle>Add an environment</CardTitle>
      <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[1fr_2fr_auto_auto] sm:items-end">
        <Field id="env-name" label="Name">
          <Input id="env-name" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field id="env-desc" label="Description">
          <Input id="env-desc" value={description} onChange={(e) => setDescription(e.target.value)} />
        </Field>
        <label className="flex items-center gap-2 pb-2 text-sm">
          <input type="checkbox" checked={prod} onChange={(e) => setProd(e.target.checked)} />
          Production
        </label>
        <Button type="submit" disabled={!name.trim() || create.isPending}>
          <Plus className="size-4" aria-hidden />
          Add
        </Button>
      </form>
      <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground">
          Secret location (where this environment's endpoint passwords live in Infisical)
        </summary>
        <div className="mt-3">
          <SecretScopeFields value={scope} onChange={setScope} idPrefix="new-scope" />
        </div>
      </details>
      {create.isError && <ErrorText>{errorText(create.error)}</ErrorText>}
    </Card>
  )
}

export function EnvironmentsPage() {
  const [showArchived, setShowArchived] = useState(false)
  const envs = useEnvironments(showArchived)
  const { data: session } = useSession()
  const canCreate = session?.permissions.includes('environment.manage') ?? false

  return (
    <div className="max-w-5xl space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-xl font-semibold tracking-tight">Environments</h1>
        <label className="flex items-center gap-2 text-sm text-muted-foreground">
          <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />
          Show archived
        </label>
      </div>
      {canCreate && <CreateEnvironment />}
      {envs.isError && <ErrorText>{errorText(envs.error)}</ErrorText>}
      {envs.data?.length === 0 && (
        <Card>
          <CardDescription>
            {canCreate
              ? 'No environments yet. Create your first one above, for example Staging or Production.'
              : 'No environments are shared with you yet. Ask an administrator for access.'}
          </CardDescription>
        </Card>
      )}
      <div className="grid gap-3 sm:grid-cols-2">
        {(envs.data ?? []).map((env) => (
          <Link key={env.id} to={`/environments/${env.id}`} className="block">
            <Card className="h-full space-y-2 transition-colors hover:bg-muted/50">
              <div className="flex items-center justify-between gap-2">
                <CardTitle>{env.name}</CardTitle>
                <EnvBadges production={env.is_production} status={env.status} />
              </div>
              {env.description && <CardDescription>{env.description}</CardDescription>}
              <p className="text-xs text-muted-foreground">
                {env.cluster_count} {env.cluster_count === 1 ? 'cluster' : 'clusters'} · {env.endpoint_count}{' '}
                {env.endpoint_count === 1 ? 'endpoint' : 'endpoints'}
              </p>
            </Card>
          </Link>
        ))}
      </div>
    </div>
  )
}
