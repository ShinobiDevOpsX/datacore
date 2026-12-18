import { Dashboard } from '@/features/overview/Dashboard'
import { HealthCard } from '@/features/health/HealthCard'

export function OverviewPage() {
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Overview</h1>
        <p className="text-sm text-muted-foreground">
          Health, open work and recent changes across the environments you can see. Monitoring has the details.
        </p>
      </div>
      <Dashboard />
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <HealthCard />
      </div>
    </div>
  )
}
