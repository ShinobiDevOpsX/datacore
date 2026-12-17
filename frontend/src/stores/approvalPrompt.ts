import { create } from 'zustand'

/** One question at a time: "this needs approval, why?" Answered by <ApprovalPrompt />. */
interface ApprovalPromptState {
  open: boolean
  resolve: ((reason: string | null) => void) | null
  ask: () => Promise<string | null>
  answer: (reason: string | null) => void
}

export const useApprovalPrompt = create<ApprovalPromptState>((set, get) => ({
  open: false,
  resolve: null,
  ask: () =>
    new Promise((resolve) => {
      get().resolve?.(null) // a newer question replaces an unanswered one
      set({ open: true, resolve })
    }),
  answer: (reason) => {
    get().resolve?.(reason)
    set({ open: false, resolve: null })
  },
}))
