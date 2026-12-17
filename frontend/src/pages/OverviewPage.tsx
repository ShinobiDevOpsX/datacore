import { HealthCard } from '@/features/health/HealthCard'

export function OverviewPage() {
  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Overview</h1>
        <p className="text-sm text-muted-foreground">
          Environment health and activity appear here as modules come online.
        </p>
      </div>
      <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
        <HealthCard />
      </div>
    </div>
  )
}
