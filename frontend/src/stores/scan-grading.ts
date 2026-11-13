import { computed, ref, watch } from 'vue'
import { defineStore } from 'pinia'

import {
  beginScanReplacement,
  cancelGrading,
  cancelScanReplacement,
  clearScans,
  commitScanReplacement,
  controlGrading,
  fetchGradingPlan,
  fetchGradingWorkspace,
  fetchPreflight,
  fetchScanStudentOptions,
  freezeScans,
  removeScan,
  saveScanDecisions,
  startGrading,
  startNewScanBatch,
  startPreflight,
  supplementGrading,
  uploadScan,
  type GradingPlan,
  type SelectableGradingMode,
  type GradingWorkspace,
  type ScanDecision,
  type ScanMatchConflict,
  type ScanPreflight,
  type ScanStudentMatchOption,
} from '../api/scan-grading'
import { TERMINAL_JOB_STATUSES, type JobResponse } from '../api/jobs'
import { fetchReviewQuestions, type ReviewQuestionSummary } from '../api/review'
import { ApiError, isAmbiguousWriteError } from '../api/errors'
import { whenApiRequestsIdle } from '../api/client'
import { useJobStore } from './jobs'
import { useResultsCenterStore } from './results-center'
import { useSessionStore } from './session'
import { gradingRunState } from '../components/scan-grading/scan-stage'

export const useScanGradingStore = defineStore('scan-grading', () => {
  const jobStore = useJobStore()
  const sessionId = ref<number | null>(null)
  const workspace = ref<GradingWorkspace | null>(null)
  const preflight = ref<ScanPreflight | null>(null)
  const enhanceImages = ref(false)
  const students = ref<ScanStudentMatchOption[]>([])
  const loadState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const busyAction = ref('')
  const errorMessage = ref('')
  const decisionConflicts = ref<ScanMatchConflict[]>([])
  const activeJobId = ref<number | null>(null)
  const preflightJobId = ref<number | null>(null)
  const selectedMode = ref<SelectableGradingMode | null>(null)
  const gradingPlan = ref<GradingPlan | null>(null)
  const planState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const planErrorMessage = ref('')
  let generation = 0
  let planGeneration = 0
  let jobsInitialized = false
  let workspaceRefresh: Promise<void> | null = null
  let workspaceRefreshQueued = false
  // 复核题摘要按考试保留在同次会话里：预取与重进页面先展示上次结果，后台再刷新。
  const interventionSummaryCache = new Map<number, ReviewQuestionSummary[]>()

  const uploadBatch = computed(() => workspace.value?.upload_batch ?? null)
  const replacementBatch = computed(() => workspace.value?.replacement_batch ?? null)
  const batchEnhancement = computed(() => replacementBatch.value
    ? replacementBatch.value.enhance_images ?? null
    : preflight.value?.enhance_images ?? uploadBatch.value?.enhance_images ?? null)
  const canChooseEnhancement = computed(() => batchEnhancement.value === null)
  const imageSourceLabel = computed(() => (batchEnhancement.value ?? enhanceImages.value) ? '增强卷' : '原卷')
  const gradingRun = computed(() => workspace.value?.grading_run ?? null)
  const gradingState = computed(() => {
    if (gradingRun.value) return gradingRun.value.outcome ?? gradingRun.value.state
    const summary = workspace.value?.grading_job
    if (summary?.scan_batch_id !== uploadBatch.value?.batch_id) return ''
    if (!summary) return ''
    if (summary.status === 'succeeded') return summary.run_state ?? 'finished'
    if (!TERMINAL_JOB_STATUSES.has(summary.status)) return summary.cancel_requested ? 'cancel_requested' : 'starting'
    return summary.status
  })
  const gradingPresentation = computed(() => gradingRunState(gradingState.value))
  watch(gradingState, (state) => {
    if (sessionId.value && workspace.value) {
      useSessionStore().updateGradingState(sessionId.value, state)
    }
  })
  const preflightJob = computed(() => (
    preflightJobId.value === null ? null : jobStore.jobs[preflightJobId.value] ?? null
  ))
  const gradingJob = computed(() => (
    activeJobId.value === null ? null : jobStore.jobs[activeJobId.value] ?? null
  ))
  const planRevisionMarker = computed(() => [
    sessionId.value ?? '',
    uploadBatch.value?.batch_id ?? '',
    uploadBatch.value?.revision ?? -1,
    preflight.value?.revision ?? -1,
  ].join(':'))

  function safeMessage(error: unknown): string {
    if (error instanceof ApiError && error.code === 'scan_decision_revision_conflict') {
      return '匹配结果已在其他页面更新，本次选择尚未保存。已尝试刷新最新结果，请核对后再提交。'
    }
    if (error instanceof ApiError && error.code === 'grading_preflight_stale') {
      return '评分依据或样卷题框已经更新，请重新运行扫描预检后再预览批改计划。'
    }
    if (error instanceof ApiError && error.code === 'scan_preflight_outdated') {
      return '新增了答卷文件，请先重新运行预检，再开始批改或补批。'
    }
    if (error instanceof ApiError && error.code === 'grading_config_changed') {
      return '评分依据（细则、参考答案、题框或模型）与本次批改不一致，新匹配的答卷不能补批。'
    }
    if (error instanceof ApiError && error.code === 'scan_replacement_training_snapshot_exists') {
      return '这场考试已经生成了独立训练任务。为避免训练材料失去来源，当前不能清空旧答卷；请先处理对应训练任务。'
    }
    if (error instanceof ApiError && (
      error.code === 'scan_replacement_active_work'
      || error.code === 'scan_analysis_still_active'
      || error.code === 'grading_run_still_active'
    )) {
      return '这场考试仍有预检、批改或报告任务正在运行，请先完成或取消任务。'
    }
    return error instanceof Error && error.message ? error.message : '操作没有完成，请稍后重试。'
  }

  function isCurrent(id: number, expectedGeneration: number): boolean {
    return sessionId.value === id && generation === expectedGeneration
  }

  function invalidatePlan(): void {
    planGeneration += 1
    gradingPlan.value = null
    planState.value = 'idle'
    planErrorMessage.value = ''
  }

  function resetPlanSelection(): void {
    selectedMode.value = null
    invalidatePlan()
  }

  function projectedScanJob(next: GradingWorkspace): JobResponse | null {
    const job = next.scan_analysis_job
    if (!job) return null
    const terminal = TERMINAL_JOB_STATUSES.has(job.status)
    return {
      id: job.id,
      job_type: 'scan_analysis',
      payload: { session_id: next.session_id, scan_batch_id: job.scan_batch_id },
      result: {},
      status: job.status,
      progress: job.progress,
      stage: job.status,
      detail: '',
      error: null,
      cancel_requested: job.cancel_requested,
      created_at: job.updated_at,
      started_at: null,
      updated_at: job.updated_at,
      finished_at: terminal ? job.updated_at : null,
    }
  }

  function projectedGradingJob(next: GradingWorkspace): JobResponse | null {
    const job = next.grading_job
    if (!job) return null
    const terminal = TERMINAL_JOB_STATUSES.has(job.status)
    return {
      id: job.id,
      job_type: 'grading_run',
      payload: { session_id: next.session_id, scan_batch_id: job.scan_batch_id },
      result: job.run_state ? { state: job.run_state } : {},
      status: job.status,
      progress: job.progress,
      stage: job.status,
      detail: '',
      error: null,
      cancel_requested: job.cancel_requested,
      created_at: job.updated_at,
      started_at: null,
      updated_at: job.updated_at,
      finished_at: terminal ? job.updated_at : null,
    }
  }

  function applyWorkspaceSnapshot(next: GradingWorkspace): void {
    if (next.upload_batch.batch_id !== workspace.value?.upload_batch.batch_id) enhanceImages.value = false
    workspace.value = next
    const gradingJob = projectedGradingJob(next)
    if (next.grading_run === null) {
      if (gradingJob && !jobStore.jobs[gradingJob.id]) {
        jobStore.track(gradingJob)
        if (TERMINAL_JOB_STATUSES.has(gradingJob.status)) void jobStore.refresh(gradingJob.id)
      }
      if (gradingJob && !TERMINAL_JOB_STATUSES.has(gradingJob.status)) {
        activeJobId.value = gradingJob.id
      } else {
        activeJobId.value = null
        if (gradingJob && gradingJob.status !== 'succeeded' && !errorMessage.value) {
          errorMessage.value = '批改任务未能建立运行记录，可以重新提交。'
        }
      }
    } else {
      activeJobId.value = next.grading_run.job_id ?? null
      if (gradingJob?.id === activeJobId.value && !jobStore.jobs[gradingJob.id]) {
        jobStore.track(gradingJob)
      }
      if (next.grading_run.job_status && next.grading_run.updated_at
        && next.grading_run.job_id && !jobStore.jobs[next.grading_run.job_id]) {
        jobStore.track({
          id: next.grading_run.job_id,
          job_type: 'grading_run',
          payload: { session_id: next.session_id },
          result: {},
          status: next.grading_run.job_status,
          progress: next.grading_run.progress ?? 0,
          stage: next.grading_run.job_status,
          detail: '',
          error: null,
          cancel_requested: next.grading_run.state === 'cancel_requested',
          created_at: next.grading_run.started_at ?? next.grading_run.updated_at,
          started_at: next.grading_run.started_at ?? null,
          updated_at: next.grading_run.updated_at,
          finished_at: TERMINAL_JOB_STATUSES.has(next.grading_run.job_status)
            ? next.grading_run.updated_at : null,
        })
      }
    }
    const scanJob = projectedScanJob(next)
    if (scanJob && !TERMINAL_JOB_STATUSES.has(scanJob.status)) {
      jobStore.track(scanJob)
      preflightJobId.value = scanJob.id
    } else {
      preflightJobId.value = null
    }
  }

  async function refreshWorkspaceSnapshot(): Promise<void> {
    if (workspaceRefresh) {
      workspaceRefreshQueued = true
      return workspaceRefresh
    }
    const id = sessionId.value; const current = generation
    if (!id) return
    const refresh = (async () => {
      try {
        const next = await fetchGradingWorkspace(id)
        if (isCurrent(id, current)) applyWorkspaceSnapshot(next)
      } catch (error) {
        if (isCurrent(id, current)) errorMessage.value = safeMessage(error)
      } finally {
        workspaceRefresh = null
        if (workspaceRefreshQueued) {
          workspaceRefreshQueued = false
          void refreshWorkspaceSnapshot()
        }
      }
    })()
    workspaceRefresh = refresh
    return refresh
  }

  async function load(id: number, options?: { sequential?: boolean }): Promise<void> {
    const current = ++generation
    // 同一场考试且已有完整数据时按「静默重查」处理：界面保留旧数据直到新结果到位。
    const revalidate = sessionId.value === id
      && workspace.value !== null
      && loadState.value === 'ready'
    sessionId.value = id
    workspaceRefreshQueued = false
    busyAction.value = ''
    errorMessage.value = ''
    if (!revalidate) {
      workspace.value = null
      preflight.value = null
      decisionConflicts.value = []
      students.value = []
      activeJobId.value = null
      preflightJobId.value = null
      resetPlanSelection()
      loadState.value = 'loading'
    }
    try {
      let jobsReady: Promise<void> = Promise.resolve()
      if (!jobsInitialized) {
        jobsInitialized = true
        jobsReady = jobStore.initialize()
      }
      const fetchPreflightResult = async (): Promise<{ value: ScanPreflight | null; error: unknown }> => {
        try {
          return { value: await fetchPreflight(id) ?? null, error: null }
        } catch (error) {
          return { value: null, error }
        }
      }
      // 空闲预取用 sequential：逐个发出请求，不与页面请求争抢服务进程。
      const [, next, studentList, preflightResult] = options?.sequential
        ? await (async () => {
            await jobsReady
            const nextWorkspace = await fetchGradingWorkspace(id)
            const optionList = await fetchScanStudentOptions(id).catch(() => [])
            const preflightOutcome = await fetchPreflightResult()
            return [undefined, nextWorkspace, optionList, preflightOutcome] as const
          })()
        : await Promise.all([
            jobsReady,
            fetchGradingWorkspace(id),
            fetchScanStudentOptions(id).catch(() => []),
            fetchPreflightResult(),
          ])
      if (!isCurrent(id, current)) return
      // 静默重查在新结果到手后才清瞬时状态，避免中途把已展示内容清空。
      if (revalidate) {
        decisionConflicts.value = []
        activeJobId.value = null
        preflightJobId.value = null
        resetPlanSelection()
      }
      applyWorkspaceSnapshot(next)
      students.value = studentList
      preflight.value = next.upload_batch.state === 'frozen'
        ? preflightResult.value
        : null
      // A frozen batch can still be waiting for its first successful
      // preflight (404); anything else is a real load/decode failure and
      // must be visible instead of silently disabling the grade/review rail.
      if (next.upload_batch.state === 'frozen'
        && preflightResult.error !== null
        && !(preflightResult.error instanceof ApiError
          && preflightResult.error.code === 'scan_preflight_not_found')) {
        errorMessage.value = safeMessage(preflightResult.error)
      }
      loadState.value = 'ready'
      const jobs = Object.values(jobStore.jobs).sort((left, right) => right.id - left.id)
      const gradingJob = jobs.find((job) => job.job_type === 'grading_run'
        && Number(job.payload.session_id) === id && !['succeeded', 'failed', 'cancelled'].includes(job.status))
      const scanJob = jobs.find((job) => job.job_type === 'scan_analysis'
        && Number(job.payload.session_id) === id && !TERMINAL_JOB_STATUSES.has(job.status))
      activeJobId.value = activeJobId.value ?? gradingJob?.id ?? null
      if (next.scan_analysis_job === undefined) {
        preflightJobId.value = preflightJobId.value ?? scanJob?.id ?? null
      }
    } catch (error) {
      if (!isCurrent(id, current)) return
      // 静默重查失败只提示错误，已展示的工作区数据保持可用。
      if (revalidate) {
        loadState.value = 'ready'
        errorMessage.value = safeMessage(error)
        return
      }
      loadState.value = 'error'
      errorMessage.value = safeMessage(error)
    }
  }

  function cachedInterventionSummary(id: number): ReviewQuestionSummary[] | null {
    return interventionSummaryCache.get(id) ?? null
  }

  function rememberInterventionSummary(id: number, questions: ReviewQuestionSummary[]): void {
    interventionSummaryCache.set(id, questions)
  }

  // 空闲时预取工作区与复核题摘要：首次进入批改页按已加载数据处理，不再闪恢复横幅。
  async function prefetch(id: number): Promise<void> {
    if (busyAction.value || (sessionId.value === id && (loadState.value === 'loading'
      || (loadState.value === 'ready' && workspace.value !== null)))) {
      return
    }
    // 页面自己的请求结束后再开始；持续有请求时最多等 10 秒，不退化预取收益。
    await Promise.race([
      whenApiRequestsIdle(),
      new Promise((resolve) => setTimeout(resolve, 10_000)),
    ])
    if (busyAction.value || (sessionId.value === id && (loadState.value === 'loading'
      || (loadState.value === 'ready' && workspace.value !== null)))) {
      return
    }
    await load(id, { sequential: true })
    if (!interventionSummaryCache.has(id)) {
      await fetchReviewQuestions(id, { scope: 'all' })
        .then((questions) => { rememberInterventionSummary(id, questions) })
        .catch(() => {})
    }
    if (sessionId.value === id
      && gradingPresentation.value.finished) {
      const results = useResultsCenterStore()
      if (results.sessionId !== id || !results.results) void results.load(id)
    }
  }

  async function runAction(
    name: string,
    id: number,
    expectedGeneration: number,
    action: () => Promise<void>,
  ): Promise<void> {
    if (busyAction.value || !isCurrent(id, expectedGeneration)) return
    busyAction.value = name
    errorMessage.value = ''
    try {
      await action()
    } catch (error) {
      if (isCurrent(id, expectedGeneration)) errorMessage.value = safeMessage(error)
    } finally {
      if (isCurrent(id, expectedGeneration)) busyAction.value = ''
    }
  }

  async function addFiles(files: File[]): Promise<void> {
    const id = sessionId.value; const current = generation
    if (!id || busyAction.value) return
    const replacement = replacementBatch.value !== null
    if (uploadBatch.value?.state === 'frozen' && !replacement) return
    busyAction.value = 'upload'
    errorMessage.value = ''
    let failed = 0
    for (const file of files) {
      if (!isCurrent(id, current)) return
      try { await uploadScan(id, file, replacement ? 'replacement' : 'default') } catch { failed += 1 }
    }
    if (!isCurrent(id, current)) return
    await load(id)
    if (sessionId.value === id && failed > 0) {
      errorMessage.value = `${failed} 个文件未加入队列；其他成功文件已经保留。`
    }
  }

  async function appendFiles(files: File[]): Promise<void> {
    const id = sessionId.value; const current = generation
    if (!id || busyAction.value) return
    if (uploadBatch.value?.state !== 'frozen' || replacementBatch.value) return
    busyAction.value = 'upload'
    errorMessage.value = ''
    let failed = 0
    for (const file of files) {
      if (!isCurrent(id, current)) return
      try { await uploadScan(id, file, 'append') } catch { failed += 1 }
    }
    if (!isCurrent(id, current)) return
    await load(id)
    if (sessionId.value === id && failed > 0) {
      errorMessage.value = `${failed} 个文件未加入；其他成功文件已经保留，重新预检后生效。`
    }
  }

  async function beginReplacement(): Promise<void> {
    const id = sessionId.value; const current = generation
    if (!id || replacementBatch.value) return
    await runAction('begin-replacement', id, current, async () => {
      const batch = await beginScanReplacement(id)
      if (isCurrent(id, current) && workspace.value) {
        enhanceImages.value = false
        workspace.value.replacement_batch = batch
      }
    })
  }

  async function remove(uploadId: string, append = false): Promise<void> {
    const id = sessionId.value
    const replacement = replacementBatch.value !== null
    const batch = replacementBatch.value ?? uploadBatch.value
    const current = generation
    if (!id || !batch) return
    await runAction('remove', id, current, async () => {
      const next = await removeScan(id, uploadId, batch.revision, append ? 'append' : replacement ? 'replacement' : 'default')
      if (isCurrent(id, current) && workspace.value) {
        if (replacement) workspace.value.replacement_batch = next
        else workspace.value.upload_batch = next
      }
    })
  }

  async function clear(): Promise<void> {
    const id = sessionId.value
    const replacement = replacementBatch.value !== null
    const batch = replacementBatch.value ?? uploadBatch.value
    const current = generation
    if (!id || !batch) return
    await runAction('clear', id, current, async () => {
      const next = await clearScans(id, batch.revision, replacement)
      if (isCurrent(id, current) && workspace.value) {
        if (replacement) workspace.value.replacement_batch = next
        else workspace.value.upload_batch = next
      }
    })
  }

  async function analyze(): Promise<void> {
    const id = sessionId.value; const batch = uploadBatch.value; const current = generation
    if (!id || !batch) return
    const enhancement = batchEnhancement.value ?? enhanceImages.value
    await runAction('preflight', id, current, async () => {
      if (batch.state === 'draft') {
        const frozen = await freezeScans(id, batch.revision)
        if (!isCurrent(id, current)) return
        if (workspace.value) workspace.value.upload_batch = frozen
      }
      const job = await startPreflight(id, enhancement)
      if (!isCurrent(id, current)) return
      if (workspace.value) workspace.value.upload_batch.enhance_images = enhancement
      jobStore.track(job)
      preflightJobId.value = job.id
    })
    const trackedStatus = preflightJobId.value === null ? null : jobStore.jobs[preflightJobId.value]?.status
    if (trackedStatus === 'succeeded' && isCurrent(id, current)) await refreshPreflight()
  }

  async function refreshPreflight(): Promise<void> {
    const id = sessionId.value; const current = generation
    if (!id) return
    await runAction('refresh-preflight', id, current, async () => {
      const result = await fetchPreflight(id)
      if (isCurrent(id, current)) preflight.value = result
    })
  }

  watch(
    () => preflightJobId.value === null ? null : jobStore.jobs[preflightJobId.value]?.status,
    (status) => {
      if (status === 'succeeded') void refreshPreflight()
      else if ((status === 'failed' || status === 'cancelled') && sessionId.value !== null) {
        preflightJobId.value = null
        errorMessage.value = '预检没有发布新结果；已上传文件和上一次成功结果仍然保留。'
        void refreshWorkspaceSnapshot()
      }
    },
  )

  watch(
    () => {
      const job = activeJobId.value === null ? null : jobStore.jobs[activeJobId.value]
      return job == null
        ? null
        : `${job.id}:${job.status}:${job.progress}:${job.updated_at}`
    },
    (marker) => {
      if (marker !== null) void refreshWorkspaceSnapshot()
    },
  )

  async function saveDecisions(decisions: ScanDecision[], allowPartialMatches = false): Promise<boolean> {
    const id = sessionId.value; const check = preflight.value; const current = generation
    if (!id || !check) return false
    let succeeded = false
    const changedTargets = decisions.filter((decision) => !check.decisions.some((saved) =>
      saved.target_type === decision.target_type && saved.target_id === decision.target_id
      && saved.action === decision.action && saved.student_id === decision.student_id))
    const retainedConflicts = decisionConflicts.value.filter((conflict) => !conflict.targets.some((target) =>
      changedTargets.some((change) => change.target_type === target.target_type && change.target_id === target.target_id)))
    decisionConflicts.value = retainedConflicts
    await runAction('decisions', id, current, async () => {
      let saved
      try {
        saved = allowPartialMatches
          ? await saveScanDecisions(id, check.revision, decisions, true)
          : await saveScanDecisions(id, check.revision, decisions)
      } catch (error) {
        if (isCurrent(id, current) && error instanceof ApiError && error.code === 'scan_match_conflict'
          && Array.isArray(error.details.conflicts)) {
          decisionConflicts.value = [...retainedConflicts, ...error.details.conflicts as ScanMatchConflict[]]
        }
        if (error instanceof ApiError && error.code === 'scan_decision_revision_conflict') {
          try {
            const latest = await fetchPreflight(id)
            if (isCurrent(id, current)) preflight.value = latest
          } catch { /* Keep the original conflict and the user's unsaved selections. */ }
        }
        throw error
      }
      if (!isCurrent(id, current) || preflight.value !== check) return
      check.revision = saved.revision
      check.decisions = saved.decisions
      check.pending_issue_count = saved.pending_issue_count
      check.summary = saved.summary ?? { ...check.summary, ready_to_grade: saved.ready_to_grade }
      if (saved.absent_students) check.absent_students = saved.absent_students
      if (saved.match_conflicts) check.match_conflicts = saved.match_conflicts
      decisionConflicts.value = [...retainedConflicts, ...saved.rejected_conflicts ?? []]
      succeeded = true
    })
    return succeeded
  }

  async function previewPlan(mode: SelectableGradingMode): Promise<void> {
    const id = sessionId.value; const batch = uploadBatch.value; const check = preflight.value
    const current = generation
    if (!id || !batch || !check || busyAction.value) return
    selectedMode.value = mode
    invalidatePlan()
    const currentPlanGeneration = planGeneration
    const expectedMarker = planRevisionMarker.value
    planState.value = 'loading'
    try {
      const result = await fetchGradingPlan(id, mode)
      if (!isCurrent(id, current)
        || planGeneration !== currentPlanGeneration
        || planRevisionMarker.value !== expectedMarker
        || selectedMode.value !== mode) return
      if (result.mode !== mode) throw new Error('计划返回的批改方式与当前选择不一致，请重新预览。')
      gradingPlan.value = result
      planState.value = 'ready'
    } catch (error) {
      if (!isCurrent(id, current)
        || planGeneration !== currentPlanGeneration
        || planRevisionMarker.value !== expectedMarker
        || selectedMode.value !== mode) return
      planState.value = 'error'
      planErrorMessage.value = safeMessage(error)
    }
  }

  watch(planRevisionMarker, (next, previous) => {
    if (next !== previous) invalidatePlan()
  })

  async function begin(mode: 'ai', confirmPending: boolean): Promise<void> {
    const id = sessionId.value; const batch = uploadBatch.value; const check = preflight.value
    const current = generation
    if (!id || !batch || !check) return
    invalidatePlan()
    await runAction('grading', id, current, async () => {
      const job = await startGrading(id, mode, batch.revision, check.revision, confirmPending)
      if (!isCurrent(id, current)) return
      jobStore.track(job)
      activeJobId.value = job.id
      await load(id)
      if (sessionId.value === id) activeJobId.value = job.id
    })
  }

  async function control(action: 'pause' | 'resume' | 'retry-failed'): Promise<void> {
    const id = sessionId.value; const run = gradingRun.value; const current = generation
    if (!id || !run) return
    await runAction(action, id, current, async () => {
      const result = await controlGrading(id, run.run_id, action)
      if (!isCurrent(id, current)) return
      if ('id' in result) { jobStore.track(result); activeJobId.value = result.id }
      await refreshWorkspaceSnapshot()
    })
  }

  async function cancel(): Promise<void> {
    const id = sessionId.value; const run = gradingRun.value; const current = generation
    if (!id || !run) return
    await runAction('cancel', id, current, async () => {
      const jobId = activeJobId.value ?? workspace.value?.grading_job?.id
      const result = await cancelGrading(id, run.run_id, activeJobId.value)
      if (isCurrent(id, current) && workspace.value) {
        workspace.value.grading_run = result
        if (jobId !== undefined) await jobStore.refresh(jobId)
      }
    })
  }

  async function supplement(): Promise<void> {
    const id = sessionId.value; const run = gradingRun.value; const current = generation
    if (!id || !run) return
    await runAction('supplement', id, current, async () => {
      const job = await supplementGrading(id, run.run_id)
      if (!isCurrent(id, current)) return
      jobStore.track(job)
      activeJobId.value = job.id
      await refreshWorkspaceSnapshot()
    })
  }

  async function newBatch(): Promise<void> {
    const id = sessionId.value; const current = generation
    if (!id) return
    await runAction('new-batch', id, current, async () => {
      const batch = await startNewScanBatch(id)
      if (!isCurrent(id, current) || !workspace.value) return
      workspace.value.upload_batch = batch
      enhanceImages.value = false
      workspace.value.grading_run = null
      preflight.value = null
      activeJobId.value = null
      preflightJobId.value = null
    })
  }

  async function cancelReplacement(): Promise<void> {
    const id = sessionId.value; const current = generation
    if (!id || !replacementBatch.value) return
    await runAction('cancel-replacement', id, current, async () => {
      await cancelScanReplacement(id)
      if (isCurrent(id, current) && workspace.value) workspace.value.replacement_batch = null
    })
  }

  async function commitReplacement(): Promise<void> {
    const id = sessionId.value; const candidate = replacementBatch.value; const current = generation
    const selectedEnhancement = enhanceImages.value
    if (!id || !candidate || !candidate.file_count) return
    await runAction('commit-replacement', id, current, async () => {
      let batch
      try {
        batch = await commitScanReplacement(id, candidate.revision)
      } catch (error) {
        if (!isAmbiguousWriteError(error)) throw error
        const reconciled = await fetchGradingWorkspace(id)
        if (
          reconciled.upload_batch.batch_id !== candidate.batch_id
          || reconciled.replacement_batch
        ) throw error
        applyWorkspaceSnapshot(reconciled)
        batch = reconciled.upload_batch
      }
      if (!isCurrent(id, current) || !workspace.value) return
      workspace.value.upload_batch = batch
      workspace.value.replacement_batch = null
      workspace.value.grading_run = null
      workspace.value.grading_job = null
      preflight.value = null
      activeJobId.value = null
      preflightJobId.value = null
      resetPlanSelection()
      let job: JobResponse
      try {
        enhanceImages.value = selectedEnhancement
        job = await startPreflight(id, selectedEnhancement)
        workspace.value.upload_batch.enhance_images = selectedEnhancement
      } catch {
        throw new Error('最新答卷已经替换成功，但预检没有启动。旧数据已按确认永久清除；请点击“运行或重新运行预检”。')
      }
      if (!isCurrent(id, current)) return
      jobStore.track(job)
      preflightJobId.value = job.id
    })
  }

  return { sessionId, workspace, preflight, students, loadState, busyAction, errorMessage, decisionConflicts,
    activeJobId, preflightJobId, selectedMode, gradingPlan, planState, planErrorMessage,
    uploadBatch, replacementBatch, gradingRun, gradingState, gradingPresentation, preflightJob, gradingJob,
    enhanceImages, canChooseEnhancement, imageSourceLabel,
    load, prefetch, cachedInterventionSummary, rememberInterventionSummary,
    addFiles, appendFiles, beginReplacement, remove, clear, analyze, refreshPreflight,
    saveDecisions, previewPlan, begin, control, cancel, supplement, newBatch,
    cancelReplacement, commitReplacement }
})
