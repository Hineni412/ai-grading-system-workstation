import { onScopeDispose, ref, shallowRef, watch } from 'vue'
import { defineStore } from 'pinia'

import { onRemoteApiDataWritten } from '../api/client'
import { discardEntryReads } from '../api/entry-read'
import { ApiError, isCancelled } from '../api/errors'
import { jobApi, TERMINAL_JOB_STATUSES, type JobResponse } from '../api/jobs'
import { personalReportsApi, type PersonalReportState } from '../api/personal-reports'
import {
  fetchResultsCenter,
  type ResultsCenterResponse,
} from '../api/results-center'
import { isRecord } from '../api/validation'
import { invalidateClassAnalysis } from '../components/results-center/class-analysis-cache'
import { invalidateComparisonResults } from '../components/results-center/comparison-results-cache'
import { invalidatePipelineStatus } from '../components/results-center/pipeline-status-cache'
import { invalidateSessionResults } from '../components/results-center/session-results-cache'
import { createExamResourceRead } from './exam-resource-read'
import type { InspectionState } from '../components/results-center/matrix-inspection'
import { JOB_STORAGE_KEY, useJobStore } from './jobs'

export type ResultsCenterLoader = (
  sessionId: number,
  signal: AbortSignal,
) => Promise<ResultsCenterResponse>

export interface ReviewNavigation {
  sessionId: number
  studentIds: number[]
}

export interface ResultsViewState {
  sessionId: number
  fullPath: string
  tabLabel: string
  searchQuery: string
  searchStudentId?: number | null
  selectedClass: string | null
  matrixSort: {
    key: 'student' | 'total' | 'question'
    direction: 'ascending' | 'descending'
    questionId: string | null
  }
  scrollTop: number
  scrollLeft: number
  matrixScrollTop: number
  matrixScrollLeft: number
  inspection?: InspectionState
}

function retainExamRead<T>(
  read: ReturnType<typeof createExamResourceRead<T>>,
  request: (sessionId: number, signal: AbortSignal) => Promise<T>,
) {
  const revision = ref(0)
  let loadedRevision = -1
  let pending: { sessionId: number; revision: number; promise: ReturnType<typeof read.load> } | null = null

  function load(sessionId: number, loader = request) {
    const version = revision.value
    if (pending?.sessionId === sessionId && pending.revision === version) return pending.promise
    const promise = read.load(sessionId, signal => loader(sessionId, signal)).then(outcome => {
      if (pending?.promise === promise) {
        pending = null
        if (outcome === 'loaded') loadedRevision = version
      }
      return outcome
    })
    pending = { sessionId, revision: version, promise }
    return promise
  }

  function ensure(sessionId: number) {
    if (read.sessionId.value === sessionId && loadedRevision === revision.value
      && (read.state.value === 'ready' || read.state.value === 'empty')) {
      return Promise.resolve('loaded' as const)
    }
    return load(sessionId)
  }

  function reset() {
    pending = null
    loadedRevision = -1
    read.reset()
  }

  return { revision, load, ensure, reset, current: () => !pending && loadedRevision === revision.value }
}

const scoreJobs = new Set(['grading_run', 'scan_analysis'])
const analysisJobs = new Set(['class_analysis_generate', 'import_diagnosis'])
const scoreWrites = new Set(['', 'restore', 'config', 'config/editor', 'score-import/confirm',
  'scan/preflight/decisions', 'scan-uploads/replacement/commit'])

function resultJobType(value: unknown): value is string {
  return typeof value === 'string' && (scoreJobs.has(value) || analysisJobs.has(value))
}

function resultJobRefs(value: string | null): Map<number, boolean> {
  const ids = new Map<number, boolean>()
  if (!value) return ids
  try {
    const references: unknown = JSON.parse(value)
    if (!Array.isArray(references)) return ids
    for (const entry of references) {
      if (isRecord(entry) && typeof entry.id === 'number'
        && Number.isSafeInteger(entry.id) && entry.id > 0 && resultJobType(entry.jobType)) {
        ids.set(entry.id, entry.terminal === true)
      }
    }
  } catch { /* An unreadable job index carries no completion notices. */ }
  return ids
}

export const useResultsCenterStore = defineStore('results-center', () => {
  const results = shallowRef<ResultsCenterResponse | null>(null)
  const reports = shallowRef<PersonalReportState[]>([])
  const viewState = ref<ResultsViewState | null>(null)
  const reportReturn = ref<{sessionId: number; studentId: number; reportSessionId: number} | null>(null)
  const reviewNavigation = ref<ReviewNavigation | null>(null)
  const analysisRevision = ref(0)
  const assignmentRevision = ref(0)
  const pipelineRevision = ref(0)

  const read = createExamResourceRead<ResultsCenterResponse>({
    clear: () => { results.value = null },
    apply(loaded, sessionId) {
      if (loaded.session_id !== sessionId) throw new Error('Results center scope mismatch')
      results.value = loaded
      return loaded.students.length === 0 ? 'empty' : 'ready'
    },
    errorMessage: error => error instanceof ApiError && error.message.trim()
      ? error.message
      : '当前考试的成绩暂时无法读取，请稍后重试。',
    isCancelled,
  })
  const scores = retainExamRead(read, fetchResultsCenter)
  const reportRead = createExamResourceRead<PersonalReportState[]>({
    clear: () => { reports.value = [] },
    apply(value) {
      reports.value = value
      return value.length ? 'ready' : 'empty'
    },
    errorMessage: () => '报告状态暂时无法读取。',
    isCancelled,
  })
  const reportStates = retainExamRead(reportRead, personalReportsApi.states)

  // 页面重入和恢复焦点时也核对外部写入。旧请求不能覆盖重批、切换考试或稍后完成的读取。
  let validation: AbortController | undefined
  async function verifyScores(id: number) {
    const before = results.value
    if (!before || before.session_id !== id || !scores.current()) return
    validation?.abort()
    const controller = validation = new AbortController()
    const revision = scores.revision.value
    const current = () => !controller.signal.aborted && scores.current()
      && revision === scores.revision.value && results.value === before
    try {
      const updated = await fetchResultsCenter(id, controller.signal, true, before)
      if (!current() || updated === before) return
      invalidateScores(id)
      await scores.load(id, async () => updated)
    } catch {
      // 无法确认时走原有的重新读取、错误提示和重试流程。
      if (current()) invalidateScores(id)
    } finally {
      if (validation === controller) validation = undefined
    }
  }
  onScopeDispose(() => validation?.abort())

  function matchesScope(sessionId?: number): boolean {
    return sessionId === undefined || read.sessionId.value === sessionId
  }

  function invalidateAnalysis(sessionId?: number) {
    // 评分或分析版本变化后，已发出但还未交给页面的预读也失效。
    discardEntryReads()
    invalidateClassAnalysis(sessionId)
    if (matchesScope(sessionId)) analysisRevision.value++
  }

  function invalidateReports(sessionId?: number) {
    if (sessionId === undefined || reportRead.sessionId.value === sessionId) reportStates.revision.value++
  }

  function invalidatePipeline(sessionId?: number) {
    invalidatePipelineStatus(sessionId)
    if (matchesScope(sessionId)) pipelineRevision.value++
  }

  // 工作台可能未打开过成绩明细。即使尚未建立对应的成绩读取，也要刷新考试进度。
  const workbenchRevision = ref(0)
  function invalidateScores(sessionId?: number) {
    workbenchRevision.value++
    invalidateAnalysis(sessionId)
    invalidateSessionResults(sessionId)
    invalidateComparisonResults(sessionId)
    invalidateReports(sessionId)
    invalidatePipeline(sessionId)
    if (matchesScope(sessionId)) scores.revision.value++
  }

  function onDataWritten(path: string, remote = false) {
    if (/^\/api\/students(?:\/(?:\d+|import\/commit))?$/.test(path)) {
      invalidateScores()
      return
    }
    if (/^\/api\/model-profiles\/(?:[^/]+(?:\/activate)?|routing\/task-bindings)$/.test(path)) {
      invalidatePipeline()
      return
    }
    const session = /^\/api\/sessions\/(\d+)(?:\/(.*))?$/.exec(path)
    if (!session) return
    const sessionId = Number(session[1])
    const route = session[2] ?? ''
    const assignment = /^papers\/\d+\/assignment\/(unlink|claim|discard|restore)$/.exec(route)?.[1]
    const cardChange = /^score-import\/(?:cards(?:\/\d+)?|card-mappings)$/.test(route)
    if (matchesScope(sessionId) && ((assignment && remote) || cardChange || route === 'scan-uploads/replacement/commit')) {
      assignmentRevision.value++
    }
    if (assignment === 'unlink' || assignment === 'claim' || scoreWrites.has(route)
      || /^review\/questions\/[^/]+\/confirm$/.test(route)) {
      invalidateScores(sessionId)
    } else if ((remote && /^class-analysis\/(?:causes\/edit|themes)$/.test(route))
      || cardChange || route === 'score-import/diagnosis/recover' || route === 'review/diagnoses/confirm') {
      invalidateAnalysis(sessionId)
      invalidatePipeline(sessionId)
    } else if (route === 'class-analysis/settings' || route === 'report-pipeline') {
      invalidatePipeline(sessionId)
    }
  }

  const jobStore = useJobStore()
  const completed = new Set<number>()
  const checking = new Set<number>()

  function onJobFinished(job: JobResponse) {
    if (!resultJobType(job.job_type) || !TERMINAL_JOB_STATUSES.has(job.status) || completed.has(job.id)) return
    completed.add(job.id)
    const sessionId = Number(job.payload.session_id)
    if (!Number.isSafeInteger(sessionId) || sessionId <= 0) return
    if (scoreJobs.has(job.job_type)) {
      invalidateScores(sessionId)
      if (matchesScope(sessionId)) assignmentRevision.value++
      return
    }
    invalidateAnalysis(sessionId)
    invalidatePipeline(sessionId)
    if (job.job_type === 'class_analysis_generate') {
      const summary = job.result.personal_reports
      // Cancelled or failed tasks may have saved reports before stopping.
      if (job.status !== 'succeeded' || (isRecord(summary) && Number(summary.generated) > 0)) {
        invalidateReports(sessionId)
      }
    }
  }

  const terminalJobs = () => Object.values(jobStore.jobs)
    .filter(job => resultJobType(job.job_type) && TERMINAL_JOB_STATUSES.has(job.status))
  for (const job of terminalJobs()) completed.add(job.id)
  watch(terminalJobs, jobs => jobs.forEach(onJobFinished))

  async function followRemoteJobs(candidates: number[]) {
    const ids = candidates.filter(id => !jobStore.references.has(id) && !completed.has(id) && !checking.has(id))
    if (ids.length === 0) return
    for (const id of ids) checking.add(id)
    try {
      const updates = ids.length === 1 ? [await jobApi.getJob(ids[0]!)]
        : (await jobApi.getJobStatusBatch(ids)).flatMap(row => row.job ? [row.job] : [])
      for (const job of updates) {
        if (TERMINAL_JOB_STATUSES.has(job.status)) onJobFinished(job)
        else if (!jobStore.references.has(job.id) && matchesScope(Number(job.payload.session_id))) {
          // Continue following this exam's task if the originating tab closes.
          jobStore.track(job, { announce: false })
        }
      }
    } catch { /* A later terminal reference can still trigger a fresh read. */ }
    finally { for (const id of ids) checking.delete(id) }
  }

  function onJobIndexWritten(event: StorageEvent) {
    if (event.key !== JOB_STORAGE_KEY) return
    const previous = resultJobRefs(event.oldValue)
    void followRemoteJobs([...resultJobRefs(event.newValue)]
      .filter(([id, terminal]) => previous.get(id) !== terminal).map(([id]) => id))
  }

  function onLocalDataWritten(event: Event) {
    const path = (event as CustomEvent<unknown>).detail
    if (typeof path === 'string') onDataWritten(path)
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('api-data-written', onLocalDataWritten)
    window.addEventListener('storage', onJobIndexWritten)
    const stopRemoteWrites = onRemoteApiDataWritten(path => onDataWritten(path, true))
    watch(read.sessionId, sessionId => {
      if (sessionId === null) return
      const active = [...resultJobRefs(localStorage.getItem(JOB_STORAGE_KEY))]
        .filter(([, terminal]) => !terminal).map(([id]) => id)
      void followRemoteJobs(active)
    })
    onScopeDispose(() => {
      stopRemoteWrites()
      window.removeEventListener('api-data-written', onLocalDataWritten)
      window.removeEventListener('storage', onJobIndexWritten)
    })
  }

  function reset(): void {
    scores.reset()
    reportStates.reset()
    viewState.value = null
    reviewNavigation.value = null
    reportReturn.value = null
  }

  function setReviewNavigation(value: ReviewNavigation | null): void {
    reviewNavigation.value = value
  }

  return {
    ...read,
    results,
    scoreRevision: scores.revision,
    workbenchRevision,
    analysisRevision,
    assignmentRevision,
    pipelineRevision,
    reports,
    reportSessionId: reportRead.sessionId,
    reportError: reportRead.errorMessage,
    reportRevision: reportStates.revision,
    ensureReportStates: reportStates.ensure,
    loadReportStates: reportStates.load,
    viewState,
    reviewNavigation,
    reportReturn,
    setReviewNavigation,
    load: scores.load,
    ensure: scores.ensure,
    verifyScores,
    reset,
  }
})
