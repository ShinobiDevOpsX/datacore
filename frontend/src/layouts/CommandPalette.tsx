// ⌘K / Ctrl+K jump list (D-129): the pages this person may open and the endpoints the
// server lists for them. It only navigates; every page still checks access itself.
import { CornerDownLeft, Search } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import { NAV_ITEMS } from '@/config/navigation'
import { useSession } from '@/features/auth/useSession'
import { useChEndpoints } from '@/features/clickhouse/api'
import { useKafkaEndpoints } from '@/features/kafka/api'
import { usePgEndpoints } from '@/features/postgres/api'
import { useRedisEndpoints } from '@/features/redis/api'
import { cn } from '@/lib/utils'

interface Entry {
  id: string
  label: string
  hint: string
  to: string
}

interface EndpointLike {
  id: string
  name: string
  cluster_name: string
  environment_name: string
  health_status: string
}

function endpointEntries(list: EndpointLike[] | undefined, engine: string, base: string): Entry[] {
  return (list ?? []).map((e) => ({
    id: `${base}:${e.id}`,
    label: `${e.environment_name} / ${e.cluster_name} / ${e.name}`,
    hint: `${engine} · ${e.health_status}`,
    to: `${base}/${e.id}`,
  }))
}

function Palette({ onClose }: { onClose: () => void }) {
  const navigate = useNavigate()
  const { data: session } = useSession()
  const pg = usePgEndpoints()
  const ch = useChEndpoints()
  const rd = useRedisEndpoints()
  const kf = useKafkaEndpoints()
  const [q, setQ] = useState('')
  const [active, setActive] = useState(0)
  const input = useRef<HTMLInputElement>(null)

  const entries = useMemo<Entry[]>(() => {
    const pages = NAV_ITEMS.filter((i) => !i.permission || session?.permissions.includes(i.permission)).map((i) => ({
      id: `page:${i.path}`,
      label: i.label,
      hint: 'Page',
      to: i.path,
    }))
    return [
      ...pages,
      { id: 'page:/account/security', label: 'Account security', hint: 'Page', to: '/account/security' },
      ...endpointEntries(pg.data, 'PostgreSQL', '/postgresql'),
      ...endpointEntries(ch.data, 'ClickHouse', '/clickhouse'),
      ...endpointEntries(rd.data, 'Redis', '/redis'),
      ...endpointEntries(kf.data, 'Kafka', '/kafka'),
    ]
  }, [session, pg.data, ch.data, rd.data, kf.data])

  const shown = useMemo(() => {
    const words = q.toLowerCase().split(/\s+/).filter(Boolean)
    const hits = entries.filter((e) => words.every((w) => `${e.label} ${e.hint}`.toLowerCase().includes(w)))
    return hits.slice(0, 50)
  }, [entries, q])

  useEffect(() => input.current?.focus(), [])

  const go = (e: Entry | undefined) => {
    if (!e) return
    onClose()
    navigate(e.to)
  }

  return (
    <div
      className="fixed inset-0 z-50 flex items-start justify-center bg-black/50 p-4 pt-[12vh]"
      onMouseDown={(ev) => ev.target === ev.currentTarget && onClose()}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Jump to"
        className="w-full max-w-xl overflow-hidden rounded-xl border border-border bg-card shadow-2xl"
      >
        <div className="flex items-center gap-2 border-b border-border px-3">
          <Search className="size-4 text-muted-foreground" aria-hidden />
          <input
            ref={input}
            value={q}
            onChange={(ev) => {
              setQ(ev.target.value)
              setActive(0)
            }}
            onKeyDown={(ev) => {
              if (ev.key === 'Escape') onClose()
              else if (ev.key === 'ArrowDown') {
                ev.preventDefault()
                setActive((a) => Math.min(a + 1, shown.length - 1))
              } else if (ev.key === 'ArrowUp') {
                ev.preventDefault()
                setActive((a) => Math.max(a - 1, 0))
              } else if (ev.key === 'Enter') go(shown[active])
            }}
            placeholder="Jump to a page or endpoint…"
            aria-label="Search pages and endpoints"
            role="combobox"
            aria-expanded="true"
            aria-controls="dc-palette-list"
            aria-activedescendant={shown[active] ? `dc-pal-${active}` : undefined}
            className="h-12 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
          />
          <kbd className="rounded border border-border px-1.5 text-[10px] text-muted-foreground">Esc</kbd>
        </div>
        <ul id="dc-palette-list" role="listbox" className="max-h-80 overflow-y-auto p-1.5">
          {shown.length === 0 && <li className="px-3 py-6 text-center text-sm text-muted-foreground">No matches.</li>}
          {shown.map((e, i) => (
            <li
              key={e.id}
              id={`dc-pal-${i}`}
              role="option"
              aria-selected={i === active}
              onMouseEnter={() => setActive(i)}
              onClick={() => go(e)}
              className={cn(
                'flex cursor-pointer items-center gap-3 rounded-md px-3 py-2 text-sm',
                i === active ? 'bg-muted text-foreground' : 'text-foreground/90',
              )}
            >
              <span className="flex-1 truncate">{e.label}</span>
              <span className="text-xs text-muted-foreground">{e.hint}</span>
              {i === active && <CornerDownLeft className="size-3.5 text-muted-foreground" aria-hidden />}
            </li>
          ))}
        </ul>
      </div>
    </div>
  )
}

export function useCommandPalette() {
  const [open, setOpen] = useState(false)
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === 'k') {
        ev.preventDefault()
        setOpen((o) => !o)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
  return { open, setOpen, palette: open ? <Palette onClose={() => setOpen(false)} /> : null }
}
