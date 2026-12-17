import { useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Button, ErrorText } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type Kind, MODE_LABEL, MODE_RANK, type Mode, type PolicyEnv, useKinds, usePolicies, useSetPolicy } from '@/features/audit/api'

function PolicyRow({ env, kind, canManage }: { env: PolicyEnv; kind: Kind; canManage: boolean }) {
  const set = useSetPolicy()
  const current = env.modes[kind.key] ?? 'none'
  const [lowering, setLowering] = useState<Mode | null>(null)
  const id = `p-${env.environment_id}-${kind.key}`
  const change = (mode: Mode) => {
    if (env.is_production && MODE_RANK[mode] < MODE_RANK[current]) setLowering(mode)
    else set.mutate({ environment_id: env.environment_id, kind: kind.key, mode })
  }
  return (
    <li className="py-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <label htmlFor={id} className="min-w-56 flex-1 text-sm">
          {kind.label}
          {env.overridden.includes(kind.key) && <span className="ml-2 text-xs text-muted-foreground">(changed)</span>}
        </label>
        {canManage ? (
          <select
            id={id}
            className="ml-auto rounded-md border border-border bg-card px-2 py-1 text-sm"
            value={lowering ?? current}
            disabled={set.isPending}
            onChange={(e) => change(e.target.value as Mode)}
          >
            {(['none', 'single', 'dual'] as Mode[]).map((m) => (
              <option key={m} value={m}>
                {MODE_LABEL[m]}
              </option>
            ))}
          </select>
        ) : (
          <span id={id} className="ml-auto text-sm">
            {MODE_LABEL[current]}
          </span>
        )}
      </div>
      {lowering && (
        <div className="mt-2 flex flex-wrap items-center gap-2 text-sm">
          <span>
            Lower {kind.label.toLowerCase()} on production to {MODE_LABEL[lowering].toLowerCase()}?
          </span>
          <Button
            variant="danger"
            onClick={() => {
              set.mutate({ environment_id: env.environment_id, kind: kind.key, mode: lowering })
              setLowering(null)
            }}
          >
            Yes, lower it
          </Button>
          <Button variant="secondary" onClick={() => setLowering(null)}>
            Keep {MODE_LABEL[current].toLowerCase()}
          </Button>
        </div>
      )}
      {set.isError && <ErrorText>{errorText(set.error)}</ErrorText>}
    </li>
  )
}

export function PoliciesTab() {
  const kinds = useKinds()
  const q = usePolicies()
  if (q.isPending || kinds.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>
  if (q.isError) return <ErrorText>{errorText(q.error)}</ErrorText>
  if (kinds.isError) return <ErrorText>{errorText(kinds.error)}</ErrorText>
  const { can_manage, environments } = q.data
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        Which operations need approval in each environment. Production starts with single approval, and dual approval for destructive
        operations; other environments start with none. Changes are recorded in the audit trail.
        {!can_manage && ' Only admins with policy rights can change them.'}
      </p>
      {environments.length === 0 && <p className="text-sm text-muted-foreground">No environments you can see.</p>}
      {environments.map((env) => (
        <Card key={env.environment_id} className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <CardTitle>{env.environment}</CardTitle>
            {env.is_production && <Badge variant="fail">Production</Badge>}
          </div>
          <CardDescription>
            {env.overridden.length ? `${env.overridden.length} changed from the defaults.` : 'Using the defaults.'}
          </CardDescription>
          <ul className="divide-y divide-border">
            {kinds.data.map((k) => (
              <PolicyRow key={k.key} env={env} kind={k} canManage={can_manage} />
            ))}
          </ul>
        </Card>
      ))}
    </div>
  )
}
