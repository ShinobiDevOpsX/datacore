import { Card, CardDescription, CardTitle } from '@/components/ui/card'
import type { NavItem } from '@/config/navigation'

export function PlannedModulePage({ item }: { item: NavItem }) {
  return (
    <div className="space-y-6">
      <h1 className="text-xl font-semibold tracking-tight">{item.label}</h1>
      <Card>
        <CardTitle>Not available yet</CardTitle>
        <CardDescription className="mt-1">
          This module is planned for Phase {item.phase} of the roadmap.
        </CardDescription>
      </Card>
    </div>
  )
}
