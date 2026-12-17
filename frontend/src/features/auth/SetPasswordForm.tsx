import { useMutation, useQuery } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import { Link } from 'react-router'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { AuthCard } from '@/layouts/AuthCard'
import { apiPost } from '@/services/api'

interface TokenInfo {
  email: string
  display_name: string
}

/** Shared by invitation acceptance and password reset. */
export function SetPasswordForm({
  token,
  inspectPath,
  submitPath,
  title,
  doneText,
}: {
  token: string | null
  inspectPath: string
  submitPath: string
  title: string
  doneText: string
}) {
  const info = useQuery({
    queryKey: ['token', inspectPath, token],
    queryFn: () => apiPost<TokenInfo>(inspectPath, { token }),
    enabled: Boolean(token),
    retry: false,
  })
  const submit = useMutation({ mutationFn: (password: string) => apiPost<null>(submitPath, { token, password }) })
  const [password, setPassword] = useState('')
  const [repeat, setRepeat] = useState('')

  if (!token || info.isError) {
    return (
      <AuthCard title={title}>
        <ErrorText>This link is invalid or has expired. Ask an administrator for a new one.</ErrorText>
      </AuthCard>
    )
  }
  if (!info.data) return null
  if (submit.isSuccess) {
    return (
      <AuthCard title={title}>
        <div className="space-y-4 text-sm">
          <p>{doneText}</p>
          <Link to="/login" className="underline">
            Go to sign in
          </Link>
        </div>
      </AuthCard>
    )
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    submit.mutate(password)
  }

  return (
    <AuthCard title={title}>
      <form onSubmit={onSubmit} className="space-y-4" noValidate>
        <p className="text-sm text-muted-foreground">
          {info.data.display_name} ({info.data.email})
        </p>
        <input type="email" autoComplete="username" value={info.data.email} readOnly hidden />
        <Field id="new-password" label="New password (at least 12 characters)">
          <Input id="new-password" type="password" autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} />
        </Field>
        <Field id="repeat-password" label="Repeat password">
          <Input id="repeat-password" type="password" autoComplete="new-password" value={repeat} onChange={(e) => setRepeat(e.target.value)} />
        </Field>
        {repeat && password !== repeat && <ErrorText>Passwords don't match.</ErrorText>}
        {submit.isError && <ErrorText>{errorText(submit.error)}</ErrorText>}
        <Button type="submit" className="w-full" disabled={!password || password !== repeat || submit.isPending}>
          Set password
        </Button>
      </form>
    </AuthCard>
  )
}
