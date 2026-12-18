import { Database, LogOut, Monitor, Moon, PanelLeft, Search, ShieldCheck, Sun } from 'lucide-react'
import { NavLink, Outlet, useNavigate } from 'react-router'
import { isDelivered, NAV_GROUPS, NAV_ITEMS } from '@/config/navigation'
import { ApprovalPrompt } from '@/features/audit/ApprovalPrompt'
import { useLogout, useSession } from '@/features/auth/useSession'
import { CommandPalette } from '@/layouts/CommandPalette'
import { useCommandPalette } from '@/layouts/useCommandPalette'
import { cn } from '@/lib/utils'
import { type ThemeChoice, useThemeStore } from '@/stores/theme'
import { useUiStore } from '@/stores/ui'

const THEMES: { id: ThemeChoice; label: string; icon: typeof Sun }[] = [
  { id: 'dark', label: 'Dark theme', icon: Moon },
  { id: 'light', label: 'Light theme', icon: Sun },
  { id: 'system', label: 'Use the system theme', icon: Monitor },
]

function ThemeSwitch() {
  const { choice, setChoice } = useThemeStore()
  return (
    <div role="radiogroup" aria-label="Theme" className="flex items-center rounded-md border border-border p-0.5">
      {THEMES.map(({ id, label, icon: Icon }) => (
        <button
          key={id}
          type="button"
          role="radio"
          aria-checked={choice === id}
          aria-label={label}
          title={label}
          onClick={() => setChoice(id)}
          className={cn(
            'rounded p-1 transition-colors',
            choice === id ? 'bg-muted text-foreground' : 'text-muted-foreground hover:text-foreground',
          )}
        >
          <Icon className="size-3.5" aria-hidden />
        </button>
      ))}
    </div>
  )
}

export function AppShell() {
  const { sidebarCollapsed, toggleSidebar } = useUiStore()
  const { data: session } = useSession()
  const logout = useLogout()
  const navigate = useNavigate()
  const { open, setOpen } = useCommandPalette()
  const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
  const items = NAV_ITEMS.filter((i) => !i.permission || session?.permissions.includes(i.permission))

  return (
    <div className="flex min-h-screen">
      <aside
        className={cn(
          'sticky top-0 flex h-screen shrink-0 flex-col border-r border-border bg-sidebar transition-[width]',
          sidebarCollapsed ? 'w-14' : 'w-60',
        )}
      >
        <div className="flex h-14 items-center gap-2 px-4 font-semibold">
          <Database className="size-5 shrink-0 text-accent" aria-hidden />
          {!sidebarCollapsed && <span>DataCore</span>}
        </div>
        <nav aria-label="Main" className="flex-1 overflow-y-auto px-2 pb-3">
          {NAV_GROUPS.map((group) => {
            const groupItems = items.filter((i) => i.group === group.id)
            if (groupItems.length === 0) return null
            return (
              <div key={group.id} className="mb-2">
                {group.label &&
                  (sidebarCollapsed ? (
                    <div className="mx-2 my-2 border-t border-border" aria-hidden />
                  ) : (
                    <div className="px-2.5 pt-3 pb-1 text-[11px] font-medium tracking-wide text-muted-foreground/80 uppercase">
                      {group.label}
                    </div>
                  ))}
                <div className="space-y-0.5">
                  {groupItems.map((item) => {
                    const { path, label, icon: Icon, phase } = item
                    return (
                      <NavLink
                        key={path}
                        to={path}
                        end={path === '/'}
                        title={sidebarCollapsed ? label : undefined}
                        className={({ isActive }) =>
                          cn(
                            'flex items-center gap-3 rounded-md px-2.5 py-1.5 text-sm transition-colors',
                            isActive
                              ? 'bg-muted font-medium text-foreground'
                              : 'text-muted-foreground hover:bg-muted/60 hover:text-foreground',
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
                </div>
              </div>
            )
          })}
        </nav>
      </aside>
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-14 items-center gap-3 border-b border-border bg-background/80 px-4 backdrop-blur">
          <button
            type="button"
            onClick={toggleSidebar}
            aria-label="Toggle sidebar"
            className="rounded-md p-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <PanelLeft className="size-4" aria-hidden />
          </button>
          <button
            type="button"
            onClick={() => setOpen(true)}
            aria-label="Jump to a page or endpoint"
            className="flex min-w-0 items-center gap-2 rounded-md border border-border bg-card px-2.5 py-1.5 text-sm text-muted-foreground hover:text-foreground sm:w-full sm:max-w-xs"
          >
            <Search className="size-4 shrink-0" aria-hidden />
            <span className="hidden flex-1 truncate text-left sm:inline">Jump to…</span>
            <kbd className="hidden rounded border border-border px-1.5 text-[10px] whitespace-nowrap sm:inline">
              {isMac ? '⌘K' : 'Ctrl K'}
            </kbd>
          </button>
          <span className="flex-1" />
          <ThemeSwitch />
          {session && (
            <span className="hidden text-sm text-muted-foreground md:inline" title={session.employee.email}>
              {session.employee.display_name}
            </span>
          )}
          <NavLink
            to="/account/security"
            aria-label="Account security"
            className="flex items-center gap-1.5 rounded-md px-2 py-1.5 text-sm text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <ShieldCheck className="size-4" aria-hidden />
            <span className="hidden lg:inline">Security</span>
          </NavLink>
          <button
            type="button"
            onClick={() => logout.mutate(undefined, { onSettled: () => navigate('/login') })}
            disabled={logout.isPending}
            aria-label="Sign out"
            className="flex items-center gap-1.5 rounded-md px-2 py-1.5 text-sm text-muted-foreground hover:bg-muted hover:text-foreground"
          >
            <LogOut className="size-4" aria-hidden />
            <span className="hidden lg:inline">Sign out</span>
          </button>
        </header>
        <main className="mx-auto w-full max-w-[1400px] flex-1 p-6">
          <Outlet />
          <ApprovalPrompt />
        </main>
      </div>
      {open && <CommandPalette onClose={() => setOpen(false)} />}
    </div>
  )
}
