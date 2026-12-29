/**
 * Quote-first chat answers (F4, ADR-015).
 *
 * Notebook chat answers built on retrieved passages look like:
 *
 *   <quotes>
 *   [1] P3 "exact words copied from passage P3"
 *   </quotes>
 *   Answer sentence using it [1].
 *
 * The server verifies the quotes after the turn (`message.citations`). These
 * helpers parse the raw answer (also while it streams), resolve body markers
 * with the same lenient rule as `open_notebook/utils/citations.py`, and turn
 * the body into markdown with `#cite-n` links for chips. Body `[Pk]` cites
 * (internal per-turn passage labels) become the chip of the quote taken from
 * passage Pk, or are dropped: P labels are never shown (B21).
 */
import type { MessageCitations } from '@/lib/types/api'

// Same as QUOTE_LINE in open_notebook/utils/citations.py
const P_REF = String.raw`\[?\s*(?:P|passage\s*)\s*\d+\s*\]?`
const LEGACY_REF = String.raw`(?:source:)?[A-Za-z0-9_]+(?:#\d+)?`
const QUOTE_LINE = new RegExp(
  String.raw`^\s*\[(\d+)\]\s*(${P_REF}|${LEGACY_REF})\s*[:\-–]?\s*["“«](.+?)["”»]\s*$`,
  'i'
)
const P_NUM = /^\[?\s*(?:P|passage\s*)\s*(\d+)\s*\]?$/i
const MARKER = /\[(\d+(?:\s*,\s*\d+)*)\](?!\()/g
const BODY_P_REF = /\[\s*(P\s*\d+(?:\s*,\s*P\s*\d+)*)\s*\](?!\()/gi
// Math and code are left alone: "[0, 1]" there is not a citation.
const PROTECTED = /(\$\$[\s\S]*?\$\$|\$[^$\n]+\$|```[\s\S]*?```|`[^`\n]*`)/g
const OPEN_TAG = '<quotes>'
const CLOSE_TAG = '</quotes>'

export interface ParsedQuote {
  n: number
  /** Reference as written (P3, passage 3, source:x#33) */
  ref: string
  /** Normalized label when the ref is a passage label (P3) */
  label?: string
  text: string
}

export interface ParsedCitedAnswer {
  quotes: ParsedQuote[]
  /** Answer text after the quotes block ('' while the block is still open) */
  body: string
  /** True while the quotes block is still streaming */
  quotesOpen: boolean
  /** The answer starts (or started) a quotes block */
  hasBlock: boolean
}

export interface MarkerResolution {
  markerMap: Record<string, number>
  unresolved: number[]
}

/** `P3` / `p3` / `[P3]` / `P 3` / `passage 3` -> `P3` */
export function refLabel(ref: string): string | undefined {
  const m = P_NUM.exec(ref.trim())
  return m ? `P${parseInt(m[1], 10)}` : undefined
}

function parseLine(line: string): ParsedQuote | null {
  const m = QUOTE_LINE.exec(line)
  if (!m) return null
  const ref = m[2].trim()
  return { n: parseInt(m[1], 10), ref, label: refLabel(ref), text: m[3] }
}

function isTagPrefix(s: string, tag: string): boolean {
  const t = s.trim().toLowerCase()
  return t.length > 0 && tag.startsWith(t)
}

/** Split a (possibly still streaming) answer into quotes block and body. */
export function parseCitedAnswer(content: string): ParsedCitedAnswer {
  const text = content.replace(/\r\n/g, '\n')
  const openMatch = /<quotes>/i.exec(text)
  if (!openMatch) {
    // "<quo" at the very start of a streaming answer
    if (isTagPrefix(text, OPEN_TAG) && text.trimStart().startsWith('<')) {
      return { quotes: [], body: '', quotesOpen: true, hasBlock: true }
    }
    return { quotes: [], body: text, quotesOpen: false, hasBlock: false }
  }
  const start = openMatch.index + openMatch[0].length
  const rest = text.slice(start)
  const closeMatch = /<\/quotes>/i.exec(rest)
  const seen = new Set<number>()
  const quotes: ParsedQuote[] = []
  const add = (q: ParsedQuote | null) => {
    if (q && !seen.has(q.n)) {
      seen.add(q.n)
      quotes.push(q)
    }
  }
  if (closeMatch) {
    rest.slice(0, closeMatch.index).split('\n').forEach((line) => add(parseLine(line)))
    return {
      quotes,
      body: rest.slice(closeMatch.index + closeMatch[0].length),
      quotesOpen: false,
      hasBlock: true,
    }
  }
  // Unclosed: quote lines, then the first other line starts the body (as the
  // server does). A partial last line ("[3] P2 \"the mod", "</quo") keeps the
  // block open while streaming.
  const lines = rest.split('\n')
  let pos = start
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    const isLast = i === lines.length - 1
    const q = parseLine(line)
    if (q || !line.trim()) {
      add(q)
      pos += line.length + 1
      continue
    }
    if (isLast && (/^\s*\[/.test(line) || isTagPrefix(line, CLOSE_TAG))) break
    return { quotes, body: text.slice(pos), quotesOpen: false, hasBlock: true }
  }
  return { quotes, body: '', quotesOpen: true, hasBlock: true }
}

/**
 * Lenient body-marker rule (same as `resolve_markers` on the server).
 * `[k]` (also `[k][m]`, `[k, m]`): k is a quote n -> n; else the first quote
 * (lowest n) whose ref is label Pk -> its n; else unresolved.
 */
export function resolveMarkers(
  body: string,
  quotes: Array<{ n: number; ref: string }>
): MarkerResolution {
  const ns = new Set(quotes.map((q) => q.n))
  const byLabel = new Map<number, number>()
  ;[...quotes]
    .sort((a, b) => a.n - b.n)
    .forEach((q) => {
      const label = refLabel(q.ref)
      if (label) {
        const k = parseInt(label.slice(1), 10)
        if (!byLabel.has(k)) byLabel.set(k, q.n)
      }
    })
  const markerMap: Record<string, number> = {}
  const unresolved: number[] = []
  for (const m of body.matchAll(MARKER)) {
    for (const part of m[1].split(',')) {
      const k = parseInt(part.trim(), 10)
      if (ns.has(k)) markerMap[String(k)] = k
      else if (byLabel.has(k)) markerMap[String(k)] = byLabel.get(k)!
      else if (!unresolved.includes(k)) unresolved.push(k)
    }
  }
  return { markerMap, unresolved }
}

function mapUnprotected(body: string, fn: (segment: string) => string): string {
  return body
    .split(PROTECTED)
    .map((seg, i) => (i % 2 === 1 ? seg : fn(seg)))
    .join('')
}

/**
 * Passage label -> quote n for body `[Pk]` cites: the first quote (lowest n)
 * whose written ref is Pk, else the first quote matched to passage Pk.
 */
export function passageQuoteMap(
  quotes: Array<{ n: number; ref: string; label?: string | null }>
): Record<string, number> {
  const sorted = [...quotes].sort((a, b) => a.n - b.n)
  const map: Record<string, number> = {}
  for (const q of sorted) {
    const label = refLabel(q.ref)
    if (label && !(label in map)) map[label] = q.n
  }
  for (const q of sorted) {
    if (q.label && !(q.label in map)) map[q.label] = q.n
  }
  return map
}

/**
 * Quote text to show: the verbatim source slice, or the model's quote when the
 * two differ only in whitespace (PDF text often has lost its spaces, B27).
 */
export function readableQuote(quote: string, verbatim?: string | null): string {
  if (!verbatim) return quote
  const squeeze = (s: string) => s.replace(/\s+/g, '')
  return squeeze(quote) === squeeze(verbatim) ? quote : verbatim
}

function rewriteMarkers(
  segment: string,
  markerMap: Record<string, number>,
  passageMap: Record<string, number>,
  cite: (n: number) => string
): string {
  const chips = (ns: Array<number | undefined>) =>
    [...new Set(ns.filter((n): n is number => typeof n === 'number'))].map(cite).join('')
  return segment
    .replace(MARKER, (_, group: string) =>
      chips(group.split(',').map((part) => markerMap[String(parseInt(part.trim(), 10))]))
    )
    .replace(BODY_P_REF, (_, group: string) =>
      chips(
        group.split(',').map((part) => {
          const label = refLabel(part)
          return label ? passageMap[label] : undefined
        })
      )
    )
}

/**
 * Body markdown with chips: `[k]` -> `[n](#cite-n)` via `markerMap`
 * (unresolved markers removed); `[P3]` -> `[n](#cite-n)` of the quote from
 * passage P3 (`passageMap`), else removed. Math and code spans are untouched.
 */
export function citedBodyToMarkdown(
  body: string,
  markerMap: Record<string, number>,
  passageMap: Record<string, number>
): string {
  return mapUnprotected(body, (seg) =>
    rewriteMarkers(seg, markerMap, passageMap, (n) => `[${n}](#cite-${n})`)
  )
}

/**
 * Legacy (no quotes block) answer in a session that had quote-first turns:
 * bare `[n]` / `[n, m]` markers copied from those turns point nowhere, so
 * they are removed (B20). Math, code and real links are untouched.
 */
export function stripBareMarkers(text: string): string {
  return mapUnprotected(text, (seg) => seg.replace(/[ \t]*\[\d+(?:\s*,\s*\d+)*\](?!\()/g, ''))
}

/**
 * Plain text for copy / save-as-note: body with markers and P labels
 * rewritten to the mapped `[n]` (unresolved ones removed), then the quotes
 * with their sources. Content without a quotes block or citations is
 * returned unchanged.
 */
export function toPlainCitedText(
  content: string,
  citations?: MessageCitations | null,
  quotesLabel = 'Quotes'
): string {
  const parsed = parseCitedAnswer(content)
  if (!parsed.hasBlock && !citations) return content
  const markerMap = citations?.marker_map ?? resolveMarkers(parsed.body, parsed.quotes).markerMap
  const passageMap = passageQuoteMap(citations?.quotes ?? parsed.quotes)
  const body = mapUnprotected(parsed.body, (seg) =>
    rewriteMarkers(seg, markerMap, passageMap, (n) => `[${n}]`)
  ).trim()
  const lines = citations
    ? citations.quotes.map((q) => {
        const passage = q.label ? citations.passages[q.label] : undefined
        const where = [passage?.source_title, q.source_id ? `[${q.source_id}]` : null]
          .filter(Boolean)
          .join(', ')
        const text = readableQuote(q.quote, q.verbatim).replace(/\s+/g, ' ').trim()
        return `[${q.n}] "${text}"${where ? ` (${where})` : ''}`
      })
    : parsed.quotes.map((q) => `[${q.n}] "${q.text}"`)
  if (lines.length === 0) return body
  return `${body}\n\n${quotesLabel}:\n${lines.join('\n')}`
}
