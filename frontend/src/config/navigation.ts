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
}

/** Highest roadmap phase whose modules are built. */
export const DELIVERED_PHASE = 16

export const isDelivered = (item: NavItem) => item.phase <= DELIVERED_PHASE

export const NAV_ITEMS: NavItem[] = [
  { path: '/', label: 'Overview', icon: LayoutDashboard, phase: 1 },
  { path: '/employees', label: 'Employees & Access', icon: Users, phase: 2, permission: 'employee.read' },
  { path: '/roles', label: 'Roles', icon: KeyRound, phase: 16, permission: 'employee.read' },
  { path: '/environments', label: 'Environments', icon: Server, phase: 3 },
  { path: '/postgresql', label: 'PostgreSQL', icon: Database, phase: 4 },
  { path: '/clickhouse', label: 'ClickHouse', icon: Database, phase: 5 },
  { path: '/redis', label: 'Redis', icon: Zap, phase: 6 },
  { path: '/kafka', label: 'Kafka / Redpanda', icon: Radio, phase: 7 },
  { path: '/sql', label: 'SQL Workspace', icon: SquareTerminal, phase: 8 },
  { path: '/transfers', label: 'Data Transfers', icon: ArrowLeftRight, phase: 9 },
  { path: '/migrations', label: 'Schema Migrations', icon: GitBranch, phase: 10 },
  { path: '/retention', label: 'Retention', icon: FileClock, phase: 11 },
  { path: '/monitoring', label: 'Monitoring', icon: Activity, phase: 12 },
  { path: '/audit', label: 'Audit & Approvals', icon: ShieldCheck, phase: 13 },
  { path: '/settings', label: 'Settings', icon: Settings, phase: 16, permission: 'settings.read' },
]
