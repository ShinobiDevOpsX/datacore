import { Navigate, Outlet, useLocation } from 'react-router'
import { pathForState } from './routing'
import { useSession } from './useSession'

/** Route guard. The server enforces authentication on every API call; this only routes. */
export function RequireAuth() {
  const { data: session, isPending, isError } = useSession()
  const location = useLocation()

  if (isPending) {
    return <div className="p-6 text-sm text-muted-foreground">Loading…</div>
  }
  if (isError) {
    return <div className="p-6 text-sm text-destructive">Unable to reach DataCore.</div>
  }
  const next = location.pathname + location.search
  if (!session) {
    return <Navigate to={`/login?next=${encodeURIComponent(next)}`} replace />
  }
  if (session.mfa.state !== 'complete') {
    return <Navigate to={pathForState(session.mfa.state, next)} replace />
  }
  return <Outlet />
}
