import { ArrowRight, Play, RotateCcw, Square } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import {
  type ColumnRule,
  type Content,
  type MaskKind,
  type Mode,
  type Preview,
  type SourceColumn,
  type TableSpec,
  type Transfer,
  type TransferEndpoint,
  type TransferPlan,
  useCancelTransfer,
  usePreviewTransfer,
  useResumeTransfer,
  useIncrementalPlan,
  useSourceTables,
  useStartTransfer,
  useTransfer,
  useTransferEndpoints,
  useTransfers,
} from '@/features/transfers/api'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const MODES: { value: Mode; label: string }[] = [
  { value: 'empty_only', label: 'Only if empty' },
  { value: 'append', label: 'Append' },
  { value: 'upsert', label: 'Upsert (PostgreSQL)' },
  { value: 'replace', label: 'Replace (empty first)' },
]
const n = (v: number | null | undefined) => (v == null ? '?' : v.toLocaleString())

interface Draft {
  schema_name: string | null
  name: string
  columns: string
  where: string
  mode: Mode
  rules: Record<string, ColumnRule>
  open: boolean
  watermark: string
}

const MASKS: { value: MaskKind; label: string }[] = [
  { value: 'none', label: 'Not masked' },
  { value: 'null', label: 'NULL' },
  { value: 'fixed', label: 'Fixed value' },
  { value: 'hash', label: 'Hash (keyed)' },
  { value: 'email', label: 'Fake email' },
  { value: 'partial', label: 'Partial (keep ends)' },
  { value: 'date_shift', label: 'Shift date' },
]
const labelOf = (d: { schema_name: string | null; name: string }) => (d.schema_name ? `${d.schema_name}.${d.name}` : d.name)
const meaningful = (r: ColumnRule) => r.mask !== 'none' || Boolean(r.target?.trim()) || Boolean(r.cast?.trim())

function RulesEditor({
  columns,
  rules,
  onChange,
  dataCopied,
}: {
  columns: SourceColumn[] | undefined
  rules: Record<string, ColumnRule>
  onChange: (rules: Record<string, ColumnRule>) => void
  dataCopied: boolean
}) {
  if (!columns) return <p className="text-xs text-muted-foreground">Preview the transfer once to list this table's columns here.</p>
  const set = (name: string, patch: Partial<ColumnRule>) =>
    onChange({ ...rules, [name]: { ...(rules[name] ?? { column: name, mask: 'none' }), ...patch } as ColumnRule })
  const suggestions = columns.filter((c) => c.copied && c.suggested_mask && (rules[c.name]?.mask ?? 'none') === 'none')
  return (
    <div className="space-y-2">
      {dataCopied && suggestions.length > 0 && (
        <Button
          type="button"
          variant="secondary"
          onClick={() => {
            const next = { ...rules }
            for (const c of suggestions) {
              const r: ColumnRule = { ...(next[c.name] ?? { column: c.name }), mask: c.suggested_mask ?? 'none' }
              if (r.mask === 'partial') r.keep_end = 4
              next[c.name] = r
            }
            onChange(next)
          }}
        >
          Mask {suggestions.length} sensitive-looking column(s) as suggested
        </Button>
      )}
      <div className="overflow-x-auto">
        <table className="w-full min-w-[44rem] text-sm">
          <thead className="text-left text-xs text-muted-foreground">
            <tr>
              <th className="py-1 pr-2">Column</th>
              <th className="py-1 pr-2">Mask</th>
              <th className="py-1 pr-2">Mask option</th>
              <th className="py-1 pr-2">Destination name</th>
              <th className="py-1">Destination type (new tables)</th>
            </tr>
          </thead>
          <tbody>
            {columns
              .filter((c) => c.copied)
              .map((c) => {
                const r = rules[c.name] ?? { column: c.name, mask: 'none' as MaskKind }
                return (
                  <tr key={c.name} className="border-t border-border align-top">
                    <td className="py-1 pr-2">
                      <span className="font-mono text-xs">{c.name}</span> <span className="text-xs text-muted-foreground">{c.type}</span>
                      {c.sensitive && <div className={`text-xs ${r.mask === 'none' ? 'text-destructive' : 'text-muted-foreground'}`}>looks like {c.sensitive}</div>}
                    </td>
                    <td className="py-1 pr-2">
                      <select aria-label={`Mask for ${c.name}`} className={select} disabled={!dataCopied} value={r.mask} onChange={(e) => set(c.name, { mask: e.target.value as MaskKind })}>
                        {MASKS.map((m) => (
                          <option key={m.value} value={m.value}>
                            {m.label}
                          </option>
                        ))}
                      </select>
                    </td>
                    <td className="py-1 pr-2">
                      {r.mask === 'fixed' && <Input aria-label={`Fixed value for ${c.name}`} value={r.value ?? ''} onChange={(e) => set(c.name, { value: e.target.value })} />}
                      {r.mask === 'partial' && (
                        <div className="flex gap-1">
                          <Input aria-label={`Keep first characters of ${c.name}`} type="number" min={0} max={64} title="Keep first" value={r.keep_start ?? 0} onChange={(e) => set(c.name, { keep_start: Number(e.target.value) })} />
                          <Input aria-label={`Keep last characters of ${c.name}`} type="number" min={0} max={64} title="Keep last" value={r.keep_end ?? 0} onChange={(e) => set(c.name, { keep_end: Number(e.target.value) })} />
                        </div>
                      )}
                      {r.mask === 'date_shift' && (
                        <Input aria-label={`Days to shift ${c.name} by, at most`} type="number" min={1} max={3650} value={r.shift_days ?? 30} onChange={(e) => set(c.name, { shift_days: Number(e.target.value) })} />
                      )}
                    </td>
                    <td className="py-1 pr-2">
                      <Input aria-label={`Destination name for ${c.name}`} className="font-mono text-xs" placeholder={c.name} value={r.target ?? ''} onChange={(e) => set(c.name, { target: e.target.value })} />
                    </td>
                    <td className="py-1">
                      <Input aria-label={`Type for ${c.name}`} className="font-mono text-xs" placeholder={c.target_type ?? c.type} value={r.cast ?? ''} onChange={(e) => set(c.name, { cast: e.target.value })} />
                    </td>
                  </tr>
                )
              })}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">
        Masks run in the worker before anything reaches the destination. Hash and fake-email masks are keyed and repeatable: the same value always masks the same way, so joins
        between masked tables keep working. NULL stays NULL.
      </p>
    </div>
  )
}

const keyOf = (t: { schema_name?: string | null; schema?: string | null; name: string }) =>
  `${t.schema_name ?? t.schema ?? ''}.${t.name}`

function EndpointSelect({
  id,
  label,
  endpoints,
  value,
  onChange,
}: {
  id: string
  label: string
  endpoints: TransferEndpoint[]
  value: string
  onChange: (v: string) => void
}) {
  const groups = useMemo(() => {
    const m = new Map<string, TransferEndpoint[]>()
    for (const e of endpoints) m.set(e.environment_name, [...(m.get(e.environment_name) ?? []), e])
    return [...m.entries()]
  }, [endpoints])
  return (
    <Field id={id} label={label}>
      <select id={id} className={select} value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">Choose an endpoint</option>
        {groups.map(([env, eps]) => (
          <optgroup key={env} label={env}>
            {eps.map((e) => (
              <option key={e.id} value={e.id}>
                {e.cluster_name} / {e.name} ({e.engine === 'postgresql' ? 'PostgreSQL' : 'ClickHouse'})
              </option>
            ))}
          </optgroup>
        ))}
      </select>
    </Field>
  )
}

function PreviewView({ preview }: { preview: Preview }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead className="text-left text-xs text-muted-foreground">
          <tr>
            <th className="py-1 pr-3">Table</th>
            <th className="py-1 pr-3">Action</th>
            <th className="py-1 pr-3">Source rows</th>
            <th className="py-1 pr-3">Destination rows</th>
            <th className="py-1">Checks</th>
          </tr>
        </thead>
        <tbody>
          {preview.tables.map((t) => (
            <tr key={t.table} className="border-t border-border align-top">
              <td className="py-1.5 pr-3 font-mono text-xs">{t.table}</td>
              <td className="py-1.5 pr-3">
                {t.action || '-'}
                {t.action && !t.action.startsWith('create table') && !t.action.startsWith('exists') && (
                  <div className="text-xs text-muted-foreground">{t.resumable ? `resumable (key ${t.key?.join(', ')})` : 'one pass'}</div>
                )}
              </td>
              <td className="py-1.5 pr-3">{t.source_rows == null && t.estimate != null ? `≈${n(t.estimate)}` : n(t.source_rows)}</td>
              <td className="py-1.5 pr-3">{t.target_rows == null ? '-' : n(t.target_rows)}</td>
              <td className="space-y-0.5 py-1.5">
                {t.issues.map((i) => (
                  <p key={i} className="text-destructive">
                    {i}
                  </p>
                ))}
                {t.warnings.map((w) => (
                  <p key={w} className="text-xs text-muted-foreground">
                    {w}
                  </p>
                ))}
                {!t.issues.length && !t.warnings.length && <span className="text-xs text-muted-foreground">OK</span>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function PlanBuilder({ endpoints, onStarted }: { endpoints: TransferEndpoint[]; onStarted: (id: string) => void }) {
  const [sourceId, setSourceId] = useState('')
  const [targetId, setTargetId] = useState('')
  const [sourceDb, setSourceDb] = useState('')
  const [targetDb, setTargetDb] = useState('')
  const [content, setContent] = useState<Content>('both')
  const [batch, setBatch] = useState(10000)
  const [indexes, setIndexes] = useState(true)
  const [load, setLoad] = useState(false)
  const [filter, setFilter] = useState('')
  const [drafts, setDrafts] = useState<Record<string, Draft>>({})
  const [typed, setTyped] = useState('')
  const [byName, setByName] = useState('')
  const [whole, setWhole] = useState(false)
  const [schemas, setSchemas] = useState('')
  const [allMode, setAllMode] = useState<Mode>('empty_only')
  const [targetSchema, setTargetSchema] = useState('')
  const preview = usePreviewTransfer()
  const start = useStartTransfer()

  const source = endpoints.find((e) => e.id === sourceId)
  const targets = endpoints.filter((e) => e.can_target && e.id !== sourceId)
  const target = endpoints.find((e) => e.id === targetId)
  const cross = Boolean(source && target && source.engine !== target.engine)
  const tables = useSourceTables(sourceId, sourceDb.trim(), load && Boolean(sourceId))
  const selected = Object.values(drafts)

  const plan: TransferPlan | undefined =
    sourceId && targetId && (selected.length || whole)
      ? {
          source_endpoint_id: sourceId,
          target_endpoint_id: targetId,
          ...(sourceDb.trim() ? { source_database: sourceDb.trim() } : {}),
          ...(targetDb.trim() ? { target_database: targetDb.trim() } : {}),
          content,
          include_indexes: indexes,
          batch_size: batch,
          ...(whole
            ? {
                all_tables: true,
                all_mode: allMode,
                schemas: source?.engine === 'postgresql' && schemas.trim() ? schemas.split(',').map((x) => x.trim()).filter(Boolean) : null,
              }
            : {}),
          ...(cross && source?.engine === 'clickhouse' && targetSchema.trim() ? { target_schema: targetSchema.trim() } : {}),
          tables: whole ? [] : selected.map(
            (d): TableSpec => ({
              schema_name: d.schema_name,
              name: d.name,
              columns: d.columns.trim() ? d.columns.split(',').map((c) => c.trim()).filter(Boolean) : null,
              where: d.where.trim() || null,
              mode: d.mode,
              watermark: content !== 'schema' && d.watermark.trim() ? d.watermark.trim() : null,
              rules: Object.values(d.rules)
                .filter(meaningful)
                .map((r) => ({
                  ...r,
                  target: r.target?.trim() || null,
                  cast: r.cast?.trim() || null,
                  value: r.mask === 'fixed' ? (r.value ?? '') : null,
                })),
            }),
          ),
        }
      : undefined
  const planKey = JSON.stringify(plan ?? null)
  const [previewKey, setPreviewKey] = useState('')
  const current = preview.data && previewKey === planKey ? preview.data : undefined
  // Columns from the latest preview, kept while rules are edited (the preview itself is stale).
  const [columnsSeen, setColumnsSeen] = useState<Record<string, SourceColumn[]>>({})

  const resetSource = (id: string) => {
    setSourceId(id)
    setTargetId('')
    setDrafts({})
    setLoad(false)
  }
  const toggle = (t: { schema: string | null; name: string }) =>
    setDrafts((d) => {
      const k = keyOf(t)
      if (d[k]) {
        const { [k]: _, ...rest } = d
        return rest
      }
      return { ...d, [k]: { schema_name: t.schema, name: t.name, columns: '', where: '', mode: 'empty_only', rules: {}, open: false, watermark: '' } }
    })
  const edit = (k: string, patch: Partial<Draft>) => setDrafts((d) => ({ ...d, [k]: { ...d[k], ...patch } as Draft }))

  const shown = (tables.data?.tables ?? []).filter((t) => keyOf(t).toLowerCase().includes(filter.toLowerCase())).slice(0, 300)

  return (
    <Card className="space-y-4">
      <CardTitle>New transfer</CardTitle>
      <div className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-2">
          <EndpointSelect id="tr-source" label="Source" endpoints={endpoints.filter((e) => e.can_source)} value={sourceId} onChange={resetSource} />
          <Field id="tr-source-db" label="Source database (blank: the endpoint's)">
            <Input
              id="tr-source-db"
              value={sourceDb}
              placeholder={source?.database ?? (source?.engine === 'clickhouse' ? 'default' : 'postgres')}
              onChange={(e) => {
                setSourceDb(e.target.value)
                setDrafts({})
                setLoad(false)
              }}
            />
          </Field>
        </div>
        <div className="space-y-2">
          <EndpointSelect id="tr-target" label="Destination (needs a management login)" endpoints={targets} value={targetId} onChange={setTargetId} />
          <Field id="tr-target-db" label="Destination database (blank: the endpoint's)">
            <Input id="tr-target-db" value={targetDb} onChange={(e) => setTargetDb(e.target.value)} />
          </Field>
          {cross && source?.engine === 'clickhouse' && (
            <Field id="tr-target-schema" label="Destination schema">
              <Input id="tr-target-schema" placeholder="public" value={targetSchema} onChange={(e) => setTargetSchema(e.target.value)} />
            </Field>
          )}
        </div>
      </div>
      {endpoints.some((e) => e.is_production) && <p className="text-xs text-muted-foreground">Transfers to or from production need approval when started (two approvers for production data going to a lower environment, which must also be masked).</p>}
      {cross && (
        <p className="text-xs text-muted-foreground">
          Between engines every column is given a destination type from a fixed mapping; the preview lists it per column (Columns and masking), and a column whose type has
          no equivalent needs a type before the transfer can start. Rows are converted one by one, so this is slower than a copy within one engine.
        </p>
      )}

      <div className="flex flex-wrap items-end gap-4">
        <fieldset className="space-y-1">
          <legend className="text-sm font-medium">Copy</legend>
          <div className="flex gap-3 text-sm">
            {(['both', 'schema', 'data'] as Content[]).map((c) => (
              <label key={c} className="inline-flex items-center gap-1">
                <input type="radio" name="tr-content" checked={content === c} onChange={() => setContent(c)} />
                {c === 'both' ? 'Schema and data' : c === 'schema' ? 'Schema only' : 'Data only'}
              </label>
            ))}
          </div>
        </fieldset>
        <Field id="tr-batch" label="Batch size">
          <select id="tr-batch" className={select} value={batch} onChange={(e) => setBatch(Number(e.target.value))}>
            {[1000, 5000, 10000, 50000].map((b) => (
              <option key={b} value={b}>
                {b.toLocaleString()} rows
              </option>
            ))}
          </select>
        </Field>
        {source?.engine === 'postgresql' && (
          <label className="inline-flex items-center gap-1 text-sm">
            <input type="checkbox" checked={indexes} onChange={(e) => setIndexes(e.target.checked)} />
            Create indexes on new tables
          </label>
        )}
      </div>

      <label className="inline-flex items-center gap-1 text-sm">
        <input type="checkbox" checked={whole} disabled={!sourceId} onChange={(e) => setWhole(e.target.checked)} />
        Whole database: every table on the source (at most 200)
      </label>
      {whole && (
        <div className="flex flex-wrap items-end gap-4">
          {source?.engine === 'postgresql' && (
            <Field id="tr-schemas" label="Only these schemas (comma-separated; blank: all)">
              <Input id="tr-schemas" className="font-mono text-xs" placeholder="public, sales" value={schemas} onChange={(e) => setSchemas(e.target.value)} />
            </Field>
          )}
          <Field id="tr-all-mode" label="If a destination table has rows">
            <select id="tr-all-mode" className={select} value={allMode} disabled={content === 'schema'} onChange={(e) => setAllMode(e.target.value as Mode)}>
              {MODES.map((m) => (
                <option key={m.value} value={m.value}>
                  {m.label}
                </option>
              ))}
            </select>
          </Field>
          <p className="text-xs text-muted-foreground">The preview lists the tables; the transfer copies exactly that list. Views and system schemas are left out.</p>
        </div>
      )}
      {!whole && (
      <div className="space-y-2">
        <div className="flex flex-wrap items-center gap-2">
          <Button type="button" variant="secondary" disabled={!sourceId} onClick={() => (load ? tables.refetch() : setLoad(true))}>
            {load ? 'Reload tables' : 'Load source tables'}
          </Button>
          {tables.data && <Input aria-label="Filter tables" className="max-w-xs" placeholder="Filter tables" value={filter} onChange={(e) => setFilter(e.target.value)} />}
          {tables.isFetching && <span className="text-xs text-muted-foreground">Loading…</span>}
        </div>
        {tables.isError && <ErrorText>{errorText(tables.error)}</ErrorText>}
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(e) => {
            e.preventDefault()
            const v = byName.trim()
            if (!v || !source) return
            const dot = source.engine === 'postgresql' ? v.indexOf('.') : -1
            const t = dot > 0 ? { schema: v.slice(0, dot), name: v.slice(dot + 1) } : { schema: source.engine === 'postgresql' ? 'public' : null, name: v }
            if (!drafts[keyOf(t)]) toggle(t)
            setByName('')
          }}
        >
          <Input
            aria-label="Add a table by name"
            className="max-w-xs font-mono text-xs"
            placeholder={source?.engine === 'clickhouse' ? 'table' : 'schema.table'}
            disabled={!sourceId}
            value={byName}
            onChange={(e) => setByName(e.target.value)}
          />
          <Button type="submit" variant="secondary" disabled={!sourceId || !byName.trim()}>
            Add table
          </Button>
        </form>
        {tables.data && (
          <div className="max-h-56 overflow-y-auto rounded-md border border-border p-2 text-sm">
            {shown.length === 0 && <p className="text-muted-foreground">No tables.</p>}
            {shown.map((t) => (
              <label key={keyOf(t)} className="flex items-center gap-2 py-0.5">
                <input type="checkbox" checked={Boolean(drafts[keyOf(t)])} onChange={() => toggle(t)} />
                <span className="font-mono text-xs">{t.schema ? `${t.schema}.${t.name}` : t.name}</span>
                <span className="text-xs text-muted-foreground">≈{n(t.rows)} rows</span>
              </label>
            ))}
          </div>
        )}
      </div>
      )}

      {selected.length > 0 && !whole && (
        <div className="space-y-2">
          <div className="text-sm font-medium">Selected tables ({selected.length})</div>
          {Object.entries(drafts).map(([k, d]) => (
            <div key={k} className="grid min-w-0 grid-cols-1 gap-2 rounded-md border border-border p-2 lg:grid-cols-[minmax(8rem,1fr)_2fr_2fr_minmax(9rem,1fr)]">
              <div className="self-center font-mono text-xs">{d.schema_name ? `${d.schema_name}.${d.name}` : d.name}</div>
              <Input aria-label={`Columns for ${labelOf(d)}`} placeholder="Columns (blank: all)" value={d.columns} onChange={(e) => edit(k, { columns: e.target.value })} />
              <Input
                aria-label={`Row filter for ${labelOf(d)}`}
                className="font-mono text-xs"
                placeholder="Row filter, e.g. created_at >= '2026-01-01'"
                disabled={content === 'schema'}
                value={d.where}
                onChange={(e) => edit(k, { where: e.target.value })}
              />
              <select aria-label={`If the destination has rows (${labelOf(d)})`} className={select} value={d.mode} disabled={content === 'schema'} onChange={(e) => edit(k, { mode: e.target.value as Mode })}>
                {MODES.map((m) => (
                  <option key={m.value} value={m.value}>
                    {m.label}
                  </option>
                ))}
              </select>
              <div className="min-w-0 space-y-2 lg:col-span-4">
                <Input
                  aria-label={`Watermark column for ${labelOf(d)}`}
                  className="max-w-md font-mono text-xs"
                  placeholder="Watermark column for incremental runs, e.g. updated_at (optional)"
                  disabled={content === 'schema'}
                  value={d.watermark}
                  onChange={(e) => edit(k, { watermark: e.target.value })}
                />
                <button type="button" className="text-xs text-primary underline-offset-2 hover:underline" onClick={() => edit(k, { open: !d.open })}>
                  {d.open ? 'Hide' : 'Columns and masking'}
                  {Object.values(d.rules).filter(meaningful).length ? ` (${Object.values(d.rules).filter(meaningful).length} rule(s))` : ''}
                </button>
                {d.open && (
                  <div className="mt-2">
                    <RulesEditor
                      columns={columnsSeen[labelOf(d)]}
                      rules={d.rules}
                      dataCopied={content !== 'schema'}
                      onChange={(rules) => edit(k, { rules })}
                    />
                  </div>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="flex gap-2">
        <Button
          type="button"
          disabled={!plan || preview.isPending}
          onClick={() => {
            if (!plan) return
            setTyped('')
            start.reset()
            preview.mutate(plan, {
              onSuccess: (p) => {
                setPreviewKey(planKey)
                setColumnsSeen((seen) => ({ ...seen, ...Object.fromEntries(p.tables.filter((t) => t.source_columns.length).map((t) => [t.table, t.source_columns])) }))
              },
            })
          }}
        >
          {preview.isPending ? 'Checking…' : 'Preview transfer'}
        </Button>
      </div>
      {preview.isError && <ErrorText>{errorText(preview.error)}</ErrorText>}
      {current && plan && (
        <div className="space-y-3 rounded-md border border-border p-3">
          <PreviewView preview={current} />
          {!current.startable && <ErrorText>Fix the issues above, then preview again.</ErrorText>}
          {current.startable && (
            <>
              <p className="text-xs text-muted-foreground">
                The source is read with its read-only login; the destination is written with its management login, one batch per commit. Rows already in a destination table
                are never overwritten unless its mode says so. The transfer runs in the background, and can be cancelled and resumed.
              </p>
              {current.confirm_phrase && (
                <Field id="tr-confirm" label={`Type ${current.confirm_phrase} to start`}>
                  <Input id="tr-confirm" className="font-mono text-xs" autoComplete="off" value={typed} onChange={(e) => setTyped(e.target.value)} />
                </Field>
              )}
              <Button
                type="button"
                disabled={start.isPending || (current.confirm_phrase != null && typed !== current.confirm_phrase)}
                onClick={() =>
                  start.mutate(
                    { plan: current.plan, plan_token: current.plan_token ?? '', ...(current.confirm_phrase ? { confirm: typed } : {}) },
                    {
                      onSuccess: (t) => {
                        preview.reset()
                        onStarted(t.id)
                      },
                    },
                  )
                }
              >
                <Play className="mr-1 size-4" aria-hidden />
                Start transfer
              </Button>
            </>
          )}
          {start.isError && <ErrorText>{errorText(start.error)}</ErrorText>}
        </div>
      )}
    </Card>
  )
}

const STATE_STYLE: Record<Transfer['state'], string> = {
  queued: 'text-muted-foreground',
  running: 'text-primary',
  succeeded: 'text-success',
  failed: 'text-destructive',
  cancelled: 'text-muted-foreground',
}

function StateText({ t }: { t: Transfer }) {
  return (
    <span className={STATE_STYLE[t.state]}>
      {t.stalled ? 'stalled' : t.state}
      {t.state === 'running' && t.cancel_requested ? ' (cancelling)' : ''}
      {t.validation === 'differences' ? ' · row counts differ' : ''}
    </span>
  )
}

function IncrementalRun({ id, onStarted }: { id: string; onStarted: (id: string) => void }) {
  const next = useIncrementalPlan()
  const preview = usePreviewTransfer()
  const start = useStartTransfer()
  const p = preview.data
  return (
    <div className="space-y-2 rounded-md border border-border p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="secondary"
          disabled={next.isPending || preview.isPending}
          onClick={() => {
            start.reset()
            next.mutate(id, { onSuccess: (r) => preview.mutate(r.plan) })
          }}
        >
          <RotateCcw className="mr-1 size-4" aria-hidden />
          {p ? 'Check again' : 'Run again: only new rows'}
        </Button>
        <span className="text-xs text-muted-foreground">Copies rows above the highest watermark this transfer recorded. Deleted rows aren&apos;t carried over.</span>
      </div>
      {next.data && next.data.left_out.length > 0 && (
        <p className="text-xs text-muted-foreground">Left out (no watermark column, copying again would duplicate rows): {next.data.left_out.join(', ')}</p>
      )}
      {(next.isError || preview.isError) && <ErrorText>{errorText(next.error ?? preview.error)}</ErrorText>}
      {p && (
        <>
          <PreviewView preview={p} />
          {!p.startable && <ErrorText>Fix the issues above first.</ErrorText>}
          {p.startable && (
            <Button
              type="button"
              disabled={start.isPending}
              onClick={() => start.mutate({ plan: p.plan, plan_token: p.plan_token ?? '' }, { onSuccess: (t) => onStarted(t.id) })}
            >
              <Play className="mr-1 size-4" aria-hidden />
              Start incremental run
            </Button>
          )}
        </>
      )}
      {start.isError && <ErrorText>{errorText(start.error)}</ErrorText>}
    </div>
  )
}

function Detail({ id, onOpen }: { id: string; onOpen: (id: string) => void }) {
  const q = useTransfer(id)
  const cancel = useCancelTransfer()
  const resume = useResumeTransfer()
  const t = q.data
  if (q.isError) return <ErrorText>{errorText(q.error)}</ErrorText>
  if (!t) return null
  const canResume = t.can_act && (t.state === 'failed' || t.state === 'cancelled' || t.stalled)
  const canCancel = t.can_act && (t.state === 'queued' || t.state === 'running') && !t.cancel_requested
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <CardTitle className="flex flex-wrap items-center gap-2 text-base">
          {t.source_label}
          {t.source_database ? ` · ${t.source_database}` : ''} <ArrowRight className="size-4" aria-hidden /> {t.target_label}
          {t.target_database ? ` · ${t.target_database}` : ''}
        </CardTitle>
        <div className="flex gap-2">
          {canCancel && (
            <Button type="button" variant="danger" disabled={cancel.isPending} onClick={() => cancel.mutate(t.id)}>
              <Square className="mr-1 size-4" aria-hidden />
              Cancel
            </Button>
          )}
          {canResume && (
            <Button type="button" variant="secondary" disabled={resume.isPending} onClick={() => resume.mutate(t.id)}>
              <RotateCcw className="mr-1 size-4" aria-hidden />
              Resume
            </Button>
          )}
        </div>
      </div>
      <div className="text-sm">
        <StateText t={t} /> · tables {t.tables_done}/{t.tables_total} · {t.rows_copied.toLocaleString()} rows copied
        {t.current_table && t.state === 'running' ? ` · now ${t.current_table}` : ''}
        {t.attempts > 1 ? ` · run ${t.attempts}` : ''}
      </div>
      {t.previous_transfer_id && (
        <button type="button" className="text-xs text-primary underline-offset-2 hover:underline" onClick={() => onOpen(t.previous_transfer_id ?? '')}>
          Incremental run: continues an earlier transfer
        </button>
      )}
      {t.error && <ErrorText>{t.error}</ErrorText>}
      {(cancel.isError || resume.isError) && <ErrorText>{errorText(cancel.error ?? resume.error)}</ErrorText>}
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-muted-foreground">
            <tr>
              <th className="py-1 pr-3">Table</th>
              <th className="py-1 pr-3">Mode</th>
              <th className="py-1 pr-3">Status</th>
              <th className="py-1 pr-3">Rows</th>
              <th className="py-1">Validation (source / destination)</th>
            </tr>
          </thead>
          <tbody>
            {t.tables.map((x) => (
              <tr key={x.table} className="border-t border-border align-top">
                <td className="py-1.5 pr-3 font-mono text-xs">
                  {x.table}
                  {x.where && <div className="text-muted-foreground">where {x.where}</div>}
                </td>
                <td className="py-1.5 pr-3">{MODES.find((m) => m.value === x.mode)?.label}</td>
                <td className="py-1.5 pr-3">
                  {x.status}
                  {x.created ? ' · created' : ''}
                  {x.watermark && (
                    <div className="text-xs text-muted-foreground">
                      incremental by {x.watermark}
                      {x.since ? `, above ${x.since}` : ''}
                      {x.high_water ? `; up to ${x.high_water}` : ''}
                    </div>
                  )}
                  {x.notes.map((note) => (
                    <div key={note} className="text-xs text-muted-foreground">
                      {note}
                    </div>
                  ))}
                </td>
                <td className="py-1.5 pr-3">{x.rows.toLocaleString()}</td>
                <td className={`py-1.5 ${x.validation?.status === 'differences' ? 'text-destructive' : ''}`}>
                  {x.validation ? (x.validation.note ?? `${x.validation.status} (${n(x.validation.source)} / ${n(x.validation.target)})`) : '-'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">
        Plan checksum <span className="font-mono">{t.plan_sha256.slice(0, 16)}…</span> · {t.content === 'both' ? 'schema and data' : `${t.content} only`} · batches of{' '}
        {t.plan.batch_size.toLocaleString()} rows
      </p>
      {t.can_act && t.state === 'succeeded' && t.tables.some((x) => x.watermark) && <IncrementalRun key={t.id} id={t.id} onStarted={onOpen} />}
    </Card>
  )
}

export function TransfersPage() {
  const endpoints = useTransferEndpoints()
  const transfers = useTransfers()
  const [open, setOpen] = useState<string>()
  const canCreate = (endpoints.data ?? []).some((e) => e.can_source)
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Data Transfers</h1>
        <p className="text-sm text-muted-foreground">
          Copy tables or whole databases between PostgreSQL and ClickHouse databases, in either direction: schema, data or both, with row filters, masking and
          incremental runs, in resumable batches. Every transfer is previewed, audited and validated by row counts.
        </p>
      </div>
      {endpoints.isError && <ErrorText>{errorText(endpoints.error)}</ErrorText>}
      {canCreate && endpoints.data && <PlanBuilder endpoints={endpoints.data} onStarted={setOpen} />}
      {open && <Detail id={open} onOpen={setOpen} />}
      <Card className="space-y-2">
        <CardTitle>Transfers</CardTitle>
        {transfers.isError && <ErrorText>{errorText(transfers.error)}</ErrorText>}
        {transfers.data?.length === 0 && <p className="text-sm text-muted-foreground">No transfers yet.</p>}
        <ul className="divide-y divide-border">
          {transfers.data?.map((t) => (
            <li key={t.id}>
              <button
                type="button"
                className={`w-full py-2 text-left text-sm hover:bg-muted ${open === t.id ? 'bg-muted' : ''}`}
                onClick={() => setOpen(t.id)}
              >
                <div className="flex flex-wrap items-center gap-1">
                  {t.source_label} <ArrowRight className="size-3" aria-hidden /> {t.target_label}
                </div>
                <div className="text-xs text-muted-foreground">
                  {new Date(t.created_at).toLocaleString()} · <StateText t={t} /> · {t.tables_done}/{t.tables_total} tables · {t.rows_copied.toLocaleString()} rows
                  {t.mine ? '' : ' · started by someone else'}
                </div>
              </button>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  )
}
