import { useState } from 'react'
import { Button, ErrorText, Field } from '@/components/ui/form'
import { errorText } from '@/features/employees/errors'
import { type Watched, usePromLabels, useSetTarget } from '@/features/monitoring/api'

const select = 'rounded-md border border-border bg-card px-2 py-1.5 text-sm'

/** Links an endpoint to its Prometheus host and container (D-093). */
export function Mapping({ w, onDone }: { w: Watched; onDone?: () => void }) {
  const [host, setHost] = useState(w.prom_host ?? '')
  const [container, setContainer] = useState(w.prom_container ?? '')
  const hosts = usePromLabels(null, true)
  const containers = usePromLabels(host || null, Boolean(host))
  const save = useSetTarget(w.id)
  const hostList = hosts.data?.hosts ?? []
  const containerList = containers.data?.containers ?? []
  return (
    <form
      className="grid gap-2 rounded-md border border-border p-3 sm:grid-cols-3"
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate({ host, container: container || null }, { onSuccess: () => onDone?.() })
      }}
    >
      <Field id={`ph-${w.id}`} label="Prometheus host">
        <select
          id={`ph-${w.id}`}
          className={`w-full ${select}`}
          value={host}
          onChange={(e) => {
            setHost(e.target.value)
            setContainer('')
          }}
        >
          <option value="">Choose…</option>
          {[...new Set([...(w.prom_host ? [w.prom_host] : []), ...hostList])].map((h) => (
            <option key={h} value={h}>
              {h}
            </option>
          ))}
        </select>
      </Field>
      <Field id={`pc-${w.id}`} label="Container (optional)">
        <select id={`pc-${w.id}`} className={`w-full ${select}`} value={container} disabled={!host} onChange={(e) => setContainer(e.target.value)}>
          <option value="">None</option>
          {[...new Set([...(w.prom_container && host === w.prom_host ? [w.prom_container] : []), ...containerList])].map((c) => (
            <option key={c} value={c}>
              {c}
            </option>
          ))}
        </select>
      </Field>
      <div className="flex items-end gap-2">
        <Button type="submit" disabled={!host || save.isPending}>
          Save mapping
        </Button>
        {onDone && (
          <Button variant="secondary" onClick={onDone}>
            Cancel
          </Button>
        )}
      </div>
      {(hosts.isError || containers.isError) && <ErrorText>{errorText(hosts.error ?? containers.error)}</ErrorText>}
      {save.isError && <ErrorText>{errorText(save.error)}</ErrorText>}
    </form>
  )
}
