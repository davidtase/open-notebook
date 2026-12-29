import { describe, it, expect, vi } from 'vitest'
import { render } from '@testing-library/react'
import {
  convertReferencesToCompactMarkdown,
  convertReferencesToMarkdownLinks,
  convertSourceReferences,
  parseSourceReferences,
} from './source-references'

const ID = 'zucgy17nv5bwfw71ouj9'

// B14: the model copied "(passage N)" labels into its citations
describe('B14 passage suffix in references', () => {
  it.each([
    [`See [source:${ID}, passage 33].`],
    [`See [source:${ID}, passage 25, 60].`],
    [`See [source:${ID}#33].`],
  ])('%s -> one chip, no stray text', (text) => {
    const refs = parseSourceReferences(text)
    expect(refs).toHaveLength(1)
    expect(refs[0]).toMatchObject({ type: 'source', id: ID, originalText: `source:${ID}` })

    const compact = convertReferencesToCompactMarkdown(text)
    expect(compact.startsWith(`See [1](#ref-source-${ID}).`)).toBe(true)
    expect(compact).not.toMatch(/passage|#33\]/)

    expect(convertReferencesToMarkdownLinks(text)).toBe(
      `See [[source:${ID}]](#ref-source-${ID}).`
    )

    const { container } = render(<>{convertSourceReferences(text, vi.fn())}</>)
    expect(container.querySelectorAll('button')).toHaveLength(1)
    expect(container.querySelector('button')?.textContent).toBe(`[source:${ID}]`)
    expect(container.textContent).not.toMatch(/passage|#33/)
  })

  it('plain references unchanged', () => {
    expect(convertReferencesToCompactMarkdown('A [source:abc] and [note:x]', 'R')).toBe(
      'A [1](#ref-source-abc) and [2](#ref-note-x)\n\nR:\n[1] - [source:abc](#ref-source-abc)\n[2] - [note:x](#ref-note-x)'
    )
  })
})
