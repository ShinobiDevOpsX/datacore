import { type FormEvent, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type AuditFilters, type AuditRow, filterQuery, useAuditActions, useAuditEvents, useVerifyChain, when } from '@/features/audit/api'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const OUTCOME = { success: 'ok', failure: 'fail', denied: 'fail' } as const

function Json({ label, value }: { label: string; value: unknown }) {
  if (value == null) return null
  return (
    <div>
      <p className="text-xs font-medium">{label}</p>
      <pre className="max-h-48 overflow-auto rounded-md bg-card p-2 text-xs">{JSON.stringify(value, null, 2)}</pre>
    </div>
  )
}

function Event({ e }: { e: AuditRow }) {
  const [open, setOpen] = useState(false)
  const who = e.actor_name ?? (e.actor_kind === 'employee' ? 'Removed employee' : e.actor_kind === 'system' ? 'DataCore' : 'Anonymous')
  return (
    <li className="py-2">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="w-full text-left">
        <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <span className="min-w-56 flex-1 font-mono text-sm">{e.action}</span>
          <span className="ml-auto">
            <Badge variant={OUTCOME[e.outcome]}>{e.outcome}</Badge>
          </span>
        </div>
        <p className="mt-0.5 break-all text-xs text-muted-foreground">
          {when(e.occurred_at)} · {who}
          {e.environment && ` · ${e.environment}`}
          {e.target && ` · ${e.target}`}
        </p>
      </button>
      {open && (
        <div className="mt-2 space-y-2 rounded-md border border-border bg-muted/30 p-3">
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
            <dt className="text-muted-foreground">Record</dt>
            <dd>#{e.id}</dd>
            {e.actor_email && (
              <>
                <dt className="text-muted-foreground">Actor</dt>
                <dd className="break-all">{e.actor_email}</dd>
              </>
            )}
            {e.request_id && (
              <>
                <dt className="text-muted-foreground">Request</dt>
                <dd className="break-all font-mono">{e.request_id}</dd>
              </>
            )}
            {e.job_id && (
              <>
                <dt className="text-muted-foreground">Job</dt>
                <dd className="break-all font-mono">{e.job_id}</dd>
              </>
            )}
            {e.approval_ref && (
              <>
                <dt className="text-muted-foreground">Approval</dt>
                <dd className="break-all font-mono">{e.approval_ref}</dd>
              </>
            )}
          </dl>
          <Json label="Before" value={e.before} />
          <Json label="After" value={e.after} />
          <Json label="Detail" value={e.detail} />
        </div>
      )}
    </li>
  )
}

export function TrailTab() {
  const [draft, setDraft] = useState<AuditFilters>({})
  const [filters, setFilters] = useState<AuditFilters>({})
  const actions = useAuditActions(true)
  const q = useAuditEvents(filters, true)
  const verify = useVerifyChain()
  const events = q.data?.pages.flatMap((p) => p.events) ?? []
  const set = (k: keyof AuditFilters) => (e: { target: { value: string } }) => setDraft({ ...draft, [k]: e.target.value })
  const apply = (e: FormEvent) => {
    e.preventDefault()
    setFilters({ ...draft, action: draft.action?.trim() || undefined, target: draft.target?.trim() || undefined })
  }
  const exportUrl = `/api/audit/export.csv?${filterQuery(filters)}`
  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <div>
          <CardTitle>Audit trail</CardTitle>
          <CardDescription>
            Every record is kept, can't be changed or deleted, and is chained to the one before it so tampering shows.
          </CardDescription>
        </div>
        <form onSubmit={apply} className="grid gap-3 sm:grid-cols-2">
          <Field id="f-action" label="Action starts with">
            <Input id="f-action" list="audit-actions" placeholder="approval." value={draft.action ?? ''} onChange={set('action')} />
            <datalist id="audit-actions">
              {actions.data?.map((a) => (
                <option key={a} value={a} />
              ))}
            </datalist>
          </Field>
          <Field id="f-target" label="Target starts with">
            <Input id="f-target" placeholder="employee:" value={draft.target ?? ''} onChange={set('target')} />
          </Field>
          <Field id="f-outcome" label="Outcome">
            <select id="f-outcome" className={select} value={draft.outcome ?? ''} onChange={set('outcome')}>
              <option value="">Any</option>
              <option value="success">Success</option>
              <option value="denied">Denied</option>
              <option value="failure">Failure</option>
            </select>
          </Field>
          <div className="grid grid-cols-2 gap-3">
            <Field id="f-since" label="From">
              <Input id="f-since" type="datetime-local" value={draft.since ?? ''} onChange={set('since')} />
            </Field>
            <Field id="f-until" label="Until">
              <Input id="f-until" type="datetime-local" value={draft.until ?? ''} onChange={set('until')} />
            </Field>
          </div>
          <div className="flex flex-wrap gap-2 sm:col-span-2">
            <Button type="submit">Search</Button>
            <Button
              variant="secondary"
              onClick={() => {
                setDraft({})
                setFilters({})
              }}
            >
              Clear
            </Button>
            <a className="inline-flex items-center rounded-md border border-border bg-card px-3 py-2 text-sm hover:bg-muted" href={exportUrl} download>
              Export CSV
            </a>
            <Button variant="secondary" className="ml-auto" disabled={verify.isPending} onClick={() => verify.mutate()}>
              {verify.isPending ? 'Checking…' : 'Check the chain'}
            </Button>
          </div>
        </form>
        {verify.data && (
          <p role="status" className={verify.data.intact ? 'text-sm text-success' : 'text-sm text-destructive'}>
            {verify.data.intact
              ? `Chain intact: ${verify.data.checked} records checked.`
              : `Chain broken at record #${verify.data.broken_at}. Treat the records from there on as untrusted.`}
          </p>
        )}
        {verify.isError && <ErrorText>{errorText(verify.error)}</ErrorText>}
        <p className="text-xs text-muted-foreground">Exports hold at most 10,000 records and are themselves recorded.</p>
      </Card>
      <Card>
        {q.isPending && <p className="text-sm text-muted-foreground">Loading…</p>}
        {q.isError && <ErrorText>{errorText(q.error)}</ErrorText>}
        {q.isSuccess && events.length === 0 && <p className="text-sm text-muted-foreground">No records match.</p>}
        <ul className="divide-y divide-border">
          {events.map((e) => (
            <Event key={e.id} e={e} />
          ))}
        </ul>
        {q.hasNextPage && (
          <Button variant="secondary" className="mt-3" disabled={q.isFetchingNextPage} onClick={() => q.fetchNextPage()}>
            {q.isFetchingNextPage ? 'Loading…' : 'Show older'}
          </Button>
        )}
      </Card>
    </div>
  )
}
