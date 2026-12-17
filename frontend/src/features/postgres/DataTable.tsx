import type { ReactNode } from 'react'
import { ErrorText } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import type { Row } from './api'

export interface Column {
  key: string
  label: string
  render?: (row: Row) => ReactNode
  className?: string
}

function cell(v: unknown): ReactNode {
  if (v === null || v === undefined || v === '') return <span className="text-muted-foreground">—</span>
  if (typeof v === 'boolean') return v ? 'yes' : 'no'
  if (Array.isArray(v)) return v.length ? v.join(', ') : <span className="text-muted-foreground">—</span>
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

/** Read-only table for catalog rows. Values are rendered as text, never as HTML. */
export function DataTable({
  columns,
  rows,
  empty = 'Nothing here.',
  onRowClick,
  selectedKey,
  rowKey,
}: {
  columns: Column[]
  rows: Row[] | undefined
  empty?: string
  onRowClick?: (row: Row) => void
  selectedKey?: string
  rowKey?: (row: Row) => string
}) {
  if (!rows) return null
  if (rows.length === 0) return <p className="text-sm text-muted-foreground">{empty}</p>
  return (
    <div className="overflow-x-auto rounded-lg border border-border">
      <table className="w-full text-sm">
        <thead className="bg-muted/60 text-left text-xs text-muted-foreground">
          <tr>
            {columns.map((c) => (
              <th key={c.key} className="px-3 py-2 font-medium whitespace-nowrap">
                {c.label}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => {
            const key = rowKey ? rowKey(row) : String(i)
            return (
              <tr
                key={key}
                onClick={onRowClick ? () => onRowClick(row) : undefined}
                className={`border-t border-border align-top transition-colors ${onRowClick ? 'cursor-pointer hover:bg-muted/50' : 'hover:bg-muted/30'} ${
                  selectedKey && selectedKey === key ? 'bg-muted/60' : ''
                }`}
              >
                {columns.map((c) => (
                  <td key={c.key} className={`px-3 py-2 ${c.className ?? ''}`}>
                    {c.render ? c.render(row) : cell(row[c.key])}
                  </td>
                ))}
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}

/** Loading / error / truncation wrapper around a query result. */
export function QueryState({
  query,
  children,
}: {
  query: { isPending: boolean; isError: boolean; error: unknown; data?: object }
  children: ReactNode
}) {
  if (query.isPending) return <p className="text-sm text-muted-foreground">Loading…</p>
  if (query.isError) return <ErrorText>{errorText(query.error)}</ErrorText>
  return (
    <>
      {children}
      {query.data && 'truncated' in query.data && query.data.truncated === true && (
        <p className="mt-1 text-xs text-muted-foreground">Showing the first 1000 rows.</p>
      )}
    </>
  )
}
