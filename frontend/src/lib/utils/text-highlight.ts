/**
 * Find a quote in rendered DOM text and highlight it (F4 citation click).
 *
 * Matching is tolerant: NFKC, curly quotes/dashes -> ASCII, soft hyphens
 * dropped, whitespace collapsed, lowercase; then the same with whitespace
 * dropped (PDF text often loses spaces, and markdown blocks join without
 * one); then the first 12 words. Highlighting uses the CSS Custom Highlight
 * API when the browser has it (no DOM changes), else does nothing.
 */

const HIGHLIGHT_NAME = 'citation'
const FALLBACK_WORDS = 12

const CHAR_MAP: Record<string, string> = {
  '“': '"',
  '”': '"',
  '„': '"',
  '«': '"',
  '»': '"',
  '‘': "'",
  '’': "'",
  '‚': "'",
  '–': '-',
  '—': '-',
  '‐': '-',
  '‑': '-',
  '−': '-',
}

interface Normalized {
  text: string
  /** index in the raw string of each normalized char */
  map: number[]
}

export function normalizeForMatch(raw: string, dropSpaces = false): Normalized {
  const out: string[] = []
  const map: number[] = []
  for (let i = 0; i < raw.length; i++) {
    const ch = raw[i]
    if (ch === '­') continue
    if (/\s/.test(ch)) {
      if (!dropSpaces && out.length > 0 && out[out.length - 1] !== ' ') {
        out.push(' ')
        map.push(i)
      }
      continue
    }
    for (const c of ch.normalize('NFKC')) {
      const mapped = CHAR_MAP[c] ?? c
      for (const low of mapped.toLowerCase()) {
        if (/\s/.test(low)) {
          if (!dropSpaces && out.length > 0 && out[out.length - 1] !== ' ') {
            out.push(' ')
            map.push(i)
          }
          continue
        }
        out.push(low)
        map.push(i)
      }
    }
  }
  while (out.length > 0 && out[out.length - 1] === ' ') {
    out.pop()
    map.pop()
  }
  return { text: out.join(''), map }
}

function firstWords(text: string, n = FALLBACK_WORDS): string {
  return text.trim().split(/\s+/).slice(0, n).join(' ')
}

/**
 * Range of `text` inside `root`'s text, or null. Falls back to the first
 * 12 words of `text` when the whole text is not found.
 */
export function findTextRange(root: Node, text: string): Range | null {
  if (!text || !text.trim()) return null
  const doc = root.ownerDocument ?? (root as Document)
  const walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const nodes: Text[] = []
  const starts: number[] = []
  let raw = ''
  for (let n = walker.nextNode(); n; n = walker.nextNode()) {
    const t = n as Text
    nodes.push(t)
    starts.push(raw.length)
    raw += t.data
  }
  if (!raw) return null

  const locate = (rawIndex: number): [Text, number] => {
    let lo = 0
    let hi = starts.length - 1
    while (lo < hi) {
      const mid = (lo + hi + 1) >> 1
      if (starts[mid] <= rawIndex) lo = mid
      else hi = mid - 1
    }
    return [nodes[lo], rawIndex - starts[lo]]
  }

  const candidates = [text]
  const short = firstWords(text)
  if (short !== text.trim()) candidates.push(short)
  for (const candidate of candidates) {
    for (const dropSpaces of [false, true]) {
      const hay = normalizeForMatch(raw, dropSpaces)
      const needle = normalizeForMatch(candidate, dropSpaces).text
      if (!needle) continue
      const pos = hay.text.indexOf(needle)
      if (pos < 0) continue
      const [startNode, startOffset] = locate(hay.map[pos])
      const [endNode, endOffset] = locate(hay.map[pos + needle.length - 1])
      const range = doc.createRange()
      range.setStart(startNode, startOffset)
      range.setEnd(endNode, endOffset + 1)
      return range
    }
  }
  return null
}

interface HighlightRegistry {
  set: (name: string, value: unknown) => void
  delete: (name: string) => void
  has: (name: string) => boolean
}

function registry(): { highlights: HighlightRegistry; Highlight: new (r: Range) => unknown } | null {
  const css = (globalThis as { CSS?: { highlights?: HighlightRegistry } }).CSS
  const Highlight = (globalThis as { Highlight?: new (r: Range) => unknown }).Highlight
  if (!css?.highlights || typeof Highlight !== 'function') return null
  return { highlights: css.highlights, Highlight }
}

function scrollParent(el: HTMLElement | null): HTMLElement | null {
  for (let p = el?.parentElement ?? null; p; p = p.parentElement) {
    if (p.scrollHeight > p.clientHeight && /(auto|scroll)/.test(getComputedStyle(p).overflowY)) {
      return p
    }
  }
  return null
}

/** Scroll the nearest scrolling ancestor so `range` sits mid-view (a long
 * paragraph's own scrollIntoView would center the paragraph, not the quote). */
export function scrollRangeIntoView(range: Range): void {
  const el = range.startContainer.parentElement
  if (!el) return
  const parent = scrollParent(el)
  const rect = typeof range.getBoundingClientRect === 'function' ? range.getBoundingClientRect() : null
  if (!parent || !rect || (rect.top === 0 && rect.bottom === 0)) {
    el.scrollIntoView?.({ block: 'center' })
    return
  }
  const box = parent.getBoundingClientRect()
  parent.scrollTop += rect.top - box.top - Math.max(0, (parent.clientHeight - rect.height) / 2)
}

const STYLE_ID = 'citation-highlight-style'
// Design tokens, so it follows light/dark. Injected at runtime because
// Turbopack's CSS parser rejects ::highlight() in globals.css.
const HIGHLIGHT_CSS = `::highlight(${HIGHLIGHT_NAME}) { background-color: var(--teal-tint); text-decoration: underline 2px var(--teal); }`

function ensureHighlightStyle(): void {
  if (typeof document === 'undefined' || document.getElementById(STYLE_ID)) return
  const style = document.createElement('style')
  style.id = STYLE_ID
  style.textContent = HIGHLIGHT_CSS
  document.head.appendChild(style)
}

/** Highlight `range` as `::highlight(citation)`; returns false when unsupported. */
export function applyHighlight(range: Range): boolean {
  const reg = registry()
  if (!reg) return false
  ensureHighlightStyle()
  reg.highlights.set(HIGHLIGHT_NAME, new reg.Highlight(range))
  return true
}

export function clearHighlight(): void {
  registry()?.highlights.delete(HIGHLIGHT_NAME)
}
