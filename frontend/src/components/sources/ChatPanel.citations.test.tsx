import { render, screen } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { AIMessageContent } from './ChatPanel'
import type { MessageCitations } from '@/lib/types/api'

globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver

vi.mock('@/lib/hooks/use-modal-manager', () => ({
  useModalManager: () => ({ openModal: vi.fn() }),
}))

const ANSWER =
  '<quotes>\n[1] P2 "the loss is a strong predictor"\n[2] P7 "models overfit sooner"\n</quotes>\n' +
  'Loss predicts quality [1]. Big models overfit [7]. Stray [9]. See [P2].'

const CITATIONS: MessageCitations = {
  version: 1,
  quotes: [
    {
      n: 1, label: 'P2', ref: 'P2', source_id: 'source:abc', chunk_id: 'source_embedding:1',
      order: 3, quote: 'the loss is a strong predictor', verbatim: 'The loss is a strong predictor',
      start: 0, end: 30, score: 100, status: 'verified', remapped: false,
    },
    {
      n: 2, label: 'P7', ref: 'P7', source_id: 'source:abc', chunk_id: 'source_embedding:2',
      order: 9, quote: 'models overfit sooner', verbatim: null, start: null, end: null,
      score: 40, status: 'not_found', remapped: false,
    },
  ],
  passages: {
    P2: { label: 'P2', chunk_id: 'source_embedding:1', source_id: 'source:abc', source_title: 'Paper', order: 3, content: 'The loss is a strong predictor of quality.' },
    P7: { label: 'P7', chunk_id: 'source_embedding:2', source_id: 'source:abc', source_title: 'Paper', order: 9, content: 'Other text.' },
  },
  marker_map: { '1': 1, '7': 2 },
  unresolved_markers: [9],
  body_offset: 0,
  timings_ms: {},
}

const chips = () => screen.getAllByTestId('citation-chip')

describe('AIMessageContent quote-first answers', () => {
  it('renders chips from saved citations; [7] for P7 shows quote [2]; [P2] shows [1]', () => {
    const { container } = render(
      <AIMessageContent content={ANSWER} citations={CITATIONS} onReferenceClick={vi.fn()} />
    )
    const answer = screen.getByTestId('cited-answer')
    const inBody = chips().filter((c) => !c.closest('[data-testid="quotes-list"]'))
    expect(inBody.map((c) => c.textContent)).toEqual(['[1]', '[2]', '[1]'])
    expect(inBody[1]).toHaveAttribute('data-status', 'not_found')
    expect(answer.textContent).not.toMatch(/<quotes>|\[7\]|\[9\]|passage \d|\[P\d/)
    expect(answer.textContent).toContain('chat.quotes (2)')
    expect(container.textContent).not.toContain('the loss is a strong predictor"')
  })

  it('while the block streams shows "collecting quotes", not the raw block', () => {
    render(
      <AIMessageContent content={'<quotes>\n[1] P2 "the loss is'} onReferenceClick={vi.fn()} />
    )
    expect(screen.getByTestId('collecting-quotes')).toHaveTextContent('chat.collectingQuotes')
    expect(screen.queryByText(/P2/)).toBeNull()
  })

  it('streaming body (no citations yet): pending chips via the lenient rule', () => {
    render(<AIMessageContent content={ANSWER} onReferenceClick={vi.fn()} />)
    const inBody = chips().filter((c) => !c.closest('[data-testid="quotes-list"]'))
    expect(inBody.map((c) => c.textContent)).toEqual(['[1]', '[2]', '[1]'])
    expect(inBody[0]).toHaveAttribute('data-status', 'pending')
  })

  it('B19: quotes-only answer shows the quotes list open', () => {
    const quotesOnly = ANSWER.slice(0, ANSWER.indexOf('</quotes>') + 9)
    render(<AIMessageContent content={quotesOnly} citations={CITATIONS} onReferenceClick={vi.fn()} />)
    expect(screen.getByTestId('quotes-list')).toBeVisible()
    expect(screen.getByTestId('cited-answer').textContent).toContain('The loss is a strong predictor')
  })

  it('B19: answer with a body keeps the quotes list collapsed', () => {
    render(<AIMessageContent content={ANSWER} citations={CITATIONS} onReferenceClick={vi.fn()} />)
    expect(screen.queryByTestId('quotes-list')).toBeNull()
  })

  it('B20: legacy answer after quote-first turns drops bare [n] markers', () => {
    const { container } = render(
      <AIMessageContent
        content={'Codebook collapse [1, 2]. Limits [3][4]. Paper [source:abc].'}
        onReferenceClick={vi.fn()}
        afterQuoteTurn
      />
    )
    // the legacy references footer ("[1] - source:abc") stays
    const body = (container.textContent ?? '').split('common.references')[0]
    expect(body).not.toMatch(/\[\d+(, \d+)*\]/)
    expect(body).toContain('Codebook collapse. Limits. Paper 1.')
  })

  it('legacy answers keep [source:x] compact references', () => {
    render(
      <AIMessageContent content={'Old answer [source:abc].'} onReferenceClick={vi.fn()} />
    )
    expect(screen.queryByTestId('cited-answer')).toBeNull()
    expect(screen.queryAllByTestId('citation-chip')).toHaveLength(0)
    expect(screen.getAllByRole('button')[0]).toHaveTextContent('1')
  })

  it('B14: old saved passage cites render one chip, no stray text', () => {
    const { container } = render(
      <AIMessageContent
        content={'Old [source:abc, passage 25, 60] answer.'}
        onReferenceClick={vi.fn()}
      />
    )
    expect(container.textContent).not.toMatch(/passage/)
  })
})
