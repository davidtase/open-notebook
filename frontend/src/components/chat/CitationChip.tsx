'use client'

import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { useTranslation } from '@/lib/hooks/use-translation'
import { useModalManager } from '@/lib/hooks/use-modal-manager'
import {
  CitationTarget,
  useCitationHighlightStore,
} from '@/lib/stores/citation-highlight-store'
import type { CitationQuoteStatus } from '@/lib/types/api'

/** `pending` = streaming, the server has not verified the quote yet */
export type CitationChipStatus = CitationQuoteStatus | 'pending'

export interface CitationChipProps {
  /** Text inside the brackets: quote number ("2") or passage label ("P3") */
  label: string
  status: CitationChipStatus
  /** Tooltip text: verbatim source slice, or the model's quote */
  text: string
  sourceTitle?: string | null
  /** Where a click goes; none -> the chip only shows its tooltip */
  target?: CitationTarget | null
}

const UNVERIFIED: CitationChipStatus[] = ['not_found', 'unknown_passage']

/**
 * Citation chip in a quote-first chat answer (F4). Hover or keyboard focus
 * shows the quote; click opens the source with the quote highlighted.
 * Quotes not found in the source are amber with a dashed border.
 */
export function CitationChip({ label, status, text, sourceTitle, target }: CitationChipProps) {
  const { t } = useTranslation()
  const { openModal } = useModalManager()
  const setTarget = useCitationHighlightStore((s) => s.set)
  const unverified = UNVERIFIED.includes(status)
  const clickable = !!target

  const handleClick = (e: React.MouseEvent) => {
    e.preventDefault()
    e.stopPropagation()
    if (!target) return
    setTarget(target)
    openModal('source', target.sourceId)
  }

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          onClick={handleClick}
          aria-disabled={!clickable}
          aria-label={`[${label}] ${text.slice(0, 160)}${sourceTitle ? ` (${sourceTitle})` : ''}`}
          data-testid="citation-chip"
          data-status={status}
          className={cn(
            'mx-0.5 inline rounded-sm px-0.5 text-[0.85em] font-medium align-baseline focus-visible:outline-2 focus-visible:outline-ring',
            unverified
              ? 'border border-dashed border-cite-warn text-cite-warn'
              : status === 'pending'
                ? 'text-muted-foreground'
                : 'text-cite-source hover:underline',
            clickable ? 'cursor-pointer' : 'cursor-default'
          )}
        >
          [{label}]
        </button>
      </TooltipTrigger>
      <TooltipContent className="max-w-sm text-left" data-testid="citation-tooltip">
        <p
          data-testid="citation-tooltip-quote"
          className={cn('whitespace-pre-line', unverified && 'italic')}
        >
          {text}
        </p>
        {unverified && (
          <p className="mt-1 text-[11px] opacity-80">{t('chat.quoteNotFound')}</p>
        )}
        {status === 'fuzzy' && (
          <p className="mt-1 text-[11px] opacity-80">{t('chat.quoteFuzzy')}</p>
        )}
        {sourceTitle && <p className="mt-1 text-[11px] opacity-80">{sourceTitle}</p>}
      </TooltipContent>
    </Tooltip>
  )
}
