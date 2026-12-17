import { AlertTriangle, CheckCircle2, Lock, Play, Plus, XCircle } from 'lucide-react'
import { lazy, Suspense, useMemo, useState } from 'react'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import {
  type Analysis,
  type Comparison,
  type DryRun,
  type Engine,
  type MigrationEndpoint,
  type Migration,
  type MigrationSummary,
  type Run,
  type StageStatus,
  type Stage,
  type Track,
  useAnalyze,
  useArchiveTrack,
  useCancelRun,
  useMarkInterrupted,
  useStartRun,
  useTrackRuns,
  useCompare,
  useDeleteMigration,
  useDryRun,
  useMigration,
  useMigrationEndpoints,
  useSaveMigration,
  useSaveTrack,
  useTrack,
  useTracks,
} from '@/features/migrations/api'

const SqlEditor = lazy(() => import('@/features/sql/SqlEditor'))

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const textarea = 'w-full rounded-md border border-border bg-background px-3 py-2 font-mono text-xs'
const ENGINE_LABEL: Record<Engine, string> = { postgresql: 'PostgreSQL', clickhouse: 'ClickHouse' }

// ---------------------------------------------------------------- tracks

interface StageDraft {
  endpoint_id: string
  database: string
}

function TrackEditor({ endpoints, track, onSaved, onCancel }: { endpoints: MigrationEndpoint[]; track?: Track; onSaved: (id: string) => void; onCancel: () => void }) {
  const manageable = endpoints.filter((e) => e.permissions.includes('migration.manage'))
  const [name, setName] = useState(track?.name ?? '')
  const [engine, setEngine] = useState<Engine>(track?.engine ?? manageable[0]?.engine ?? 'postgresql')
  const [description, setDescription] = useState(track?.description ?? '')
  const [stages, setStages] = useState<StageDraft[]>(track?.stages.map((s) => ({ endpoint_id: s.endpoint_id, database: s.database })) ?? [])
  const save = useSaveTrack()
  const options = manageable.filter((e) => e.engine === engine)
  const setStage = (i: number, patch: Partial<StageDraft>) => setStages(stages.map((s, j) => (j === i ? { ...s, ...patch } : s)))
  const move = (i: number, d: number) => setStages(stages.map((s, j) => (j === i ? stages[i + d] : j === i + d ? stages[i] : s) ?? s))
  const submit = () =>
    save.mutate(
      {
        id: track?.id,
        body: { name, engine, description, stages: stages.map((s) => ({ endpoint_id: s.endpoint_id, database: s.database.trim() || null })) },
      },
      { onSuccess: (t) => onSaved(t.id) },
    )
  return (
    <Card className="space-y-3">
      <CardTitle>{track ? `Edit ${track.name}` : 'New track'}</CardTitle>
      <p className="text-sm text-muted-foreground">
        A track is one database's migration history, promoted through stages in order (for example staging, then UAT, then production). Every stage uses the same
        engine.
      </p>
      <div className="grid gap-3 md:grid-cols-2">
        <Field id="track-name" label="Name">
          <Input id="track-name" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field id="track-engine" label="Engine">
          <select
            id="track-engine"
            className={select}
            value={engine}
            disabled={!!track}
            onChange={(e) => {
              setEngine(e.target.value as Engine)
              setStages([])
            }}
          >
            <option value="postgresql">PostgreSQL</option>
            <option value="clickhouse">ClickHouse</option>
          </select>
        </Field>
      </div>
      <Field id="track-description" label="Description">
        <Input id="track-description" value={description} maxLength={2000} onChange={(e) => setDescription(e.target.value)} />
      </Field>
      <div className="space-y-2">
        <p className="text-sm font-medium">Stages, in promotion order</p>
        {stages.map((s, i) => {
          const ep = endpoints.find((e) => e.id === s.endpoint_id)
          return (
            <div key={i} className="flex flex-wrap items-center gap-2">
              <span className="w-6 text-xs text-muted-foreground">{i + 1}.</span>
              <select
                aria-label={`Stage ${i + 1} endpoint`}
                className={`${select} max-w-md`}
                value={s.endpoint_id}
                onChange={(e) => setStage(i, { endpoint_id: e.target.value })}
              >
                {options.map((e) => (
                  <option key={e.id} value={e.id}>
                    {e.label}
                    {e.is_production ? ' (production)' : ''}
                  </option>
                ))}
              </select>
              <Input
                aria-label={`Stage ${i + 1} database`}
                className="max-w-48"
                placeholder={ep?.database ?? (engine === 'postgresql' ? 'postgres' : 'default')}
                value={s.database}
                maxLength={128}
                onChange={(e) => setStage(i, { database: e.target.value })}
              />
              <Button variant="secondary" disabled={i === 0} onClick={() => move(i, -1)} aria-label={`Move stage ${i + 1} up`}>
                ↑
              </Button>
              <Button variant="secondary" disabled={i === stages.length - 1} onClick={() => move(i, 1)} aria-label={`Move stage ${i + 1} down`}>
                ↓
              </Button>
              <Button variant="danger" onClick={() => setStages(stages.filter((_, j) => j !== i))}>
                Remove
              </Button>
            </div>
          )
        })}
        {options.length === 0 && <p className="text-sm text-muted-foreground">You can't manage migrations on any {ENGINE_LABEL[engine]} endpoint.</p>}
        {options.length > 0 && stages.length < 10 && (
          <Button
            variant="secondary"
            onClick={() => {
              const used = new Set(stages.map((s) => s.endpoint_id))
              const next = options.find((e) => !used.has(e.id)) ?? options[0]
              if (!next) return
              setStages([...stages, { endpoint_id: next.id, database: '' }])
            }}
          >
            <Plus className="size-4" aria-hidden /> Add stage
          </Button>
        )}
        {track && <p className="text-xs text-muted-foreground">Changing stages clears earlier dry-run results.</p>}
      </div>
      {save.isError && <ErrorText>{errorText(save.error)}</ErrorText>}
      <div className="flex gap-2">
        <Button disabled={!name.trim() || stages.length === 0 || save.isPending} onClick={submit}>
          {save.isPending ? 'Saving…' : 'Save track'}
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </Card>
  )
}

// ---------------------------------------------------------------- checks

function AnalysisView({ analysis }: { analysis: Analysis }) {
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-3 text-sm">
        {analysis.ok ? (
          <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400">
            <CheckCircle2 className="size-4" aria-hidden /> Checks passed
          </span>
        ) : (
          <span className="inline-flex items-center gap-1 text-destructive">
            <XCircle className="size-4" aria-hidden /> Needs changes
          </span>
        )}
        {analysis.destructive && (
          <span className="inline-flex items-center gap-1 text-amber-600 dark:text-amber-400">
            <AlertTriangle className="size-4" aria-hidden /> Destructive
          </span>
        )}
        {!analysis.transactional && <span className="text-amber-600 dark:text-amber-400">Has statements that can't run in a transaction</span>}
      </div>
      {analysis.errors.map((e) => (
        <ErrorText key={e}>{e}</ErrorText>
      ))}
      {analysis.statements.length > 0 && (
        <div className="overflow-x-auto">
          <table className="w-full min-w-[40rem] text-sm">
            <thead>
              <tr className="text-left text-xs text-muted-foreground">
                <th className="py-1 pr-3">#</th>
                <th className="py-1 pr-3">Statement</th>
                <th className="py-1">Notes</th>
              </tr>
            </thead>
            <tbody>
              {analysis.statements.map((s) => (
                <tr key={s.index} className="border-t border-border align-top">
                  <td className="py-1.5 pr-3 text-xs text-muted-foreground">{s.index}</td>
                  <td className="max-w-md truncate py-1.5 pr-3 font-mono text-xs" title={s.preview}>
                    {s.preview}
                  </td>
                  <td className="py-1.5 text-xs">
                    {s.error && <p className="text-destructive">{s.error}</p>}
                    {s.destructive.map((d) => (
                      <p key={d} className="text-amber-600 dark:text-amber-400">
                        {d}
                      </p>
                    ))}
                    {!s.transactional && <p className="text-amber-600 dark:text-amber-400">Can't run in a transaction: a dry run skips it.</p>}
                    {!s.error && s.destructive.length === 0 && s.transactional && <span className="text-muted-foreground">—</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function DryRunBadge({ run }: { run: DryRun | null | undefined }) {
  if (!run) return <span className="text-xs text-muted-foreground">not run</span>
  if (!run.current) return <span className="text-xs text-muted-foreground">outdated</span>
  return run.ok ? (
    <span className="text-xs text-emerald-600 dark:text-emerald-400">passed</span>
  ) : (
    <span className="text-xs text-destructive">failed</span>
  )
}

function DryRunResult({ run }: { run: DryRun }) {
  return (
    <div className="space-y-1 text-xs">
      <p className={run.ok ? 'text-emerald-600 dark:text-emerald-400' : 'text-destructive'}>
        {run.ok ? 'Dry run passed' : 'Dry run failed'} · {new Date(run.at).toLocaleString()}
        {run.current ? '' : ' · the script changed since'}
      </p>
      {run.error && <p className="whitespace-pre-wrap text-destructive">{run.error}</p>}
      {run.results.length > 0 && (
        <p className="text-muted-foreground">{run.results.map((r) => `${r.index}: ${r.status}`).join(' · ')}</p>
      )}
    </div>
  )
}

// ---------------------------------------------------------------- migrations

function MigrationEditor({
  track,
  id,
  versions,
  onDone,
}: {
  track: Track
  id?: string
  versions: number[]
  onDone: (id?: string) => void
}) {
  const existing = useMigration(id)
  if (id && existing.isError) return <ErrorText>{errorText(existing.error)}</ErrorText>
  if (id && !existing.data) return <p className="text-sm text-muted-foreground">Loading…</p>
  return <MigrationForm track={track} m={existing.data} versions={versions} onDone={onDone} />
}

function MigrationForm({
  track,
  m,
  versions,
  onDone,
}: {
  track: Track
  m?: Migration
  versions: number[]
  onDone: (id?: string) => void
}) {
  const id = m?.id
  const [name, setName] = useState(m?.name ?? '')
  const [script, setScript] = useState(m?.script ?? '')
  const [recoveryScript, setRecoveryScript] = useState(m?.recovery_script ?? '')
  const [notes, setNotes] = useState(m?.recovery_notes ?? '')
  const [deps, setDeps] = useState<number[]>(m?.depends_on ?? [])
  const save = useSaveMigration()
  const del = useDeleteMigration()
  const analyze = useAnalyze()
  const dry = useDryRun()
  const [stageRun, setStageRun] = useState<{ stage: string; run: DryRun }>()
  const locked = m?.status === 'locked'
  const editable = track.can_write && !locked
  const earlier = versions.filter((v) => v < (m?.version ?? Infinity))
  const dirty = !!m && (name !== m.name || script !== m.script || recoveryScript !== m.recovery_script || notes !== m.recovery_notes || deps.join() !== m.depends_on.join())
  const analysis = analyze.data ?? m?.analysis
  const submit = () =>
    save.mutate(
      { trackId: track.id, id, body: { name, script, recovery_script: recoveryScript, recovery_notes: notes, depends_on: deps } },
      { onSuccess: (r) => { analyze.reset(); onDone(r.id) } },
    )
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <CardTitle>{m ? `Version ${m.version}: ${m.name}` : 'New migration'}</CardTitle>
        {locked && (
          <span className="inline-flex items-center gap-1 text-xs text-muted-foreground">
            <Lock className="size-3" aria-hidden /> Locked: it has run
          </span>
        )}
      </div>
      {m && <p className="font-mono text-xs break-all text-muted-foreground">SHA-256 {m.checksum}</p>}
      <Field id="mig-name" label="Name">
        <Input id="mig-name" value={name} maxLength={200} disabled={!editable} onChange={(e) => setName(e.target.value)} />
      </Field>
      <div className="space-y-1.5">
        <p className="text-sm font-medium">Script</p>
        <div className="h-64 overflow-hidden rounded-md border border-border">
          <Suspense fallback={<p className="p-2 text-sm text-muted-foreground">Loading editor…</p>}>
            <SqlEditor
              value={script}
              onChange={(v) => editable && setScript(v)}
              onRun={() => analyze.mutate({ engine: track.engine, script })}
              language={track.engine === 'postgresql' ? 'pgsql' : 'sql'}
            />
          </Suspense>
        </div>
        <p className="text-xs text-muted-foreground">
          Statements separated by semicolons. Ctrl+Enter checks the script. Privileges, transaction control and maintenance commands aren't allowed.
        </p>
      </div>
      <div className="flex flex-wrap gap-2">
        <Button variant="secondary" disabled={!script.trim() || analyze.isPending} onClick={() => analyze.mutate({ engine: track.engine, script })}>
          {analyze.isPending ? 'Checking…' : 'Check script'}
        </Button>
      </div>
      {analyze.isError && <ErrorText>{errorText(analyze.error)}</ErrorText>}
      {analysis && <AnalysisView analysis={analysis} />}
      <div className="grid gap-3 md:grid-cols-2">
        <div className="space-y-1.5">
          <label htmlFor="mig-recovery" className="text-sm font-medium">
            Recovery script (optional)
          </label>
          <textarea
            id="mig-recovery"
            className={textarea}
            rows={5}
            value={recoveryScript}
            disabled={!editable}
            onChange={(e) => setRecoveryScript(e.target.value)}
          />
        </div>
        <div className="space-y-1.5">
          <label htmlFor="mig-notes" className="text-sm font-medium">
            Recovery notes
          </label>
          <textarea
            id="mig-notes"
            className={`${textarea} font-sans`}
            rows={5}
            value={notes}
            disabled={!editable}
            onChange={(e) => setNotes(e.target.value)}
          />
        </div>
      </div>
      <p className="text-xs text-muted-foreground">
        Not every change can be undone automatically: say how to recover if this goes wrong.
        {track.engine === 'clickhouse' ? ' ClickHouse changes are never transactional, so a recovery plan is always expected.' : ''}
      </p>
      {m?.recovery_needed && (
        <p className="inline-flex items-center gap-1 text-sm text-amber-600 dark:text-amber-400">
          <AlertTriangle className="size-4" aria-hidden /> This migration needs a recovery script or notes.
        </p>
      )}
      {earlier.length > 0 && (
        <fieldset className="space-y-1">
          <legend className="text-sm font-medium">Depends on</legend>
          <div className="flex flex-wrap gap-3">
            {earlier.map((v) => (
              <label key={v} className="inline-flex items-center gap-1 text-sm">
                <input
                  type="checkbox"
                  disabled={!editable}
                  checked={deps.includes(v)}
                  onChange={(e) => setDeps(e.target.checked ? [...deps, v].sort((a, b) => a - b) : deps.filter((d) => d !== v))}
                />
                Version {v}
              </label>
            ))}
          </div>
        </fieldset>
      )}
      {save.isError && <ErrorText>{errorText(save.error)}</ErrorText>}
      {del.isError && <ErrorText>{errorText(del.error)}</ErrorText>}
      <div className="flex flex-wrap gap-2">
        {editable && (
          <Button disabled={!name.trim() || !script.trim() || save.isPending || (!!m && !dirty)} onClick={submit}>
            {save.isPending ? 'Saving…' : m ? 'Save changes' : 'Save draft'}
          </Button>
        )}
        <Button variant="secondary" onClick={() => onDone(undefined)}>
          Close
        </Button>
        {editable && m && (
          <Button
            variant="danger"
            disabled={del.isPending}
            onClick={() => window.confirm(`Delete draft version ${m.version}?`) && del.mutate(m.id, { onSuccess: () => onDone(undefined) })}
          >
            Delete draft
          </Button>
        )}
      </div>
      {m && (
        <div className="space-y-2 border-t border-border pt-3">
          <p className="text-sm font-medium">Dry runs</p>
          <p className="text-xs text-muted-foreground">
            PostgreSQL: the saved script runs in a transaction on the stage and is always rolled back (it needs the endpoint's management login). ClickHouse: a
            syntax check only. Production stages aren't dry-run: the migration must be applied on a lower stage first, then the run needs approval.
          </p>
          {dirty && <p className="text-xs text-amber-600 dark:text-amber-400">Save your changes first: dry runs use the saved script.</p>}
          <ul className="space-y-2">
            {track.stages.map((s) => {
              const run = stageRun?.stage === s.id ? stageRun.run : m.dry_runs[s.id]
              const why = stageBlock(s, track.engine)
              return (
                <li key={s.id} className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2 text-sm">
                    <span>
                      {s.position + 1}. {s.label} · <span className="font-mono text-xs">{s.database}</span>
                    </span>
                    <DryRunBadge run={run} />
                    {why ? (
                      <span className="text-xs text-muted-foreground">{why}</span>
                    ) : (
                      <Button
                        variant="secondary"
                        disabled={dry.isPending || dirty || !m.analysis.ok}
                        onClick={() => dry.mutate({ id: m.id, stage_id: s.id }, { onSuccess: (r) => setStageRun({ stage: s.id, run: r }) })}
                      >
                        <Play className="size-4" aria-hidden /> {dry.isPending && dry.variables?.stage_id === s.id ? 'Running…' : 'Dry run'}
                      </Button>
                    )}
                  </div>
                  {run && <DryRunResult run={run} />}
                </li>
              )
            })}
          </ul>
          {dry.isError && <ErrorText>{errorText(dry.error)}</ErrorText>}
        </div>
      )}
      {m && <RunsSection track={track} m={m} />}
    </Card>
  )
}

const STATUS_TEXT: Record<StageStatus | 'queued' | 'running', string> = {
  pending: 'not applied',
  applied: 'applied',
  recovered: 'recovered',
  partial: 'partly applied',
  unknown: 'state unknown',
  queued: 'queued',
  running: 'running',
}

function StatusBadge({ status }: { status: StageStatus | 'queued' | 'running' }) {
  const tone =
    status === 'applied'
      ? 'text-emerald-600 dark:text-emerald-400'
      : status === 'partial' || status === 'unknown'
        ? 'text-destructive'
        : status === 'queued' || status === 'running'
          ? 'text-primary'
          : 'text-muted-foreground'
  return <span className={`text-xs ${tone}`}>{STATUS_TEXT[status]}</span>
}

const CHANGED_TEXT = { none: 'nothing was changed', partial: 'the statements before the failure stay applied', all: 'all applied', unknown: 'what the database holds is unknown' }

function RunResult({ run }: { run: Run }) {
  const cancel = useCancelRun()
  const interrupted = useMarkInterrupted()
  return (
    <div className="space-y-1 rounded-md border border-border p-2 text-xs">
      <p>
        <span className="font-medium">{run.kind === 'apply' ? 'Apply' : 'Recovery'}</span> · {run.state}
        {run.changed && run.state !== 'succeeded' && run.state !== 'cancelled' ? ` · ${CHANGED_TEXT[run.changed]}` : ''} ·{' '}
        {new Date(run.created_at).toLocaleString()}
        {run.transactional ? ' · one transaction' : ' · statement by statement'}
      </p>
      {run.error && <p className="whitespace-pre-wrap text-destructive">{run.error}</p>}
      {run.results.length > 0 && (
        <p className="text-muted-foreground">
          {run.results.map((r) => `${r.index}: ${r.status}${r.ms != null ? ` (${r.ms} ms)` : ''}`).join(' · ')}
        </p>
      )}
      <div className="flex gap-2">
        {run.state === 'queued' && (
          <Button variant="secondary" disabled={cancel.isPending} onClick={() => cancel.mutate(run.id)}>
            Cancel
          </Button>
        )}
        {run.can_mark_interrupted && (
          <Button
            variant="danger"
            disabled={interrupted.isPending}
            onClick={() =>
              window.confirm('Mark this run interrupted? Check the database first: some statements may have been applied.') && interrupted.mutate(run.id)
            }
          >
            Mark interrupted
          </Button>
        )}
      </div>
      {cancel.isError && <ErrorText>{errorText(cancel.error)}</ErrorText>}
      {interrupted.isError && <ErrorText>{errorText(interrupted.error)}</ErrorText>}
    </div>
  )
}

function RunControl({ m, stageId, kind }: { m: Migration; stageId: string; kind: 'apply' | 'recovery' }) {
  const check = m.stages[stageId]?.[kind]
  const start = useStartRun()
  const [confirm, setConfirm] = useState('')
  if (!check) return null
  if (!check.ok) {
    if (kind === 'recovery' && !m.recovery_script.trim()) return null
    return (
      <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer">{kind === 'apply' ? 'Why can’t it run here?' : 'Why can’t recovery run?'}</summary>
        <ul className="list-disc pl-5">
          {check.problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      </details>
    )
  }
  return (
    <div className="flex flex-wrap items-center gap-2">
      {check.confirm && (
        <Input
          aria-label={`Type ${check.confirm} to confirm ${kind}`}
          className="max-w-56"
          placeholder={`Type ${check.confirm} to confirm`}
          value={confirm}
          onChange={(e) => setConfirm(e.target.value)}
        />
      )}
      <Button
        variant={kind === 'apply' ? 'primary' : 'danger'}
        disabled={start.isPending || (!!check.confirm && confirm.trim() !== check.confirm)}
        onClick={() => start.mutate({ id: m.id, stage_id: stageId, kind, confirm: confirm.trim() || undefined }, { onSuccess: () => setConfirm('') })}
      >
        {start.isPending ? 'Queueing…' : kind === 'apply' ? 'Apply' : 'Run recovery script'}
      </Button>
      {start.isError && <ErrorText>{errorText(start.error)}</ErrorText>}
    </div>
  )
}

function RunsSection({ track, m }: { track: Track; m: Migration }) {
  return (
    <div className="space-y-2 border-t border-border pt-3">
      <p className="text-sm font-medium">Runs</p>
      <p className="text-xs text-muted-foreground">
        A migration runs on each stage in order, after a passing dry run of the current script there and once the versions it depends on are applied there.
        PostgreSQL scripts whose statements can all run in a transaction are applied all-or-nothing; others, and every ClickHouse script, run statement by
        statement, so a failure can leave earlier statements applied. Nothing is undone automatically: run the recovery script, or follow the notes.
      </p>
      <ul className="space-y-3">
        {track.stages.map((s) => {
          const info = m.stages[s.id]
          const runs = m.runs.filter((r) => r.stage_id === s.id).slice(0, 3)
          return (
            <li key={s.id} className="space-y-1">
              <div className="flex flex-wrap items-center gap-2 text-sm">
                <span>
                  {s.position + 1}. {s.label} · <span className="font-mono text-xs">{s.database}</span>
                </span>
                {info && <StatusBadge status={info.active_run ? 'running' : info.status} />}
              </div>
              {info && !info.active_run && (
                <div className="space-y-1">
                  <RunControl key={`${s.id}-apply-${m.runs.length}`} m={m} stageId={s.id} kind="apply" />
                  <RunControl key={`${s.id}-recovery-${m.runs.length}`} m={m} stageId={s.id} kind="recovery" />
                </div>
              )}
              {runs.map((r) => (
                <RunResult key={r.id} run={r} />
              ))}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

function History({ trackId }: { trackId: string }) {
  const runs = useTrackRuns(trackId)
  if (runs.isError) return <ErrorText>{errorText(runs.error)}</ErrorText>
  if (!runs.data?.length) return null
  return (
    <Card className="space-y-2">
      <CardTitle>History</CardTitle>
      <div className="overflow-x-auto">
        <table className="w-full min-w-[40rem] text-sm">
          <thead>
            <tr className="text-left text-xs text-muted-foreground">
              <th className="py-1 pr-3">When</th>
              <th className="py-1 pr-3">Version</th>
              <th className="py-1 pr-3">Stage</th>
              <th className="py-1 pr-3">Kind</th>
              <th className="py-1 pr-3">Outcome</th>
            </tr>
          </thead>
          <tbody>
            {runs.data.map((r) => (
              <tr key={r.id} className="border-t border-border align-top">
                <td className="py-1.5 pr-3 text-xs">{new Date(r.created_at).toLocaleString()}</td>
                <td className="py-1.5 pr-3">{r.version}</td>
                <td className="py-1.5 pr-3 text-xs">{r.stage}</td>
                <td className="py-1.5 pr-3 text-xs">{r.kind}</td>
                <td className="py-1.5 pr-3 text-xs">
                  <span className={r.state === 'succeeded' ? 'text-emerald-600 dark:text-emerald-400' : r.state === 'failed' || r.state === 'interrupted' ? 'text-destructive' : ''}>
                    {r.state}
                  </span>
                  {r.changed && r.state !== 'succeeded' && r.state !== 'cancelled' ? ` · ${CHANGED_TEXT[r.changed]}` : ''}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

function stageBlock(s: Stage, engine: Engine): string | null {
  if (!s.can_run) return 'You can’t run migrations here.'
  if (s.is_production) return 'Production isn’t dry-run: apply on a lower stage first.'
  if (!s.active) return 'Endpoint disabled or archived.'
  if (engine === 'postgresql' && !s.has_manage_login) return 'No management login on this endpoint.'
  return null
}

function TrackView({ id, endpoints, onEdit }: { id: string; endpoints: MigrationEndpoint[]; onEdit: () => void }) {
  const track = useTrack(id)
  const archive = useArchiveTrack()
  const [open, setOpen] = useState<string | 'new'>()
  const t = track.data
  if (track.isError) return <ErrorText>{errorText(track.error)}</ErrorText>
  if (!t) return <p className="text-sm text-muted-foreground">Loading…</p>
  const versions = t.migrations.map((m) => m.version)
  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <div className="flex flex-wrap items-start justify-between gap-2">
          <div>
            <CardTitle>
              {t.name} <span className="text-sm font-normal text-muted-foreground">· {ENGINE_LABEL[t.engine]}{t.status === 'archived' ? ' · archived' : ''}</span>
            </CardTitle>
            {t.description && <p className="text-sm text-muted-foreground">{t.description}</p>}
          </div>
          {t.can_manage && (
            <div className="flex gap-2">
              <Button variant="secondary" onClick={onEdit} disabled={endpoints.length === 0}>
                Edit track
              </Button>
              <Button variant="secondary" disabled={archive.isPending} onClick={() => archive.mutate(t.id)}>
                {t.status === 'archived' ? 'Restore' : 'Archive'}
              </Button>
            </div>
          )}
        </div>
        {archive.isError && <ErrorText>{errorText(archive.error)}</ErrorText>}
        <div className="overflow-x-auto">
          <table className="w-full min-w-[40rem] text-sm">
            <thead>
              <tr className="text-left text-xs text-muted-foreground">
                <th className="py-1 pr-3">Version</th>
                <th className="py-1 pr-3">Name</th>
                <th className="py-1 pr-3">Checks</th>
                {t.stages.map((s) => (
                  <th key={s.id} className="py-1 pr-3" title={`${s.label} · ${s.database}`}>
                    {s.position + 1}. {s.label.split(' / ')[0]}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {t.migrations.map((m: MigrationSummary) => (
                <tr key={m.id} className={`border-t border-border align-top ${open === m.id ? 'bg-muted' : ''}`}>
                  <td className="py-1.5 pr-3">
                    <button type="button" className="text-primary underline-offset-2 hover:underline" onClick={() => setOpen(m.id)}>
                      {m.version}
                    </button>
                    {m.status === 'locked' && <Lock className="ml-1 inline size-3 text-muted-foreground" aria-label="locked" />}
                  </td>
                  <td className="py-1.5 pr-3">{m.name}</td>
                  <td className="py-1.5 pr-3 text-xs">
                    {m.ok ? 'ok' : <span className="text-destructive">needs changes</span>}
                    {m.destructive && <span className="text-amber-600 dark:text-amber-400"> · destructive</span>}
                    {!m.transactional && <span className="text-amber-600 dark:text-amber-400"> · non-transactional</span>}
                  </td>
                  {t.stages.map((s) => (
                    <td key={s.id} className="py-1.5 pr-3">
                      <StatusBadge status={m.stage_status[s.id] ?? 'pending'} />
                      <div className="text-[11px] text-muted-foreground">
                        dry run: <DryRunBadge run={m.dry_runs[s.id]} />
                      </div>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {t.migrations.length === 0 && <p className="text-sm text-muted-foreground">No migrations yet.</p>}
        {t.can_write && (
          <Button variant="secondary" onClick={() => setOpen('new')}>
            <Plus className="size-4" aria-hidden /> New migration
          </Button>
        )}
      </Card>
      {open && (
        <MigrationEditor
          key={open}
          track={t}
          id={open === 'new' ? undefined : open}
          versions={versions}
          onDone={(next) => setOpen(next)}
        />
      )}
      <History trackId={t.id} />
    </div>
  )
}

// ---------------------------------------------------------------- comparison

function CompareCard({ endpoints }: { endpoints: MigrationEndpoint[] }) {
  const readable = endpoints.filter((e) => e.permissions.includes('migration.read') && e.active)
  const [a, setA] = useState({ endpoint_id: readable[0]?.id ?? '', database: '' })
  const [b, setB] = useState({ endpoint_id: readable[1]?.id ?? readable[0]?.id ?? '', database: '' })
  const compare = useCompare()
  const engineOf = (id: string) => readable.find((e) => e.id === id)?.engine
  const mismatch = !!a.endpoint_id && !!b.endpoint_id && engineOf(a.endpoint_id) !== engineOf(b.endpoint_id)
  const side = (label: string, v: typeof a, set: (v: typeof a) => void) => (
    <div className="flex flex-wrap items-center gap-2">
      <span className="w-4 text-sm font-medium">{label}</span>
      <select aria-label={`Side ${label} endpoint`} className={`${select} max-w-md`} value={v.endpoint_id} onChange={(e) => set({ ...v, endpoint_id: e.target.value })}>
        {readable.map((e) => (
          <option key={e.id} value={e.id}>
            {e.label} ({ENGINE_LABEL[e.engine]})
          </option>
        ))}
      </select>
      <Input
        aria-label={`Side ${label} database`}
        className="max-w-48"
        placeholder={readable.find((e) => e.id === v.endpoint_id)?.database ?? 'default database'}
        value={v.database}
        maxLength={128}
        onChange={(e) => set({ ...v, database: e.target.value })}
      />
    </div>
  )
  if (readable.length === 0) return null
  return (
    <Card className="space-y-3">
      <CardTitle>Compare schemas</CardTitle>
      <p className="text-sm text-muted-foreground">Reads table, column, index and constraint definitions from two databases of one engine (read-only).</p>
      {side('A', a, setA)}
      {side('B', b, setB)}
      {mismatch && <p className="text-xs text-destructive">Both sides must use the same engine.</p>}
      <Button
        variant="secondary"
        disabled={!a.endpoint_id || !b.endpoint_id || mismatch || compare.isPending}
        onClick={() =>
          compare.mutate({
            a: { endpoint_id: a.endpoint_id, database: a.database.trim() || null },
            b: { endpoint_id: b.endpoint_id, database: b.database.trim() || null },
          })
        }
      >
        {compare.isPending ? 'Comparing…' : 'Compare'}
      </Button>
      {compare.isError && <ErrorText>{errorText(compare.error)}</ErrorText>}
      {compare.data && <ComparisonView c={compare.data} />}
    </Card>
  )
}

function ComparisonView({ c }: { c: Comparison }) {
  return (
    <div className="space-y-2 text-sm">
      <p className="text-xs text-muted-foreground">
        A: {c.a.label} · {c.a.database} ({c.tables_a} tables) — B: {c.b.label} · {c.b.database} ({c.tables_b} tables)
      </p>
      {c.same && <p className="text-emerald-600 dark:text-emerald-400">The schemas match.</p>}
      {c.only_in_a.length > 0 && (
        <p>
          <span className="font-medium">Only in A:</span> <span className="font-mono text-xs">{c.only_in_a.join(', ')}</span>
        </p>
      )}
      {c.only_in_b.length > 0 && (
        <p>
          <span className="font-medium">Only in B:</span> <span className="font-mono text-xs">{c.only_in_b.join(', ')}</span>
        </p>
      )}
      {c.changed.map((t) => (
        <div key={t.table}>
          <p className="font-mono text-xs font-medium">{t.table}</p>
          <ul className="list-disc pl-5 text-xs">
            {t.changes.map((x) => (
              <li key={x}>{x}</li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  )
}

// ---------------------------------------------------------------- page

export function MigrationsPage() {
  const endpoints = useMigrationEndpoints()
  const tracks = useTracks()
  const [open, setOpen] = useState<string>()
  const [editing, setEditing] = useState<'new' | string>()
  const eps = useMemo(() => endpoints.data ?? [], [endpoints.data])
  const canCreate = eps.some((e) => e.permissions.includes('migration.manage'))
  const editTrack = editing && editing !== 'new' ? tracks.data?.find((t) => t.id === editing) : undefined
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Schema Migrations</h1>
        <p className="text-sm text-muted-foreground">
          Versioned migration scripts per database, checked for destructive and non-transactional changes, dry-run on lower stages, and compared across
          environments. Migrations are applied stage by stage with their history kept; on production each run needs approval.
        </p>
      </div>
      {endpoints.isError && <ErrorText>{errorText(endpoints.error)}</ErrorText>}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-[18rem_minmax(0,1fr)]">
        <Card className="h-fit space-y-2">
          <div className="flex items-center justify-between">
            <CardTitle>Tracks</CardTitle>
            {canCreate && (
              <Button variant="secondary" onClick={() => setEditing('new')}>
                <Plus className="size-4" aria-hidden /> New
              </Button>
            )}
          </div>
          {tracks.isError && <ErrorText>{errorText(tracks.error)}</ErrorText>}
          {tracks.data?.length === 0 && <p className="text-sm text-muted-foreground">No tracks yet.</p>}
          <ul className="divide-y divide-border">
            {tracks.data?.map((t) => (
              <li key={t.id}>
                <button
                  type="button"
                  className={`w-full py-2 text-left text-sm hover:bg-muted ${open === t.id ? 'bg-muted' : ''}`}
                  onClick={() => {
                    setOpen(t.id)
                    setEditing(undefined)
                  }}
                >
                  <div>{t.name}</div>
                  <div className="text-xs text-muted-foreground">
                    {ENGINE_LABEL[t.engine]} · {t.stages.length} stage{t.stages.length === 1 ? '' : 's'} · {t.migrations ?? 0} migration
                    {t.migrations === 1 ? '' : 's'}
                    {t.status === 'archived' ? ' · archived' : ''}
                  </div>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <div className="min-w-0 space-y-4">
          {editing && (
            <TrackEditor
              key={editing}
              endpoints={eps}
              track={editTrack}
              onCancel={() => setEditing(undefined)}
              onSaved={(id) => {
                setEditing(undefined)
                setOpen(id)
              }}
            />
          )}
          {open && !editing && <TrackView key={open} id={open} endpoints={eps} onEdit={() => setEditing(open)} />}
          <CompareCard key={eps.length} endpoints={eps} />
        </div>
      </div>
    </div>
  )
}
