import {
  Activity,
  ArrowLeftRight,
  Database,
  FileClock,
  GitBranch,
  LayoutDashboard,
  type LucideIcon,
  Radio,
  KeyRound,
  Server,
  Settings,
  ShieldCheck,
  SquareTerminal,
  Users,
  Zap,
} from 'lucide-react'

export interface NavItem {
  path: string
  label: string
  icon: LucideIcon
  /** Roadmap phase that delivers the module (SPEC §11). */
  phase: number
  /** Org-level permission needed to see the item. The server enforces it regardless. */
  permission?: string
  /** Sidebar section (D-129). */
  group: NavGroup
}

export type NavGroup = 'main' | 'engines' | 'operate' | 'admin'

export const NAV_GROUPS: { id: NavGroup; label: string | null }[] = [
  { id: 'main', label: null },
  { id: 'engines', label: 'Engines' },
  { id: 'operate', label: 'Operate' },
  { id: 'admin', label: 'Administration' },
]

/** Highest roadmap phase whose modules are built. */
export const DELIVERED_PHASE = 16

export const isDelivered = (item: NavItem) => item.phase <= DELIVERED_PHASE

export const NAV_ITEMS: NavItem[] = [
  { path: '/', label: 'Overview', icon: LayoutDashboard, phase: 1, group: 'main' },
  { path: '/employees', label: 'Employees & Access', icon: Users, phase: 2, permission: 'employee.read', group: 'admin' },
  { path: '/roles', label: 'Roles', icon: KeyRound, phase: 16, permission: 'employee.read', group: 'admin' },
  { path: '/environments', label: 'Environments', icon: Server, phase: 3, group: 'main' },
  { path: '/postgresql', label: 'PostgreSQL', icon: Database, phase: 4, group: 'engines' },
  { path: '/clickhouse', label: 'ClickHouse', icon: Database, phase: 5, group: 'engines' },
  { path: '/redis', label: 'Redis', icon: Zap, phase: 6, group: 'engines' },
  { path: '/kafka', label: 'Kafka / Redpanda', icon: Radio, phase: 7, group: 'engines' },
  { path: '/sql', label: 'SQL Workspace', icon: SquareTerminal, phase: 8, group: 'operate' },
  { path: '/transfers', label: 'Data Transfers', icon: ArrowLeftRight, phase: 9, group: 'operate' },
  { path: '/migrations', label: 'Schema Migrations', icon: GitBranch, phase: 10, group: 'operate' },
  { path: '/retention', label: 'Retention', icon: FileClock, phase: 11, group: 'operate' },
  { path: '/monitoring', label: 'Monitoring', icon: Activity, phase: 12, group: 'operate' },
  { path: '/audit', label: 'Audit & Approvals', icon: ShieldCheck, phase: 13, group: 'operate' },
  { path: '/settings', label: 'Settings', icon: Settings, phase: 16, permission: 'settings.read', group: 'admin' },
]
