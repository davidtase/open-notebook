import { create } from 'zustand'
import { persist } from 'zustand/middleware'

interface ChatRetrievalState {
  // Notebook chat: send only the most relevant passages of "Full" sources
  // (context mode "search") instead of their whole text.
  searchPassages: boolean
  setSearchPassages: (value: boolean) => void
}

export const useChatRetrievalStore = create<ChatRetrievalState>()(
  persist(
    (set) => ({
      searchPassages: true,
      setSearchPassages: (value) => set({ searchPassages: value }),
    }),
    {
      name: 'chat-retrieval-storage',
    }
  )
)
