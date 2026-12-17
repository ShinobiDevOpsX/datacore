import { KeyRound } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Navigate, useNavigate, useSearchParams } from 'react-router'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { mfaErrorMessage, usePasskeyAuthenticate, useVerify } from '@/features/auth/mfa'
import { pathForState, safeNext } from '@/features/auth/routing'
import { useLogout, useSession } from '@/features/auth/useSession'
import { AuthCard } from '@/layouts/AuthCard'

/** Second step of sign-in: authenticator code, passkey, or a recovery code. */
export function MfaVerifyPage() {
  const [params] = useSearchParams()
  const next = safeNext(params.get('next'))
  const navigate = useNavigate()
  const { data: session, isPending } = useSession()
  const totp = useVerify('totp')
  const recovery = useVerify('recovery')
  const passkey = usePasskeyAuthenticate()
  const logout = useLogout()
  const [useRecovery, setUseRecovery] = useState(false)
  const [code, setCode] = useState('')

  if (isPending) return null
  if (!session) return <Navigate to={`/login?next=${encodeURIComponent(next)}`} replace />
  if (session.mfa.state !== 'verify') return <Navigate to={pathForState(session.mfa.state, next)} replace />

  const done = { onSuccess: () => navigate(next, { replace: true }) }
  const active = useRecovery ? recovery : totp
  const showCode = useRecovery || session.mfa.totp

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    active.mutate(code, { ...done, onSettled: () => setCode('') })
  }

  return (
    <AuthCard title="Verify it's you">
      <div className="space-y-5">
        {session.mfa.passkeys > 0 && !useRecovery && (
          <div className="space-y-2">
            <Button className="w-full" onClick={() => passkey.mutate(undefined, done)} disabled={passkey.isPending}>
              <KeyRound className="size-4" aria-hidden />
              {passkey.isPending ? 'Waiting for passkey…' : 'Use a passkey'}
            </Button>
            {passkey.isError && <ErrorText>{mfaErrorMessage(passkey.error)}</ErrorText>}
          </div>
        )}
        {showCode && (
          <form onSubmit={onSubmit} className="space-y-4" noValidate>
            <Field id="mfa-code" label={useRecovery ? 'Recovery code' : 'Code from your authenticator app'}>
              <Input
                id="mfa-code"
                autoFocus
                autoComplete="one-time-code"
                inputMode={useRecovery ? 'text' : 'numeric'}
                maxLength={useRecovery ? 11 : 6}
                value={code}
                onChange={(e) => setCode(useRecovery ? e.target.value : e.target.value.replace(/\D/g, ''))}
              />
            </Field>
            {active.isError && <ErrorText>{mfaErrorMessage(active.error)}</ErrorText>}
            <Button
              type="submit"
              variant={session.mfa.passkeys > 0 && !useRecovery ? 'secondary' : 'primary'}
              className="w-full"
              disabled={active.isPending || code.length < 6}
            >
              Verify
            </Button>
          </form>
        )}
        <div className="flex justify-between text-sm">
          {session.mfa.recovery_remaining > 0 ? (
            <button type="button" className="text-muted-foreground underline" onClick={() => setUseRecovery(!useRecovery)}>
              {useRecovery ? 'Use another method' : 'Use a recovery code'}
            </button>
          ) : (
            <span />
          )}
          <button
            type="button"
            className="text-muted-foreground underline"
            onClick={() => logout.mutate(undefined, { onSettled: () => navigate('/login', { replace: true }) })}
          >
            Cancel
          </button>
        </div>
      </div>
    </AuthCard>
  )
}
