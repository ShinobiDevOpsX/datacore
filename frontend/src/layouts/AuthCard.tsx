import { Database } from 'lucide-react'
import type { ReactNode } from 'react'
import { Card, CardTitle } from '@/components/ui/card'

/** Centered card used by the sign-in steps (outside the app shell). */
export function AuthCard({ title, children, wide }: { title: string; children: ReactNode; wide?: boolean }) {
  return (
    <div className="flex min-h-screen items-center justify-center bg-background p-4">
      <Card className={wide ? 'w-full max-w-lg' : 'w-full max-w-sm'}>
        <div className="mb-5 space-y-2">
          <div className="flex items-center gap-2 font-semibold">
            <Database className="size-5 text-accent" aria-hidden />
            DataCore
          </div>
          <CardTitle className="text-lg">{title}</CardTitle>
        </div>
        {children}
      </Card>
    </div>
  )
}
