export interface SessionEmployee {
  id: string
  email: string
  display_name: string
}

export type MfaState = 'complete' | 'verify' | 'enroll'

export interface MfaInfo {
  state: MfaState
  required: boolean
  totp: boolean
  passkeys: number
  recovery_remaining: number
}

export interface SessionInfo {
  employee: SessionEmployee
  csrf_token: string
  mfa: MfaInfo
  /** Org-level permissions; UI visibility only, the server checks every request. */
  permissions: string[]
}

export interface EnrolledResult {
  session: SessionInfo
  recovery_codes: string[] | null
}

export interface TotpSetup {
  secret: string
  uri: string
  qr_svg_data_uri: string
}

export interface Passkey {
  id: string
  name: string
  created_at: string
  last_used_at: string | null
}
