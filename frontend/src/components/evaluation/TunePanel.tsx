import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'
import { apiClient } from '../../services/api'
import type { TuneStatus } from '../../types/index'

export function TunePanel({ kbId, onApplied }: { kbId: string; onApplied: () => void }) {
  const [state, setState] = useState<TuneStatus | null>(null)
  const running = state?.status === 'running'
  const applied = useRef(onApplied)

  useEffect(() => {
    applied.current = onApplied
  }, [onApplied])

  useEffect(() => {
    apiClient.getTuneStatus(kbId).then(setState).catch(() => setState(null))
  }, [kbId])

  useEffect(() => {
    if (!running) return
    const timer = window.setInterval(async () => {
      try {
        const next = await apiClient.getTuneStatus(kbId)
        setState(next)
        if (next.status === 'completed' && next.applied) applied.current()
      } catch {
        // keep polling; a single failed request is not the end of the job
      }
    }, 3000)
    return () => window.clearInterval(timer)
  }, [kbId, running])

  const start = async () => {
    const ok = window.confirm(
      'Tune this knowledge base? Test questions are written from your documents and several ' +
        'search settings are compared. This makes a few hundred LLM calls and takes 10-20 minutes.'
    )
    if (!ok) return
    try {
      setState(await apiClient.startTune(kbId))
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Could not start tuning')
    }
  }

  return (
    <div className="card mb-4">
      <div className="flex items-center justify-between gap-4">
        <div>
          <h3 className="text-lg font-semibold text-white">Tune search automatically</h3>
          <p className="text-xs text-gray-400 mt-1">
            One button: finds the search settings that answer best on this knowledge base.
          </p>
        </div>
        <button onClick={start} disabled={running} className="btn-primary whitespace-nowrap">
          {running ? 'Tuning…' : 'Tune this KB'}
        </button>
      </div>

      {running && (
        <p className="text-sm text-gray-300 mt-3">
          {state.stage} ({state.done ?? 0}/{state.total ?? '?'}). You can leave this page.
        </p>
      )}
      {state?.status === 'failed' && <p className="text-sm text-red-400 mt-3">{state.error}</p>}
      {state?.status === 'completed' && state.scores && (
        <div className="text-sm text-gray-300 mt-3">
          <p className="font-medium">
            {state.applied
              ? `Applied: ${state.winner}. New chats use it.`
              : 'Your current settings are already as good as any tested; nothing changed.'}
          </p>
          <ul className="mt-2 text-xs text-gray-400">
            {Object.entries(state.scores)
              .sort((a, b) => b[1] - a[1])
              .map(([name, score]) => (
                <li key={name}>
                  {score.toFixed(2)} · {name}
                </li>
              ))}
          </ul>
          <p className="text-xs text-gray-500 mt-1">Judge score on {state.questions} questions.</p>
        </div>
      )}
    </div>
  )
}
