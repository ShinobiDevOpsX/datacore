import type { MfaState } from '@/types/auth'

/** Only same-app paths are allowed as a post-login target (no open redirects). */
export function safeNext(raw: string | null): string {
  if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/\\')) return '/'
  return raw
}

/** Where a session in the given MFA state should go next. */
export function pathForState(state: MfaState, next: string): string {
  const q = `?next=${encodeURIComponent(next)}`
  if (state === 'verify') return `/login/verify${q}`
  if (state === 'enroll') return `/mfa/setup${q}`
  return next
}
