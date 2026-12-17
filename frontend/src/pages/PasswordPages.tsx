import { useMutation } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import { Link } from 'react-router'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { SetPasswordForm } from '@/features/auth/SetPasswordForm'
import { useFragmentToken } from '@/features/auth/token'
import { errorText } from '@/features/employees/errors'
import { AuthCard } from '@/layouts/AuthCard'
import { apiPost } from '@/services/api'

export function AcceptInvitePage() {
  return (
    <SetPasswordForm
      token={useFragmentToken()}
      inspectPath="/auth/invitations/inspect"
      submitPath="/auth/invitations/accept"
      title="Welcome to DataCore"
      doneText="Your password is set. Sign in to finish setting up two-factor authentication."
    />
  )
}

export function ResetPasswordPage() {
  return (
    <SetPasswordForm
      token={useFragmentToken()}
      inspectPath="/auth/password/inspect"
      submitPath="/auth/password/reset"
      title="Choose a new password"
      doneText="Your password has been changed and you've been signed out everywhere. Sign in again."
    />
  )
}

export function ForgotPasswordPage() {
  const [email, setEmail] = useState('')
  const forgot = useMutation({ mutationFn: (e: string) => apiPost<unknown>('/auth/password/forgot', { email: e }) })

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    forgot.mutate(email)
  }

  return (
    <AuthCard title="Reset your password">
      {forgot.isSuccess ? (
        <div className="space-y-4 text-sm">
          <p>If an account exists for that email, a reset link is on its way. It expires soon, so use it promptly.</p>
          <Link to="/login" className="underline">
            Back to sign in
          </Link>
        </div>
      ) : (
        <form onSubmit={onSubmit} className="space-y-4" noValidate>
          <Field id="forgot-email" label="Email">
            <Input id="forgot-email" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} />
          </Field>
          {forgot.isError && <ErrorText>{errorText(forgot.error)}</ErrorText>}
          <Button type="submit" className="w-full" disabled={!email || forgot.isPending}>
            Send reset link
          </Button>
          <Link to="/login" className="block text-center text-sm text-muted-foreground underline">
            Back to sign in
          </Link>
        </form>
      )}
    </AuthCard>
  )
}
