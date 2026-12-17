import type { ButtonHTMLAttributes, InputHTMLAttributes, ReactNode } from 'react'
import { cn } from '@/lib/utils'

export function Button({
  className,
  variant = 'primary',
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: 'primary' | 'secondary' | 'danger' }) {
  return (
    <button
      type="button"
      className={cn(
        'inline-flex items-center justify-center gap-2 rounded-md px-3 py-2 text-sm font-medium disabled:opacity-50',
        variant === 'primary' && 'bg-primary text-primary-foreground',
        variant === 'secondary' && 'border border-border bg-card hover:bg-muted',
        variant === 'danger' && 'border border-destructive/40 text-destructive hover:bg-destructive/10',
        className,
      )}
      {...props}
    />
  )
}

export function Input({ className, ...props }: InputHTMLAttributes<HTMLInputElement>) {
  return (
    <input
      className={cn(
        'w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-primary/40',
        className,
      )}
      {...props}
    />
  )
}

export function Field({ id, label, children }: { id: string; label: string; children: ReactNode }) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        {label}
      </label>
      {children}
    </div>
  )
}

// Set by features/audit/request.ts when a change was sent for approval instead of run: not an error.
const REQUESTED_PREFIX = 'Sent for approval.'

export function ErrorText({ children }: { children: ReactNode }) {
  if (typeof children === 'string' && children.startsWith(REQUESTED_PREFIX))
    return (
      <p role="status" className="text-sm text-success">
        {children}
      </p>
    )
  return (
    <p role="alert" className="text-sm text-destructive">
      {children}
    </p>
  )
}
