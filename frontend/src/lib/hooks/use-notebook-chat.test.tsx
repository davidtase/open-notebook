import { ReactNode } from 'react'
import { renderHook, waitFor, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useNotebookChat } from './use-notebook-chat'
import { chatApi } from '@/lib/api/chat'
import { useChatRetrievalStore } from '@/lib/stores/chat-retrieval-store'
import type { SourceListResponse, NoteResponse } from '@/lib/types/api'

vi.mock('@/lib/api/chat', () => ({
  chatApi: {
    listSessions: vi.fn(),
    getSession: vi.fn(),
    buildContext: vi.fn(),
  },
}))

vi.mock('@/lib/hooks/use-translation', () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}))

vi.mock('sonner', () => ({
  toast: { error: vi.fn(), success: vi.fn() },
}))

function wrapper({ children }: { children: ReactNode }) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
}

const sources = [{ id: 'source:a' }, { id: 'source:b' }] as unknown as SourceListResponse[]
const notes: NoteResponse[] = []
const contextSelections = { sources: { 'source:a': 'full', 'source:b': 'insights' }, notes: {} } as never

function lastConfig() {
  const calls = vi.mocked(chatApi.buildContext).mock.calls
  return calls[calls.length - 1][0].context_config
}

describe('useNotebookChat context mapping', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(chatApi.listSessions).mockResolvedValue([])
    vi.mocked(chatApi.buildContext).mockResolvedValue({ context: { sources: [], notes: [] }, token_count: 0, char_count: 0 })
  })

  it('maps Full sources to "search" when Search passages is on', async () => {
    act(() => useChatRetrievalStore.getState().setSearchPassages(true))
    renderHook(() => useNotebookChat({ notebookId: 'notebook:1', sources, notes, contextSelections }), { wrapper })
    await waitFor(() => expect(chatApi.buildContext).toHaveBeenCalled())
    expect(lastConfig().sources).toEqual({ 'source:a': 'search', 'source:b': 'insights' })
  })

  it('maps Full sources to "full content" when off, and rebuilds on toggle', async () => {
    act(() => useChatRetrievalStore.getState().setSearchPassages(false))
    renderHook(() => useNotebookChat({ notebookId: 'notebook:1', sources, notes, contextSelections }), { wrapper })
    await waitFor(() => expect(chatApi.buildContext).toHaveBeenCalled())
    expect(lastConfig().sources['source:a']).toBe('full content')

    act(() => useChatRetrievalStore.getState().setSearchPassages(true))
    await waitFor(() => expect(lastConfig().sources['source:a']).toBe('search'))
  })
})
