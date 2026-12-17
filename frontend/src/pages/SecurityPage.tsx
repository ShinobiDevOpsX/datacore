import { type FormEvent, useState } from 'react'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { MyActivityCard, MySessionsCard, PasswordChangeCard } from '@/features/account/AccountPanels'
import { PasskeyEnroll, TotpEnroll } from '@/features/auth/EnrollMethods'
import { mfaErrorMessage, usePasskeys, useRegenerateRecovery, useRemoveMethod } from '@/features/auth/mfa'
import { RecoveryCodes } from '@/features/auth/RecoveryCodes'
import { useSession } from '@/features/auth/useSession'
import type { EnrolledResult } from '@/types/auth'

/** Asks for the password before a sensitive change (re-authentication). */
function PasswordConfirm({
  label,
  pending,
  error,
  onConfirm,
  onCancel,
}: {
  label: string
  pending: boolean
  error: unknown
  onConfirm: (password: string) => void
  onCancel: () => void
}) {
  const [password, setPassword] = useState('')
  function onSubmit(e: FormEvent) {
    e.preventDefault()
    onConfirm(password)
    setPassword('')
  }
  return (
    <form onSubmit={onSubmit} className="mt-3 space-y-2 rounded-md border border-border p-3">
      <Field id="reauth-password" label="Confirm with your password">
        <Input
          id="reauth-password"
          type="password"
          autoComplete="current-password"
          autoFocus
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </Field>
      {error !== null && <ErrorText>{mfaErrorMessage(error)}</ErrorText>}
      <div className="flex gap-2">
        <Button type="submit" variant="danger" disabled={!password || pending}>
          {label}
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  )
}

type Pending = { kind: 'totp' } | { kind: 'passkey'; id: string } | { kind: 'recovery' } | null

export function SecurityPage() {
  const { data: session } = useSession()
  const passkeys = usePasskeys(Boolean(session))
  const remove = useRemoveMethod()
  const regenerate = useRegenerateRecovery()
  const [confirming, setConfirming] = useState<Pending>(null)
  const [newCodes, setNewCodes] = useState<string[] | null>(null)

  if (!session) return null
  const { mfa } = session
  const onEnrolled = (r: EnrolledResult) => {
    if (r.recovery_codes) setNewCodes(r.recovery_codes)
  }
  const confirm = (password: string) => {
    if (!confirming) return
    if (confirming.kind === 'recovery') {
      regenerate.mutate(password, {
        onSuccess: (r) => {
          setNewCodes(r.recovery_codes)
          setConfirming(null)
        },
      })
    } else {
      remove.mutate(
        { password, passkeyId: confirming.kind === 'passkey' ? confirming.id : undefined },
        { onSuccess: () => setConfirming(null) },
      )
    }
  }
  const confirmBox = (label: string) => (
    <PasswordConfirm
      label={label}
      pending={remove.isPending || regenerate.isPending}
      error={confirming?.kind === 'recovery' ? regenerate.error : remove.error}
      onConfirm={confirm}
      onCancel={() => {
        setConfirming(null)
        remove.reset()
        regenerate.reset()
      }}
    />
  )

  return (
    <div className="max-w-2xl space-y-4">
      <h1 className="text-xl font-semibold tracking-tight">Account security</h1>
      {newCodes && (
        <Card>
          <CardTitle className="mb-3">New recovery codes</CardTitle>
          <RecoveryCodes codes={newCodes} onDone={() => setNewCodes(null)} />
        </Card>
      )}

      <Card className="space-y-3">
        <div className="flex items-center justify-between">
          <CardTitle>Authenticator app</CardTitle>
          <Badge>{mfa.totp ? 'On' : 'Off'}</Badge>
        </div>
        {mfa.totp ? (
          <>
            <CardDescription>Codes from your authenticator app are accepted at sign-in.</CardDescription>
            {confirming?.kind === 'totp' ? (
              confirmBox('Remove authenticator app')
            ) : (
              <Button variant="danger" onClick={() => setConfirming({ kind: 'totp' })}>
                Remove
              </Button>
            )}
          </>
        ) : (
          <TotpEnroll onEnrolled={onEnrolled} />
        )}
      </Card>

      <Card className="space-y-3">
        <CardTitle>Passkeys</CardTitle>
        <ul className="divide-y divide-border">
          {(passkeys.data ?? []).map((p) => (
            <li key={p.id} className="py-2">
              <div className="flex items-center justify-between gap-3 text-sm">
                <div>
                  <div className="font-medium">{p.name}</div>
                  <div className="text-xs text-muted-foreground">
                    Added {new Date(p.created_at).toLocaleDateString()}
                    {p.last_used_at && ` · last used ${new Date(p.last_used_at).toLocaleDateString()}`}
                  </div>
                </div>
                {!(confirming?.kind === 'passkey' && confirming.id === p.id) && (
                  <Button variant="danger" onClick={() => setConfirming({ kind: 'passkey', id: p.id })}>
                    Remove
                  </Button>
                )}
              </div>
              {confirming?.kind === 'passkey' && confirming.id === p.id && confirmBox('Remove passkey')}
            </li>
          ))}
        </ul>
        <PasskeyEnroll onEnrolled={onEnrolled} />
      </Card>

      <Card className="space-y-3">
        <div className="flex items-center justify-between">
          <CardTitle>Recovery codes</CardTitle>
          <Badge>{mfa.recovery_remaining} left</Badge>
        </div>
        <CardDescription>Single-use codes for when you can't use your authenticator or passkey.</CardDescription>
        {confirming?.kind === 'recovery' ? (
          confirmBox('Generate new codes')
        ) : (
          <Button
            variant="secondary"
            disabled={!mfa.totp && mfa.passkeys === 0}
            onClick={() => setConfirming({ kind: 'recovery' })}
          >
            Generate new codes
          </Button>
        )}
      </Card>
      <PasswordChangeCard />
      <MySessionsCard />
      <MyActivityCard />
    </div>
  )
}
