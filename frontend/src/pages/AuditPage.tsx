import { useState } from 'react'
import { useSearchParams } from 'react-router'
import { Tabs } from '@/components/ui/tabs'
import { ApprovalsTab } from '@/features/audit/Approvals'
import { PoliciesTab } from '@/features/audit/Policies'
import { TrailTab } from '@/features/audit/Trail'
import { useSession } from '@/features/auth/useSession'

type Tab = 'approvals' | 'trail' | 'policies'

export function AuditPage() {
  const [params] = useSearchParams()
  const request = params.get('request')
  const [tab, setTab] = useState<Tab>('approvals')
  const { data: session } = useSession()
  const canRead = session?.permissions.includes('audit.read') ?? false
  const tabs: [Tab, string][] = [['approvals', 'Approvals'], ...(canRead ? [['trail', 'Audit trail'] as [Tab, string]] : []), ['policies', 'Policies']]
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Audit & Approvals</h1>
        <p className="text-sm text-muted-foreground">
          Approval requests for sensitive operations, the policies that decide which need approval, and the full audit trail.
        </p>
      </div>
      <Tabs tabs={tabs} value={tab} onChange={setTab} />
      {tab === 'approvals' && <ApprovalsTab initial={request} />}
      {tab === 'trail' && canRead && <TrailTab />}
      {tab === 'policies' && <PoliciesTab />}
    </div>
  )
}
