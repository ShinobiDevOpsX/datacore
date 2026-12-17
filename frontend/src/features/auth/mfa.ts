import {
  type PublicKeyCredentialCreationOptionsJSON,
  type PublicKeyCredentialRequestOptionsJSON,
  startAuthentication,
  startRegistration,
  WebAuthnError,
} from '@simplewebauthn/browser'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ApiError, apiGet, apiPost, setCsrfToken } from '@/services/api'
import type { EnrolledResult, Passkey, TotpSetup } from '@/types/auth'
import { SESSION_KEY } from './useSession'

const PASSKEYS_KEY = ['auth', 'passkeys'] as const

/** Stores the (possibly rotated) session returned after an MFA step. */
function useApplySession() {
  const qc = useQueryClient()
  return (result: EnrolledResult) => {
    setCsrfToken(result.session.csrf_token)
    qc.setQueryData(SESSION_KEY, result.session)
    void qc.invalidateQueries({ queryKey: PASSKEYS_KEY })
  }
}

export function useTotpSetup() {
  return useMutation({ mutationFn: () => apiPost<TotpSetup>('/auth/mfa/totp/setup') })
}

export function useTotpConfirm() {
  const apply = useApplySession()
  return useMutation({
    mutationFn: (code: string) => apiPost<EnrolledResult>('/auth/mfa/totp/confirm', { code }),
    onSuccess: apply,
  })
}

export function useVerify(kind: 'totp' | 'recovery') {
  const apply = useApplySession()
  return useMutation({
    mutationFn: (code: string) => apiPost<EnrolledResult>(`/auth/mfa/${kind}/verify`, { code }),
    onSuccess: apply,
  })
}

export function usePasskeyRegister() {
  const apply = useApplySession()
  return useMutation({
    mutationFn: async (name: string) => {
      const optionsJSON = await apiPost<PublicKeyCredentialCreationOptionsJSON>(
        '/auth/mfa/passkeys/register/options',
      )
      const credential = await startRegistration({ optionsJSON })
      return apiPost<EnrolledResult>('/auth/mfa/passkeys/register', { credential, name })
    },
    onSuccess: apply,
  })
}

export function usePasskeyAuthenticate() {
  const apply = useApplySession()
  return useMutation({
    mutationFn: async () => {
      const optionsJSON = await apiPost<PublicKeyCredentialRequestOptionsJSON>(
        '/auth/mfa/passkeys/authenticate/options',
      )
      const credential = await startAuthentication({ optionsJSON })
      return apiPost<EnrolledResult>('/auth/mfa/passkeys/authenticate', { credential })
    },
    onSuccess: apply,
  })
}

export function usePasskeys(enabled: boolean) {
  return useQuery({
    queryKey: PASSKEYS_KEY,
    queryFn: () => apiGet<Passkey[]>('/auth/mfa/passkeys'),
    enabled,
  })
}

function useRefreshAfter() {
  const qc = useQueryClient()
  return () => {
    void qc.invalidateQueries({ queryKey: SESSION_KEY })
    void qc.invalidateQueries({ queryKey: PASSKEYS_KEY })
  }
}

export function useRemoveMethod() {
  const refresh = useRefreshAfter()
  return useMutation({
    mutationFn: (input: { password: string; passkeyId?: string }) =>
      apiPost<{ removed: string }>(
        input.passkeyId ? `/auth/mfa/passkeys/${input.passkeyId}/remove` : '/auth/mfa/totp/remove',
        { password: input.password },
      ),
    onSuccess: refresh,
  })
}

export function useRegenerateRecovery() {
  const refresh = useRefreshAfter()
  return useMutation({
    mutationFn: (password: string) =>
      apiPost<{ recovery_codes: string[] }>('/auth/mfa/recovery/regenerate', { password }),
    onSuccess: refresh,
  })
}

export function mfaErrorMessage(err: unknown): string {
  if (err instanceof WebAuthnError || (err instanceof Error && err.name === 'NotAllowedError')) {
    return 'The passkey prompt was cancelled or timed out.'
  }
  if (err instanceof ApiError) {
    if (err.status === 429) return 'Too many attempts. Wait a few minutes and try again.'
    if (err.status === 400 || err.status === 401) return err.message
  }
  return 'Something went wrong. Try again.'
}
