import { ApiError } from '@/services/api'

export function errorText(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "You don't have permission to do that."
    // 502/504 carry database/worker messages the server has already scrubbed of secrets.
    if (err.status < 500 || err.status === 502 || err.status === 504) return err.message
  }
  return 'Something went wrong. Try again.'
}
