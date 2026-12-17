import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { type FormEvent, useState } from 'react'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { ActivityList, SessionList } from '@/features/employees/shared'
import { apiGet, apiPost } from '@/services/api'
import type { ActivityRow, SessionRow } from '@/types/employees'

export function PasswordChangeCard() {
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const change = useMutation({
    mutationFn: () => apiPost<null>('/auth/password/change', { current_password: current, new_password: next }),
    onSettled: () => {
      setCurrent('')
      setNext('')
    },
  })
  function onSubmit(e: FormEvent) {
    e.preventDefault()
    change.mutate()
  }
  return (
    <Card className="space-y-3">
      <CardTitle>Change password</CardTitle>
      <form onSubmit={onSubmit} className="space-y-3" noValidate>
        <Field id="cur-pw" label="Current password">
          <Input id="cur-pw" type="password" autoComplete="current-password" value={current} onChange={(e) => setCurrent(e.target.value)} />
        </Field>
        <Field id="new-pw" label="New password (at least 12 characters)">
          <Input id="new-pw" type="password" autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} />
        </Field>
        {change.isError && <ErrorText>{errorText(change.error)}</ErrorText>}
        {change.isSuccess && <p className="text-sm text-muted-foreground">Password changed. Your other sessions were signed out.</p>}
        <Button type="submit" disabled={!current || !next || change.isPending}>
          Change password
        </Button>
      </form>
    </Card>
  )
}

export function MySessionsCard() {
  const qc = useQueryClient()
  const sessions = useQuery({ queryKey: ['auth', 'my-sessions'], queryFn: () => apiGet<SessionRow[]>('/auth/sessions') })
  const revoke = useMutation({
    mutationFn: (id: string) => apiPost<null>(`/auth/sessions/${id}/revoke`),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ['auth', 'my-sessions'] }),
  })
  return (
    <Card className="space-y-3">
      <CardTitle>Your sessions</CardTitle>
      <SessionList sessions={sessions.data ?? []} onRevoke={(id) => revoke.mutate(id)} pending={revoke.isPending} />
      {revoke.isError && <ErrorText>{errorText(revoke.error)}</ErrorText>}
    </Card>
  )
}

export function MyActivityCard() {
  const activity = useQuery({ queryKey: ['auth', 'my-activity'], queryFn: () => apiGet<ActivityRow[]>('/auth/activity') })
  return (
    <Card className="space-y-3">
      <CardTitle>Recent account activity</CardTitle>
      <ActivityList events={activity.data ?? []} />
    </Card>
  )
}
