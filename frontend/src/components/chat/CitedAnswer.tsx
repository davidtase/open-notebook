'use client'

import { MarkdownRenderer } from '@/components/ui/markdown-renderer'
import { CitationChip, CitationChipProps } from '@/components/chat/CitationChip'
import { CollectingQuotes, QuotesList } from '@/components/chat/QuotesList'
import {
  ParsedCitedAnswer,
  citedBodyToMarkdown,
  passageQuoteMap,
  readableQuote,
  resolveMarkers,
} from '@/lib/utils/cited-answer'
import {
  ReferenceType,
  convertReferencesToMarkdownLinks,
  createCompactReferenceLinkComponent,
} from '@/lib/utils/source-references'
import type { MessageCitations } from '@/lib/types/api'

/** Chip data per quote n, from server citations (after the turn) or from
 * the parsed block (while streaming). Body `[Pk]` cites reuse these chips
 * (`passageQuoteMap`); P labels are never shown (B21). */
export function buildChips(
  parsed: ParsedCitedAnswer,
  citations: MessageCitations | null | undefined
): Map<number, CitationChipProps> {
  const quotes = new Map<number, CitationChipProps>()
  if (citations) {
    for (const q of citations.quotes) {
      const passage = q.label ? citations.passages[q.label] : undefined
      const verified = q.status === 'verified' || q.status === 'fuzzy'
      quotes.set(q.n, {
        label: String(q.n),
        status: q.status,
        text: readableQuote(q.quote, verified ? q.verbatim : null),
        sourceTitle: passage?.source_title,
        target:
          passage && q.status !== 'unknown_passage'
            ? {
                sourceId: passage.source_id,
                passage: passage.content,
                start: verified ? q.start : null,
                end: verified ? q.end : null,
                quote: verified ? q.verbatim : null,
              }
            : null,
      })
    }
    return quotes
  }
  for (const q of parsed.quotes) {
    quotes.set(q.n, { label: String(q.n), status: 'pending', text: q.text })
  }
  return quotes
}

interface CitedAnswerProps {
  parsed: ParsedCitedAnswer
  citations?: MessageCitations | null
  onReferenceClick: (type: string, id: string) => void
}

/** AI answer in the quote-first format (F4): body with chips + quotes list. */
export function CitedAnswer({ parsed, citations, onReferenceClick }: CitedAnswerProps) {
  if (parsed.quotesOpen) {
    return <CollectingQuotes count={parsed.quotes.length} />
  }
  const chips = buildChips(parsed, citations)
  const markerMap = citations?.marker_map ?? resolveMarkers(parsed.body, parsed.quotes).markerMap
  const passageMap = passageQuoteMap(citations?.quotes ?? parsed.quotes)
  const markdown = convertReferencesToMarkdownLinks(
    citedBodyToMarkdown(parsed.body, markerMap, passageMap)
  ).trim()
  // Quotes-only answer (no body text): show the quotes open (B19). Only once
  // the turn is done (server citations), so a streaming body doesn't flicker.
  const quotesOnly = !!citations && !markdown
  const LegacyLink = createCompactReferenceLinkComponent(
    onReferenceClick as (type: ReferenceType, id: string) => void
  )
  const Link = (props: React.AnchorHTMLAttributes<HTMLAnchorElement>) => {
    const href = props.href ?? ''
    if (href.startsWith('#cite-')) {
      const chip = chips.get(parseInt(href.slice(6), 10))
      return chip ? <CitationChip {...chip} /> : null
    }
    return <LegacyLink {...props} />
  }
  return (
    <div data-testid="cited-answer">
      {markdown && <MarkdownRenderer components={{ a: Link }}>{markdown}</MarkdownRenderer>}
      <QuotesList chips={[...chips.values()]} defaultOpen={quotesOnly} />
    </div>
  )
}
