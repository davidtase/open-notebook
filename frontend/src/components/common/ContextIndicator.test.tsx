import { render, screen, fireEvent } from '@testing-library/react'
import { describe, it, expect, vi } from 'vitest'
import { TooltipProvider } from '@/components/ui/tooltip'
import { ContextIndicator } from './ContextIndicator'

function renderIndicator(props: Partial<React.ComponentProps<typeof ContextIndicator>> = {}) {
  return render(
    <TooltipProvider>
      <ContextIndicator sourcesInsights={0} sourcesFull={1} notesCount={0} tokenCount={0} {...props} />
    </TooltipProvider>
  )
}

describe('ContextIndicator search passages switch', () => {
  it('shows the switch with Full sources and a handler, reflecting the state', () => {
    renderIndicator({ searchPassages: true, onSearchPassagesChange: vi.fn() })
    const sw = screen.getByRole('switch', { name: 'chat.searchPassages' })
    expect(sw).toHaveAttribute('aria-checked', 'true')
    // search mode: token count shown even when 0 (passages come per question)
    expect(screen.getByText('0 tokens')).toBeInTheDocument()
  })

  it('toggles through the handler', () => {
    const onChange = vi.fn()
    renderIndicator({ searchPassages: true, onSearchPassagesChange: onChange })
    fireEvent.click(screen.getByRole('switch'))
    expect(onChange).toHaveBeenCalledWith(false)
  })

  it('off state shows the full token count', () => {
    renderIndicator({ searchPassages: false, onSearchPassagesChange: vi.fn(), tokenCount: 24918 })
    expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'false')
    expect(screen.getByText('24.9K tokens')).toBeInTheDocument()
  })

  it('is hidden without Full sources', () => {
    renderIndicator({ sourcesFull: 0, sourcesInsights: 1, searchPassages: true, onSearchPassagesChange: vi.fn() })
    expect(screen.queryByRole('switch')).not.toBeInTheDocument()
  })

  it('is hidden without a handler (source chat)', () => {
    renderIndicator({ searchPassages: true })
    expect(screen.queryByRole('switch')).not.toBeInTheDocument()
  })
})
