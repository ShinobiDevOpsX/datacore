import { useMutation, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import { Navigate, useNavigate } from 'react-router'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { pathForState } from '@/features/auth/routing'
import { SESSION_KEY } from '@/features/auth/useSession'
import { useSetupStatus } from '@/features/auth/useSetupStatus'
import { AuthCard } from '@/layouts/AuthCard'
import { ApiError, apiPost, setCsrfToken } from '@/services/api'
import type { SessionInfo } from '@/types/auth'

const DEV_COMMAND = 'docker compose -f deployment/compose.yaml exec api python -m app.cli setup-code'
const PROD_COMMAND =
  'docker compose exec api python -m app.core.bootstrap --inherit -- python -m app.cli setup-code'

function setupError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 429) return 'Too many attempts. Wait a few minutes and try again.'
    if (err.status < 500) return err.message
  }
  return 'Setup is unavailable right now. Try again later.'
}

/** First-run page: creates the first admin with a one-time code issued on the server (D-113). */
export function SetupPage() {
  const status = useSetupStatus()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const [code, setCode] = useState('')
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [repeat, setRepeat] = useState('')
  const submit = useMutation({
    mutationFn: () =>
      apiPost<SessionInfo>('/setup', { code, email, display_name: name, password }),
    onSuccess: (session) => {
      setCsrfToken(session.csrf_token)
      qc.setQueryData(SESSION_KEY, session)
      qc.setQueryData(['setup', 'status'], { required: false })
      navigate(pathForState(session.mfa.state, '/'), { replace: true })
    },
    onError: (err) => {
      if (err instanceof ApiError && err.status === 409) {
        void qc.invalidateQueries({ queryKey: ['setup', 'status'] })
      }
    },
  })

  if (status.isPending) return null
  if (!status.data?.required) return <Navigate to="/login" replace />

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    submit.mutate()
  }

  const ready = code && name && email && password && password === repeat && !submit.isPending

  return (
    <AuthCard title="Set up DataCore" wide>
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        <div className="space-y-2 text-sm text-muted-foreground">
          <p>
            There are no accounts yet. Create the first administrator. After that this page closes for good,
            and new people join only when an administrator invites them.
          </p>
          <p>To prove you run this server, get a one-time setup code by running this on the server:</p>
          <pre className="overflow-x-auto rounded-md bg-muted px-3 py-2 text-xs text-foreground">{DEV_COMMAND}</pre>
          <p>In production, from the deployment folder:</p>
          <pre className="overflow-x-auto rounded-md bg-muted px-3 py-2 text-xs text-foreground">{PROD_COMMAND}</pre>
          <p>The code works once and expires after 30 minutes.</p>
        </div>
        <Field id="setup-code" label="Setup code">
          <Input
            id="setup-code"
            autoComplete="one-time-code"
            spellCheck={false}
            placeholder="XXXXX-XXXXX-XXXXX-XXXXX"
            value={code}
            onChange={(e) => setCode(e.target.value)}
          />
        </Field>
        <Field id="setup-name" label="Your name">
          <Input id="setup-name" autoComplete="name" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        <Field id="setup-email" label="Email">
          <Input id="setup-email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <Field id="setup-password" label="Password (at least 12 characters)">
          <Input id="setup-password" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <Field id="setup-repeat" label="Repeat password">
          <Input id="setup-repeat" type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} />
        </Field>
        {repeat && password !== repeat && <ErrorText>Passwords don't match.</ErrorText>}
        {submit.isError && <ErrorText>{setupError(submit.error)}</ErrorText>}
        <Button type="submit" className="w-full" disabled={!ready}>
          {submit.isPending ? 'Creating…' : 'Create administrator'}
        </Button>
        <p className="text-xs text-muted-foreground">Next you'll set up two-factor authentication.</p>
      </form>
    </AuthCard>
  )
}
