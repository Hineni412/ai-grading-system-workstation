import { computed, onScopeDispose, reactive, ref, watch } from 'vue'
import { defineStore } from 'pinia'
import { readLocalPreference, writeLocalPreference } from '../lib/local-preferences'

import { ApiError } from '../api/errors'
import { jobApi, JOB_STATUSES, subscribeTaskUpdates, type JobResponse, TERMINAL_JOB_STATUSES } from '../api/jobs'

export const JOB_STORAGE_KEY = 'ai-grading:tracked-jobs:v1'

export interface PersistedJobReference {
  id: number
  jobType: string
  trackedAt: string
  terminal?: true
  readAt?: string
  dismissedAt?: string
  mutedStatus?: JobResponse['status']
}

interface JobSyncError {
  kind: 'not_found' | 'network' | 'server' | 'other'
  message: string
  requestId: string
}

function isPersistedReference(value: unknown): value is PersistedJobReference {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const candidate = value as Record<string, unknown>
  return (
    Number.isSafeInteger(candidate.id) &&
    Number(candidate.id) > 0 &&
    typeof candidate.jobType === 'string' &&
    candidate.jobType.length > 0 &&
    typeof candidate.trackedAt === 'string' &&
    candidate.trackedAt.length > 0 &&
    (candidate.readAt === undefined || (typeof candidate.readAt === 'string' && Number.isFinite(Date.parse(candidate.readAt)))) &&
    (candidate.dismissedAt === undefined || (typeof candidate.dismissedAt === 'string' && Number.isFinite(Date.parse(candidate.dismissedAt)))) &&
    (candidate.mutedStatus === undefined || JOB_STATUSES.some(status => status === candidate.mutedStatus)) &&
    (candidate.terminal === undefined || candidate.terminal === true)
  )
}

function safeSyncError(error: unknown): JobSyncError {
  const kind = error instanceof ApiError && (
    error.kind === 'not_found' || error.kind === 'network' || error.kind === 'server'
  ) ? error.kind : 'other'
  return {
    kind,
    message: kind === 'not_found' ? '该任务已无法恢复' : '任务状态暂时无法更新',
    requestId: error instanceof ApiError ? error.requestId : '',
  }
}

function shouldReplaceJob(current: JobResponse | undefined, next: JobResponse): boolean {
  if (!current) return true
  const currentTerminal = TERMINAL_JOB_STATUSES.has(current.status)
  const nextTerminal = TERMINAL_JOB_STATUSES.has(next.status)
  if (nextTerminal !== currentTerminal) return nextTerminal
  if (!currentTerminal && next.status === 'queued' && current.status !== 'queued') return false
  const currentTime = Date.parse(current.updated_at)
  const nextTime = Date.parse(next.updated_at)
  if (Number.isFinite(currentTime) && Number.isFinite(nextTime)) {
    if (nextTime > currentTime) return true
    if (nextTime < currentTime) return false
  }
  if (next.cancel_requested !== current.cancel_requested) return next.cancel_requested
  return true
}

interface JobRead {
  controller: AbortController
  promise: Promise<void>
}

export const useJobStore = defineStore('jobs', () => {
  const jobs = ref<Record<number, JobResponse>>({})
  const syncErrors = ref<Record<number, JobSyncError>>({})
  const announcements = ref<number[]>([])
  const completions = ref<{ id: number; live: boolean }[]>([])
  const references = reactive(new Map<number, PersistedJobReference>())
  const activeIds = computed(() => [...references.values()].filter(ref => !ref.terminal).map(ref => ref.id))
  const inFlight = new Map<number, JobRead>()
  const cancellations = new Map<number, JobRead>()
  const changedIds = new Set<number>()
  let unsubscribe: (() => void) | undefined
  let flushing = false
  let initialized = false
  let restoring = false
  let initializationPromise: Promise<void> | undefined

  function persistReferences(): void {
    if (!references.size) writeLocalPreference(JOB_STORAGE_KEY, null)
    else writeLocalPreference(
      JOB_STORAGE_KEY,
      JSON.stringify([...references.values()].sort((left, right) => left.id - right.id)),
    )
  }

  function readReferences(): void {
    const raw = readLocalPreference(JOB_STORAGE_KEY)
    if (!raw) return
    try {
      const parsed: unknown = JSON.parse(raw)
      if (!Array.isArray(parsed)) throw new Error('invalid index')
      const now = Date.now()
      for (const reference of parsed.filter(isPersistedReference)) {
        if (references.has(reference.id) || (reference.dismissedAt && now - Date.parse(reference.dismissedAt) >= 86_400_000)) continue
        const { id, jobType, trackedAt, terminal, readAt, dismissedAt, mutedStatus } = reference
        references.set(id, { id, jobType, trackedAt, terminal, readAt, dismissedAt, mutedStatus })
      }
      persistReferences()
    } catch {
      writeLocalPreference(JOB_STORAGE_KEY, null)
    }
  }

  function trackResultJobs(job: JobResponse): void {
    if (!['question_import', 'tagging_sync', 'question_bank_sync', 'config_generation'].includes(job.job_type)) return
    for (const [field, jobType] of [['question_bank_sync_job_id', 'question_bank_sync'], ['chapter_type_job_id', 'chapter_type_organize']] as const) {
      const id = Number(job.result[field])
      if (!Number.isSafeInteger(job.result[field]) || id <= 0 || id === job.id || jobs.value[id]) continue
      if (!references.has(id)) {
        references.set(id, { id, jobType, trackedAt: new Date().toISOString() })
        persistReferences()
      }
      void refresh(id)
    }
  }

  function accept(job: JobResponse): void {
    const id = job.id
    const previous = jobs.value[id]
    const reference = references.get(id)
    delete syncErrors.value[id]
    if (!reference || !shouldReplaceJob(previous, job)) return
    const terminal = TERMINAL_JOB_STATUSES.has(job.status)
    const wasActive = previous ? !TERMINAL_JOB_STATUSES.has(previous.status) : !reference.terminal
    jobs.value[id] = job
    if (terminal && wasActive) {
      completions.value.push({ id, live: !restoring && previous !== undefined })
      const path = /question|tag|taxonomy|skill|chapter_type|classification/.test(job.job_type) ? '/api/question-bank/background'
        : /training_assessment|training_evidence/.test(job.job_type) ? '/api/training/submissions/background'
          : /grading|class_analysis/.test(job.job_type) ? '/api/sessions/background' : ''
      if (path && typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('api-data-written', { detail: path }))
      }
    }
    // 只收起当时的状态。任务恢复或结束后，新的进度和结果仍可见。
    const changed = reference.mutedStatus !== undefined && reference.mutedStatus !== job.status
    if (terminal !== (reference.terminal === true) || changed) {
      references.set(id, { ...reference, terminal: terminal ? true : undefined, mutedStatus: changed ? undefined : reference.mutedStatus })
      persistReferences()
    }
    trackResultJobs(job)
  }

  function remove(id: number): void {
    inFlight.delete(id)
    cancellations.get(id)?.controller.abort()
    cancellations.delete(id)
    references.delete(id)
    delete jobs.value[id]
    delete syncErrors.value[id]
    persistReferences()
  }

  function readBatch(ids: number[]): Promise<void> {
    const controller = new AbortController()
    const current = (id: number) => !controller.signal.aborted && inFlight.get(id) === request
    const request: JobRead = { controller, promise: Promise.resolve().then(async () => {
      try {
        if (ids.length === 1) {
          const id = ids[0]!
          const job = await jobApi.getJob(id, controller.signal)
          if (current(id)) accept(job)
          return
        }
        const records = await jobApi.getJobStatusBatch(ids, controller.signal)
        for (const item of records) {
          if (!current(item.id)) continue
          if (item.job) accept(item.job)
          else remove(item.id)
        }
      } catch (error) {
        const failure = safeSyncError(error)
        for (const id of ids) {
          if (!current(id)) continue
          if (failure.kind === 'not_found' && ids.length === 1) remove(id)
          else syncErrors.value[id] = failure
        }
      } finally {
        for (const id of ids) if (inFlight.get(id) === request) inFlight.delete(id)
      }
    }) }
    for (const id of ids) inFlight.set(id, request)
    return request.promise
  }

  async function refreshMany(ids: number[]): Promise<void> {
    const toRead: number[] = []
    const requests = new Set<Promise<void>>()
    for (const id of ids) {
      if (!references.has(id)) continue
      const pending = inFlight.get(id)
      if (pending) requests.add(pending.promise)
      else toRead.push(id)
    }
    for (let offset = 0; offset < toRead.length; offset += 50) {
      requests.add(readBatch(toRead.slice(offset, offset + 50)))
    }
    await Promise.all(requests)
  }

  function refresh(id: number): Promise<void> {
    return refreshMany([id])
  }

  function enqueueChanges(ids: number[]): void {
    for (const id of ids) changedIds.add(id)
    if (flushing || !changedIds.size) return
    flushing = true
    queueMicrotask(async () => {
      try {
        while (changedIds.size) {
          const pending = [...changedIds]
          changedIds.clear()
          // An earlier read may have started before this change was committed.
          await Promise.all(pending.map(id => inFlight.get(id)?.promise))
          await refreshMany(pending)
        }
      } finally { flushing = false }
    })
  }

  watch(activeIds, (ids, previous) => {
    if (!ids.length) {
      unsubscribe?.()
      unsubscribe = undefined
      return
    }
    if (unsubscribe) {
      enqueueChanges(ids.filter(id => !previous.includes(id)))
      return
    }
    unsubscribe = subscribeTaskUpdates(updates => {
      if (updates === null) enqueueChanges(activeIds.value)
      else enqueueChanges(updates.flatMap(update => {
        if (update[0] !== 'job') return []
        const reference = references.get(update[1])
        return reference && (!reference.terminal || jobs.value[reference.id]) ? [reference.id] : []
      }))
    }, () => {
      for (const id of activeIds.value) syncErrors.value[id] ??= safeSyncError(null)
    })
  })

  function initialize(): Promise<void> {
    if (initialized) return Promise.resolve()
    if (initializationPromise) return initializationPromise
    const attempt = (async () => {
      restoring = true
      try {
        readReferences()
        try {
          const active = await jobApi.listActiveJobs()
          for (const item of active.items) {
            if (references.has(item.id)) continue
            references.set(item.id, { id: item.id, jobType: item.job_type, trackedAt: new Date().toISOString() })
          }
          persistReferences()
        } catch { /* 已有引用仍可恢复。 */ }
        await refreshMany([...references.values()]
          .filter(ref => !ref.terminal || (!ref.readAt && !ref.dismissedAt)).map(ref => ref.id))
        initialized = true
      } finally {
        restoring = false
        initializationPromise = undefined
      }
    })()
    initializationPromise = attempt
    return attempt
  }

  async function refreshTracked(
    matches: (reference: PersistedJobReference) => boolean,
    options: { refreshLoaded?: boolean } = {},
  ): Promise<void> {
    await initialize()
    await refreshMany([...references.values()]
      .filter(ref => matches(ref) && (options.refreshLoaded || !jobs.value[ref.id])).map(ref => ref.id))
  }

  function track(job: JobResponse, options?: { announce?: boolean }): void {
    const isNew = !references.has(job.id)
    if (isNew) {
      const trackedAt = new Date().toISOString()
      const terminal = TERMINAL_JOB_STATUSES.has(job.status)
      references.set(job.id, {
        id: job.id, jobType: job.job_type, trackedAt,
        ...(terminal ? { terminal: true, readAt: trackedAt } : {}),
      })
      persistReferences()
    }
    accept(job)
    const age = Date.now() - Date.parse(job.created_at)
    if (isNew && options?.announce !== false && age >= 0 && age <= 15_000) announce(job.id)
  }

  function cancel(id: number): Promise<void> {
    const pending = cancellations.get(id)
    if (pending) return pending.promise
    const current = jobs.value[id]
    if (!current || !references.has(id)) return Promise.reject(new Error('Job is not tracked'))
    if (TERMINAL_JOB_STATUSES.has(current.status)) return Promise.reject(new Error('Job is already complete'))
    const controller = new AbortController()
    const request: JobRead = { controller, promise: Promise.resolve().then(async () => {
      try {
        const next = await jobApi.cancelJob(id, controller.signal)
        if (!controller.signal.aborted && references.has(id)) accept(next)
      } catch (error) {
        if (!controller.signal.aborted && references.has(id)) syncErrors.value[id] = safeSyncError(error)
      } finally {
        if (cancellations.get(id) === request) cancellations.delete(id)
      }
    }) }
    cancellations.set(id, request)
    return request.promise
  }

  function announce(id: number): void {
    const job = jobs.value[id]
    if (job && !TERMINAL_JOB_STATUSES.has(job.status)) announcements.value.push(id)
  }

  function markRead(id: number): void {
    const reference = references.get(id)
    if (!reference || reference.readAt) return
    references.set(id, { ...reference, readAt: new Date().toISOString() })
    persistReferences()
  }

  function dismiss(ids: number[]): void {
    const now = new Date().toISOString()
    let changed = false
    for (const id of ids) {
      const reference = references.get(id)
      if (!reference?.terminal || reference.dismissedAt) continue
      references.set(id, { ...reference, dismissedAt: now })
      changed = true
    }
    if (changed) persistReferences()
  }

  function setMuted(ids: number[], muted: boolean): void {
    for (const id of ids) {
      const reference = references.get(id)
      const job = jobs.value[id]
      if (!reference || !job || reference.dismissedAt) continue
      references.set(id, { ...reference, mutedStatus: muted ? job.status : undefined })
    }
    persistReferences()
  }

  onScopeDispose(() => {
    unsubscribe?.()
    changedIds.clear()
    for (const request of new Set([...inFlight.values(), ...cancellations.values()])) request.controller.abort()
    inFlight.clear()
    cancellations.clear()
  })

  return {
    jobs, syncErrors, references, announcements, completions,
    initialize, track, announce, markRead, dismiss, refresh, refreshTracked, cancel, remove, setMuted,
  }
})
