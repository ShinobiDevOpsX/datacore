// Grafana panels on the Overview (Phase 21, D-149). The browser loads each panel straight
// from Grafana with its own Grafana sign-in; DataCore only stores which panel to show and
// builds the address from the configured Grafana base, so a frame can't point elsewhere.
import { ExternalLink, Plus, Trash2 } from 'lucide-react'
import { useState } from 'react'
import { Card, CardTitle } from '@/components/ui/card'
import { Button, ErrorText, Field, Input } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import {
  type GrafanaPanel,
  type PanelSlot,
  panelUrl,
  SLOT,
  useAddPanel,
  useMonitoringConfig,
  usePanels,
  useRemovePanel,
} from '@/features/monitoring/api'
import { useThemeStore } from '@/stores/theme'

const select = 'w-full rounded-md border border-border bg-card px-3 py-2 text-sm'

function PanelFrame({ base, p, from, canManage }: { base: string; p: GrafanaPanel; from: string; canManage: boolean }) {
  const theme = useThemeStore((s) => s.theme)
  const remove = useRemovePanel()
  const [confirm, setConfirm] = useState(false)
  return (
    <Card className="space-y-2 p-3">
      <div className="flex items-center justify-between gap-2">
        <p className="min-w-0 truncate text-sm font-medium" title={p.title}>
          {p.title}
        </p>
        <div className="flex shrink-0 items-center gap-1">
          <a
            href={panelUrl(base, p, { solo: false, from })}
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-xs text-accent hover:underline"
          >
            Open in Grafana <ExternalLink className="size-3.5" aria-hidden />
          </a>
          {canManage &&
            (confirm ? (
              <>
                <Button variant="danger" className="px-2 py-1 text-xs" disabled={remove.isPending} onClick={() => remove.mutate(p.id)}>
                  Remove
                </Button>
                <Button variant="secondary" className="px-2 py-1 text-xs" onClick={() => setConfirm(false)}>
                  Keep
                </Button>
              </>
            ) : (
              <button
                type="button"
                className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
                aria-label={`Remove panel ${p.title}`}
                onClick={() => setConfirm(true)}
              >
                <Trash2 className="size-3.5" aria-hidden />
              </button>
            ))}
        </div>
      </div>
      <iframe
        title={p.title}
        src={panelUrl(base, p, { solo: true, from, theme })}
        className="h-56 w-full rounded-md border border-border bg-muted/30"
        loading="lazy"
        referrerPolicy="no-referrer"
        sandbox="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox"
      />
      {remove.isError && <ErrorText>{errorText(remove.error)}</ErrorText>}
    </Card>
  )
}

function AddPanel({ environmentId, slots, onDone }: { environmentId: string; slots: PanelSlot[]; onDone: () => void }) {
  const add = useAddPanel()
  const [slot, setSlot] = useState<PanelSlot>(slots[0] ?? 'postgresql')
  const [title, setTitle] = useState('')
  const [url, setUrl] = useState('')
  return (
    <form
      className="grid gap-2 rounded-md border border-border p-3 md:grid-cols-[10rem_1fr_2fr_auto]"
      onSubmit={(e) => {
        e.preventDefault()
        add.mutate({ environment_id: environmentId, slot, title: title.trim(), url: url.trim() }, { onSuccess: onDone })
      }}
    >
      <Field id="gp-slot" label="Section">
        <select id="gp-slot" className={select} value={slot} onChange={(e) => setSlot(e.target.value as PanelSlot)}>
          {slots.map((s) => (
            <option key={s} value={s}>
              {SLOT[s]}
            </option>
          ))}
        </select>
      </Field>
      <Field id="gp-title" label="Title">
        <Input id="gp-title" value={title} maxLength={100} placeholder="Connections" onChange={(e) => setTitle(e.target.value)} />
      </Field>
      <Field id="gp-url" label="Grafana panel link">
        <Input id="gp-url" value={url} maxLength={2000} placeholder="Panel menu → View, then copy the address" onChange={(e) => setUrl(e.target.value)} />
      </Field>
      <div className="flex items-end gap-2">
        <Button type="submit" disabled={add.isPending || !title.trim() || !url.trim()}>
          Add
        </Button>
        <Button variant="secondary" onClick={onDone}>
          Cancel
        </Button>
      </div>
      {add.isError && (
        <div className="md:col-span-4">
          <ErrorText>{errorText(add.error)}</ErrorText>
        </div>
      )}
    </form>
  )
}

/**
 * The panels of one environment for the given sections. `title` heads the block; with no
 * panels, admins see how to add one and everyone else a short note.
 */
export function GrafanaPanels({
  environmentId,
  environmentName,
  slots,
  from,
  title,
  refreshKey,
}: {
  environmentId: string
  environmentName: string
  slots: PanelSlot[]
  from: string
  title: string
  refreshKey: number
}) {
  const config = useMonitoringConfig()
  const panels = usePanels(environmentId)
  const [adding, setAdding] = useState(false)
  const base = config.data?.grafana_url ?? null
  const list = (panels.data?.panels ?? []).filter((p) => slots.includes(p.slot))
  const canManage = Boolean(panels.data?.can_manage)
  const grouped = slots.map((s) => [s, list.filter((p) => p.slot === s)] as const).filter(([, ps]) => ps.length > 0)

  return (
    <section aria-label={title} className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-sm font-medium text-muted-foreground">
          {title} · {environmentName}
        </h2>
        {base && canManage && !adding && (
          <Button variant="secondary" className="px-2 py-1 text-xs" onClick={() => setAdding(true)}>
            <Plus className="size-3.5" aria-hidden /> Add panel
          </Button>
        )}
      </div>
      {config.data && !base && (
        <Card className="p-4 text-sm text-muted-foreground">
          Grafana isn&apos;t set up for DataCore. Set <span className="font-mono">DATACORE_GRAFANA_URL</span> to the address people open Grafana
          at, then add panels here.
        </Card>
      )}
      {panels.isError && <ErrorText>{errorText(panels.error)}</ErrorText>}
      {base && adding && <AddPanel environmentId={environmentId} slots={slots} onDone={() => setAdding(false)} />}
      {base && panels.data && list.length === 0 && !adding && (
        <Card className="p-4 text-sm text-muted-foreground">
          No Grafana panels for {environmentName} yet.
          {canManage
            ? ' Choose Add panel and paste the link of a panel (its menu → View).'
            : ' An admin can add them.'}
        </Card>
      )}
      {base &&
        grouped.map(([slot, ps]) => (
          <div key={slot} className="space-y-2">
            {slots.length > 1 && <CardTitle className="text-xs font-medium text-muted-foreground">{SLOT[slot]}</CardTitle>}
            <div className="grid gap-3 lg:grid-cols-2" key={refreshKey}>
              {ps.map((p) => (
                <PanelFrame key={p.id} base={base} p={p} from={from} canManage={canManage} />
              ))}
            </div>
          </div>
        ))}
      {base && list.length > 0 && (
        <p className="text-xs text-muted-foreground">
          Panels load from Grafana with your Grafana sign-in. If one stays blank, sign in to Grafana in this browser.
        </p>
      )}
    </section>
  )
}
