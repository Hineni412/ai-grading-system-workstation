import { onRemoteApiDataWritten } from './client'
import { cropUrlWithoutOutline, fetchReviewItems, fetchReviewQuestions } from './review'

// 只有教师点题后才开始读本场答卷。与路由加载并行，交给同一次导航，不能跨次复用。
function start(session: number, question: string) {
  const controller = new AbortController()
  const { signal } = controller
  const images: HTMLImageElement[] = []
  const cancel = () => controller.abort()
  const timeout = window.setTimeout(cancel, 3000)
  const unsubscribe = onRemoteApiDataWritten(cancel)
  window.addEventListener('api-data-written', cancel)
  window.addEventListener('pagehide', cancel)
  window.addEventListener('storage', cancel)
  signal.addEventListener('abort', () => {
    clearTimeout(timeout)
    unsubscribe()
    window.removeEventListener('api-data-written', cancel)
    window.removeEventListener('pagehide', cancel)
    window.removeEventListener('storage', cancel)
    images.length = 0
    if (pending?.cancel === cancel) pending = undefined
  }, { once: true })
  const questions = fetchReviewQuestions(session, { signal, scope: 'all' }).catch(() => null)
  const items = fetchReviewItems(session, question, { signal, scope: 'all' }).then(rows => {
    if (signal.aborted || rows.some(row => row.session_id !== session || row.question_id !== question)) return null
    // 与原有图片元素请求同一 URL。只提前解码，不保存副本，不改变原卷清理和 no-store 规则。
    for (const { media } of rows.slice(0, 2)) {
      const url = cropUrlWithoutOutline(media.crop_url)
      if (media.originals_available === false || !url?.startsWith(`/api/sessions/${session}/`)) continue
      const img = new Image()
      images.push(img)
      img.fetchPriority = 'high'
      img.src = url
      void img.decode().catch(() => {})
    }
    return rows
  }).catch(() => null)
  return { session, question, questions, items, signal, cancel }
}

let pending: ReturnType<typeof start> | undefined

export function openReviewEntry(session: number, question: string) {
  pending?.cancel()
  pending = start(session, question)
  return pending.cancel
}

export function takeReviewEntry(session: number, question: string | null) {
  const entry = pending
  pending = undefined
  if (entry?.session === session && entry.question === question && !entry.signal.aborted) return entry
  entry?.cancel()
  return undefined
}
