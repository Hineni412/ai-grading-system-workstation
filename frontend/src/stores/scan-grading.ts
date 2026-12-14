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
  type ScanUploadMode,
} from '../api/scan-grading'
import { TERMINAL_JOB_STATUSES, type JobResponse } from '../api/jobs'
import type { ReviewQuestionSummary } from '../api/review'
import { ApiError, isAmbiguousWriteError } from '../api/errors'
import { useJobStore } from './jobs'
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
  const preflightRefreshFailed = ref(false)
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
  let workspaceRefresh: Promise<boolean> | null = null
  let workspaceRefreshQueued = false
  let pendingPreflightRefresh: { batchId: string; jobId: number } | null = null
  // 复核题摘要按考试保留在同次会话里：预取与重进页面先展示上次结果，后台再刷新。
  const interventionSummaryCache = new Map<number, ReviewQuestionSummary[]>()

  const uploadBatch = computed(() => workspace.value?.upload_batch ?? null)
  const replacementBatch = computed(() => workspace.value?.replacement_batch ?? null)
  const replacementRecovery = computed(() => workspace.value?.replacement_recovery ?? null)
  const uploadBlocker = computed(() => workspace.value?.upload_actions.message ?? '')
  const draftUploadAction = computed(() => replacementBatch.value ? 'upload_replacement' : 'upload_draft')
  function canUploadAction(action: string): boolean {
    return !busyAction.value && (workspace.value?.upload_actions.allowed.includes(action) ?? false)
  }
  function canRemoveAppended(uploadId: string): boolean {
    return canUploadAction('append')
      && (workspace.value?.upload_actions.removable_appended_ids.includes(uploadId) ?? false)
  }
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
  watch(gradingState, (state) => {
    if (state && sessionId.value && workspace.value) {
      const sessions = useSessionStore()
      if (gradingRunState(state).finished) {
        void sessions.refreshGradingState(sessionId.value).catch(() => {})
      } else {
        sessions.updateGradingState(sessionId.value, state)
      }
    }
  })
  const preflightJob = computed(() => (
    preflightJobId.value === null ? null : jobStore.jobs[preflightJobId.value] ?? null
  ))
  const gradingJob = computed(() => (
    activeJobId.value === null ? null : jobStore.jobs[activeJobId.value] ?? null
  ))
  const canEditDecisions = computed(() => Boolean(preflight.value
    && !preflightJobId.value
    && !activeJobId.value
    && !preflightRefreshFailed.value
    && !replacementBatch.value && !replacementRecovery.value))
  const matchReady = computed(() => canEditDecisions.value && !preflight.value?.input_changed
    && !preflight.value?.grading_blockers.length)
  const examGradingState = computed(() => useSessionStore().sessions
    .find(exam => exam.id === sessionId.value)?.grading_state)
  // 外部助手只保存成绩，不建立应用内批改任务。考试状态已按本批原卷和学生核对。
  const savedGradingState = computed(() => {
    if (gradingState.value || !matchReady.value || busyAction.value === 'grading') return ''
    const state = examGradingState.value
    return state === 'completed' || state === 'review_required' || state === 'partial' ? state : ''
  })
  const gradingPresentation = computed(() => {
    const state = gradingState.value
    const exam = examGradingState.value
    if ((state === 'partial' || state === 'review_required')
      && (exam === 'completed' || exam === 'review_required')) {
      return gradingRunState(exam)
    }
    // 只交回部分答卷时仍可继续批改，不能当作已结束的运行。
    if (savedGradingState.value === 'partial') return { ...gradingRunState('partial'), finished: false }
    return gradingRunState(state || savedGradingState.value)
  })
  const canSupplement = computed(() => matchReady.value && !busyAction.value && !activeJobId.value
    && (gradingRun.value?.allowed_actions.includes('supplement_new_matches') ?? false))
  const planRevisionMarker = computed(() => [
    sessionId.value ?? '',
    uploadBatch.value?.batch_id ?? '',
    uploadBatch.value?.revision ?? -1,
    preflight.value?.revision ?? -1,
    preflight.value?.assignment_revision ?? -1,
    preflightJobId.value ?? '',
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
    if (error instanceof ApiError && error.code === 'scan_upload_revision_conflict') {
      return '答卷批次已更新，请刷新工作区后重试。'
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
    const nextBatchId = next.upload_batch.batch_id
    if (pendingPreflightRefresh && pendingPreflightRefresh.batchId !== nextBatchId) pendingPreflightRefresh = null
    if (nextBatchId !== workspace.value?.upload_batch.batch_id) {
      enhanceImages.value = false
      preflight.value = null
      preflightRefreshFailed.value = false
      decisionConflicts.value = []
      resetPlanSelection()
      if (workspace.value) useSessionStore().updateGradingState(next.session_id, 'created')
    }
    if (next.replacement_recovery) preflight.value = null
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
    if (scanJob && !TERMINAL_JOB_STATUSES.has(scanJob.status)
      && !TERMINAL_JOB_STATUSES.has(jobStore.jobs[scanJob.id]?.status ?? scanJob.status)) {
      jobStore.track(scanJob)
      preflightJobId.value = scanJob.id
    } else {
      preflightJobId.value = null
    }
  }

  async function refreshWorkspaceSnapshot(fresh = false): Promise<boolean> {
    const id = sessionId.value; const current = generation
    if (!id) return false
    if (workspaceRefresh) {
      if (fresh) {
        await workspaceRefresh
        return isCurrent(id, current) && await refreshWorkspaceSnapshot(true)
      }
      workspaceRefreshQueued = true
      return workspaceRefresh
    }
    const refresh = (async () => {
      try {
        const next = await fetchGradingWorkspace(id)
        if (!isCurrent(id, current)) return false
        applyWorkspaceSnapshot(next)
        return true
      } catch (error) {
        if (isCurrent(id, current)) errorMessage.value = safeMessage(error)
        return false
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

  async function load(id: number): Promise<void> {
    const current = ++generation
    // 同一场考试且已有完整数据时按「静默重查」处理：界面保留旧数据直到新结果到位。
    const revalidate = sessionId.value === id
      && workspace.value !== null
      && loadState.value === 'ready'
    sessionId.value = id
    workspaceRefreshQueued = false
    pendingPreflightRefresh = null
    busyAction.value = ''
    errorMessage.value = ''
    preflightRefreshFailed.value = false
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
      const [, next, studentList, preflightResult] = await Promise.all([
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
      preflight.value = !next.replacement_recovery && next.upload_batch.state === 'frozen'
        && preflightResult.value?.scan_batch_id === next.upload_batch.batch_id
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
      if (preflightResult.value && !preflight.value && next.upload_batch.state === 'frozen'
        && !next.replacement_recovery) {
        await reloadPreflight(id, current)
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
      if (isCurrent(id, expectedGeneration)) {
        busyAction.value = ''
        refreshAfterPreflightCompletion()
      }
    }
  }

  async function uploadFiles(files: File[], mode: ScanUploadMode): Promise<void> {
    const id = sessionId.value; const current = generation
    const batch = mode === 'replacement' ? replacementBatch.value : uploadBatch.value
    if (!id || !batch || !canUploadAction(mode === 'append' ? 'append' : draftUploadAction.value)) return
    await runAction('upload', id, current, async () => {
      const failures: unknown[] = []
      for (const file of files) {
        if (!isCurrent(id, current)) return
        try { await uploadScan(id, file, mode, batch.batch_id) } catch (error) { failures.push(error) }
      }
      if (!isCurrent(id, current)) return
      await refreshWorkspaceSnapshot(true)
      if (mode === 'append' && isCurrent(id, current)) await reloadPreflight(id, current)
      if (failures.length) {
        throw new Error(failures.length === 1 ? safeMessage(failures[0])
          : failures.length + ' 个文件未加入，已上传的文件仍保留。' + safeMessage(failures[0]))
      }
    })
  }

  function addFiles(files: File[]): Promise<void> {
    return uploadFiles(files, replacementBatch.value ? 'replacement' : 'default')
  }

  function appendFiles(files: File[]): Promise<void> {
    return uploadFiles(files, 'append')
  }

  async function beginReplacement(): Promise<void> {
    const id = sessionId.value; const current = generation
    if (!id || !canUploadAction('begin_replacement')) return
    await runAction('begin-replacement', id, current, async () => {
      await beginScanReplacement(id)
      if (!isCurrent(id, current)) return
      enhanceImages.value = false
      resetPlanSelection()
      await refreshWorkspaceSnapshot(true)
    })
  }

  async function remove(uploadId: string, append = false): Promise<void> {
    const id = sessionId.value; const current = generation
    const replacement = replacementBatch.value !== null
    const batch = replacementBatch.value ?? uploadBatch.value
    if (!id || !batch || !(append ? canRemoveAppended(uploadId) : canUploadAction(draftUploadAction.value))) return
    await runAction('remove', id, current, async () => {
      try {
        await removeScan(id, uploadId, batch, append ? 'append' : replacement ? 'replacement' : 'default')
      } finally {
        if (isCurrent(id, current)) await refreshWorkspaceSnapshot(true)
        if (append && isCurrent(id, current)) await reloadPreflight(id, current)
      }
    })
  }

  async function clear(): Promise<void> {
    const id = sessionId.value; const current = generation
    const batch = replacementBatch.value ?? uploadBatch.value
    if (!id || !batch?.file_count || !canUploadAction(draftUploadAction.value)) return
    await runAction('clear', id, current, async () => {
      await clearScans(id, batch, Boolean(replacementBatch.value))
      if (isCurrent(id, current)) await refreshWorkspaceSnapshot(true)
    })
  }

  async function analyze(): Promise<void> {
    const id = sessionId.value; const batch = uploadBatch.value; const current = generation
    if (!id || !batch || !canUploadAction('preflight')) return
    const enhancement = batchEnhancement.value ?? enhanceImages.value
    await runAction('preflight', id, current, async () => {
      try {
        if (batch.state === 'draft') await freezeScans(id, batch)
        if (!isCurrent(id, current)) return
        const job = await startPreflight(id, enhancement, batch.batch_id)
        if (!isCurrent(id, current)) return
        jobStore.track(job)
        preflightJobId.value = job.id
      } finally {
        if (isCurrent(id, current)) await refreshAfterPreflightStart(id, current)
      }
    })
  }

  async function refreshAfterPreflightStart(id: number, current: number): Promise<void> {
    const loaded = await refreshWorkspaceSnapshot(true)
    if (!loaded || !isCurrent(id, current)) return
    const completed = workspace.value?.scan_analysis_job
    if (completed?.status !== 'succeeded' || completed.scan_batch_id !== uploadBatch.value?.batch_id) return
    pendingPreflightRefresh = null
    await reloadPreflight(id, current, true)
  }

  async function reloadPreflight(id: number, current: number, completionRefresh = false): Promise<void> {
    if (replacementRecovery.value) return
    try {
      const result = await fetchPreflight(id)
      if (isCurrent(id, current) && !replacementRecovery.value
        && result.scan_batch_id === uploadBatch.value?.batch_id) {
        preflight.value = result
        preflightRefreshFailed.value = false
      }
    } catch (error) {
      if (error instanceof ApiError && error.code === 'scan_preflight_not_found' && !completionRefresh) {
        if (isCurrent(id, current)) preflight.value = null
        return
      }
      if (completionRefresh && isCurrent(id, current)) preflightRefreshFailed.value = true
      throw error
    }
  }

  async function refreshPreflight(): Promise<void> {
    const id = sessionId.value; const current = generation
    if (!id) return
    await runAction('refresh-preflight', id, current, async () => {
      const loaded = await refreshWorkspaceSnapshot(true)
      if (!isCurrent(id, current)) return
      if (loaded) await reloadPreflight(id, current,
        preflightRefreshFailed.value || workspace.value?.scan_analysis_job?.status === 'succeeded')
      else preflightRefreshFailed.value = true
    })
  }

  function refreshAfterPreflightCompletion(): void {
    const completion = pendingPreflightRefresh
    if (!completion || busyAction.value) return
    pendingPreflightRefresh = null
    if (completion.batchId !== uploadBatch.value?.batch_id) return
    // Retire the event before reading so a failed read cannot reschedule it.
    if (preflightJobId.value === completion.jobId) preflightJobId.value = null
    void refreshPreflight()
  }

  watch(
    [preflightJobId, () => preflightJob.value?.status],
    ([jobId, status]) => {
      const id = sessionId.value; const batchId = uploadBatch.value?.batch_id
      if (status === 'succeeded' && jobId !== null && id !== null && batchId
        && Number(preflightJob.value?.payload.session_id) === id
        && preflightJob.value?.payload.scan_batch_id === batchId) {
        pendingPreflightRefresh = { batchId, jobId }
        refreshAfterPreflightCompletion()
      }
      if ((status === 'failed' || status === 'cancelled') && sessionId.value !== null) {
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
        : `${job.id}:${job.status}:${job.stage}:${job.progress}:${job.updated_at}`
    },
    (marker) => {
      if (marker !== null) void refreshWorkspaceSnapshot()
    },
  )

  async function saveDecisions(decisions: ScanDecision[], allowPartialMatches = false): Promise<boolean> {
    const id = sessionId.value; const check = preflight.value; const current = generation
    if (!id || !check || !canEditDecisions.value) return false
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
        saved = await saveScanDecisions(id, check, decisions, allowPartialMatches)
      } catch (error) {
        if (isCurrent(id, current) && error instanceof ApiError && error.code === 'scan_match_conflict'
          && Array.isArray(error.details.conflicts)) {
          decisionConflicts.value = [...retainedConflicts, ...error.details.conflicts as ScanMatchConflict[]]
        }
        if (error instanceof ApiError && error.code === 'scan_decision_revision_conflict') {
          try {
            await refreshWorkspaceSnapshot(true)
            if (isCurrent(id, current)) await reloadPreflight(id, current)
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
      check.grading_blockers = saved.grading_blockers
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
      if (result.mode !== mode || result.scan_batch_id !== batch.batch_id
        || result.upload_revision !== batch.revision || result.decision_revision !== check.revision) {
        await refreshWorkspaceSnapshot(true)
        if (isCurrent(id, current)) await reloadPreflight(id, current)
        throw new Error('答卷或匹配已更新，请重新预览批改计划。')
      }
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

  async function begin(confirmPending: boolean): Promise<void> {
    const id = sessionId.value; const plan = gradingPlan.value
    const current = generation
    if (!id || !matchReady.value || plan?.mode !== 'ai' || plan.status !== 'ready') return
    invalidatePlan()
    await runAction('grading', id, current, async () => {
      const job = await startGrading(id, plan, confirmPending)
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
    if (!id || !run || !canSupplement.value) return
    await runAction('supplement', id, current, async () => {
      const job = await supplementGrading(id, run.run_id)
      if (!isCurrent(id, current)) return
      jobStore.track(job)
      activeJobId.value = job.id
      await refreshWorkspaceSnapshot()
    })
  }

  async function cancelReplacement(): Promise<void> {
    const id = sessionId.value; const current = generation
    const candidate = replacementBatch.value
    if (!id || !candidate || !canUploadAction('cancel_replacement')) return
    await runAction('cancel-replacement', id, current, async () => {
      await cancelScanReplacement(id, candidate.batch_id)
      if (isCurrent(id, current)) await refreshWorkspaceSnapshot(true)
    })
  }

  async function commitReplacement(): Promise<void> {
    const id = sessionId.value; const candidate = replacementBatch.value; const current = generation
    const selectedEnhancement = enhanceImages.value
    if (!id || !candidate || !canUploadAction('commit_replacement')) return
    await runAction('commit-replacement', id, current, async () => {
      try {
        await commitScanReplacement(id, candidate, selectedEnhancement)
      } catch (error) {
        const cleanupPending = error instanceof ApiError && error.code === 'scan_replacement_cleanup_pending'
        if (!isAmbiguousWriteError(error) && !cleanupPending) throw error
        if (!isCurrent(id, current)) return
        await refreshWorkspaceSnapshot(true)
        if (!isCurrent(id, current)) return
        if (replacementRecovery.value) return
        if (uploadBatch.value?.batch_id !== candidate.batch_id) throw error
      }
      if (!isCurrent(id, current)) return
      try {
        const job = await startPreflight(id, selectedEnhancement, candidate.batch_id)
        if (isCurrent(id, current)) jobStore.track(job)
      } catch (error) {
        throw new Error(`新答卷已生效。预检未启动。${safeMessage(error)}`)
      } finally {
        if (isCurrent(id, current)) await refreshAfterPreflightStart(id, current)
      }
    })
  }

  return { sessionId, workspace, preflight, students, loadState, busyAction, errorMessage, decisionConflicts,
    activeJobId, preflightJobId, selectedMode, gradingPlan, planState, planErrorMessage, preflightRefreshFailed,
    uploadBatch, replacementBatch, gradingRun, gradingState, savedGradingState, gradingPresentation, preflightJob, gradingJob,
    replacementRecovery, uploadBlocker, draftUploadAction, canUploadAction, canRemoveAppended,
    canEditDecisions, matchReady, canSupplement,
    enhanceImages, canChooseEnhancement, imageSourceLabel,
    load, cachedInterventionSummary, rememberInterventionSummary,
    addFiles, appendFiles, beginReplacement, remove, clear, analyze, refreshPreflight,
    saveDecisions, previewPlan, begin, control, cancel, supplement,
    cancelReplacement, commitReplacement }
})
