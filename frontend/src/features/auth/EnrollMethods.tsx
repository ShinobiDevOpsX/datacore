import { KeyRound, Smartphone } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import type { EnrolledResult } from '@/types/auth'
import { mfaErrorMessage, usePasskeyRegister, useTotpConfirm, useTotpSetup } from './mfa'

export function TotpEnroll({ onEnrolled }: { onEnrolled: (r: EnrolledResult) => void }) {
  const setup = useTotpSetup()
  const confirm = useTotpConfirm()
  const [code, setCode] = useState('')

  if (!setup.data) {
    return (
      <div className="space-y-2">
        <Button variant="secondary" className="w-full" onClick={() => setup.mutate()} disabled={setup.isPending}>
          <Smartphone className="size-4" aria-hidden />
          Set up an authenticator app
        </Button>
        {setup.isError && <ErrorText>{mfaErrorMessage(setup.error)}</ErrorText>}
      </div>
    )
  }

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    confirm.mutate(code, { onSuccess: onEnrolled, onSettled: () => setCode('') })
  }

  return (
    <form onSubmit={onSubmit} className="space-y-4 rounded-md border border-border p-4">
      <p className="text-sm">Scan this code with your authenticator app, then enter the 6-digit code it shows.</p>
      <img src={setup.data.qr_svg_data_uri} alt="Authenticator setup QR code" className="mx-auto size-44" />
      <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer">Can't scan? Enter this key manually</summary>
        <code className="mt-1 block break-all font-mono">{setup.data.secret}</code>
      </details>
      <Field id="totp-confirm" label="6-digit code">
        <Input
          id="totp-confirm"
          inputMode="numeric"
          autoComplete="one-time-code"
          maxLength={6}
          value={code}
          onChange={(e) => setCode(e.target.value.replace(/\D/g, ''))}
        />
      </Field>
      {confirm.isError && <ErrorText>{mfaErrorMessage(confirm.error)}</ErrorText>}
      <Button type="submit" className="w-full" disabled={code.length !== 6 || confirm.isPending}>
        Verify and enable
      </Button>
    </form>
  )
}

export function PasskeyEnroll({ onEnrolled }: { onEnrolled: (r: EnrolledResult) => void }) {
  const register = usePasskeyRegister()
  const [name, setName] = useState('')
  const supported = typeof window !== 'undefined' && 'PublicKeyCredential' in window

  if (!supported) {
    return <p className="text-sm text-muted-foreground">This browser doesn't support passkeys.</p>
  }

  return (
    <div className="space-y-2">
      <Field id="passkey-name" label="Passkey name (optional)">
        <Input
          id="passkey-name"
          placeholder="e.g. Work laptop"
          maxLength={64}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </Field>
      <Button
        variant="secondary"
        className="w-full"
        disabled={register.isPending}
        onClick={() => register.mutate(name || 'Passkey', { onSuccess: onEnrolled })}
      >
        <KeyRound className="size-4" aria-hidden />
        {register.isPending ? 'Waiting for passkey…' : 'Add a passkey'}
      </Button>
      {register.isError && <ErrorText>{mfaErrorMessage(register.error)}</ErrorText>}
    </div>
  )
}
