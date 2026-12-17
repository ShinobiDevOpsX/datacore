import { useApprovalPrompt } from '@/stores/approvalPrompt'
import { ApiError } from '@/services/api'

export const REQUESTED = 'Sent for approval. Once it is approved, run it from Audit & Approvals.'

/** Sends a change. Where the environment's policy needs approval, asks for a reason, sends the
 * request instead and rejects with an "approval requested" notice: nothing has run yet. */
export async function withApproval<T>(send: (extra: { reason?: string }) => Promise<T>): Promise<T> {
  try {
    return await send({})
  } catch (err) {
    if (!(err instanceof ApiError) || err.status !== 409 || err.code !== 'approval_required') throw err
    const reason = await useApprovalPrompt.getState().ask()
    if (!reason) throw new ApiError(400, 'refused', 'Not sent: this change needs approval.', null)
    await send({ reason })
    throw new ApiError(202, 'approval_requested', REQUESTED, null)
  }
}
