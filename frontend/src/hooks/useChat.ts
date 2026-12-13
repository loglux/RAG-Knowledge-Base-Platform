import { useState, useCallback, useEffect } from 'react'
import { toast } from 'sonner'
import { apiClient } from '../services/api'
import type { ChatMessage, ChatRequest, ConversationSummary } from '../types/index'

const CONVERSATION_KEY_PREFIX = 'chat_conversation_'
export function useChat(kbId: string) {
  const conversationKey = `${CONVERSATION_KEY_PREFIX}${kbId}`

  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [conversationId, setConversationId] = useState<string | null>(() => {
    try {
      return localStorage.getItem(conversationKey)
    } catch {
      return null
    }
  })
  const [conversations, setConversations] = useState<ConversationSummary[]>([])
  const [conversationsLoading, setConversationsLoading] = useState(false)
  const [isLoading, setIsLoading] = useState(false)
  const [isStreaming, setIsStreaming] = useState(false)
  const [streamStatus, setStreamStatus] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [forceNewChat, setForceNewChat] = useState(false)

  useEffect(() => {
    let isMounted = true

    const loadConversations = async () => {
      if (!kbId) return
      setConversationsLoading(true)
      try {
        const list = await apiClient.listConversations(kbId)
        if (!isMounted) return
        setConversations(list)

        if (conversationId) {
          const stillExists = list.some((convo) => convo.id === conversationId)
          if (!stillExists) {
            setConversationId(null)
            setMessages([])
            try {
              localStorage.removeItem(conversationKey)
            } catch (removeError) {
              console.error('Failed to clear conversation id:', removeError)
            }
          }
          return
        }

        if (forceNewChat) {
          return
        }

        let storedId: string | null = null
        try {
          storedId = localStorage.getItem(conversationKey)
        } catch {
          storedId = null
        }

        const preferred = list.find((convo) => convo.id === storedId) ?? list[0]
        if (!preferred) {
          setMessages([])
          return
        }

        setConversationId(preferred.id)
        try {
          localStorage.setItem(conversationKey, preferred.id)
        } catch (e) {
          console.error('Failed to persist conversation id:', e)
        }
      } catch (e) {
        console.error('Failed to load conversations:', e)
        toast.error('Failed to load conversations', {
          description: e instanceof Error ? e.message : undefined,
        })
      } finally {
        if (isMounted) {
          setConversationsLoading(false)
        }
      }
    }

    if (kbId) {
      loadConversations()
    }

    return () => {
      isMounted = false
    }
  }, [kbId, conversationId, conversationKey, forceNewChat])

  useEffect(() => {
    let isMounted = true

    const loadConversationMessages = async () => {
      if (!conversationId) {
        setMessages([])
        return
      }
      try {
        const history = await apiClient.getConversationMessages(conversationId)
        if (!isMounted) return
        setMessages(history.map(msg => ({
          id: msg.id,
          role: msg.role,
          content: msg.content,
          sources: msg.sources,
          timestamp: msg.timestamp,
          message_index: msg.message_index,
          model: msg.model,
          use_self_check: msg.use_self_check,
          prompt_version_id: msg.prompt_version_id,
          rating: msg.rating ?? 0,
          rating_comment: msg.rating_comment ?? null,
        })))
      } catch (e) {
        console.error('Failed to load conversation history:', e)
        toast.error('Failed to load conversation history', {
          description: e instanceof Error ? e.message : undefined,
        })
        if (conversationId) {
          setConversationId(null)
          try {
            localStorage.removeItem(conversationKey)
          } catch (removeError) {
            console.error('Failed to clear conversation id:', removeError)
          }
        }
      }
    }

    loadConversationMessages()

    return () => {
      isMounted = false
    }
  }, [conversationId, conversationKey])

  const refreshConversations = useCallback(async () => {
    if (!kbId) return
    try {
      const list = await apiClient.listConversations(kbId)
      setConversations(list)
    } catch (e) {
      console.error('Failed to refresh conversations:', e)
    }
  }, [kbId])

  const selectConversation = useCallback((id: string) => {
    setForceNewChat(false)
    setConversationId(id)
    try {
      localStorage.setItem(conversationKey, id)
    } catch (e) {
      console.error('Failed to persist conversation id:', e)
    }
  }, [conversationKey])

  const sendMessage = useCallback(
    async (
      question: string,
      topK = 5,
      temperature = 0.7,
      retrievalMode: 'dense' | 'hybrid' = 'dense',
      lexicalTopK?: number,
      hybridDenseWeight?: number,
      hybridLexicalWeight?: number,
      bm25MatchMode?: string | null,
      bm25MinShouldMatch?: number | null,
      bm25UsePhrase?: boolean | null,
      bm25Analyzer?: string | null,
      rerankEnabled = false,
      rerankProvider?: string | null,
      rerankModel?: string | null,
      rerankCandidatePool?: number | null,
      rerankTopN?: number | null,
      rerankMinScore?: number | null,
      maxContextChars?: number,
      scoreThreshold?: number,
      llmModel?: string,
      llmProvider?: string,
      useMmr = false,
      mmrDiversity = 0.5,
      useSelfCheck = false,
      useConversationHistory = true,
      conversationHistoryLimit = 10,
      useDocumentFilter = false,
      documentIds: string[] = [],
      contextExpansion: string[] = [],
      contextWindow = 0
    ) => {
      if (!question.trim()) return

      const userMessage: ChatMessage = {
        role: 'user',
        content: question,
        timestamp: new Date().toISOString(),
      }

      setMessages((prev) => [...prev, userMessage])
      setIsLoading(true)
      setError(null)

      // The partial answer is tied to its own question, so switching chats drops it.
      let draft: ChatMessage | null = null

      try {
        const wasNewConversation = !conversationId
        const request: ChatRequest = {
          question,
          knowledge_base_id: kbId,
          conversation_id: conversationId || undefined,
          top_k: topK,
          temperature,
          retrieval_mode: retrievalMode,
          lexical_top_k: lexicalTopK,
          hybrid_dense_weight: hybridDenseWeight,
          hybrid_lexical_weight: hybridLexicalWeight,
          bm25_match_mode: bm25MatchMode ?? undefined,
          bm25_min_should_match: bm25MinShouldMatch ?? undefined,
          bm25_use_phrase: bm25UsePhrase ?? undefined,
          bm25_analyzer: bm25Analyzer ?? undefined,
          rerank_enabled: rerankEnabled,
          rerank_provider: rerankProvider ?? undefined,
          rerank_model: rerankModel ?? undefined,
          rerank_candidate_pool: rerankCandidatePool ?? undefined,
          rerank_top_n: rerankTopN ?? undefined,
          rerank_min_score: rerankMinScore ?? undefined,
          max_context_chars: maxContextChars,
          score_threshold: scoreThreshold,
          llm_model: llmModel,
          llm_provider: llmProvider,
          use_mmr: useMmr,
          mmr_diversity: mmrDiversity,
          use_self_check: useSelfCheck,
          use_conversation_history: useConversationHistory,
          conversation_history_limit: conversationHistoryLimit,
          use_document_filter: useDocumentFilter,
          document_ids: useDocumentFilter ? documentIds : undefined,
          context_expansion: contextExpansion.length > 0 ? contextExpansion : undefined,
          context_window: contextExpansion.includes('window') ? contextWindow : undefined,
        }

        let text = ''
        const response = await apiClient.chatStream(request, {
          onStatus: setStreamStatus,
          onToken: (piece) => {
            text += piece
            const previous = draft
            const next: ChatMessage = {
              role: 'assistant',
              content: text,
              timestamp: previous?.timestamp ?? new Date().toISOString(),
            }
            draft = next
            setIsStreaming(true)
            setMessages((prev) => {
              if (previous) return prev.map((m) => (m === previous ? next : m))
              return prev.includes(userMessage) ? [...prev, next] : prev
            })
          },
        })

        if (response.conversation_id && response.conversation_id !== conversationId) {
          setForceNewChat(false)
          setConversationId(response.conversation_id)
          try {
            localStorage.setItem(conversationKey, response.conversation_id)
          } catch (e) {
            console.error('Failed to persist conversation id:', e)
          }
        }
        refreshConversations()
        if (wasNewConversation) {
          refreshConversations()
        }

        const assistantMessage: ChatMessage = {
          id: response.assistant_message_id,
          role: 'assistant',
          content: response.answer,
          sources: response.sources,
          timestamp: new Date().toISOString(),
          model: response.model,
          use_mmr: response.use_mmr,
          mmr_diversity: response.mmr_diversity,
          use_self_check: response.use_self_check,
          prompt_version_id: response.prompt_version_id,
        }

        setMessages((prev) => {
          const next = prev.filter((m) => m !== draft)
          if (response.user_message_id) {
            for (let i = next.length - 1; i >= 0; i -= 1) {
              if (next[i].role === 'user' && !next[i].id) {
                next[i] = { ...next[i], id: response.user_message_id }
                break
              }
            }
          }
          next.push(assistantMessage)
          return next
        })
      } catch (err) {
        const errorMessage = err instanceof Error ? err.message : 'Failed to send message'
        setError(errorMessage)

        // Add error message to chat
        const errorChatMessage: ChatMessage = {
          role: 'assistant',
          content: `Error: ${errorMessage}`,
          timestamp: new Date().toISOString(),
        }
        setMessages((prev) => [...prev, errorChatMessage])
      } finally {
        setIsLoading(false)
        setIsStreaming(false)
        setStreamStatus(null)
      }
    },
    [kbId, conversationId, conversationKey, refreshConversations]
  )

  const deleteMessagePair = useCallback(async (messageId: string, pair = true) => {
    if (!conversationId) return
    try {
      const response = await apiClient.deleteConversationMessage(conversationId, messageId, pair)
      const deletedSet = new Set(response.deleted_ids)
      setMessages((prev) => prev.filter((msg) => !msg.id || !deletedSet.has(msg.id)))
    } catch (e) {
      console.error('Failed to delete chat message:', e)
      toast.error('Failed to delete message', {
        description: e instanceof Error ? e.message : undefined,
      })
    }
  }, [conversationId])

  const startNewChat = useCallback(() => {
    setMessages([])
    setError(null)
    setForceNewChat(true)
    try {
      localStorage.removeItem(conversationKey)
      setConversationId(null)
    } catch (e) {
      console.error('Failed to clear chat history:', e)
    }
  }, [conversationKey])

  const deleteConversation = useCallback(async (id: string) => {
    try {
      await apiClient.deleteConversation(id)
      if (id === conversationId) {
        setConversationId(null)
        setMessages([])
        try {
          localStorage.removeItem(conversationKey)
        } catch (e) {
          console.error('Failed to clear conversation id:', e)
        }
      }
      refreshConversations()
    } catch (e) {
      console.error('Failed to delete conversation:', e)
      toast.error('Failed to delete conversation', {
        description: e instanceof Error ? e.message : undefined,
      })
    }
  }, [conversationId, conversationKey, refreshConversations])

  const renameConversation = useCallback(async (id: string, title: string | null) => {
    try {
      await apiClient.updateConversationTitle(id, { title })
      refreshConversations()
    } catch (e) {
      console.error('Failed to rename conversation:', e)
      toast.error('Failed to rename conversation', {
        description: e instanceof Error ? e.message : undefined,
      })
    }
  }, [refreshConversations])

  const rateMessage = useCallback(
    async (messageId: string, rating: -1 | 0 | 1) => {
      if (!conversationId) return
      // Optimistic local update — the click feels instant and the API call
      // either confirms or reverts.
      const previous = messages.find((m) => m.id === messageId)?.rating ?? 0
      setMessages((prev) =>
        prev.map((m) => (m.id === messageId ? { ...m, rating } : m))
      )
      try {
        const updated = await apiClient.rateMessage(conversationId, messageId, rating)
        setMessages((prev) =>
          prev.map((m) =>
            m.id === messageId
              ? { ...m, rating: updated.rating ?? 0, rating_comment: updated.rating_comment ?? null }
              : m
          )
        )
        // Brief confirmation so the user actually sees the click did something —
        // emojis on Windows/Linux don't always honour CSS color, so the border
        // and background change might still be subtle.
        if (rating === 1) toast.success('Marked as helpful 👍')
        else if (rating === -1) toast('Flagged for review 👎')
        else toast('Rating cleared')
      } catch (e) {
        // Revert on failure.
        setMessages((prev) =>
          prev.map((m) => (m.id === messageId ? { ...m, rating: previous } : m))
        )
        console.error('Failed to set message rating:', e)
        toast.error('Failed to save rating', {
          description: e instanceof Error ? e.message : undefined,
        })
      }
    },
    [conversationId, messages]
  )

  return {
    conversations,
    conversationsLoading,
    messages,
    isLoading,
    isStreaming,
    streamStatus,
    error,
    setError,
    sendMessage,
    deleteMessagePair,
    startNewChat,
    deleteConversation,
    renameConversation,
    selectConversation,
    rateMessage,
    conversationId,
  }
}
