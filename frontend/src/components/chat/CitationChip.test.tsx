import { act, fireEvent, render, screen } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { CitationChip } from './CitationChip'
import { useCitationHighlightStore } from '@/lib/stores/citation-highlight-store'

// Radix tooltip measures its content; jsdom has no ResizeObserver.
globalThis.ResizeObserver ??= class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as unknown as typeof ResizeObserver

const openModal = vi.fn()
vi.mock('@/lib/hooks/use-modal-manager', () => ({
  useModalManager: () => ({ openModal }),
}))

const target = {
  sourceId: 'source:abc',
  passage: 'Before. The exact quote. After.',
  start: 8,
  end: 24,
  quote: 'The exact quote.',
}

describe('CitationChip', () => {
  beforeEach(() => {
    openModal.mockClear()
    act(() => useCitationHighlightStore.getState().clear())
  })

  it('shows the verbatim quote and source title on focus', async () => {
    render(<CitationChip label="2" status="verified" text="The exact quote." sourceTitle="Paper" target={target} />)
    const chip = screen.getByTestId('citation-chip')
    expect(chip).toHaveTextContent('[2]')
    act(() => chip.focus())
    const quotes = await screen.findAllByTestId('citation-tooltip-quote')
    expect(quotes[0]).toHaveTextContent('The exact quote.')
    expect(screen.getAllByText('Paper').length).toBeGreaterThan(0)
    expect(chip).toHaveAttribute('aria-label', '[2] The exact quote. (Paper)')
  })

  it('click stores the highlight target and opens the source', () => {
    render(<CitationChip label="2" status="verified" text="The exact quote." target={target} />)
    fireEvent.click(screen.getByTestId('citation-chip'))
    expect(useCitationHighlightStore.getState().target).toEqual(target)
    expect(openModal).toHaveBeenCalledWith('source', 'source:abc')
  })

  it('not found: amber dashed chip and note in the tooltip', async () => {
    render(<CitationChip label="3" status="not_found" text="made up words" target={null} />)
    const chip = screen.getByTestId('citation-chip')
    expect(chip.className).toContain('border-dashed')
    expect(chip.className).toContain('text-cite-warn')
    expect(chip).toHaveAttribute('data-status', 'not_found')
    act(() => chip.focus())
    expect((await screen.findAllByText('chat.quoteNotFound')).length).toBeGreaterThan(0)
    fireEvent.click(chip)
    expect(openModal).not.toHaveBeenCalled()
  })

  it('fuzzy: close-match note', async () => {
    render(<CitationChip label="1" status="fuzzy" text="close" target={target} />)
    act(() => screen.getByTestId('citation-chip').focus())
    expect((await screen.findAllByText('chat.quoteFuzzy')).length).toBeGreaterThan(0)
  })
})
