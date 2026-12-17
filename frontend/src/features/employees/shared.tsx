import { Copy } from 'lucide-react'
import { useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/form'
import type { ActivityRow, EmployeeStatus, LinkResult, SessionRow } from '@/types/employees'

export function StatusBadge({ status, locked }: { status: EmployeeStatus; locked?: boolean }) {
  return (
    <span className="inline-flex gap-1">
      <Badge variant={status === 'active' ? 'ok' : status === 'disabled' ? 'fail' : 'muted'}>{status}</Badge>
      {locked && <Badge variant="fail">locked</Badge>}
    </span>
  )
}

/** Shows a one-time invite/reset link when no email was sent. */
export function LinkNotice({ result, what }: { result: LinkResult; what: string }) {
  const [copied, setCopied] = useState(false)
  if (result.delivered) return <p className="text-sm text-muted-foreground">The {what} email has been sent.</p>
  if (!result.link) return null
  return (
    <div className="space-y-2 rounded-md border border-border bg-muted/50 p-3 text-sm">
      <p>
        No email server is configured, so send this {what} link to the employee yourself, over a trusted channel. It
        works once and won't be shown again.
      </p>
      <code className="block break-all font-mono text-xs">{result.link}</code>
      <Button variant="secondary" onClick={() => void navigator.clipboard.writeText(result.link ?? '').then(() => setCopied(true))}>
        <Copy className="size-4" aria-hidden />
        {copied ? 'Copied' : 'Copy link'}
      </Button>
    </div>
  )
}

const fmt = (iso: string) => new Date(iso).toLocaleString()

export function SessionList({
  sessions,
  onRevoke,
  pending,
}: {
  sessions: SessionRow[]
  onRevoke?: (id: string) => void
  pending?: boolean
}) {
  if (sessions.length === 0) return <p className="text-sm text-muted-foreground">No active sessions.</p>
  return (
    <ul className="divide-y divide-border text-sm">
      {sessions.map((s) => (
        <li key={s.id} className="flex items-center justify-between gap-3 py-2">
          <div className="min-w-0">
            <div className="truncate font-medium">
              {s.user_agent ?? 'Unknown device'} {s.current && <Badge variant="ok">this session</Badge>}
            </div>
            <div className="text-xs text-muted-foreground">
              {s.ip ?? 'unknown IP'} · signed in {fmt(s.created_at)} · last seen {fmt(s.last_seen_at)}
              {s.mfa_state !== 'complete' && ` · ${s.mfa_state}`}
            </div>
          </div>
          {onRevoke && !s.current && (
            <Button variant="danger" disabled={pending} onClick={() => onRevoke(s.id)}>
              Sign out
            </Button>
          )}
        </li>
      ))}
    </ul>
  )
}

export function ActivityList({ events }: { events: ActivityRow[] }) {
  if (events.length === 0) return <p className="text-sm text-muted-foreground">No activity yet.</p>
  return (
    <ul className="divide-y divide-border text-sm">
      {events.map((e) => (
        <li key={e.id} className="flex items-center justify-between gap-3 py-1.5">
          <span className="font-mono text-xs">{e.action}</span>
          <span className="flex items-center gap-2 text-xs text-muted-foreground">
            <Badge variant={e.outcome === 'success' ? 'muted' : 'fail'}>{e.outcome}</Badge>
            {fmt(e.occurred_at)}
          </span>
        </li>
      ))}
    </ul>
  )
}
