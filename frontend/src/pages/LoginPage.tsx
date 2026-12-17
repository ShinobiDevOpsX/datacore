import { Database } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Link, Navigate, useNavigate, useSearchParams } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { pathForState, safeNext } from '@/features/auth/routing'
import { useLogin, useSession } from '@/features/auth/useSession'
import { useSetupStatus } from '@/features/auth/useSetupStatus'
import { ApiError } from '@/services/api'

function errorMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 401) return 'Invalid email or password.'
    if (err.status === 429) return 'Too many attempts. Wait a few minutes and try again.'
  }
  return 'Sign-in is unavailable right now. Try again later.'
}

export function LoginPage() {
  const [params] = useSearchParams()
  const next = safeNext(params.get('next'))
  const navigate = useNavigate()
  const { data: session } = useSession()
  const login = useLogin()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')

  const setup = useSetupStatus()

  if (session) return <Navigate to={pathForState(session.mfa.state, next)} replace />
  // A fresh install has no accounts: send the first visitor to setup instead.
  if (setup.data?.required) return <Navigate to="/setup" replace />

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    login.mutate(
      { email, password },
      {
        onSuccess: (s) => navigate(pathForState(s.mfa.state, next), { replace: true }),
        onSettled: () => setPassword(''),
      },
    )
  }

  const input =
    'w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-primary/40'

  return (
    <div className="flex min-h-screen items-center justify-center bg-muted/40 p-4">
      <Card className="w-full max-w-sm">
        <div className="mb-5 space-y-2">
          <div className="flex items-center gap-2 font-semibold">
            <Database className="size-5" aria-hidden />
            DataCore
          </div>
          <CardTitle className="text-lg">Sign in</CardTitle>
        </div>
        <form onSubmit={onSubmit} className="space-y-4" noValidate>
          <div className="space-y-1.5">
            <label htmlFor="email" className="text-sm font-medium">
              Email
            </label>
            <input
              id="email"
              type="email"
              autoComplete="username"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className={input}
            />
          </div>
          <div className="space-y-1.5">
            <label htmlFor="password" className="text-sm font-medium">
              Password
            </label>
            <input
              id="password"
              type="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className={input}
            />
          </div>
          {login.isError && (
            <p role="alert" className="text-sm text-destructive">
              {errorMessage(login.error)}
            </p>
          )}
          <button
            type="submit"
            disabled={login.isPending || !email || !password}
            className="w-full rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground disabled:opacity-50"
          >
            {login.isPending ? 'Signing in…' : 'Sign in'}
          </button>
          <Link to="/forgot-password" className="block text-center text-sm text-muted-foreground underline">
            Forgot password?
          </Link>
        </form>
      </Card>
    </div>
  )
}
