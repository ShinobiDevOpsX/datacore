// Light / dark / system theme (D-129). Dark is the default. The choice is a display
// preference only, kept in this browser; nothing about it reaches the server.
import { create } from 'zustand'

export type ThemeChoice = 'dark' | 'light' | 'system'
export type Theme = 'dark' | 'light'

const KEY = 'datacore.theme'
const media = () => window.matchMedia('(prefers-color-scheme: light)')

function stored(): ThemeChoice {
  try {
    const v = localStorage.getItem(KEY)
    return v === 'light' || v === 'system' || v === 'dark' ? v : 'dark'
  } catch {
    return 'dark'
  }
}

const resolve = (c: ThemeChoice): Theme => (c === 'system' ? (media().matches ? 'light' : 'dark') : c)

function paint(t: Theme) {
  const root = document.documentElement
  root.classList.toggle('dark', t === 'dark')
  root.classList.toggle('light', t === 'light')
}

interface ThemeState {
  choice: ThemeChoice
  theme: Theme
  setChoice: (c: ThemeChoice) => void
}

export const useThemeStore = create<ThemeState>()((set) => ({
  choice: stored(),
  theme: resolve(stored()),
  setChoice: (choice) => {
    try {
      localStorage.setItem(KEY, choice)
    } catch {
      /* private mode: the choice lasts for this page only */
    }
    const theme = resolve(choice)
    paint(theme)
    set({ choice, theme })
  },
}))

/** Paints the saved theme and follows the OS while the choice is "system". Call once, before render. */
export function initTheme() {
  paint(useThemeStore.getState().theme)
  media().addEventListener('change', () => {
    const { choice } = useThemeStore.getState()
    if (choice !== 'system') return
    const theme = resolve(choice)
    paint(theme)
    useThemeStore.setState({ theme })
  })
}
