import { useState } from 'react'
import { Tabs } from '@/components/ui/tabs'
import { EndpointsTab } from '@/features/monitoring/Endpoints'
import { JobsTab } from '@/features/monitoring/Jobs'
import { ServicesTab } from '@/features/monitoring/Services'

type Tab = 'endpoints' | 'jobs' | 'services'

export function MonitoringPage() {
  const [tab, setTab] = useState<Tab>('endpoints')
  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold tracking-tight">Monitoring</h1>
        <p className="text-sm text-muted-foreground">Health and key figures for the endpoints you can monitor, background jobs, and which services use which databases.</p>
      </div>
      <Tabs
        tabs={[
          ['endpoints', 'Endpoints'],
          ['jobs', 'Background jobs'],
          ['services', 'Services'],
        ]}
        value={tab}
        onChange={setTab}
      />
      {tab === 'endpoints' && <EndpointsTab />}
      {tab === 'jobs' && <JobsTab />}
      {tab === 'services' && <ServicesTab />}
    </div>
  )
}
