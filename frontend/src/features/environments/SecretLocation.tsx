// Where an environment's endpoint secrets must live (KI-139, D-133). Endpoint secret
// references outside it are refused, so a person who manages one environment can't
// borrow another environment's credentials. Only organization-wide admins can change it.
import { KeyRound } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { useUpdateEnvironment } from '@/features/environments/api'
import { emptyScope, scopeFilled, scopeLabel } from '@/features/environments/secretScope'
import type { EnvironmentDetail, SecretScope } from '@/types/environments'

export function SecretScopeFields({
  value,
  onChange,
  idPrefix,
}: {
  value: SecretScope
  onChange: (v: SecretScope) => void
  idPrefix: string
}) {
  return (
    <div className="grid gap-3 sm:grid-cols-3">
      <Field id={`${idPrefix}-project`} label="Infisical project">
        <Input
          id={`${idPrefix}-project`}
          value={value.project}
          onChange={(e) => onChange({ ...value, project: e.target.value })}
          placeholder="datacore"
        />
      </Field>
      <Field id={`${idPrefix}-env`} label="Infisical environment">
        <Input
          id={`${idPrefix}-env`}
          value={value.environment}
          onChange={(e) => onChange({ ...value, environment: e.target.value })}
          placeholder="staging"
        />
      </Field>
      <Field id={`${idPrefix}-path`} label="Folder">
        <Input
          id={`${idPrefix}-path`}
          value={value.path}
          onChange={(e) => onChange({ ...value, path: e.target.value })}
          placeholder="/"
        />
      </Field>
    </div>
  )
}


export function SecretLocation({ env }: { env: EnvironmentDetail }) {
  const update = useUpdateEnvironment(env.id)
  const [editing, setEditing] = useState(false)
  const [value, setValue] = useState<SecretScope>(env.secret_scope ?? emptyScope())
  if (!env.secret_scope && !env.can_set_secret_scope) return null

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    update.mutate(
      { secret_scope: { ...value, project: value.project.trim(), environment: value.environment.trim() } },
      { onSuccess: () => setEditing(false) },
    )
  }

  return (
    <div className="space-y-2 border-t border-border pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <span className="inline-flex items-center gap-2">
          <KeyRound className="size-4 text-muted-foreground" aria-hidden />
          <span className="text-muted-foreground">Secret location:</span>
          {env.secret_scope ? (
            <span className="font-mono text-xs">{scopeLabel(env.secret_scope)}</span>
          ) : (
            <span className="text-warning">not set: endpoints here can't use secrets yet</span>
          )}
        </span>
        {env.can_set_secret_scope && !editing && env.status !== 'archived' && (
          <Button variant="secondary" onClick={() => setEditing(true)}>
            {env.secret_scope ? 'Change' : 'Set location'}
          </Button>
        )}
      </div>
      {editing && (
        <form onSubmit={onSubmit} className="space-y-3">
          <SecretScopeFields value={value} onChange={setValue} idPrefix="scope" />
          <p className="text-xs text-muted-foreground">
            Endpoint secrets in this environment must be in this Infisical project and environment, inside this
            folder. Use a location that holds only this environment's credentials.
          </p>
          {update.isError && <ErrorText>{errorText(update.error)}</ErrorText>}
          <div className="flex gap-2">
            <Button type="submit" disabled={!scopeFilled(value) || update.isPending}>
              Save location
            </Button>
            <Button type="button" variant="secondary" onClick={() => setEditing(false)}>
              Cancel
            </Button>
          </div>
        </form>
      )}
    </div>
  )
}
