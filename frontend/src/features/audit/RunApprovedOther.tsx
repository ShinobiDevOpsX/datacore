import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { Link } from 'react-router'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import type { ApprovalDetail } from '@/features/audit/api'
import { errorText } from '@/features/employees/errors'
import { apiPost } from '@/services/api'

type Plan = Record<string, unknown>
const str = (v: unknown) => (typeof v === 'string' ? v : '')

interface Action {
  label: string
  /** Typed to confirm, as the module asks for it. */
  phrase?: string
  send: (confirm: string) => Promise<unknown>
  done: (out: unknown) => { text: string; link?: { to: string; label: string } }
}

/** Approved transfers, migrations, retention changes, Redis bulk deletes, environment deletes and policies
 * (Phase 13c): sent to their module exactly as approved, with the request id. */
function actionFor(d: ApprovalDetail): Action | null {
  const p = d.plan as Plan
  const id = d.id
  const ep = d.endpoint_id
  if (d.kind === 'migration' || d.kind === 'migration_destructive') {
    return {
      label: p.run === 'recovery' ? 'Run the recovery now' : 'Apply it now',
      phrase: str(p.database),
      send: (confirm) =>
        apiPost(`/migrations/${str(p.migration)}/runs`, { stage_id: p.stage, kind: p.run, confirm, approval_id: id }),
      done: (out) => ({
        text: `Run ${(out as { state?: string }).state ?? 'queued'}.`,
        link: { to: '/migrations', label: 'Open Schema Migrations' },
      }),
    }
  }
  if (d.kind === 'environment_delete' && typeof p.environment_id === 'string') {
    return {
      label: 'Delete the environment now',
      phrase: str(p.name),
      send: (confirm) => apiPost(`/environments/${str(p.environment_id)}/delete`, { confirm, approval_id: id }),
      done: () => ({ text: `${str(p.name)} and everything in it were deleted.`, link: { to: '/environments', label: 'Open Environments' } }),
    }
  }
  if (typeof p.policy === 'string') {
    return {
      label: 'Activate the policy',
      send: () => apiPost(`/retention/policies/${p.policy}/activate`, { approval_id: id }),
      done: () => ({ text: 'Policy active: it runs daily while its definition is unchanged.', link: { to: '/retention', label: 'Open Retention' } }),
    }
  }
  if (!ep || typeof p.op !== 'string') return null
  const base = `/retention/endpoints/${ep}`
  const table = str(p.table)
  const fields = { database: p.database, schema_name: p.schema_name, table: p.table, approval_id: id }
  switch (p.op) {
    case 'pg_apply':
    case 'ch_apply':
      return {
        label: p.action === 'drop' ? 'Drop the partitions now' : 'Archive the partitions now',
        phrase: p.action === 'drop' ? `drop ${table}` : table,
        send: (confirm) => apiPost(`${base}/apply`, { ...fields, cutoff: p.cutoff, action: p.action, partitions: p.partitions, confirm }),
        done: (out) => ({ text: `${((out as { results?: unknown[] }).results ?? []).length} partition(s) handled; see the results in Retention.` }),
      }
    case 'pg_create':
      return {
        label: 'Create the partitions now',
        send: () => apiPost(`${base}/create`, { ...fields, interval: p.interval, count: p.count }),
        done: () => ({ text: 'Partitions created.' }),
      }
    case 'redis_ttl':
      return {
        label: 'Set the expiry now',
        phrase: str(p.match),
        send: (confirm) =>
          apiPost(`${base}/redis/ttl`, { db: p.redis_db ?? 0, match: p.match, ttl_seconds: p.ttl_seconds, dry_run: false, confirm, approval_id: id }),
        done: (out) => ({ text: `${(out as { applied?: number }).applied ?? 0} key(s) given an expiry.` }),
      }
    case 'redis_delete':
      return {
        label: 'Delete the keys now',
        phrase: `delete ${str(p.match)}`,
        send: (confirm) =>
          apiPost(`${base}/redis/delete`, { db: p.redis_db ?? 0, match: p.match, max_keys: p.max_keys, dry_run: false, confirm, approval_id: id }),
        done: (out) => ({ text: `${(out as { deleted?: number }).deleted ?? 0} key(s) deleted.` }),
      }
  }
  return null
}

export function RunApprovedOther({ d }: { d: ApprovalDetail }) {
  if (d.kind === 'transfer' || d.kind === 'transfer_to_lower') return <RunTransfer d={d} />
  const action = actionFor(d)
  return action ? <Confirmed action={action} /> : null
}

function Confirmed({ action }: { action: Action }) {
  const qc = useQueryClient()
  const [typed, setTyped] = useState('')
  const run = useMutation({ mutationFn: () => action.send(typed), onSettled: () => qc.invalidateQueries({ queryKey: ['approvals'] }) })
  if (run.isSuccess) return <Done {...action.done(run.data)} />
  return (
    <div className="space-y-2">
      {action.phrase && (
        <Field id="run-confirm" label={`Type ${action.phrase} to run it`}>
          <Input id="run-confirm" className="font-mono text-xs" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
        </Field>
      )}
      <Button disabled={run.isPending || (Boolean(action.phrase) && typed !== action.phrase)} onClick={() => run.mutate()}>
        {run.isPending ? 'Running…' : action.label}
      </Button>
      <p className="text-xs text-muted-foreground">Runs once, exactly as approved. If it fails, request approval again.</p>
      {run.isError && <ErrorText>{errorText(run.error)}</ErrorText>}
    </div>
  )
}

function Done({ text, link }: { text: string; link?: { to: string; label: string } }) {
  return (
    <div role="status" className="space-y-1 rounded-md border border-success/40 p-2">
      <p className="text-success">{text}</p>
      {link && (
        <Link className="underline" to={link.to}>
          {link.label}
        </Link>
      )}
    </div>
  )
}

interface TransferPreview {
  plan: Plan
  plan_token: string | null
  startable: boolean
  confirm_phrase: string | null
  tables: { issues: string[] }[]
}

/** A transfer is previewed again (fresh row counts and a new token), then started. */
function RunTransfer({ d }: { d: ApprovalDetail }) {
  const qc = useQueryClient()
  const [typed, setTyped] = useState('')
  const preview = useMutation({ mutationFn: () => apiPost<TransferPreview>('/transfers/preview', d.plan) })
  const start = useMutation({
    mutationFn: (p: TransferPreview) =>
      apiPost('/transfers', { plan: p.plan, plan_token: p.plan_token, confirm: p.confirm_phrase ? typed : undefined, approval_id: d.id }),
    onSettled: () => qc.invalidateQueries({ queryKey: ['approvals'] }),
  })
  if (start.isSuccess) return <Done text="Transfer started." link={{ to: '/transfers', label: 'Follow it in Data Transfers' }} />
  const p = preview.data
  const issues = p?.tables.flatMap((t) => t.issues) ?? []
  return (
    <div className="space-y-2">
      {!p && (
        <Button disabled={preview.isPending} onClick={() => preview.mutate()}>
          {preview.isPending ? 'Checking…' : 'Check it again before starting'}
        </Button>
      )}
      {p && !p.startable && (
        <ErrorText>{issues[0] ?? 'The transfer can’t start as approved.'} Request approval again for a changed plan.</ErrorText>
      )}
      {p?.startable && (
        <>
          {p.confirm_phrase && (
            <Field id="tr-confirm" label={`Type ${p.confirm_phrase} to start it`}>
              <Input id="tr-confirm" className="font-mono text-xs" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
            </Field>
          )}
          <Button disabled={start.isPending || (Boolean(p.confirm_phrase) && typed !== p.confirm_phrase)} onClick={() => start.mutate(p)}>
            {start.isPending ? 'Starting…' : 'Start the transfer'}
          </Button>
        </>
      )}
      <p className="text-xs text-muted-foreground">Runs once, exactly as approved. A failed transfer can be resumed; a new one needs a new approval.</p>
      {preview.isError && <ErrorText>{errorText(preview.error)}</ErrorText>}
      {start.isError && <ErrorText>{errorText(start.error)}</ErrorText>}
    </div>
  )
}
