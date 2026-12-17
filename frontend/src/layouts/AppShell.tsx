import { Database, LogOut, PanelLeft, ShieldCheck } from 'lucide-react'
import { NavLink, Outlet, useNavigate } from 'react-router'
import { isDelivered, NAV_ITEMS } from '@/config/navigation'
import { ApprovalPrompt } from '@/features/audit/ApprovalPrompt'
import { useLogout, useSession } from '@/features/auth/useSession'
import { cn } from '@/lib/utils'
import { useUiStore } from '@/stores/ui'

export function AppShell() {
  const { sidebarCollapsed, toggleSidebar } = useUiStore()
  const { data: session } = useSession()
  const logout = useLogout()
  const navigate = useNavigate()

  return (
    <div className="flex min-h-screen">
      <aside
        className={cn(
          'flex shrink-0 flex-col border-r border-border bg-card transition-[width]',
          sidebarCollapsed ? 'w-14' : 'w-60',
        )}
      >
        <div className="flex h-14 items-center gap-2 border-b border-border px-4 font-semibold">
          <Database className="size-5 shrink-0" aria-hidden />
          {!sidebarCollapsed && <span>DataCore</span>}
        </div>
        <nav aria-label="Main" className="flex-1 space-y-0.5 overflow-y-auto p-2">
          {NAV_ITEMS.filter((i) => !i.permission || session?.permissions.includes(i.permission)).map((item) => {
            const { path, label, icon: Icon, phase } = item
            return (
            <NavLink
              key={path}
              to={path}
              end={path === '/'}
              title={sidebarCollapsed ? label : undefined}
              className={({ isActive }) =>
                cn(
                  'flex items-center gap-3 rounded-md px-2.5 py-2 text-sm',
                  isActive ? 'bg-muted font-medium' : 'text-muted-foreground hover:bg-muted',
                )
              }
            >
              <Icon className="size-4 shrink-0" aria-hidden />
              {!sidebarCollapsed && (
                <>
                  <span className="flex-1 truncate">{label}</span>
                  {!isDelivered(item) && <span className="text-[10px] uppercase">P{phase}</span>}
                </>
              )}
            </NavLink>
            )
          })}
        </nav>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 items-center gap-3 border-b border-border bg-card px-4">
          <button
            type="button"
            onClick={toggleSidebar}
            aria-label="Toggle sidebar"
            className="rounded-md p-1.5 hover:bg-muted"
          >
            <PanelLeft className="size-4" aria-hidden />
          </button>
          <span className="flex-1 text-sm text-muted-foreground">
            Database operations control plane
          </span>
          {session && (
            <span className="text-sm" title={session.employee.email}>
              {session.employee.display_name}
            </span>
          )}
          <NavLink
            to="/account/security"
            className="flex items-center gap-1.5 rounded-md px-2 py-1.5 text-sm hover:bg-muted"
          >
            <ShieldCheck className="size-4" aria-hidden />
            Security
          </NavLink>
          <button
            type="button"
            onClick={() => logout.mutate(undefined, { onSettled: () => navigate('/login') })}
            disabled={logout.isPending}
            className="flex items-center gap-1.5 rounded-md px-2 py-1.5 text-sm hover:bg-muted"
          >
            <LogOut className="size-4" aria-hidden />
            Sign out
          </button>
        </header>
        <main className="flex-1 p-6">
          <Outlet />
          <ApprovalPrompt />
        </main>
      </div>
    </div>
  )
}
