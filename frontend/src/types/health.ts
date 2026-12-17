export type CheckStatus = 'ok' | 'fail'

export interface ReadyResponse {
  status: CheckStatus
  checks: Record<string, CheckStatus>
}
