import { ref } from 'vue'

type ExamReadState = 'idle' | 'loading' | 'ready' | 'empty' | 'error' | 'stale-error'
type ExamReadOutcome = 'loaded' | 'failed' | 'superseded'

export function createExamResourceRead<T>(options: {
  clear: () => void
  apply: (value: T, sessionId: number) => 'ready' | 'empty'
  errorMessage: (error: unknown) => string
  isCancelled?: (error: unknown) => boolean
}) {
  const sessionId = ref<number | null>(null)
  const state = ref<ExamReadState>('idle')
  const errorMessage = ref('')
  const updatedAt = ref<string | null>(null)
  let controller: AbortController | null = null
  let scopeVersion = 0
  let lastSuccess: 'ready' | 'empty' | null = null

  function setScope(nextSessionId: number | null) {
    scopeVersion += 1
    sessionId.value = nextSessionId
    lastSuccess = null
    updatedAt.value = null
    options.clear()
  }

  function captureScope(): () => boolean {
    const version = scopeVersion
    return () => scopeVersion === version
  }

  function reset() {
    controller?.abort()
    controller = null
    setScope(null)
    state.value = 'idle'
    errorMessage.value = ''
  }

  async function load(
    nextSessionId: number,
    request: (signal: AbortSignal) => Promise<T>,
  ): Promise<ExamReadOutcome> {
    if (!Number.isSafeInteger(nextSessionId) || nextSessionId <= 0) throw new Error('Invalid session id')
    controller?.abort()
    const next = new AbortController()
    controller = next
    if (sessionId.value !== nextSessionId) setScope(nextSessionId)
    const isCurrent = () => controller === next && !next.signal.aborted && sessionId.value === nextSessionId
    state.value = 'loading'
    errorMessage.value = ''

    try {
      const value = await request(next.signal)
      if (!isCurrent()) return 'superseded'
      lastSuccess = options.apply(value, nextSessionId)
      state.value = lastSuccess
      updatedAt.value = new Date().toISOString()
      return 'loaded'
    } catch (error) {
      if (!isCurrent()) return 'superseded'
      if (options.isCancelled?.(error)) {
        state.value = lastSuccess ?? 'idle'
        return 'superseded'
      }
      state.value = lastSuccess === null ? 'error' : 'stale-error'
      errorMessage.value = options.errorMessage(error)
      return 'failed'
    } finally {
      if (controller === next) controller = null
    }
  }

  return { sessionId, state, errorMessage, updatedAt, captureScope, load, reset }
}
