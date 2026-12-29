import { describe, it, expect, afterEach, vi } from 'vitest'
import { applyHighlight, clearHighlight, findTextRange, normalizeForMatch } from './text-highlight'

function dom(html: string): HTMLElement {
  const div = document.createElement('div')
  div.innerHTML = html
  document.body.appendChild(div)
  return div
}

afterEach(() => {
  document.body.innerHTML = ''
  vi.unstubAllGlobals()
})

describe('normalizeForMatch', () => {
  it('maps normalized chars back to the raw string', () => {
    const raw = 'A  ﬁne “day”'
    const n = normalizeForMatch(raw)
    expect(n.text).toBe('a fine "day"')
    expect(n.map[2]).toBe(raw.indexOf('ﬁ'))
    expect(n.map[3]).toBe(raw.indexOf('ﬁ'))
    expect(normalizeForMatch(raw, true).text).toBe('afine"day"')
  })
})

describe('findTextRange', () => {
  it('finds text across element boundaries and whitespace', () => {
    const root = dom('<p>The detector <strong>resolution</strong>\n  improves with energy.</p>')
    const range = findTextRange(root, 'detector resolution improves')
    expect(range?.toString()).toBe('detector resolution\n  improves')
  })

  it('finds PDF text with lost spaces', () => {
    const root = dom('<p>N.</p><p>Largermodelsoverfit sooner on data</p>')
    expect(findTextRange(root, 'Larger models overfit sooner')?.toString()).toBe(
      'Largermodelsoverfit sooner'
    )
  })

  it('falls back to the first 12 words', () => {
    const words = 'one two three four five six seven eight nine ten eleven twelve'
    const root = dom(`<p>${words} thirteen</p>`)
    expect(findTextRange(root, `${words} NOT IN DOC`)?.toString()).toBe(words)
  })

  it('returns null when not found', () => {
    expect(findTextRange(dom('<p>abc</p>'), 'zzz')).toBeNull()
    expect(findTextRange(dom('<p>abc</p>'), '  ')).toBeNull()
  })
})

describe('applyHighlight', () => {
  it('is a no-op without the Highlight API (jsdom)', () => {
    const range = findTextRange(dom('<p>abc def</p>'), 'def')!
    expect(applyHighlight(range)).toBe(false)
    expect(() => clearHighlight()).not.toThrow()
  })

  it('registers the citation highlight when supported', () => {
    const registry = new Map<string, unknown>()
    vi.stubGlobal('CSS', { highlights: registry })
    vi.stubGlobal('Highlight', class {
      constructor(public range: Range) {}
    })
    const range = findTextRange(dom('<p>abc def</p>'), 'def')!
    expect(applyHighlight(range)).toBe(true)
    expect(registry.has('citation')).toBe(true)
    expect(document.getElementById('citation-highlight-style')?.textContent).toContain(
      '::highlight(citation)'
    )
    clearHighlight()
    expect(registry.has('citation')).toBe(false)
  })
})
