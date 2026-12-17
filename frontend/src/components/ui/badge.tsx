import { cva, type VariantProps } from 'class-variance-authority'
import type { HTMLAttributes } from 'react'
import { cn } from '@/lib/utils'

// A status badge always carries its label: colour is never the only signal.
const badge = cva('inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-xs font-medium', {
  variants: {
    variant: {
      ok: 'border-success/30 bg-success/10 text-success',
      warn: 'border-warning/30 bg-warning/10 text-warning',
      fail: 'border-destructive/30 bg-destructive/10 text-destructive',
      muted: 'border-border bg-muted text-muted-foreground',
    },
  },
  defaultVariants: { variant: 'muted' },
})

export function Badge({
  className,
  variant,
  ...props
}: HTMLAttributes<HTMLSpanElement> & VariantProps<typeof badge>) {
  return <span className={cn(badge({ variant }), className)} {...props} />
}
