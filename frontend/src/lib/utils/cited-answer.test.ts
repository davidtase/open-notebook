import { describe, it, expect } from 'vitest'
import {
  citedBodyToMarkdown,
  passageQuoteMap,
  parseCitedAnswer,
  readableQuote,
  refLabel,
  resolveMarkers,
  stripBareMarkers,
  toPlainCitedText,
} from './cited-answer'
import type { MessageCitations } from '@/lib/types/api'

const q = (n: number, ref: string) => ({ n, ref })

describe('parseCitedAnswer', () => {
  it('splits a closed block', () => {
    const p = parseCitedAnswer('<quotes>\n[1] P1 "a b c"\n[2] P3 "d e"\n</quotes>\nBody [1].')
    expect(p.hasBlock).toBe(true)
    expect(p.quotesOpen).toBe(false)
    expect(p.quotes).toEqual([
      { n: 1, ref: 'P1', label: 'P1', text: 'a b c' },
      { n: 2, ref: 'P3', label: 'P3', text: 'd e' },
    ])
    expect(p.body).toBe('\nBody [1].')
  })

  it('no block -> whole text is the body', () => {
    expect(parseCitedAnswer('Plain [source:x].')).toEqual({
      quotes: [],
      body: 'Plain [source:x].',
      quotesOpen: false,
      hasBlock: false,
    })
  })

  it('keeps the block open while streaming', () => {
    expect(parseCitedAnswer('<quo').quotesOpen).toBe(true)
    const partial = parseCitedAnswer('<quotes>\n[1] P1 "a b c"\n[2] P2 "the mod')
    expect(partial.quotesOpen).toBe(true)
    expect(partial.body).toBe('')
    expect(partial.quotes).toHaveLength(1)
    expect(parseCitedAnswer('<quotes>\n[1] P1 "a b c"\n</quo').quotesOpen).toBe(true)
  })

  it('unclosed block: first other line starts the body (like the server)', () => {
    const p = parseCitedAnswer('<quotes>\n[1] P1 "a b c"\nThe answer starts\nmore')
    expect(p.quotesOpen).toBe(false)
    expect(p.body).toBe('The answer starts\nmore')
  })

  it('handles CRLF, curly quotes, guillemets and lenient refs', () => {
    const p = parseCitedAnswer(
      '<quotes>\r\n[1] p3 “curly”\r\n[2] passage 4: «guill»\r\n[3] source:abc#33 "legacy"\r\n</quotes>\r\nB'
    )
    expect(p.quotes.map((x) => [x.n, x.label, x.text])).toEqual([
      [1, 'P3', 'curly'],
      [2, 'P4', 'guill'],
      [3, undefined, 'legacy'],
    ])
  })

  it('refLabel normalizes label forms', () => {
    for (const r of ['P3', 'p3', '[P3]', 'P 3', 'passage 3']) expect(refLabel(r)).toBe('P3')
    expect(refLabel('source:x#3')).toBeUndefined()
  })
})

// Same cases as tests/test_citations.py (parity with the server rule)
describe('resolveMarkers', () => {
  it('quote number', () => {
    expect(resolveMarkers('A [1].', [q(1, 'P4')])).toEqual({ markerMap: { '1': 1 }, unresolved: [] })
  })
  it('label number maps to the quote of that passage', () => {
    expect(resolveMarkers('A [7].', [q(1, 'P2'), q(2, 'P7')])).toEqual({
      markerMap: { '7': 2 },
      unresolved: [],
    })
  })
  it('quote number wins over label', () => {
    expect(resolveMarkers('A [1].', [q(1, 'P4'), q(2, 'P5'), q(3, 'P1')]).markerMap).toEqual({ '1': 1 })
  })
  it('unresolved', () => {
    expect(resolveMarkers('A [9]. B [9].', [q(1, 'P2')])).toEqual({ markerMap: {}, unresolved: [9] })
  })
  it.each(['A [1, 7].', 'A [1][7].', 'A [1] [7].'])('groups %s', (body) => {
    expect(resolveMarkers(body, [q(1, 'P2'), q(2, 'P7')]).markerMap).toEqual({ '1': 1, '7': 2 })
  })
  it('first quote of a label', () => {
    expect(resolveMarkers('[8]', [q(3, 'P8'), q(1, 'P8')]).markerMap).toEqual({ '8': 1 })
  })
})

describe('citedBodyToMarkdown', () => {
  it('maps markers, drops unresolved, P labels -> quote chips (B21)', () => {
    const md = citedBodyToMarkdown(
      'A [7]. B [1][9]. See [P3, P5]. Old [P8]. Both [P3][P2].',
      { '7': 2, '1': 1 },
      { P3: 1, P2: 2 }
    )
    expect(md).toBe(
      'A [2](#cite-2). B [1](#cite-1). See [1](#cite-1). Old . Both [1](#cite-1)[2](#cite-2).'
    )
    expect(md).not.toMatch(/\[P\d/)
  })

  it('a group mapping twice to one quote gives one chip', () => {
    expect(citedBodyToMarkdown('A [P3, P4].', {}, { P3: 1, P4: 1 })).toBe('A [1](#cite-1).')
  })

  it('leaves math, code and real links alone', () => {
    const md = citedBodyToMarkdown('x $[0, 1]$ and `a[1]` [1](http://e.x) [1]', { '1': 1 }, {})
    expect(md).toBe('x $[0, 1]$ and `a[1]` [1](http://e.x) [1](#cite-1)')
  })
})

describe('passageQuoteMap', () => {
  it('written ref first, lowest n; then matched label', () => {
    expect(
      passageQuoteMap([
        { n: 3, ref: 'P2' },
        { n: 1, ref: 'P2' },
        { n: 2, ref: 'P9', label: 'P4' },
        { n: 4, ref: 'source:x#3', label: 'P2' },
      ])
    ).toEqual({ P2: 1, P9: 2, P4: 2 })
  })
})

describe('readableQuote (B27)', () => {
  it("shows the model's quote when only whitespace differs, else the source slice", () => {
    expect(readableQuote('We apply it', 'Weapplyit')).toBe('We apply it')
    expect(readableQuote('We applied it', 'We apply it')).toBe('We apply it')
    expect(readableQuote('Not in source', null)).toBe('Not in source')
  })
})

describe('stripBareMarkers (B20)', () => {
  it('drops bare [n] / [n, m], keeps source ids, math, code, links', () => {
    expect(
      stripBareMarkers('Collapse [1, 2]. Fix [3][4]. See [source:abc]. $[0, 1]$ `a[1]` [1](http://e.x)')
    ).toBe('Collapse. Fix. See [source:abc]. $[0, 1]$ `a[1]` [1](http://e.x)')
  })
})

describe('toPlainCitedText', () => {
  const content = '<quotes>\n[1] P2 "model says"\n[2] P7 "other"\n</quotes>\nAnswer [7]. More [1][9]. See [P2].'
  const citations: MessageCitations = {
    version: 1,
    quotes: [
      {
        n: 1, label: 'P2', ref: 'P2', source_id: 'source:abc', chunk_id: 'c', order: 1,
        quote: 'model says', verbatim: 'Model\nsays', start: 0, end: 10, score: 100,
        status: 'verified', remapped: false,
      },
      {
        n: 2, label: null, ref: 'P7', source_id: null, chunk_id: null, order: null,
        quote: 'other', verbatim: null, start: null, end: null, score: 0,
        status: 'unknown_passage', remapped: false,
      },
    ],
    passages: {
      P2: { label: 'P2', chunk_id: 'c', source_id: 'source:abc', source_title: 'Paper', order: 1, content: 'Model\nsays more' },
    },
    marker_map: { '7': 2, '1': 1 },
    unresolved_markers: [9],
    body_offset: 0,
    timings_ms: {},
  }

  it('has no block or labels, has the quotes list with sources', () => {
    const text = toPlainCitedText(content, citations)
    expect(text).toBe(
      'Answer [2]. More [1]. See [1].\n\nQuotes:\n[1] "Model says" (Paper, [source:abc])\n[2] "other"'
    )
    expect(text).not.toMatch(/<quotes>|\bP\d/)
  })

  it('returns legacy content unchanged', () => {
    expect(toPlainCitedText('Old [source:x].', null)).toBe('Old [source:x].')
  })
})
