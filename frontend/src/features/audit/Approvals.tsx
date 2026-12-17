import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router'
import { Badge } from '@/components/ui/badge'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type ApprovalDetail, type ApprovalRow, type ApprovalState, useApproval, useApprovals, useDecide, when } from '@/features/audit/api'
import { RunApprovedOther } from '@/features/audit/RunApprovedOther'
import { apiPost } from '@/services/api'

const STATE: Record<ApprovalState, { label: string; variant: 'ok' | 'fail' | 'muted' }> = {
  pending: { label: 'Waiting', variant: 'muted' },
  approved: { label: 'Approved', variant: 'ok' },
  rejected: { label: 'Rejected', variant: 'fail' },
  cancelled: { label: 'Cancelled', variant: 'muted' },
  expired: { label: 'Expired', variant: 'muted' },
  used: { label: 'Used', variant: 'muted' },
}

export function StateBadge({ state }: { state: ApprovalState }) {
  return <Badge variant={STATE[state].variant}>{STATE[state].label}</Badge>
}

function Row({ r, open, onOpen }: { r: ApprovalRow; open: boolean; onOpen: () => void }) {
  return (
    <li className="py-3">
      <button type="button" onClick={onOpen} aria-expanded={open} className="w-full text-left">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <span className="min-w-56 flex-1 font-medium">{r.summary}</span>
          <span className="ml-auto flex items-center gap-2">
            {r.can_decide && <Badge>Needs your decision</Badge>}
            <StateBadge state={r.state} />
          </span>
        </div>
        <p className="mt-1 text-xs text-muted-foreground">
          {r.kind_label} · {r.environment} · {r.target} · by {r.mine ? 'you' : r.requester} · {when(r.requested_at)} · approvals{' '}
          {r.approvals} of {r.required}
        </p>
      </button>
      {open && <Detail id={r.id} />}
    </li>
  )
}

function Detail({ id }: { id: string }) {
  const q = useApproval(id)
  const act = useDecide(id)
  const [comment, setComment] = useState('')
  const [confirmCancel, setConfirmCancel] = useState(false)
  if (q.isPending) return <p className="mt-3 text-sm text-muted-foreground">Loading…</p>
  if (q.isError) return <ErrorText>{errorText(q.error)}</ErrorText>
  const d = q.data
  return (
    <div className="mt-3 space-y-3 rounded-md border border-border bg-muted/30 p-3 text-sm">
      <div>
        <p className="font-medium">Reason</p>
        <p className="whitespace-pre-wrap">{d.reason}</p>
      </div>
      <div>
        <p className="font-medium">Exact plan</p>
        <pre className="mt-1 max-h-72 overflow-auto rounded-md bg-card p-2 text-xs">{JSON.stringify(d.plan, null, 2)}</pre>
        <p className="mt-1 break-all text-xs text-muted-foreground">
          Fingerprint {d.plan_sha256}. Any change to the plan needs a new approval.
        </p>
      </div>
      <p className="text-xs text-muted-foreground">
        {d.state === 'pending' && `Waits until ${when(d.expires_at)}.`}
        {d.state === 'approved' && `Can be run once by the requester until ${when(d.expires_at)}.`}
        {d.state === 'used' && `Used ${when(d.used_at)}.`}
        {['rejected', 'cancelled', 'expired'].includes(d.state) && `Closed ${when(d.closed_at)}.`}
      </p>
      {d.decisions.length > 0 && (
        <ul className="space-y-1">
          {d.decisions.map((x) => (
            <li key={x.approver + x.decided_at}>
              <span className={x.decision === 'approve' ? 'text-success' : 'text-destructive'}>
                {x.decision === 'approve' ? 'Approved' : 'Rejected'}
              </span>{' '}
              by {x.approver} · {when(x.decided_at)}
              {x.comment && <span className="text-muted-foreground"> — {x.comment}</span>}
            </li>
          ))}
        </ul>
      )}
      {d.can_decide && (
        <div className="space-y-2">
          <Field id={`c-${id}`} label="Comment (needed to reject)">
            <Input id={`c-${id}`} value={comment} maxLength={1000} onChange={(e) => setComment(e.target.value)} />
          </Field>
          <div className="flex flex-wrap gap-2">
            <Button disabled={act.isPending} onClick={() => act.mutate({ action: 'approve', comment })}>
              Approve
            </Button>
            <Button
              variant="danger"
              disabled={act.isPending || !comment.trim()}
              onClick={() => act.mutate({ action: 'reject', comment })}
            >
              Reject
            </Button>
          </div>
        </div>
      )}
      {d.mine && d.state === 'approved' && <RunApproved d={d} />}
      {d.mine && d.state === 'approved' && <RunApprovedOther d={d} />}
      {d.can_cancel &&
        (confirmCancel ? (
          <div className="flex flex-wrap items-center gap-2">
            <span>Cancel this request?</span>
            <Button variant="danger" disabled={act.isPending} onClick={() => act.mutate({ action: 'cancel' })}>
              Yes, cancel it
            </Button>
            <Button variant="secondary" onClick={() => setConfirmCancel(false)}>
              Keep it
            </Button>
          </div>
        ) : (
          <Button variant="secondary" onClick={() => setConfirmCancel(true)}>
            Cancel request
          </Button>
        ))}
      {act.isError && <ErrorText>{errorText(act.error)}</ErrorText>}
    </div>
  )
}

const ENGINES = ['postgres', 'clickhouse', 'redis', 'kafka']

/** Runs an approved request exactly as approved: engine changes here, SQL in the workspace. */
function RunApproved({ d }: { d: ApprovalDetail }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const plan = d.plan as { engine?: string; op?: string; params?: Record<string, unknown>; sql?: string; database?: string | null }
  const run = useMutation({
    mutationFn: () =>
      apiPost<{ message?: string; password?: string }>(`/endpoints/${d.endpoint_id}/${plan.engine}/changes/${plan.op}`, {
        params: plan.params ?? {},
        approval_id: d.id,
      }),
    onSettled: () => qc.invalidateQueries({ queryKey: ['approvals'] }),
  })
  if (typeof plan.sql === 'string' && d.endpoint_id) {
    return (
      <Button
        onClick={() =>
          navigate('/sql', { state: { approval: { id: d.id, endpoint_id: d.endpoint_id, database: plan.database ?? null, sql: plan.sql } } })
        }
      >
        Open in SQL workspace to run
      </Button>
    )
  }
  if (!plan.engine || !ENGINES.includes(plan.engine) || !plan.op || !d.endpoint_id) return null
  if (run.isSuccess)
    return (
      <div role="status" className="space-y-1 rounded-md border border-success/40 p-2">
        <p className="text-success">{run.data.message ?? 'Done.'}</p>
        {run.data.password && (
          <p>
            Generated password, shown only now: <code className="select-all break-all font-mono">{run.data.password}</code>
          </p>
        )}
      </div>
    )
  return (
    <div className="space-y-1">
      <Button disabled={run.isPending} onClick={() => run.mutate()}>
        {run.isPending ? 'Running…' : 'Run it now'}
      </Button>
      <p className="text-xs text-muted-foreground">Runs once, exactly as approved. If it fails, request approval again.</p>
      {run.isError && <ErrorText>{errorText(run.error)}</ErrorText>}
    </div>
  )
}

export function ApprovalsTab({ initial }: { initial: string | null }) {
  const [state, setState] = useState<'open' | 'closed'>('open')
  const [open, setOpen] = useState<string | null>(initial)
  const q = useApprovals(state)
  const rows = q.data ?? []
  const waiting = rows.filter((r) => r.can_decide).length
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div>
          <CardTitle>Approval requests</CardTitle>
          <CardDescription>
            Requests come from the modules that run the operation. Nobody approves their own request, and an approval counts for one run.
          </CardDescription>
        </div>
        <select
          aria-label="Show"
          className="ml-auto rounded-md border border-border bg-card px-3 py-2 text-sm"
          value={state}
          onChange={(e) => setState(e.target.value as 'open' | 'closed')}
        >
          <option value="open">Open</option>
          <option value="closed">Closed</option>
        </select>
      </div>
      {state === 'open' && waiting > 0 && <p className="text-sm font-medium">{waiting} waiting for your decision.</p>}
      {q.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
      {q.isError && <ErrorText>{errorText(q.error)}</ErrorText>}
      {q.isSuccess && rows.length === 0 && (
        <p className="text-sm text-muted-foreground">{state === 'open' ? 'No open requests.' : 'No closed requests yet.'}</p>
      )}
      <ul className="divide-y divide-border">
        {rows.map((r) => (
          <Row key={r.id} r={r} open={open === r.id} onOpen={() => setOpen(open === r.id ? null : r.id)} />
        ))}
      </ul>
    </Card>
  )
}
