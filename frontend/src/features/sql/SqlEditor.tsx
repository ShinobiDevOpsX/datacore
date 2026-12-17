import { useEffect, useRef } from 'react'
// Bundled locally (no CDN): only the core editor and the SQL grammars are loaded.
import * as monaco from 'monaco-editor/editor/editor.api'
import 'monaco-editor/languages/definitions/sql/register'
import 'monaco-editor/languages/definitions/pgsql/register'
import EditorWorker from 'monaco-editor/editor/editor.worker?worker'
import { type Theme, useThemeStore } from '@/stores/theme'

// The editor background matches DataCore's card colour in each theme (D-129).
monaco.editor.defineTheme('datacore-dark', {
  base: 'vs-dark',
  inherit: true,
  rules: [],
  colors: { 'editor.background': '#11151a', 'editorGutter.background': '#11151a' },
})
const monacoTheme = (t: Theme) => (t === 'dark' ? 'datacore-dark' : 'vs')

declare global {
  interface Window {
    MonacoEnvironment?: { getWorker: () => Worker }
  }
}
window.MonacoEnvironment = { getWorker: () => new EditorWorker() }

export default function SqlEditor({
  value,
  onChange,
  onRun,
  language,
}: {
  value: string
  onChange: (v: string) => void
  onRun: () => void
  language: 'sql' | 'pgsql'
}) {
  const host = useRef<HTMLDivElement>(null)
  const editor = useRef<monaco.editor.IStandaloneCodeEditor | null>(null)
  const latest = useRef({ onChange, onRun })
  useEffect(() => {
    latest.current = { onChange, onRun }
  })

  useEffect(() => {
    if (!host.current) return
    const ed = monaco.editor.create(host.current, {
      value,
      language,
      theme: monacoTheme(useThemeStore.getState().theme),
      minimap: { enabled: false },
      automaticLayout: true,
      fontSize: 13,
      scrollBeyondLastLine: false,
      wordWrap: 'on',
      tabSize: 2,
      ariaLabel: 'SQL query',
    })
    ed.onDidChangeModelContent(() => latest.current.onChange(ed.getValue()))
    ed.addCommand(monaco.KeyMod.CtrlCmd | monaco.KeyCode.Enter, () => latest.current.onRun())
    editor.current = ed
    return () => {
      ed.getModel()?.dispose()
      ed.dispose()
    }
    // oxlint-disable-next-line react-hooks/exhaustive-deps -- the editor is created once; later value/language changes are applied by the effects below
  }, [])

  const theme = useThemeStore((s) => s.theme)
  useEffect(() => {
    monaco.editor.setTheme(monacoTheme(theme))
  }, [theme])

  useEffect(() => {
    const model = editor.current?.getModel()
    if (model) monaco.editor.setModelLanguage(model, language)
  }, [language])

  useEffect(() => {
    const ed = editor.current
    if (ed && ed.getValue() !== value) ed.setValue(value)
  }, [value])

  return <div ref={host} className="h-64 overflow-hidden rounded-md border border-border" />
}
