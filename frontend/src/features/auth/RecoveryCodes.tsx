import { Copy, Download } from 'lucide-react'
import { useState } from 'react'
import { Button } from '@/components/ui/form'

/** One-time display of new recovery codes. They can't be shown again. */
export function RecoveryCodes({ codes, onDone }: { codes: string[]; onDone?: () => void }) {
  const [copied, setCopied] = useState(false)
  const text = codes.join('\n')

  function download() {
    const url = URL.createObjectURL(new Blob([`DataCore recovery codes\n\n${text}\n`], { type: 'text/plain' }))
    const a = document.createElement('a')
    a.href = url
    a.download = 'datacore-recovery-codes.txt'
    a.click()
    URL.revokeObjectURL(url)
  }

  return (
    <div className="space-y-4">
      <p className="text-sm text-muted-foreground">
        Save these recovery codes somewhere safe, like a password manager. Each works once if you lose your
        authenticator. They won't be shown again.
      </p>
      <ul className="grid grid-cols-2 gap-2 rounded-md border border-border bg-muted/50 p-3 font-mono text-sm">
        {codes.map((c) => (
          <li key={c}>{c}</li>
        ))}
      </ul>
      <div className="flex gap-2">
        <Button
          variant="secondary"
          onClick={() => void navigator.clipboard.writeText(text).then(() => setCopied(true))}
        >
          <Copy className="size-4" aria-hidden />
          {copied ? 'Copied' : 'Copy'}
        </Button>
        <Button variant="secondary" onClick={download}>
          <Download className="size-4" aria-hidden />
          Download
        </Button>
      </div>
      {onDone && (
        <Button className="w-full" onClick={onDone}>
          I've saved my recovery codes
        </Button>
      )}
    </div>
  )
}
