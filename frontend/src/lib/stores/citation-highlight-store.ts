import { create } from 'zustand'

/** What a clicked citation chip asks the source view to show (F4). */
export interface CitationTarget {
  sourceId: string
  /** Passage (chunk) content the quote was matched in */
  passage: string
  /** Quote offsets in `passage` (whole passage when absent) */
  start?: number | null
  end?: number | null
  /** Exact quote text to find in the rendered document */
  quote?: string | null
}

interface CitationHighlightState {
  target: CitationTarget | null
  set: (target: CitationTarget) => void
  /** Clear; with `sourceId`, only when the target belongs to that source. */
  clear: (sourceId?: string) => void
}

// Not persisted: a highlight only lives while the source dialog is open.
export const useCitationHighlightStore = create<CitationHighlightState>()((set, get) => ({
  target: null,
  set: (target) => set({ target }),
  clear: (sourceId) => {
    const current = get().target
    if (!current) return
    if (sourceId && !sameSourceId(current.sourceId, sourceId)) return
    set({ target: null })
  },
}))

export function sameSourceId(a: string, b: string): boolean {
  const norm = (s: string) => (s.startsWith('source:') ? s : `source:${s}`)
  return norm(a) === norm(b)
}
