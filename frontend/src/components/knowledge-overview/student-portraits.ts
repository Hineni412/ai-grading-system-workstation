import { inject, onScopeDispose, provide, ref, watch, type InjectionKey } from 'vue'
import { onRemoteApiDataWritten } from '../../api/client'
import { getMechanismProfile, type MechanismProfile } from '../../api/cause-overview'
import type { TrainingOverview, TrainingOverviewStudent } from '../../api/training'

const recentLimit = 24
const lifetimeMs = 60_000
const portraitsKey: InjectionKey<ReturnType<typeof createPortraits>> = Symbol('student-portraits')

interface PortraitEntry {
  request: Promise<MechanismProfile | null>
  value?: MechanismProfile
  controller?: AbortController
  prefetch: boolean
  expires: number
}

// 只在当前名单内共享。切人时保留刚发出的请求，切回时复用；换名单或收到写入通知时一并失效。
function createPortraits() {
  const revision = ref(0)
  const entries = new Map<string, PortraitEntry>()
  let hoverTimer: number | undefined

  function discard(key: string) {
    entries.get(key)?.controller?.abort()
    entries.delete(key)
  }
  function clear() {
    window.clearTimeout(hoverTimer)
    for (const key of entries.keys()) discard(key)
    revision.value++
  }
  window.addEventListener('api-data-written', clear)
  onScopeDispose(() => window.removeEventListener('api-data-written', clear))
  onScopeDispose(onRemoteApiDataWritten(clear))
  onScopeDispose(clear)

  function load(studentId: number, sessionIds: number[], inspector: boolean, prefetch: boolean) {
    const key = [inspector, studentId, ...sessionIds].join(':')
    const cached = entries.get(key)
    if (cached && cached.expires > Date.now()) {
      if (!prefetch) cached.prefetch = false
      entries.delete(key)
      entries.set(key, cached)
      return cached
    }
    if (cached) discard(key)
    // 预读不能取消点选中的学生。连续切换时优先释放还没用到的预读请求。
    const pending = [...entries].filter(([, entry]) => entry.controller)
    if (pending.length >= 3) {
      if (prefetch) return
      discard((pending.find(([, entry]) => entry.prefetch) ?? pending[0]!)[0])
    }
    if (entries.size >= recentLimit) discard([...entries].find(([, entry]) => entry.value)![0])
    const controller = new AbortController()
    const request = getMechanismProfile(studentId, sessionIds, controller.signal, inspector, prefetch)
      .then(value => {
        // 预读只取已发布内容。等待期间恰好点中了该生，才回退到实时计算。
        if (!value && prefetch && !entry.prefetch && !controller.signal.aborted) {
          return getMechanismProfile(studentId, sessionIds, controller.signal, inspector)
        }
        return value
      })
    const entry: PortraitEntry = { request, controller, prefetch, expires: Infinity }
    entries.set(key, entry)
    function remove() {
      if (entries.get(key) === entry) entries.delete(key)
    }
    void request.then(value => {
      if (!value) return remove()
      entry.value = value
      entry.controller = undefined
      entry.expires = Date.now() + lifetimeMs
    }, remove)
    return entry
  }
  function read(studentId: number, sessionIds: number[], inspector = false) {
    const entry = load(studentId, sessionIds, inspector, false)!
    return entry.value ?? entry.request
  }
  function prefetch(student?: TrainingOverviewStudent) {
    if (!student?.exam_positions.length) return
    return load(Number(student.student_id), student.exam_positions.map(p => p.session_id), true, true)
  }
  function hover(student?: TrainingOverviewStudent) {
    window.clearTimeout(hoverTimer)
    if (student) hoverTimer = window.setTimeout(() => prefetch(student), 16)
  }
  return { read, prefetch, hover, revision, clear }
}

export function provideStudentPortraits(overview: () => TrainingOverview) {
  const portraits = createPortraits()
  watch(overview, portraits.clear)
  provide(portraitsKey, portraits)
  return portraits
}

export function useStudentPortraits() {
  return inject(portraitsKey, createPortraits, true)
}
