import { useState } from 'react'
import { Navigate, useNavigate, useSearchParams } from 'react-router'
import { PasskeyEnroll, TotpEnroll } from '@/features/auth/EnrollMethods'
import { RecoveryCodes } from '@/features/auth/RecoveryCodes'
import { pathForState, safeNext } from '@/features/auth/routing'
import { useLogout, useSession } from '@/features/auth/useSession'
import { AuthCard } from '@/layouts/AuthCard'
import type { EnrolledResult } from '@/types/auth'

/** Required first-time MFA setup (policy). */
export function MfaSetupPage() {
  const [params] = useSearchParams()
  const next = safeNext(params.get('next'))
  const navigate = useNavigate()
  const { data: session, isPending } = useSession()
  const logout = useLogout()
  const [codes, setCodes] = useState<string[] | null>(null)

  if (isPending) return null
  if (!session) return <Navigate to={`/login?next=${encodeURIComponent(next)}`} replace />

  if (codes) {
    return (
      <AuthCard title="Save your recovery codes" wide>
        <RecoveryCodes codes={codes} onDone={() => navigate(next, { replace: true })} />
      </AuthCard>
    )
  }
  if (session.mfa.state !== 'enroll') return <Navigate to={pathForState(session.mfa.state, next)} replace />

  const onEnrolled = (r: EnrolledResult) => {
    if (r.recovery_codes) setCodes(r.recovery_codes)
    else navigate(next, { replace: true })
  }

  return (
    <AuthCard title="Set up two-factor authentication" wide>
      <div className="space-y-5">
        <p className="text-sm text-muted-foreground">
          DataCore requires a second sign-in step. Choose an authenticator app or a passkey. You can add the other
          later.
        </p>
        <TotpEnroll onEnrolled={onEnrolled} />
        <div className="text-center text-xs uppercase text-muted-foreground">or</div>
        <PasskeyEnroll onEnrolled={onEnrolled} />
        <button
          type="button"
          className="text-sm text-muted-foreground underline"
          onClick={() => logout.mutate(undefined, { onSettled: () => navigate('/login', { replace: true }) })}
        >
          Sign out
        </button>
      </div>
    </AuthCard>
  )
}
