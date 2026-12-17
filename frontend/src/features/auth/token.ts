import { useState } from 'react'

/** Reads `#token=…` once and removes it from the address bar and history. The token is in
 * the fragment so it's never sent to servers or leaked via the Referer header. */
export function useFragmentToken(): string | null {
  const [token] = useState(() => {
    const raw = new URLSearchParams(window.location.hash.slice(1)).get('token')
    if (raw) window.history.replaceState(null, '', window.location.pathname)
    return raw
  })
  return token
}
