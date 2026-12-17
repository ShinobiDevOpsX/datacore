import { Play, Square } from 'lucide-react'
import { lazy, Suspense, useMemo, useState } from 'react'
import { Link, useLocation } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { EnvBadges } from '@/features/environments/badges'
import type { Row } from '@/features/postgres/api'
import { DataTable } from '@/features/postgres/DataTable'
import {
  type HistoryItem,
  type QueryResult,
  type WritePreview,
  useCancelQuery,
  usePreviewWrite,
  useRequestWrite,
  useRunQuery,
  useSqlDefaults,
  useSqlEndpoints,
  useSqlHistory,
} from '@/features/sql/api'

// Monaco is large: loaded only when this page opens.
const SqlEditor = lazy(() => import('@/features/sql/SqlEditor'))

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const LIMITS = [100, 1000, 5000, 10000]

function Results({ result }: { result: QueryResult }) {
  const rows: Row[] = result.rows.map((r) => Object.fromEntries(r.map((v, i) => [`c${i}`, v])))
  return (
    <Card className="space-y-2">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <CardTitle>Results</CardTitle>
        <span className="text-xs text-muted-foreground">
          {result.statement ? `${result.statement} · ` : ''}
          {result.affected_rows != null ? `${result.affected_rows.toLocaleString()} row(s) affected · ` : ''}
          {result.statement && result.columns.length === 0 ? '' : `${result.row_count.toLocaleString()} row(s) · `}
          {result.duration_ms.toLocaleString()} ms
        </span>
      </div>
      {result.truncated && <p className="text-xs text-amber-600 dark:text-amber-400">{result.truncated_reason}</p>}
      {result.columns.length === 0 ? (
        <p className="text-sm text-muted-foreground">{result.statement ? 'Done.' : 'The statement returned no columns.'}</p>
      ) : (
        <DataTable
          rows={rows}
          empty="No rows."
          rowKey={(r) => String(rows.indexOf(r))}
          columns={result.columns.map((c, i) => ({
            key: `c${i}`,
            label: `${c.name} (${c.type})`,
            className: 'font-mono text-xs whitespace-pre-wrap break-all max-w-md align-top',
            render: (r: Row) => (r[`c${i}`] === null ? <span className="text-muted-foreground">NULL</span> : String(r[`c${i}`])),
          }))}
        />
      )}
    </Card>
  )
}

function ConfirmWrite({
  preview,
  busy,
  onExecute,
  onCancel,
  approvalId,
  onRequest,
}: {
  preview: WritePreview
  busy: boolean
  onExecute: (typed: string) => void
  onCancel: () => void
  approvalId?: string
  onRequest: (reason: string) => void
}) {
  const [typed, setTyped] = useState('')
  const [reason, setReason] = useState('')
  const needs = preview.approval.mode !== 'none'
  return (
    <div className={`space-y-2 rounded-md border p-3 ${preview.destructive ? 'border-destructive/60' : 'border-border'}`}>
      <div className="text-sm font-medium">
        {preview.statement} on {preview.environment_name}
        {preview.database ? ` · database ${preview.database}` : ''}
      </div>
      {preview.reasons.map((r) => (
        <p key={r} className="text-sm text-destructive">
          {r}
        </p>
      ))}
      <p className="text-xs text-muted-foreground">
        {preview.transactional
          ? 'Runs in a transaction with the management login: it is committed if it succeeds and rolled back if it fails or times out.'
          : 'Runs with the management login. ClickHouse has no rollback: a statement that fails or is stopped may have partly run.'}{' '}
        The statement and its outcome are audited.
      </p>
      {needs && !approvalId && (
        <div className="space-y-2 rounded-md border border-border bg-muted/30 p-2">
          <p className="text-sm">
            This statement needs {preview.approval.mode === 'dual' ? 'two approvals' : 'an approval'} here before it can run. Approvers
            see the exact statement.
          </p>
          <Field id="sql-reason" label="Why is it needed?">
            <Input id="sql-reason" value={reason} maxLength={1000} onChange={(e) => setReason(e.target.value)} />
          </Field>
          <div className="flex gap-2">
            <Button type="button" disabled={reason.trim().length < 5 || busy} onClick={() => onRequest(reason.trim())}>
              Request approval
            </Button>
            <Button type="button" variant="secondary" onClick={onCancel}>
              Back
            </Button>
          </div>
        </div>
      )}
      {needs && approvalId && <p className="text-sm text-success">Running with your approved request. It can be used once.</p>}
      {(!needs || approvalId) && (
      <>
      <Field id="sql-confirm" label={`Type ${preview.confirm_phrase} to run it`}>
        <Input id="sql-confirm" className="font-mono text-xs" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
      </Field>
      <div className="flex gap-2">
        <Button type="button" disabled={typed !== preview.confirm_phrase || busy} onClick={() => onExecute(typed)}>
          Run write
        </Button>
        <Button type="button" variant="secondary" onClick={onCancel}>
          Back
        </Button>
      </div>
      </>
      )}
    </div>
  )
}

function History({ endpointId, onPick }: { endpointId?: string; onPick: (h: HistoryItem) => void }) {
  const history = useSqlHistory(endpointId)
  return (
    <Card className="space-y-2">
      <CardTitle>Your recent queries</CardTitle>
      <p className="text-xs text-muted-foreground">Kept for 90 days. Only you see them here; queries are also in the audit log.</p>
      {history.isError && <ErrorText>{errorText(history.error)}</ErrorText>}
      <ul className="max-h-96 space-y-1 overflow-y-auto">
        {(history.data ?? []).map((h) => (
          <li key={h.id}>
            <button
              type="button"
              onClick={() => onPick(h)}
              className="w-full rounded-md border border-border p-2 text-left hover:bg-muted/50"
              title="Load into the editor"
            >
              <div className="truncate font-mono text-xs">{h.query_text}</div>
              <div className="text-xs text-muted-foreground">
                {h.mode === 'write' ? 'write · ' : ''}
                {new Date(h.started_at).toLocaleString()} · {h.state}
                {h.row_count != null ? ` · ${h.row_count} row(s)` : ''}
                {h.duration_ms != null ? ` · ${h.duration_ms} ms` : ''}
              </div>
              {h.error && <div className="truncate text-xs text-destructive">{h.error}</div>}
            </button>
          </li>
        ))}
        {history.data?.length === 0 && <li className="text-sm text-muted-foreground">No queries yet.</li>}
      </ul>
    </Card>
  )
}

export function SqlWorkspacePage() {
  // Handed over from Audit & Approvals: an approved statement to run once (router state, never the URL).
  const location = useLocation()
  const handoff = (location.state as { approval?: { id: string; endpoint_id: string; database: string | null; sql: string } } | null)
    ?.approval
  const endpoints = useSqlEndpoints()
  const [endpointId, setEndpointId] = useState(handoff?.endpoint_id ?? '')
  const [sql, setSql] = useState(handoff?.sql ?? 'SELECT 1')
  const [database, setDatabase] = useState(handoff?.database ?? '')
  const defaults = useSqlDefaults()
  // Unset until the user picks: the Settings page's defaults apply.
  const [pickedLimit, setLimit] = useState<number>()
  const [pickedTimeout, setTimeoutSeconds] = useState<string>()
  const limit = pickedLimit ?? defaults.data?.row_limit ?? 1000
  const timeout = pickedTimeout ?? String(defaults.data?.timeout_seconds ?? 30)
  const limits = useMemo(() => [...new Set([...LIMITS, limit])].sort((a, b) => a - b), [limit])
  const [running, setRunning] = useState<string>()
  const run = useRunQuery()
  const cancel = useCancelQuery()
  const previewWrite = usePreviewWrite()
  const [mode, setMode] = useState<'read' | 'write'>(handoff ? 'write' : 'read')
  const [preview, setPreview] = useState<WritePreview>()
  const requestWrite = useRequestWrite()
  const [approvalId, setApprovalId] = useState<string | undefined>(handoff?.id)

  const ep = endpoints.data?.find((e) => e.id === endpointId)
  const groups = useMemo(() => {
    const m = new Map<string, NonNullable<typeof endpoints.data>>()
    for (const e of endpoints.data ?? []) m.set(e.environment_name, [...(m.get(e.environment_name) ?? []), e])
    return [...m.entries()]
  }, [endpoints.data])

  const seconds = Number(timeout)
  const valid = Boolean(ep?.can_query) && sql.trim() !== '' && Number.isInteger(seconds) && seconds >= 1 && seconds <= 300

  const writing = mode === 'write' && Boolean(ep?.can_write)
  const dbParam = database.trim() ? { database: database.trim() } : {}

  function execute(extra: { mode?: 'write'; plan_token?: string; confirm?: string; approval_id?: string } = {}) {
    if (!ep) return
    const queryId = crypto.randomUUID()
    setRunning(queryId)
    cancel.reset()
    run.mutate(
      { endpoint_id: ep.id, sql, row_limit: limit, timeout_seconds: seconds, query_id: queryId, ...dbParam, ...extra },
      {
        onSettled: () => {
          setRunning(undefined)
          setPreview(undefined)
          if (extra.approval_id) setApprovalId(undefined) // used up either way
        },
      },
    )
  }

  function onRun() {
    if (!ep || !valid || run.isPending || previewWrite.isPending) return
    if (writing) {
      run.reset()
      previewWrite.mutate({ endpoint_id: ep.id, sql, ...dbParam }, { onSuccess: setPreview })
      return
    }
    execute()
  }

  const resetWrite = () => {
    setPreview(undefined)
    previewWrite.reset()
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">SQL Workspace</h1>
        <p className="text-sm text-muted-foreground">
          Read-only queries on PostgreSQL and ClickHouse: one statement per run, with row and time limits. Every query is
          audited with its text; results are never stored.
        </p>
      </div>
      {endpoints.isError && <ErrorText>{errorText(endpoints.error)}</ErrorText>}
      {endpoints.data?.length === 0 && (
        <p className="text-sm text-muted-foreground">No endpoints you may query. Ask an Admin for the SQL workspace permission.</p>
      )}
      <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_22rem]">
        <div className="space-y-4">
          <Card className="space-y-3">
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)_7rem_7rem]">
              <Field id="sql-endpoint" label="Endpoint">
                <select
                  id="sql-endpoint"
                  className={select}
                  value={endpointId}
                  onChange={(e) => {
                    setEndpointId(e.target.value)
                    setDatabase('')
                    setMode('read')
                    resetWrite()
                  }}
                >
                  <option value="">Choose an endpoint</option>
                  {groups.map(([env, list]) => (
                    <optgroup key={env} label={env}>
                      {list.map((e) => (
                        <option key={e.id} value={e.id} disabled={!e.can_query}>
                          {e.cluster_name} / {e.name} ({e.engine === 'postgresql' ? 'PostgreSQL' : 'ClickHouse'})
                          {e.is_production ? ' · production' : ''}
                          {!e.can_query ? ' · not permitted' : ''}
                        </option>
                      ))}
                    </optgroup>
                  ))}
                </select>
              </Field>
              <Field id="sql-db" label="Database">
                <Input id="sql-db" value={database} onChange={(e) => setDatabase(e.target.value)} placeholder={ep?.database ?? 'default'} />
              </Field>
              <Field id="sql-limit" label="Row limit">
                <select id="sql-limit" className={select} value={limit} onChange={(e) => setLimit(Number(e.target.value))}>
                  {limits.map((l) => (
                    <option key={l} value={l}>
                      {l.toLocaleString()}
                    </option>
                  ))}
                </select>
              </Field>
              <Field id="sql-timeout" label="Timeout (s)">
                <Input id="sql-timeout" inputMode="numeric" value={timeout} onChange={(e) => setTimeoutSeconds(e.target.value)} />
              </Field>
            </div>
            {ep && (
              <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                <EnvBadges production={ep.is_production} status="active" />
                {ep.host}:{ep.port}
                {(ep.can_write || ep.write_blocked) && (
                  <span className="ml-auto inline-flex items-center gap-3 text-sm text-foreground" role="radiogroup" aria-label="Query mode">
                    <label className="inline-flex items-center gap-1">
                      <input type="radio" name="sql-mode" checked={mode === 'read'} onChange={() => { setMode('read'); resetWrite() }} />
                      Read-only
                    </label>
                    <label className="inline-flex items-center gap-1" title={ep.write_blocked ?? undefined}>
                      <input type="radio" name="sql-mode" checked={mode === 'write'} disabled={!ep.can_write} onChange={() => setMode('write')} />
                      Write
                    </label>
                  </span>
                )}
              </div>
            )}
            {ep?.write_blocked && <p className="text-xs text-muted-foreground">Writes: {ep.write_blocked}</p>}
            <Suspense fallback={<div className="h-64 rounded-md border border-border p-3 text-sm text-muted-foreground">Loading editor…</div>}>
              <SqlEditor
                value={sql}
                onChange={(v) => {
                  setSql(v)
                  if (preview) resetWrite()
                }}
                onRun={onRun}
                language={ep?.engine === 'postgresql' ? 'pgsql' : 'sql'}
              />
            </Suspense>
            <div className="flex flex-wrap items-center gap-2">
              <Button type="button" onClick={onRun} disabled={!valid || run.isPending || previewWrite.isPending || Boolean(preview)}>
                <Play className="mr-1 size-4" aria-hidden />
                {writing ? 'Preview write' : 'Run'}
              </Button>
              {running && (
                <Button type="button" variant="secondary" disabled={cancel.isPending} onClick={() => cancel.mutate(running)}>
                  <Square className="mr-1 size-4" aria-hidden />
                  Cancel
                </Button>
              )}
              <span className="text-xs text-muted-foreground">Ctrl/Cmd + Enter runs the query.</span>
              {run.isPending && <span className="text-sm">Running…</span>}
            </div>
            {preview && (
              <ConfirmWrite
                preview={preview}
                busy={run.isPending}
                onExecute={(typed) =>
                  execute({ mode: 'write', plan_token: preview.plan_token, confirm: typed, ...(approvalId ? { approval_id: approvalId } : {}) })
                }
                onCancel={resetWrite}
                approvalId={approvalId}
                onRequest={(reason) =>
                  ep && requestWrite.mutate({ endpoint_id: ep.id, sql, ...dbParam, reason }, { onSuccess: () => setPreview(undefined) })
                }
              />
            )}
            {requestWrite.isSuccess && (
              <p role="status" className="text-sm text-success">
                Sent for approval. Once it is approved, run it from <Link className="underline" to="/audit">Audit & Approvals</Link>.
              </p>
            )}
            {requestWrite.isError && <ErrorText>{errorText(requestWrite.error)}</ErrorText>}
            {previewWrite.isError && <ErrorText>{errorText(previewWrite.error)}</ErrorText>}
            {cancel.isError && <ErrorText>{errorText(cancel.error)}</ErrorText>}
            {run.isError && <ErrorText>{errorText(run.error)}</ErrorText>}
          </Card>
          {run.isSuccess && <Results result={run.data} />}
        </div>
        <History
          endpointId={endpointId || undefined}
          onPick={(h) => {
            setSql(h.query_text)
            if (h.database) setDatabase(h.database)
          }}
        />
      </div>
    </div>
  )
}
