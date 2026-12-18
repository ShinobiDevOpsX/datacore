import type { SecretScope } from '@/types/environments'

export const emptyScope = (): SecretScope => ({ project: '', environment: '', path: '/' })
export const scopeFilled = (s: SecretScope) => Boolean(s.project.trim() && s.environment.trim())
export const scopeLabel = (s: SecretScope) => `${s.project} / ${s.environment} ${s.path}`
