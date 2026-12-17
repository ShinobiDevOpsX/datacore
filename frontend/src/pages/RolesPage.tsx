import { Plus } from 'lucide-react'
import { type FormEvent, useMemo, useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { useSession } from '@/features/auth/useSession'
import {
  useArchiveRole,
  useCreateRole,
  useDeleteRole,
  usePermissions,
  useRoles,
  useUpdateRole,
} from '@/features/employees/api'
import { errorText } from '@/features/employees/errors'
import type { PermissionDef, Role, RoleInput } from '@/types/employees'

const EMPTY: RoleInput = { name: '', description: '', permissions: [], mfa_required: true }

function groupOf(key: string): string {
  return key.split('.')[0] ?? key
}

/** Permission checkboxes, grouped by area. Ones you don't hold yourself can't be added. */
function PermissionPicker({
  all,
  held,
  value,
  onChange,
}: {
  all: PermissionDef[]
  held: Set<string>
  value: string[]
  onChange: (v: string[]) => void
}) {
  const groups = useMemo(() => {
    const out = new Map<string, PermissionDef[]>()
    for (const p of all) out.set(groupOf(p.key), [...(out.get(groupOf(p.key)) ?? []), p])
    return [...out.entries()]
  }, [all])
  const chosen = new Set(value)
  function toggle(key: string) {
    const next = new Set(chosen)
    if (next.has(key)) next.delete(key)
    else next.add(key)
    onChange([...next].sort())
  }
  return (
    <div className="max-h-96 space-y-3 overflow-y-auto rounded-md border border-border p-3">
      {groups.map(([group, perms]) => (
        <fieldset key={group}>
          <legend className="mb-1 text-xs font-semibold uppercase tracking-wide text-muted-foreground">{group}</legend>
          <div className="grid gap-1 sm:grid-cols-2">
            {perms.map((p) => {
              const locked = !held.has(p.key) && !chosen.has(p.key)
              return (
                <label
                  key={p.key}
                  className={`flex gap-2 rounded px-1 py-0.5 text-sm ${locked ? 'opacity-50' : 'hover:bg-muted'}`}
                  title={locked ? "You don't hold this permission yourself" : p.description}
                >
                  <input
                    type="checkbox"
                    className="mt-1"
                    checked={chosen.has(p.key)}
                    disabled={locked}
                    onChange={() => toggle(p.key)}
                  />
                  <span>
                    <code className="text-xs">{p.key}</code>
                    <span className="block text-xs text-muted-foreground">{p.description}</span>
                  </span>
                </label>
              )
            })}
          </div>
        </fieldset>
      ))}
    </div>
  )
}

function RoleForm({
  initial,
  submitLabel,
  pending,
  error,
  onSubmit,
  onCancel,
}: {
  initial: RoleInput
  submitLabel: string
  pending: boolean
  error: unknown
  onSubmit: (v: RoleInput) => void
  onCancel: () => void
}) {
  const perms = usePermissions()
  const { data: session } = useSession()
  const held = useMemo(() => new Set(session?.permissions ?? []), [session])
  const [v, setV] = useState(initial)
  const id = initial.name ? 'edit' : 'new'

  function submit(e: FormEvent) {
    e.preventDefault()
    onSubmit(v)
  }

  return (
    <form onSubmit={submit} className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <Field id={`${id}-name`} label="Name">
          <Input id={`${id}-name`} value={v.name} maxLength={100} onChange={(e) => setV({ ...v, name: e.target.value })} />
        </Field>
        <Field id={`${id}-desc`} label="Description">
          <Input
            id={`${id}-desc`}
            value={v.description}
            maxLength={500}
            onChange={(e) => setV({ ...v, description: e.target.value })}
          />
        </Field>
      </div>
      <label className="flex items-center gap-2 text-sm">
        <input type="checkbox" checked={v.mfa_required} onChange={(e) => setV({ ...v, mfa_required: e.target.checked })} />
        Require two-factor sign-in for anyone with this role
      </label>
      <div>
        <p className="mb-1 text-sm font-medium">Permissions ({v.permissions.length})</p>
        <PermissionPicker
          all={perms.data ?? []}
          held={held}
          value={v.permissions}
          onChange={(permissions) => setV({ ...v, permissions })}
        />
      </div>
      {error ? <ErrorText>{errorText(error)}</ErrorText> : null}
      <div className="flex gap-2">
        <Button type="submit" disabled={pending || !v.name.trim() || v.permissions.length === 0}>
          {submitLabel}
        </Button>
        <Button type="button" variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  )
}

function RoleCard({ role, canManage }: { role: Role; canManage: boolean }) {
  const [editing, setEditing] = useState(false)
  const update = useUpdateRole()
  const archive = useArchiveRole()
  const remove = useDeleteRole()
  const error = archive.error ?? remove.error

  if (editing) {
    return (
      <Card className="space-y-3">
        <CardTitle>Edit {role.name}</CardTitle>
        <CardDescription>
          Changes apply at once to the {role.holders} {role.holders === 1 ? 'person' : 'people'} with this role.
        </CardDescription>
        <RoleForm
          initial={{
            name: role.name,
            description: role.description,
            permissions: role.permissions,
            mfa_required: role.mfa_required,
          }}
          submitLabel="Save role"
          pending={update.isPending}
          error={update.error}
          onSubmit={(v) => update.mutate({ id: role.id, ...v }, { onSuccess: () => setEditing(false) })}
          onCancel={() => {
            update.reset()
            setEditing(false)
          }}
        />
      </Card>
    )
  }

  return (
    <Card className={`space-y-2 ${role.archived ? 'opacity-70' : ''}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <CardTitle className="flex flex-wrap items-center gap-2">
            {role.name}
            <Badge variant="muted">{role.built_in ? 'Built-in' : 'Custom'}</Badge>
            {role.archived && <Badge variant="muted">Archived</Badge>}
            {role.mfa_required && <Badge variant="muted">Two-factor required</Badge>}
          </CardTitle>
          {role.description && <CardDescription>{role.description}</CardDescription>}
          <p className="mt-1 text-xs text-muted-foreground">
            {role.holders} {role.holders === 1 ? 'person has' : 'people have'} this role
          </p>
        </div>
        {canManage && !role.built_in && (
          <div className="flex flex-wrap gap-2">
            {!role.archived && (
              <Button variant="secondary" onClick={() => setEditing(true)}>
                Edit
              </Button>
            )}
            <Button
              variant="secondary"
              disabled={archive.isPending}
              onClick={() => archive.mutate({ id: role.id, archived: !role.archived })}
            >
              {role.archived ? 'Restore' : 'Archive'}
            </Button>
            {role.holders === 0 && (
              <Button
                variant="danger"
                disabled={remove.isPending}
                onClick={() => {
                  if (window.confirm(`Delete the role "${role.name}"? This can't be undone.`)) remove.mutate(role.id)
                }}
              >
                Delete
              </Button>
            )}
          </div>
        )}
      </div>
      <div className="flex flex-wrap gap-1">
        {role.permissions.map((p) => (
          <code key={p} className="rounded bg-muted px-1.5 py-0.5 text-xs">
            {p}
          </code>
        ))}
      </div>
      {error ? <ErrorText>{errorText(error)}</ErrorText> : null}
    </Card>
  )
}

export function RolesPage() {
  const roles = useRoles()
  const create = useCreateRole()
  const { data: session } = useSession()
  const canManage = session?.permissions.includes('role.manage') ?? false
  const [creating, setCreating] = useState(false)
  const [showArchived, setShowArchived] = useState(false)
  const list = (roles.data ?? []).filter((r) => showArchived || !r.archived)
  const archivedCount = (roles.data ?? []).filter((r) => r.archived).length

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight">Roles</h1>
          <p className="text-sm text-muted-foreground">
            A role is a named set of permissions you grant to people on their employee page. Built-in roles can't be
            changed. A custom role can only contain permissions you hold yourself, and you can't change a role you
            have.
          </p>
        </div>
        {canManage && !creating && (
          <Button onClick={() => setCreating(true)}>
            <Plus className="mr-1 inline h-4 w-4" />
            New role
          </Button>
        )}
      </div>

      {creating && (
        <Card className="space-y-3">
          <CardTitle>New role</CardTitle>
          <RoleForm
            initial={EMPTY}
            submitLabel="Create role"
            pending={create.isPending}
            error={create.error}
            onSubmit={(v) => create.mutate(v, { onSuccess: () => setCreating(false) })}
            onCancel={() => {
              create.reset()
              setCreating(false)
            }}
          />
        </Card>
      )}

      {roles.error ? <ErrorText>{errorText(roles.error)}</ErrorText> : null}
      {archivedCount > 0 && (
        <label className="flex items-center gap-2 text-sm text-muted-foreground">
          <input type="checkbox" checked={showArchived} onChange={(e) => setShowArchived(e.target.checked)} />
          Show {archivedCount} archived {archivedCount === 1 ? 'role' : 'roles'}
        </label>
      )}
      <div className="grid gap-3">
        {list.map((r) => (
          <RoleCard key={r.id} role={r} canManage={canManage} />
        ))}
      </div>
    </div>
  )
}
