import { UserPlus } from 'lucide-react'
import { type FormEvent, useState } from 'react'
import { Link } from 'react-router'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { useEmployees, useInvite, useRoles } from '@/features/employees/api'
import { errorText } from '@/features/employees/errors'
import { LinkNotice, StatusBadge } from '@/features/employees/shared'
import { useSession } from '@/features/auth/useSession'

function InviteForm() {
  const invite = useInvite()
  const roles = useRoles()
  const { data: session } = useSession()
  const canGrant = session?.permissions.includes('access.grant') ?? false
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [role, setRole] = useState('viewer')

  function onSubmit(e: FormEvent) {
    e.preventDefault()
    invite.mutate(
      { email, display_name: name, role: canGrant && role ? role : null },
      {
        onSuccess: () => {
          setEmail('')
          setName('')
        },
      },
    )
  }

  return (
    <Card className="space-y-3">
      <CardTitle>Invite an employee</CardTitle>
      <form onSubmit={onSubmit} className="grid gap-3 sm:grid-cols-[1fr_1fr_auto_auto] sm:items-end">
        <Field id="inv-email" label="Email">
          <Input id="inv-email" type="email" value={email} onChange={(e) => setEmail(e.target.value)} />
        </Field>
        <Field id="inv-name" label="Name">
          <Input id="inv-name" value={name} onChange={(e) => setName(e.target.value)} />
        </Field>
        {canGrant && (
          <Field id="inv-role" label="Role">
            <select
              id="inv-role"
              value={role}
              onChange={(e) => setRole(e.target.value)}
              className="block w-full rounded-md border border-border bg-background px-3 py-2 text-sm"
            >
              <option value="">No role</option>
              {(roles.data ?? []).filter((r) => !r.archived).map((r) => (
                <option key={r.key} value={r.key}>
                  {r.name}
                </option>
              ))}
            </select>
          </Field>
        )}
        <Button type="submit" disabled={!email || !name || invite.isPending}>
          <UserPlus className="size-4" aria-hidden />
          Invite
        </Button>
      </form>
      {invite.isError && <ErrorText>{errorText(invite.error)}</ErrorText>}
      {invite.data && <LinkNotice result={invite.data} what="invitation" />}
    </Card>
  )
}

export function EmployeesPage() {
  const employees = useEmployees()
  const { data: session } = useSession()

  return (
    <div className="max-w-5xl space-y-4">
      <h1 className="text-xl font-semibold tracking-tight">Employees & Access</h1>
      {session?.permissions.includes('employee.invite') && <InviteForm />}
      <Card className="overflow-x-auto p-0">
        {employees.isError ? (
          <p className="p-5">
            <ErrorText>{errorText(employees.error)}</ErrorText>
          </p>
        ) : (
          <table className="w-full text-sm">
            <thead className="border-b border-border text-left text-xs uppercase text-muted-foreground">
              <tr>
                <th className="px-4 py-2 font-medium">Name</th>
                <th className="px-4 py-2 font-medium">Status</th>
                <th className="px-4 py-2 font-medium">Roles</th>
                <th className="px-4 py-2 font-medium">MFA</th>
                <th className="px-4 py-2 font-medium">Last sign-in</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              {(employees.data ?? []).map((e) => (
                <tr key={e.id} className="hover:bg-muted/50">
                  <td className="px-4 py-2">
                    <Link to={`/employees/${e.id}`} className="font-medium hover:underline">
                      {e.display_name}
                    </Link>
                    <div className="text-xs text-muted-foreground">{e.email}</div>
                  </td>
                  <td className="px-4 py-2">
                    <StatusBadge status={e.status} locked={e.locked} />
                  </td>
                  <td className="px-4 py-2">{e.roles.join(', ') || '—'}</td>
                  <td className="px-4 py-2">{e.mfa_enabled ? 'On' : 'Off'}</td>
                  <td className="px-4 py-2 text-muted-foreground">
                    {e.last_login_at ? new Date(e.last_login_at).toLocaleString() : 'Never'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </div>
  )
}
