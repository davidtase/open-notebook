'use client'

import { FileText, Lightbulb, StickyNote } from 'lucide-react'
import { Badge } from '@/components/ui/badge'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'
import { useTranslation } from '@/lib/hooks/use-translation'

// Passages per question (OPEN_NOTEBOOK_RETRIEVAL_TOP_K) x chunk size (400 tokens).
const PASSAGE_TOKENS_PER_QUESTION = 8 * 400

interface ContextIndicatorProps {
  sourcesInsights: number
  sourcesFull: number
  notesCount: number
  tokenCount?: number
  charCount?: number
  className?: string
  // Notebook chat "Search passages" switch (shown with Full sources + handler)
  searchPassages?: boolean
  onSearchPassagesChange?: (value: boolean) => void
}

// Helper function to format large numbers with K/M suffixes
function formatNumber(num: number): string {
  if (num >= 1000000) {
    return `${(num / 1000000).toFixed(1)}M`
  }
  if (num >= 1000) {
    return `${(num / 1000).toFixed(1)}K`
  }
  return num.toString()
}

export function ContextIndicator({
  sourcesInsights,
  sourcesFull,
  notesCount,
  tokenCount,
  charCount,
  className,
  searchPassages,
  onSearchPassagesChange
}: ContextIndicatorProps) {
  const { t } = useTranslation()
  const showSearchSwitch = sourcesFull > 0 && !!onSearchPassagesChange
  const searching = showSearchSwitch && !!searchPassages
  const hasContext = (sourcesInsights + sourcesFull) > 0 || notesCount > 0

  if (!hasContext) {
    return (
      <div className={cn('flex-shrink-0 text-xs text-muted-foreground py-2 px-3 border-t', className)}>
        No sources or notes included in context. Toggle icons on cards to include them.
      </div>
    )
  }

  return (
    <div className={cn('flex-shrink-0 flex items-center justify-between gap-2 py-2 px-3 border-t bg-muted/30', className)}>
      <div className="flex items-center gap-2">
        <span className="text-xs font-medium text-muted-foreground">Context:</span>

        <div className="flex items-center gap-1.5">
          {sourcesInsights > 0 && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Badge variant="outline" className="text-xs flex items-center gap-1 px-1.5 py-0.5 text-ctx-insights border-ctx-insights/50 cursor-default">
                  <Lightbulb className="h-3 w-3" />
                  <span>{sourcesInsights}</span>
                </Badge>
              </TooltipTrigger>
              <TooltipContent>
                <p>Insights for {sourcesInsights} source{sourcesInsights !== 1 ? 's' : ''}</p>
              </TooltipContent>
            </Tooltip>
          )}

          {sourcesFull > 0 && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Badge variant="outline" className="text-xs flex items-center gap-1 px-1.5 py-0.5 text-ctx-full border-ctx-full/50 cursor-default">
                  <FileText className="h-3 w-3" />
                  <span>{sourcesFull}</span>
                </Badge>
              </TooltipTrigger>
              <TooltipContent>
                <p>{sourcesFull} full source{sourcesFull !== 1 ? 's' : ''}</p>
              </TooltipContent>
            </Tooltip>
          )}
        </div>

        {notesCount > 0 && (
          <>
            {(sourcesInsights > 0 || sourcesFull > 0) && (
              <span className="text-muted-foreground">•</span>
            )}
            <Tooltip>
              <TooltipTrigger asChild>
                <Badge variant="outline" className="text-xs flex items-center gap-1 px-1.5 py-0.5 text-ctx-full border-ctx-full/50 cursor-default">
                  <StickyNote className="h-3 w-3" />
                  <span>{notesCount}</span>
                </Badge>
              </TooltipTrigger>
              <TooltipContent>
                <p>{notesCount} full note{notesCount !== 1 ? 's' : ''}</p>
              </TooltipContent>
            </Tooltip>
          </>
        )}
      </div>

      {showSearchSwitch && (
        <Tooltip>
          <TooltipTrigger asChild>
            <button
              type="button"
              role="switch"
              aria-checked={!!searchPassages}
              onClick={() => onSearchPassagesChange?.(!searchPassages)}
              className="flex items-center gap-1.5 text-xs text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded-sm"
            >
              <span
                aria-hidden="true"
                className={cn(
                  'relative inline-flex h-4 w-7 flex-shrink-0 items-center rounded-full border transition-colors',
                  searchPassages ? 'bg-primary border-primary' : 'bg-muted border-input'
                )}
              >
                <span
                  className={cn(
                    'inline-block h-3 w-3 rounded-full bg-background shadow transition-transform',
                    searchPassages ? 'translate-x-3' : 'translate-x-0.5'
                  )}
                />
              </span>
              <span>{t('chat.searchPassages')}</span>
            </button>
          </TooltipTrigger>
          <TooltipContent className="max-w-xs">
            <p>{t('chat.searchPassagesHint')}</p>
          </TooltipContent>
        </Tooltip>
      )}

      {(tokenCount !== undefined || charCount !== undefined) && (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          {tokenCount !== undefined && searching && (
            <Tooltip>
              <TooltipTrigger asChild>
                <span className="cursor-default">{formatNumber(tokenCount)} tokens</span>
              </TooltipTrigger>
              <TooltipContent>
                <p>{t('chat.searchPassagesTokens', { count: PASSAGE_TOKENS_PER_QUESTION })}</p>
              </TooltipContent>
            </Tooltip>
          )}
          {tokenCount !== undefined && !searching && tokenCount > 0 && (
            <span>{formatNumber(tokenCount)} tokens</span>
          )}
          {tokenCount !== undefined && charCount !== undefined && tokenCount > 0 && charCount > 0 && (
            <span>/</span>
          )}
          {charCount !== undefined && charCount > 0 && (
            <span>{formatNumber(charCount)} chars</span>
          )}
        </div>
      )}
    </div>
  )
}
