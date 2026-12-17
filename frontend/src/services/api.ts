/** Thin fetch wrapper. Same-origin only; the browser never holds database credentials. */

export class ApiError extends Error {
  readonly status: number
  readonly code: string
  readonly requestId: string | null

  constructor(status: number, code: string, message: string, requestId: string | null) {
    super(message)
    this.status = status
    this.code = code
    this.requestId = requestId
  }
}

interface ErrorBody {
  error?: { code?: string; message?: string; request_id?: string }
}

// CSRF token for the current session. Kept in memory only, never in storage.
let csrfToken: string | null = null

export function setCsrfToken(token: string | null): void {
  csrfToken = token
}

async function request<T>(
  method: string,
  path: string,
  init?: { allowStatus?: number[]; json?: unknown },
): Promise<T> {
  const headers: Record<string, string> = { accept: 'application/json' }
  if (init?.json !== undefined) headers['content-type'] = 'application/json'
  if (method !== 'GET' && csrfToken) headers['x-csrf-token'] = csrfToken
  const res = await fetch(`/api${path}`, {
    method,
    credentials: 'same-origin',
    headers,
    body: init?.json === undefined ? undefined : JSON.stringify(init.json),
  })
  const body: unknown = res.status === 204 ? null : await res.json().catch(() => null)
  if (!res.ok && !init?.allowStatus?.includes(res.status)) {
    const err = (body as ErrorBody | null)?.error
    throw new ApiError(
      res.status,
      err?.code ?? 'http_error',
      err?.message ?? 'Request failed.',
      err?.request_id ?? res.headers.get('x-request-id'),
    )
  }
  return body as T
}

export function apiGet<T>(path: string, init?: { allowStatus?: number[] }): Promise<T> {
  return request<T>('GET', path, init)
}

export function apiPost<T>(path: string, json?: unknown): Promise<T> {
  return request<T>('POST', path, { json })
}

export function apiRequest<T>(method: 'PATCH' | 'PUT' | 'DELETE', path: string, json?: unknown): Promise<T> {
  return request<T>(method, path, { json })
}
