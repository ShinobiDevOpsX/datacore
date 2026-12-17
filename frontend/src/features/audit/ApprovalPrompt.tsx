import { useState } from 'react'
import { Button } from '@/components/ui/form'
import { useApprovalPrompt } from '@/stores/approvalPrompt'

export function ApprovalPrompt() {
  const { open, answer } = useApprovalPrompt()
  const [reason, setReason] = useState('')
  if (!open) return null
  const done = (r: string | null) => {
    setReason('')
    answer(r)
  }
  const ok = reason.trim().length >= 5
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div role="dialog" aria-modal="true" aria-labelledby="ap-title" className="w-full max-w-md space-y-3 rounded-lg border border-border bg-card p-5 shadow-lg">
        <h2 id="ap-title" className="text-base font-semibold">
          This change needs approval
        </h2>
        <p className="text-sm text-muted-foreground">
          Nothing runs yet. Approvers see exactly what you asked for and your reason; once approved, you run it once from Audit &
          Approvals.
        </p>
        <label htmlFor="ap-reason" className="text-sm font-medium">
          Why is it needed?
        </label>
        <textarea
          id="ap-reason"
          className="min-h-24 w-full rounded-md border border-border bg-background px-3 py-2 text-sm"
          maxLength={1000}
          value={reason}
          autoFocus
          onChange={(e) => setReason(e.target.value)}
        />
        <div className="flex justify-end gap-2">
          <Button variant="secondary" onClick={() => done(null)}>
            Don't send
          </Button>
          <Button disabled={!ok} onClick={() => done(reason.trim())}>
            Request approval
          </Button>
        </div>
      </div>
    </div>
  )
}
