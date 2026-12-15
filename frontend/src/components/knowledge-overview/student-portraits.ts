import { inject, onScopeDispose, provide, ref, watch, type InjectionKey } from 'vue'
import { onRemoteApiDataWritten } from '../../api/client'
import { getMechanismProfile, type MechanismProfile } from '../../api/cause-overview'
import type { TrainingOverview } from '../../api/training'

const recentLimit = 12
const lifetimeMs = 60_000
const portraitsKey: InjectionKey<ReturnType<typeof createPortraits>> = Symbol('student-portraits')

interface PortraitEntry {
  request: Promise<MechanismProfile>
  controller?: AbortController
  expires: number
}

// 只在当前名单内共享。切人时保留刚发出的请求，切回时复用；换名单或收到写入通知时一并失效。
function createPortraits() {
  const revision = ref(0)
  const entries = new Map<string, PortraitEntry>()

  function discard(key: string) {
    entries.get(key)?.controller?.abort()
    entries.delete(key)
  }
  function clear() {
    for (const key of entries.keys()) discard(key)
    revision.value++
  }
  window.addEventListener('api-data-written', clear)
  onScopeDispose(() => window.removeEventListener('api-data-written', clear))
  onScopeDispose(onRemoteApiDataWritten(clear))
  onScopeDispose(clear)

  function read(studentId: number, sessionIds: number[], inspector = false) {
    const key = [inspector, studentId, ...sessionIds].join(':')
    const cached = entries.get(key)
    if (cached && cached.expires > Date.now()) {
      entries.delete(key)
      entries.set(key, cached)
      return cached.request
    }
    if (cached) discard(key)
    // 连按方向键时只保留当前和上一人的未完成请求，避免排队拖慢最后选中的学生。
    const pending = [...entries].filter(([, entry]) => entry.controller)
    if (pending.length >= 2) discard(pending[0]![0])
    if (entries.size >= recentLimit) discard(entries.keys().next().value!)
    const controller = new AbortController()
    const request = getMechanismProfile(studentId, sessionIds, controller.signal, inspector)
    const entry: PortraitEntry = { request, controller, expires: Infinity }
    entries.set(key, entry)
    void request.then(() => {
      entry.controller = undefined
      entry.expires = Date.now() + lifetimeMs
    }, () => {
      if (entries.get(key) === entry) entries.delete(key)
    })
    return request
  }
  return { read, revision, clear }
}

export function provideStudentPortraits(overview: () => TrainingOverview) {
  const portraits = createPortraits()
  watch(overview, portraits.clear)
  provide(portraitsKey, portraits)
}

export function useStudentPortraits() {
  return inject(portraitsKey, createPortraits, true)
}
