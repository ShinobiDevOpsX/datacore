import { useInfiniteQuery, useQuery } from '@tanstack/react-query'
import { apiGet } from '@/services/api'
import type { Row } from '@/features/postgres/api'

export interface RedisEndpoint {
  id: string
  name: string
  host: string
  port: number
  role: string
  engine_version: string | null
  health_status: 'unknown' | 'healthy' | 'unhealthy'
  effective_status: 'active' | 'disabled' | 'archived'
  cluster_id: string
  cluster_name: string
  environment_id: string
  environment_name: string
  is_production: boolean
  permissions: string[]
  has_manage_login: boolean
  changes_blocked: string | null
}

/** A Redis key or value: text, or `{hex}` when it isn't UTF-8. */
export type RedisText = string | { hex: string }

export interface RedisRows {
  rows: Row[]
  truncated?: boolean
  server_version: string
}
export interface RedisOneRow {
  row: Row | null
  server_version: string
}
export interface KeyPage {
  rows: Row[]
  cursor: string
  done: boolean
}
export interface ValuePage {
  type: string
  cut: boolean
  value?: RedisText
  length?: number
  rows?: Row[]
  cursor?: string
  start?: number
  after?: string
  done?: boolean
  groups?: Row[] | null
}

export type RedisParams = Partial<
  Record<'db' | 'match' | 'type' | 'cursor' | 'key' | 'key_hex' | 'start' | 'after', string>
>

export const isHex = (v: unknown): v is { hex: string } =>
  typeof v === 'object' && v !== null && 'hex' in v && typeof (v as { hex: unknown }).hex === 'string'

/** Text for display; binary shown as `0x…`. */
export const redisText = (v: unknown): string =>
  isHex(v) ? `0x${v.hex}` : typeof v === 'string' ? v : v === null || v === undefined ? '' : JSON.stringify(v)

/** The request parameter naming a key. */
export const keyParam = (k: unknown): RedisParams => (isHex(k) ? { key_hex: k.hex } : { key: String(k) })

const url = (endpointId: string, op: string, params: RedisParams) => {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v) q.set(k, v)
  const qs = q.toString()
  return `/endpoints/${endpointId}/redis/${op}${qs ? `?${qs}` : ''}`
}

export const useRedisEndpoints = () =>
  useQuery({ queryKey: ['redis', 'endpoints'], queryFn: () => apiGet<RedisEndpoint[]>('/redis/endpoints') })

/** One bounded read, run by a worker against the endpoint. */
export function useRedis<T = RedisRows>(
  endpointId: string | undefined,
  op: string,
  params: RedisParams = {},
  opts: { enabled?: boolean; refetchInterval?: number | false } = {},
) {
  return useQuery({
    queryKey: ['redis', endpointId, op, params],
    queryFn: () => apiGet<T>(url(endpointId ?? '', op, params)),
    enabled: Boolean(endpointId) && (opts.enabled ?? true),
    refetchInterval: opts.refetchInterval,
    retry: false,
    staleTime: 15_000,
  })
}

/** Keys a SCAN page at a time; `fetchNextPage` follows the cursor. */
export function useRedisKeys(endpointId: string, params: RedisParams, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: ['redis', endpointId, 'keys', params],
    queryFn: ({ pageParam }) => apiGet<KeyPage>(url(endpointId, 'keys', { ...params, cursor: pageParam })),
    initialPageParam: '0',
    getNextPageParam: (last) => (last.done ? undefined : last.cursor),
    enabled,
    retry: false,
    staleTime: 15_000,
  })
}

/** A key's contents, a page at a time (cursor, index or stream ID, by type). */
export function useRedisValue(endpointId: string, params: RedisParams, enabled: boolean) {
  return useInfiniteQuery({
    queryKey: ['redis', endpointId, 'value', params],
    queryFn: ({ pageParam }) => apiGet<ValuePage>(url(endpointId, 'value', { ...params, ...pageParam })),
    initialPageParam: {} as RedisParams,
    getNextPageParam: (last): RedisParams | undefined => {
      if (last.done !== false) return undefined
      if (last.cursor !== undefined) return { cursor: last.cursor }
      if (last.start !== undefined) return { start: String(last.start + 500) }
      if (last.after) return { after: last.after }
      return undefined
    },
    enabled,
    retry: false,
    staleTime: 15_000,
  })
}
