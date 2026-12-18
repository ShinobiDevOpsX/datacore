import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { apiGet, apiPost } from '@/services/api'
import type { EnvironmentDetail } from '@/types/environments'

interface Preview {
  name: string
  is_production: boolean
  approval: 'none' | 'single' | 'dual'
  clusters: number
  endpoints: number
  transfers: number
  transfers_shared: number
  sql_queries: number
  migration_stages: number
  migration_runs: number
  retention_policies: number
  access_grants: number
  running: string[]
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/** Permanent deletion of an environment with everything in it (D-135): shows what goes,
 * asks for the typed name and, where the environment's policy needs it, a reason to send
 * it for approval. The audit log is kept. The page places the button and the panel. */
export function DeleteButton({ onClick }: { onClick: () => void }) {
  return (
    <Button variant="danger" onClick={onClick}>
      Delete…
    </Button>
  )
}

export function DeletePanel({ env, onClose }: { env: EnvironmentDetail; onClose: () => void }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const [typed, setTyped] = useState('')
  const [reason, setReason] = useState('')
  const preview = useQuery({
    queryKey: ['environments', env.id, 'delete-preview'],
    queryFn: () => apiGet<Preview>(`/environments/${env.id}/delete-preview`),
    staleTime: 0,
  })
  const del = useMutation({
    mutationFn: () =>
      apiPost<{ deleted?: boolean; message?: string }>(`/environments/${env.id}/delete`, {
        confirm: typed,
        ...(needsApproval ? { reason } : {}),
      }),
    onSuccess: (out) => {
      if (out.deleted) {
        qc.removeQueries({ queryKey: ['environments', env.id] })
        void qc.invalidateQueries({ queryKey: ['environments'] })
        void navigate('/environments')
      } else {
        void qc.invalidateQueries({ queryKey: ['approvals'] })
      }
    },
  })
  const p = preview.data
  const needsApproval = Boolean(p && p.approval !== 'none')
  const requested = del.isSuccess && !del.data.deleted

  const items = p
    ? [
        plural(p.clusters, 'cluster'),
        plural(p.endpoints, 'endpoint'),
        p.transfers ? plural(p.transfers, 'transfer') : '',
        p.sql_queries ? plural(p.sql_queries, 'SQL history entry', 'SQL history entries') : '',
        p.migration_stages ? `${plural(p.migration_stages, 'migration stage')} (${plural(p.migration_runs, 'run')})` : '',
        p.retention_policies ? plural(p.retention_policies, 'retention policy', 'retention policies') : '',
        p.access_grants ? plural(p.access_grants, 'access grant') : '',
      ].filter(Boolean)
    : []

  return (
    <div role="dialog" aria-label={`Delete ${env.name}`} className="w-full space-y-3 rounded-md border border-destructive/50 p-3 text-sm">
      <p className="font-medium">Delete {env.name} permanently?</p>
      {preview.isError && <ErrorText>{errorText(preview.error)}</ErrorText>}
      {p && (
        <>
          <p>
            This removes the environment and everything in it: {items.join(', ')}, plus its monitoring data and approval
            policies. It can’t be undone. The audit log is kept. The databases themselves are not touched.
          </p>
          {p.transfers_shared > 0 && (
            <p className="text-warning">
              {plural(p.transfers_shared, 'transfer')} to or from another environment will also disappear from that
              environment’s history.
            </p>
          )}
          {p.running.length > 0 && (
            <ErrorText>Something is running here ({p.running.join(', ')}). Wait for it or cancel it first.</ErrorText>
          )}
          {needsApproval && !requested && (
            <p className="text-muted-foreground">
              {p.approval === 'dual' ? 'Two other admins must approve' : 'Another admin must approve'} this first. Give a
              reason to send it; once approved, delete it from Audit &amp; Approvals.
            </p>
          )}
          {requested ? (
            <p role="status" className="text-success">
              Sent for approval. Once it is approved, delete it from Audit &amp; Approvals.
            </p>
          ) : (
            <form
              className="space-y-2"
              onSubmit={(e) => {
                e.preventDefault()
                del.mutate()
              }}
            >
              <Field id="del-confirm" label={`Type ${env.name} to confirm`}>
                <Input id="del-confirm" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
              </Field>
              {needsApproval && (
                <Field id="del-reason" label="Reason">
                  <Input id="del-reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} />
                </Field>
              )}
              <div className="flex flex-wrap gap-2">
                <Button
                  type="submit"
                  variant="danger"
                  disabled={
                    del.isPending || typed !== env.name || p.running.length > 0 || (needsApproval && !reason.trim())
                  }
                >
                  {del.isPending ? 'Working…' : needsApproval ? 'Request approval' : 'Delete permanently'}
                </Button>
                <Button type="button" variant="secondary" onClick={onClose}>
                  Keep it
                </Button>
              </div>
            </form>
          )}
          {del.isError && <ErrorText>{errorText(del.error)}</ErrorText>}
        </>
      )}
    </div>
  )
}
