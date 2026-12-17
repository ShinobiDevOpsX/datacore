import { useState } from 'react'
import { Link } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import {
  type Policy,
  type PolicyRun,
  type RetentionEndpoint,
  type TableRef,
  useCreatePolicy,
  usePolicies,
  usePolicyAction,
  usePolicyRuns,
  useUpdatePolicy,
} from '@/features/retention/api'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const STATE: Record<PolicyRun['state'], string> = {
  running: 'running',
  succeeded: 'done',
  failed: 'failed',
  held: 'held: more due than allowed',
  refused: 'refused',
  nothing: 'nothing due',
  interrupted: 'interrupted',
}
const when = (v: string | null) => (v ? new Date(v).toLocaleString() : '—')
const tableName = (p: Pick<Policy, 'schema_name' | 'table'>) => (p.schema_name ? `${p.schema_name}.${p.table}` : p.table)

function RunLine({ r, hideError = false }: { r: PolicyRun; hideError?: boolean }) {
  const bad = ['failed', 'held', 'refused', 'interrupted'].includes(r.state)
  return (
    <li className="text-xs">
      <span className="text-muted-foreground">{when(r.started_at)}</span> · {r.trigger === 'schedule' ? 'scheduled' : 'run now'} · cutoff {r.cutoff ?? '—'} ·{' '}
      <span className={bad ? 'text-destructive' : ''}>{STATE[r.state]}</span>
      {r.planned > 0 ? ` · ${r.done} of ${r.planned} partitions` : ''}
      {r.error && !hideError ? <span className="block text-muted-foreground">{r.error}</span> : null}
    </li>
  )
}

function PolicyRow({ p }: { p: Policy }) {
  const [open, setOpen] = useState(false)
  const [keep, setKeep] = useState(String(p.keep_days))
  const [max, setMax] = useState(String(p.max_partitions))
  const [action, setAction] = useState(p.action)
  const [confirm, setConfirm] = useState('')
  const runs = usePolicyRuns(p.id, open)
  const act = usePolicyAction(p.id)
  const update = useUpdatePolicy(p.id)
  const keepN = Number(keep) || 0
  const riskier = action === 'drop' && (p.action !== 'drop' || keepN < p.keep_days)
  const phrase = `drop ${p.table}`
  const changed = keepN !== p.keep_days || Number(max) !== p.max_partitions || action !== p.action
  return (
    <li className="space-y-2 border-t border-border py-3">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <p className="text-sm font-medium">
            {p.name}{' '}
            <span className={`rounded px-1.5 py-0.5 text-xs ${p.status === 'active' ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-400' : 'bg-amber-500/15 text-amber-700 dark:text-amber-400'}`}>
              {p.status}
            </span>
          </p>
          <p className="break-all text-xs text-muted-foreground">
            {p.endpoint_label} · {p.database} · <span className="font-mono">{tableName(p)}</span>
          </p>
          <p className="text-xs">
            {p.action === 'drop' ? 'Drop' : 'Archive'} partitions older than {p.keep_days} days (today: before {p.cutoff_today}), at most {p.max_partitions} per run
            {p.owner ? ` · runs as ${p.owner}` : ''}
          </p>
          {p.paused_reason && <p className="text-xs text-amber-700 dark:text-amber-400">{p.paused_reason}</p>}
          {p.needs_approval && (
            <p className="text-xs text-amber-700 dark:text-amber-400">
              Its definition needs {p.needs_approval === 'dual' ? 'two approvals' : 'an approval'} here before it runs. Once approved,
              activate it from{' '}
              <Link className="underline" to="/audit">
                Audit &amp; Approvals
              </Link>
              .
            </p>
          )}
          {p.last_run && (
            <ul>
              <RunLine r={p.last_run} hideError={p.last_run.error === p.paused_reason} />
            </ul>
          )}
        </div>
        <div className="flex flex-wrap gap-1">
          <Button variant="secondary" onClick={() => setOpen(!open)}>
            {open ? 'Close' : 'Details'}
          </Button>
          {p.can_manage && (
            <>
              <Button variant="secondary" disabled={act.isPending} onClick={() => act.mutate('run')}>
                {act.isPending && act.variables === 'run' ? 'Running…' : 'Run now'}
              </Button>
              <Button variant="secondary" disabled={act.isPending} onClick={() => act.mutate(p.status === 'active' ? 'pause' : 'resume')}>
                {p.status === 'active' ? 'Pause' : 'Resume'}
              </Button>
            </>
          )}
        </div>
      </div>
      {act.isError && <ErrorText>{errorText(act.error)}</ErrorText>}
      {act.data && act.variables === 'run' && (
        <p className="text-xs">
          Run: {STATE[(act.data.state as PolicyRun['state']) ?? 'nothing']}
          {act.data.error ? ` · ${String(act.data.error)}` : ''}
        </p>
      )}
      {open && (
        <div className="space-y-3 rounded-md border border-border p-3">
          {p.can_manage && (
            <div className="space-y-2">
              <div className="flex flex-wrap items-end gap-2">
                <Field id={`keep-${p.id}`} label="Keep (days)">
                  <Input id={`keep-${p.id}`} type="number" min={1} max={36500} className="w-28" value={keep} onChange={(e) => setKeep(e.target.value)} />
                </Field>
                <Field id={`max-${p.id}`} label="Most per run">
                  <Input id={`max-${p.id}`} type="number" min={1} max={50} className="w-24" value={max} onChange={(e) => setMax(e.target.value)} />
                </Field>
                <Field id={`act-${p.id}`} label="Action">
                  <select id={`act-${p.id}`} className={`${select} w-32`} value={action} onChange={(e) => setAction(e.target.value as Policy['action'])}>
                    <option value="archive">archive</option>
                    <option value="drop">drop</option>
                  </select>
                </Field>
                {riskier && (
                  <Input aria-label="Confirmation" className="w-56" placeholder={`Type ${phrase} to confirm`} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
                )}
                <Button
                  disabled={!changed || update.isPending || (riskier && confirm.trim() !== phrase)}
                  onClick={() => update.mutate({ keep_days: keepN, max_partitions: Number(max), action, confirm: confirm.trim() })}
                >
                  Save
                </Button>
              </div>
              <p className="text-xs text-muted-foreground">Saving or resuming makes you the policy's owner: scheduled runs use your rights.</p>
              {update.isError && <ErrorText>{errorText(update.error)}</ErrorText>}
            </div>
          )}
          <div>
            <p className="text-xs font-medium">Recent runs</p>
            {runs.isError && <ErrorText>{errorText(runs.error)}</ErrorText>}
            <ul className="space-y-1">
              {(runs.data ?? []).map((r) => (
                <RunLine key={r.id} r={r} />
              ))}
            </ul>
            {runs.data && runs.data.length === 0 && <p className="text-xs text-muted-foreground">No runs yet.</p>}
          </div>
          {p.can_manage && (
            <Button variant="danger" disabled={act.isPending} onClick={() => act.mutate('delete')}>
              Delete policy
            </Button>
          )}
        </div>
      )}
    </li>
  )
}

export function PoliciesCard() {
  const policies = usePolicies()
  const rows = policies.data ?? []
  return (
    <Card className="space-y-2">
      <CardTitle>Daily policies</CardTitle>
      <p className="text-sm text-muted-foreground">
        Each policy runs about once a day, re-planned from the live table. If more partitions are due than it allows, or its owner loses access, it pauses
        until someone reviews it. Policies don't run on production yet. Create one from a table's partition screen below.
      </p>
      {policies.isError && <ErrorText>{errorText(policies.error)}</ErrorText>}
      {policies.data && rows.length === 0 && <p className="text-sm text-muted-foreground">No policies yet.</p>}
      <ul>
        {rows.map((p) => (
          <PolicyRow key={p.id} p={p} />
        ))}
      </ul>
    </Card>
  )
}

export function PolicyForm({ ep, refTable, blocked }: { ep: RetentionEndpoint; refTable: TableRef; blocked: string | null }) {
  const policies = usePolicies()
  const create = useCreatePolicy()
  const [name, setName] = useState(refTable.table)
  const [keep, setKeep] = useState('90')
  const [max, setMax] = useState('12')
  const [action, setAction] = useState<'archive' | 'drop'>('archive')
  const [confirm, setConfirm] = useState('')
  const existing = (policies.data ?? []).find(
    (p) => p.endpoint_id === ep.id && p.table === refTable.table && (p.schema_name ?? null) === (refTable.schema_name ?? null),
  )
  const phrase = `drop ${refTable.table}`
  return (
    <Card className="space-y-3">
      <CardTitle>Daily policy</CardTitle>
      {existing ? (
        <p className="text-sm">
          This table has the policy “{existing.name}” ({existing.status}): {existing.action} partitions older than {existing.keep_days} days. Manage it under Daily
          policies above.
        </p>
      ) : blocked ? (
        <p className="text-sm text-muted-foreground">{blocked}</p>
      ) : (
        <>
          <p className="text-sm text-muted-foreground">Archive (or drop) partitions older than a number of days, every day.</p>
          <div className="flex flex-wrap items-end gap-2">
            <Field id="pname" label="Name">
              <Input id="pname" className="w-48" maxLength={100} value={name} onChange={(e) => setName(e.target.value)} />
            </Field>
            <Field id="pkeep" label="Keep (days)">
              <Input id="pkeep" type="number" min={1} max={36500} className="w-28" value={keep} onChange={(e) => setKeep(e.target.value)} />
            </Field>
            <Field id="pmax" label="Most per run">
              <Input id="pmax" type="number" min={1} max={50} className="w-24" value={max} onChange={(e) => setMax(e.target.value)} />
            </Field>
            <Field id="pact" label="Action">
              <select id="pact" className={`${select} w-32`} value={action} onChange={(e) => setAction(e.target.value as 'archive' | 'drop')}>
                <option value="archive">archive</option>
                <option value="drop">drop</option>
              </select>
            </Field>
          </div>
          {action === 'drop' && (
            <Input aria-label="Policy confirmation" className="max-w-64" placeholder={`Type ${phrase} to confirm`} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
          )}
          <Button
            disabled={create.isPending || !name.trim() || !(Number(keep) >= 1) || (action === 'drop' && confirm.trim() !== phrase)}
            onClick={() =>
              create.mutate({
                name: name.trim(),
                endpoint_id: ep.id,
                database: refTable.database,
                schema_name: refTable.schema_name ?? null,
                table: refTable.table,
                keep_days: Number(keep),
                action,
                max_partitions: Number(max) || 12,
                confirm: confirm.trim(),
              })
            }
          >
            {create.isPending ? 'Saving…' : 'Save policy'}
          </Button>
          {create.isError && <ErrorText>{errorText(create.error)}</ErrorText>}
        </>
      )}
      {create.data && (
        <p className="text-xs text-emerald-700 dark:text-emerald-400">
          Saved. {create.data.due_now} partition{create.data.due_now === 1 ? ' is' : 's are'} due today
          {create.data.due_now > create.data.max_partitions ? ', more than the limit: the first run will pause it for review' : ''}.
        </p>
      )}
    </Card>
  )
}
