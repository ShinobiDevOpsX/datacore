import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { createBrowserRouter, Navigate, RouterProvider } from 'react-router'
import { isDelivered, NAV_ITEMS } from '@/config/navigation'
import { RequireAuth } from '@/features/auth/RequireAuth'
import { AppShell } from '@/layouts/AppShell'
import { EmployeeDetailPage } from '@/pages/EmployeeDetailPage'
import { RolesPage } from '@/pages/RolesPage'
import { EmployeesPage } from '@/pages/EmployeesPage'
import { EnvironmentDetailPage } from '@/pages/EnvironmentDetailPage'
import { EnvironmentsPage } from '@/pages/EnvironmentsPage'
import { ClickHouseEndpointPage } from '@/pages/ClickHouseEndpointPage'
import { ClickHousePage } from '@/pages/ClickHousePage'
import { PostgresEndpointPage } from '@/pages/PostgresEndpointPage'
import { PostgresPage } from '@/pages/PostgresPage'
import { LoginPage } from '@/pages/LoginPage'
import { AcceptInvitePage, ForgotPasswordPage, ResetPasswordPage } from '@/pages/PasswordPages'
import { MfaSetupPage } from '@/pages/MfaSetupPage'
import { MfaVerifyPage } from '@/pages/MfaVerifyPage'
import { NotFoundPage } from '@/pages/NotFoundPage'
import { OverviewPage } from '@/pages/OverviewPage'
import { PlannedModulePage } from '@/pages/PlannedModulePage'
import { SecurityPage } from '@/pages/SecurityPage'
import { SettingsPage } from '@/pages/SettingsPage'
import { SetupPage } from '@/pages/SetupPage'
import { RedisPage } from '@/pages/RedisPage'
import { RedisEndpointPage } from '@/pages/RedisEndpointPage'
import { KafkaPage } from '@/pages/KafkaPage'
import { KafkaEndpointPage } from '@/pages/KafkaEndpointPage'
import { SqlWorkspacePage } from '@/pages/SqlWorkspacePage'
import { TransfersPage } from '@/pages/TransfersPage'
import { MigrationsPage } from '@/pages/MigrationsPage'
import { AuditPage } from '@/pages/AuditPage'
import { RetentionPage } from '@/pages/RetentionPage'
import { initTheme } from '@/stores/theme'
import './index.css'

initTheme()

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
})

const router = createBrowserRouter([
  { path: '/login', element: <LoginPage /> },
  { path: '/setup', element: <SetupPage /> },
  { path: '/login/verify', element: <MfaVerifyPage /> },
  { path: '/mfa/setup', element: <MfaSetupPage /> },
  { path: '/invite', element: <AcceptInvitePage /> },
  { path: '/reset-password', element: <ResetPasswordPage /> },
  { path: '/forgot-password', element: <ForgotPasswordPage /> },
  {
    element: <RequireAuth />,
    children: [
      {
        element: <AppShell />,
        children: [
          { index: true, element: <OverviewPage /> },
          { path: 'account/security', element: <SecurityPage /> },
          { path: 'employees', element: <EmployeesPage /> },
          { path: 'employees/:id', element: <EmployeeDetailPage /> },
          { path: 'roles', element: <RolesPage /> },
          { path: 'environments', element: <EnvironmentsPage /> },
          { path: 'environments/:id', element: <EnvironmentDetailPage /> },
          { path: 'postgresql', element: <PostgresPage /> },
          { path: 'postgresql/:id', element: <PostgresEndpointPage /> },
          { path: 'clickhouse', element: <ClickHousePage /> },
          { path: 'clickhouse/:id', element: <ClickHouseEndpointPage /> },
          { path: 'redis', element: <RedisPage /> },
          { path: 'redis/:id', element: <RedisEndpointPage /> },
          { path: 'kafka', element: <KafkaPage /> },
          { path: 'kafka/:id', element: <KafkaEndpointPage /> },
          { path: 'sql', element: <SqlWorkspacePage /> },
          { path: 'transfers', element: <TransfersPage /> },
          { path: 'migrations', element: <MigrationsPage /> },
          { path: 'retention', element: <RetentionPage /> },
          // The Monitoring page was folded into the Overview (Phase 21, D-149).
          { path: 'monitoring', element: <Navigate to="/" replace /> },
          { path: 'audit', element: <AuditPage /> },
          { path: 'settings', element: <SettingsPage /> },
          ...NAV_ITEMS.filter((i) => !isDelivered(i)).map((item) => ({
            path: item.path,
            element: <PlannedModulePage item={item} />,
          })),
          { path: '*', element: <NotFoundPage /> },
        ],
      },
    ],
  },
])

const root = document.getElementById('root')
if (!root) throw new Error('missing #root')

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
)
