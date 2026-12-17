import { useState } from 'react'
import { Link } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type RetentionEndpoint, useRedisCoverage, useRedisDelete, useRedisTtl } from '@/features/retention/api'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'
const shown = (v: string | { hex: string } | null) => (v == null ? '(no prefix)' : typeof v === 'string' ? v : `0x${v.hex}`)

function duration(s: number | null): string {
  if (s == null) return '—'
  if (s >= 86400) return `${+(s / 86400).toFixed(1)} d`
  if (s >= 3600) return `${+(s / 3600).toFixed(1)} h`
  return `${s} s`
}

const UNITS = { minutes: 60, hours: 3600, days: 86400 } as const

export function RedisExpiry({ ep, blocked }: { ep: RetentionEndpoint; blocked: string | null }) {
  const [db, setDb] = useState('0')
  const [match, setMatch] = useState('*')
  const [sep, setSep] = useState(':')
  const coverage = useRedisCoverage(ep.id)
  const [pattern, setPattern] = useState('')
  const [amount, setAmount] = useState('7')
  const [unit, setUnit] = useState<keyof typeof UNITS>('days')
  const [confirm, setConfirm] = useState('')
  const preview = useRedisTtl(ep.id)
  const apply = useRedisTtl(ep.id)
  const dbN = Math.max(0, Math.min(255, Number(db) || 0))
  const ttl = Math.round((Number(amount) || 0) * UNITS[unit])
  const body = { db: dbN, match: pattern.trim(), ttl_seconds: ttl }
  const reset = () => {
    preview.reset()
    apply.reset()
    setConfirm('')
  }
  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <CardTitle>Key expiry by prefix</CardTitle>
          <Link className="text-sm text-primary underline-offset-2 hover:underline" to={`/redis/${ep.id}`}>
            Set one key's TTL on the Redis page
          </Link>
        </div>
        <div className="flex flex-wrap items-end gap-2">
          <Field id="rdb" label="Database">
            <Input id="rdb" type="number" min={0} max={255} className="w-20" value={db} onChange={(e) => setDb(e.target.value)} />
          </Field>
          <Field id="rmatch" label="Keys matching">
            <Input id="rmatch" className="w-48" maxLength={256} value={match} onChange={(e) => setMatch(e.target.value)} />
          </Field>
          <Field id="rsep" label="Prefix ends at">
            <select id="rsep" className={`${select} w-20`} value={sep} onChange={(e) => setSep(e.target.value)}>
              {[':', '.', '_', '/', '|', '#', '-'].map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </Field>
          <Button variant="secondary" disabled={coverage.isPending || !match} onClick={() => coverage.mutate({ db: dbN, match, separator: sep })}>
            {coverage.isPending ? 'Scanning…' : 'Scan'}
          </Button>
        </div>
        {coverage.isError && <ErrorText>{errorText(coverage.error)}</ErrorText>}
        {coverage.data && (
          <>
            <p className="text-xs text-muted-foreground">
              Read {coverage.data.scanned.toLocaleString()} of {coverage.data.dbsize.toLocaleString()} keys
              {coverage.data.truncated ? ` (stopped at ${coverage.data.key_cap.toLocaleString()}; narrow the pattern for exact counts)` : ''}.
            </p>
            <div className="overflow-x-auto">
              <table className="w-full min-w-[36rem] text-sm">
                <thead>
                  <tr className="text-left text-xs text-muted-foreground">
                    <th className="py-1 pr-3">Prefix</th>
                    <th className="py-1 pr-3">Keys</th>
                    <th className="py-1 pr-3">Without TTL</th>
                    <th className="py-1 pr-3">TTL range</th>
                    <th className="py-1" />
                  </tr>
                </thead>
                <tbody>
                  {coverage.data.groups.map((g) => (
                    <tr key={shown(g.prefix)} className="border-t border-border align-top">
                      <td className="py-1.5 pr-3 font-mono text-xs break-all">{shown(g.prefix)}</td>
                      <td className="py-1.5 pr-3 text-xs">{g.keys.toLocaleString()}</td>
                      <td className={`py-1.5 pr-3 text-xs ${g.without_ttl ? 'text-amber-700 dark:text-amber-400' : ''}`}>
                        {g.without_ttl.toLocaleString()}
                        {g.samples_without.length > 0 && (
                          <span className="block break-all font-mono text-muted-foreground">{g.samples_without.map(shown).join(', ')}</span>
                        )}
                      </td>
                      <td className="py-1.5 pr-3 text-xs">
                        {g.with_ttl ? `${duration(g.min_ttl_s)} – ${duration(g.max_ttl_s)}` : '—'}
                      </td>
                      <td className="py-1.5 text-xs">
                        {g.without_ttl > 0 && typeof g.prefix === 'string' && (
                          <button
                            type="button"
                            className="text-primary underline-offset-2 hover:underline"
                            onClick={() => {
                              setPattern(`${g.prefix}*`)
                              reset()
                            }}
                          >
                            Give these a TTL
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </Card>
      <Card className="space-y-3">
        <CardTitle>Bulk TTL for keys without one</CardTitle>
        <p className="text-sm text-muted-foreground">
          Gives keys that match a prefix pattern and have no TTL an expiry. Keys that already expire are left alone. At most 10,000 keys per run: run again for
          more.
        </p>
        <div className="flex flex-wrap items-end gap-2">
          <Field id="tpat" label="Pattern (starts with a prefix)">
            <Input
              id="tpat"
              className="w-56"
              maxLength={256}
              placeholder="session:*"
              value={pattern}
              onChange={(e) => {
                setPattern(e.target.value)
                reset()
              }}
            />
          </Field>
          <Field id="tamt" label="Expire after">
            <Input
              id="tamt"
              type="number"
              min={1}
              className="w-24"
              value={amount}
              onChange={(e) => {
                setAmount(e.target.value)
                reset()
              }}
            />
          </Field>
          <Field id="tunit" label="Unit">
            <select
              id="tunit"
              className={`${select} w-28`}
              value={unit}
              onChange={(e) => {
                setUnit(e.target.value as keyof typeof UNITS)
                reset()
              }}
            >
              {Object.keys(UNITS).map((u) => (
                <option key={u} value={u}>
                  {u}
                </option>
              ))}
            </select>
          </Field>
          <Button variant="secondary" disabled={preview.isPending || !pattern.trim()} onClick={() => preview.mutate({ ...body, dry_run: true })}>
            Preview
          </Button>
        </div>
        {preview.isError && <ErrorText>{errorText(preview.error)}</ErrorText>}
        {preview.data && (
          <div className="space-y-2">
            <p className="text-sm">
              {preview.data.matched.toLocaleString()} keys match; {preview.data.without_ttl.toLocaleString()} have no TTL
              {preview.data.truncated ? ' (stopped at 10,000 keys)' : ''}.
            </p>
            {preview.data.samples.length > 0 && <p className="break-all font-mono text-xs text-muted-foreground">{preview.data.samples.map(shown).join(', ')}</p>}
            {blocked ? (
              <p className="text-xs text-muted-foreground">{blocked}</p>
            ) : (
              preview.data.without_ttl > 0 && (
                <div className="flex flex-wrap items-center gap-2">
                  <Input aria-label="TTL confirmation" className="max-w-64" placeholder={`Type ${body.match} to confirm`} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
                  <Button disabled={apply.isPending || confirm.trim() !== body.match} onClick={() => apply.mutate({ ...body, dry_run: false, confirm: confirm.trim() })}>
                    {apply.isPending ? 'Working…' : `Set TTL on ${preview.data.without_ttl.toLocaleString()} keys`}
                  </Button>
                </div>
              )
            )}
          </div>
        )}
        {apply.isError && <ErrorText>{errorText(apply.error)}</ErrorText>}
        {apply.data && (
          <p className="text-sm text-emerald-700 dark:text-emerald-400">
            TTL set on {apply.data.applied.toLocaleString()} keys{apply.data.skipped ? `; ${apply.data.skipped} skipped (got a TTL or were removed meanwhile)` : ''}.
            {apply.data.truncated ? ' More keys may match: preview again.' : ''}
          </p>
        )}
      </Card>
      <BulkDelete ep={ep} blocked={blocked} />
    </div>
  )
}

/** Deletes keys by prefix pattern (Phase 13c): preview first; the run is capped at a key limit
 * and refused if more keys match by then. Production needs two approvals by default. */
function BulkDelete({ ep, blocked }: { ep: RetentionEndpoint; blocked: string | null }) {
  const [db, setDb] = useState('0')
  const [pattern, setPattern] = useState('')
  const [limit, setLimit] = useState('')
  const [confirm, setConfirm] = useState('')
  const preview = useRedisDelete(ep.id)
  const run = useRedisDelete(ep.id)
  const body = { db: Math.max(0, Math.min(255, Number(db) || 0)), match: pattern.trim() }
  const max = Number(limit)
  const phrase = `delete ${body.match}`
  const reset = () => {
    preview.reset()
    run.reset()
    setConfirm('')
  }
  const p = preview.data
  return (
    <Card className="space-y-3">
      <CardTitle>Delete keys by prefix</CardTitle>
      <p className="text-xs text-muted-foreground">
        Bounded SCAN, never KEYS or FLUSHDB. Preview first; the delete stops if more keys match than the limit you set
        {ep.is_production ? '. On production it needs approval first (two approvers by default)' : ''}. Deleted keys can't be recovered.
      </p>
      <div className="flex flex-wrap items-end gap-2">
        <Field id="ddb" label="Database">
          <Input
            id="ddb"
            type="number"
            min={0}
            max={255}
            className="w-20"
            value={db}
            onChange={(e) => {
              setDb(e.target.value)
              reset()
            }}
          />
        </Field>
        <Field id="dmatch" label="Keys matching (fixed prefix)">
          <Input
            id="dmatch"
            className="w-56"
            maxLength={256}
            placeholder="cache:old:*"
            value={pattern}
            onChange={(e) => {
              setPattern(e.target.value)
              reset()
            }}
          />
        </Field>
        <Button variant="secondary" disabled={preview.isPending || !body.match} onClick={() => preview.mutate({ ...body, dry_run: true })}>
          Preview
        </Button>
      </div>
      {preview.isError && <ErrorText>{errorText(preview.error)}</ErrorText>}
      {p && (
        <div className="space-y-2">
          <p className="text-sm">
            {p.matched.toLocaleString()} keys match{p.truncated ? ` (stopped at ${p.key_cap.toLocaleString()}: narrow the pattern to delete)` : ''}.
          </p>
          {p.samples.length > 0 && <p className="break-all font-mono text-xs text-muted-foreground">{p.samples.map(shown).join(', ')}</p>}
          {blocked ? (
            <p className="text-xs text-muted-foreground">{blocked}</p>
          ) : (
            p.matched > 0 &&
            !p.truncated && (
              <div className="flex flex-wrap items-end gap-2">
                <Field id="dlimit" label="Delete at most">
                  <Input
                    id="dlimit"
                    type="number"
                    min={1}
                    max={p.key_cap}
                    className="w-28"
                    placeholder={String(p.matched)}
                    value={limit}
                    onChange={(e) => setLimit(e.target.value)}
                  />
                </Field>
                <Input aria-label="Delete confirmation" className="max-w-64" placeholder={`Type ${phrase} to confirm`} value={confirm} onChange={(e) => setConfirm(e.target.value)} />
                <Button
                  variant="danger"
                  disabled={run.isPending || confirm.trim() !== phrase || !(max >= 1)}
                  onClick={() => run.mutate({ ...body, max_keys: max, dry_run: false, confirm: confirm.trim() })}
                >
                  {run.isPending ? 'Deleting…' : 'Delete keys'}
                </Button>
              </div>
            )
          )}
        </div>
      )}
      {run.isError && <ErrorText>{errorText(run.error)}</ErrorText>}
      {run.data && <p className="text-sm text-emerald-700 dark:text-emerald-400">{run.data.deleted.toLocaleString()} keys deleted.</p>}
    </Card>
  )
}
