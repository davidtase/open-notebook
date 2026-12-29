'use client'

import { useState } from 'react'
import { ChevronRight, Loader2 } from 'lucide-react'
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible'
import { CitationChip, CitationChipProps } from '@/components/chat/CitationChip'
import { useTranslation } from '@/lib/hooks/use-translation'
import { cn } from '@/lib/utils'

interface QuotesListProps {
  chips: CitationChipProps[]
  /** Open until the user toggles it (quotes-only answers, B19) */
  defaultOpen?: boolean
}

/** Collapsible "Quotes (n)" list under a quote-first answer (F4). */
export function QuotesList({ chips, defaultOpen = false }: QuotesListProps) {
  const { t } = useTranslation()
  const [userOpen, setOpen] = useState<boolean | null>(null)
  const open = userOpen ?? defaultOpen
  if (chips.length === 0) return null
  return (
    <Collapsible
      open={open}
      onOpenChange={setOpen}
      className={cn(!defaultOpen && 'mt-2 border-t pt-2')}
    >
      <CollapsibleTrigger
        className="flex items-center gap-1 text-xs font-medium text-muted-foreground hover:text-foreground"
        data-testid="quotes-toggle"
      >
        <ChevronRight className={cn('h-3.5 w-3.5 transition-transform', open && 'rotate-90')} />
        {t('chat.quotes')} ({chips.length})
      </CollapsibleTrigger>
      <CollapsibleContent>
        <ol className="mt-2 space-y-2 text-xs" data-testid="quotes-list">
          {chips.map((chip) => (
            <li key={chip.label} className="flex gap-1.5">
              <span className="shrink-0">
                <CitationChip {...chip} />
              </span>
              <span className="min-w-0">
                <span className={cn('break-words', chip.status === 'not_found' || chip.status === 'unknown_passage' ? 'italic text-muted-foreground' : '')}>
                  {chip.text}
                </span>
                {chip.sourceTitle && (
                  <span className="block text-[11px] text-muted-foreground">{chip.sourceTitle}</span>
                )}
              </span>
            </li>
          ))}
        </ol>
      </CollapsibleContent>
    </Collapsible>
  )
}

/** Shown instead of the raw quotes block while it streams. */
export function CollectingQuotes({ count }: { count: number }) {
  const { t } = useTranslation()
  return (
    <p className="flex items-center gap-2 text-sm text-muted-foreground" data-testid="collecting-quotes">
      <Loader2 className="h-3.5 w-3.5 animate-spin" />
      {t('chat.collectingQuotes', { count })}
    </p>
  )
}
