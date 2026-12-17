import { onScopeDispose, ref, shallowRef } from 'vue'
import { defineStore } from 'pinia'

import { onRemoteApiDataWritten } from '../api/client'
import type { SessionSummary } from '../api/sessions'
import type { RegionReadiness } from '../api/template-regions'
import type { SessionQuestionBankAnalysisStatus } from '../api/session-question-bank-sync'
import type { TrainingPaperListResponse } from '../api/training'
import type { ExamReport, Highlights } from '../components/workbench/workbench-report'
import { isCancelled } from '../api/errors'
import {
  fetchSessionAnomalies,
  fetchWorkbenchOverview,
  type SessionAnomaly,
  type SessionAnomalyResponse,
  type WorkbenchOverview,
} from '../api/workbench'

export type ResourceState = 'idle' | 'loading' | 'ready' | 'empty' | 'stale-error' | 'error'
interface CompletedHome {
  report: ExamReport
  causes?: Highlights
  readiness: RegionReadiness
  analysis: SessionQuestionBankAnalysisStatus
  training: TrainingPaperListResponse
}
export type OverviewLoader = (
  sessionId: number | null,
  curriculumVolumeId: string | null,
  signal: AbortSignal,
) => Promise<WorkbenchOverview>
export type AnomalyLoader = (
  sessionId: number,
  signal: AbortSignal,
  page?: number,
) => Promise<SessionAnomalyResponse>

export const useWorkbenchStore = defineStore('workbench', () => {
  const sessionId = ref<number | null>(null)
  const overview = shallowRef<WorkbenchOverview | null>(null)
  const anomalies = ref<SessionAnomaly[]>([])
  const overviewState = ref<ResourceState>('idle')
  const anomaliesState = ref<ResourceState>('idle')
  const overviewError = ref('')
  const anomaliesError = ref('')
  const overviewUpdatedAt = ref<string | null>(null)
  const anomaliesUpdatedAt = ref<string | null>(null)
  const anomaliesTotal = ref(0)
  const anomaliesPage = ref(1)
  const anomaliesPageSize = ref(100)
  const anomaliesTotalPages = ref(0)

  let overviewController: AbortController | null = null
  let anomaliesController: AbortController | null = null
  const overviewGeneration = ref(0)
  let overviewVolumeId: string | null | undefined
  let anomaliesGeneration = 0

  // 只保留一场已核对的讲评，短时返回时与概览一起恢复。复核中、读取失败或写入过均不复用。
  let completed: CompletedHome | undefined
  let expiresAt = 0
  let expiry: ReturnType<typeof setTimeout> | undefined
  let revision = 0
  let readRevision = -1
  function invalidateCompleted() {
    revision++
    completed = undefined
    clearTimeout(expiry)
  }
  if (typeof window !== 'undefined') {
    const stopRemote = onRemoteApiDataWritten(invalidateCompleted)
    window.addEventListener('api-data-written', invalidateCompleted)
    window.addEventListener('storage', invalidateCompleted)
    onScopeDispose(() => {
      invalidateCompleted()
      stopRemote()
      window.removeEventListener('api-data-written', invalidateCompleted)
      window.removeEventListener('storage', invalidateCompleted)
    })
  }

  function rememberCompleted(home: WorkbenchOverview, data: CompletedHome) {
    if (home !== overview.value || readRevision !== revision || data.report.session !== sessionId.value || completed) return
    completed = data
    const lifetime = 30_000
    expiresAt = Date.now() + lifetime
    expiry = setTimeout(invalidateCompleted, lifetime)
  }

  function recentCompleted(exam: SessionSummary | null, volume: string | null) {
    const previous = overview.value?.current_session
    if (!completed || !exam || !previous || overviewState.value !== 'ready' || volume !== overviewVolumeId
      || exam.id !== previous.id || exam.kind !== previous.kind || exam.grading_state !== previous.grading_state
      || exam.name !== previous.name || exam.has_results !== previous.has_results
      || exam.updated_at !== previous.updated_at || Date.now() >= expiresAt) return
    return completed
  }

  function resetForSession(nextSessionId: number | null): void {
    if (sessionId.value === nextSessionId) return
    invalidateCompleted()
    overviewController?.abort()
    anomaliesController?.abort()
    overviewController = null
    anomaliesController = null
    overviewGeneration.value += 1
    anomaliesGeneration += 1
    sessionId.value = nextSessionId
    overview.value = null
    anomalies.value = []
    overviewState.value = 'idle'
    anomaliesState.value = 'idle'
    overviewError.value = ''
    anomaliesError.value = ''
    overviewUpdatedAt.value = null
    anomaliesUpdatedAt.value = null
    anomaliesTotal.value = 0
    anomaliesPage.value = 1
    anomaliesPageSize.value = 100
    anomaliesTotalPages.value = 0
  }

  // 只留最近考试列表。不能用预读结果替代本次的成绩和当前考试进度核对。
  let preview: { id: number; volume: string | null; version: number; until: number; rows: WorkbenchOverview['recent_sessions'] } | null = null
  async function prepareRecent(id: number, volume: string | null) {
    const version = revision
    try {
      const data = await fetchWorkbenchOverview(id, volume)
      if (version === revision && data.current_session?.id === id && overviewState.value === 'idle') {
        preview = { id, volume, version, until: Date.now() + 15_000, rows: data.recent_sessions }
      }
    } catch { /* 当前页不依赖预读，进入工作台后仍有完整错误处理。 */ }
  }
  function takeRecent(id: number | null, volume: string | null) {
    const entry = preview
    preview = null
    if (entry && entry.version === revision && entry.id === id && entry.volume === volume && entry.until > Date.now()) return entry.rows
    return []
  }

  async function loadOverview(
    nextSessionId: number | null,
    curriculumVolumeId: string | null = null,
    source: OverviewLoader | WorkbenchOverview = fetchWorkbenchOverview,
  ): Promise<void> {
    resetForSession(nextSessionId)
    if (overviewVolumeId !== curriculumVolumeId) {
      overview.value = null
      overviewUpdatedAt.value = null
      overviewVolumeId = curriculumVolumeId
    }
    overviewController?.abort()
    const controller = new AbortController()
    overviewController = controller
    const generation = ++overviewGeneration.value
    invalidateCompleted()
    readRevision = revision
    overviewState.value = 'loading'
    overviewError.value = ''

    try {
      const loaded = typeof source === 'function'
        ? await source(nextSessionId, curriculumVolumeId, controller.signal) : source
      if (generation !== overviewGeneration.value || sessionId.value !== nextSessionId) return
      if (
        (nextSessionId === null && loaded.current_session !== null) ||
        (nextSessionId !== null && loaded.current_session?.id !== nextSessionId)
      ) {
        throw new Error('Workbench overview scope mismatch')
      }
      overview.value = loaded
      overviewState.value = loaded.current_session === null ? 'empty' : 'ready'
      overviewUpdatedAt.value = new Date().toISOString()
    } catch (error) {
      if (generation !== overviewGeneration.value || sessionId.value !== nextSessionId) return
      if (isCancelled(error)) {
        overviewState.value = overviewUpdatedAt.value === null
          ? 'idle'
          : overview.value?.current_session === null ? 'empty' : 'ready'
        return
      }
      overviewState.value = overviewUpdatedAt.value === null ? 'error' : 'stale-error'
      overviewError.value = '工作台数据暂时无法更新'
    } finally {
      if (overviewController === controller) overviewController = null
    }
  }

  async function loadAnomalies(
    nextSessionId: number,
    loader: AnomalyLoader = fetchSessionAnomalies,
    page = 1,
    append = false,
  ): Promise<void> {
    resetForSession(nextSessionId)
    anomaliesController?.abort()
    const controller = new AbortController()
    anomaliesController = controller
    const generation = ++anomaliesGeneration
    anomaliesState.value = 'loading'
    anomaliesError.value = ''

    try {
      const loaded = await loader(nextSessionId, controller.signal, page)
      if (generation !== anomaliesGeneration || sessionId.value !== nextSessionId) return
      const seen = new Set(anomalies.value.map((item) => item.anomaly_id))
      anomalies.value = append
        ? [...anomalies.value, ...loaded.items.filter((item) => {
            if (seen.has(item.anomaly_id)) return false
            seen.add(item.anomaly_id)
            return true
          })]
        : [...loaded.items]
      anomaliesTotal.value = loaded.total
      anomaliesPage.value = loaded.page
      anomaliesPageSize.value = loaded.page_size
      anomaliesTotalPages.value = loaded.total_pages
      anomaliesState.value = anomalies.value.length === 0 ? 'empty' : 'ready'
      anomaliesUpdatedAt.value = new Date().toISOString()
    } catch (error) {
      if (generation !== anomaliesGeneration || sessionId.value !== nextSessionId) return
      if (isCancelled(error)) {
        anomaliesState.value = anomaliesUpdatedAt.value === null
          ? 'idle'
          : anomalies.value.length === 0 ? 'empty' : 'ready'
        return
      }
      anomaliesState.value = anomaliesUpdatedAt.value === null ? 'error' : 'stale-error'
      anomaliesError.value = '异常清单暂时无法更新'
    } finally {
      if (anomaliesController === controller) anomaliesController = null
    }
  }

  async function loadMoreAnomalies(loader: AnomalyLoader = fetchSessionAnomalies): Promise<void> {
    if (sessionId.value === null || anomaliesPage.value >= anomaliesTotalPages.value) return
    await loadAnomalies(sessionId.value, loader, anomaliesPage.value + 1, true)
  }

  return {
    sessionId,
    overview,
    anomalies,
    overviewState,
    overviewGeneration,
    anomaliesState,
    overviewError,
    anomaliesError,
    overviewUpdatedAt,
    anomaliesUpdatedAt,
    anomaliesTotal,
    anomaliesPage,
    anomaliesPageSize,
    anomaliesTotalPages,
    loadOverview,
    prepareRecent,
    takeRecent,
    recentCompleted,
    rememberCompleted,
    loadAnomalies,
    loadMoreAnomalies,
    resetForSession,
  }
})
