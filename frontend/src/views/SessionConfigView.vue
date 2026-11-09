<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { useRoute } from 'vue-router'
import { useResizeObserver } from '@vueuse/core'

import ConfigStageRail from '../components/config/ConfigStageRail.vue'
import ConfigSourceUpload from '../components/config/ConfigSourceUpload.vue'
import ConfigGenerationPanel from '../components/config/ConfigGenerationPanel.vue'
import ConfigSaveResult from '../components/config/ConfigSaveResult.vue'
import QuestionBlockReview from '../components/config/QuestionBlockReview.vue'
import RubricEditorTable from '../components/config/RubricEditorTable.vue'
import ScoringUnitEditor from '../components/config/ScoringUnitEditor.vue'
import SessionDraftPanel from '../components/config/SessionDraftPanel.vue'
import AppButton from '../components/design-system/AppButton.vue'
import StatusBadge from '../components/design-system/StatusBadge.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import { ApiError, isAmbiguousWriteError, isAuthoritativeNotFoundError } from '../api/errors'
import {
  abandonConfigGenerationRequest,
  createClientRequestToken,
  fetchConfigEditor,
  fetchConfigGenerationPreview,
  fetchConfigGenerationJobByToken,
  saveConfigEditor,
  submitConfigGeneration,
  type ConfigEditorCommand,
  type ConfigEditorResponse,
  type ConfigEditorSaveRequest,
  type ConfigEditorSaveResponse,
  type ConfigGenerationRequest,
} from '../api/config-workspace'
import type { JobResponse } from '../api/jobs'
import type { SessionKind } from '../api/sessions'
import { fetchScoreImportState } from '../api/score-import'
import { fetchRegionReadiness, type RegionReadiness } from '../api/template-regions'
import { chapterTypeCostNote } from '../api/question-bank'
import { useConfirm } from '../composables/useConfirm'
import { useConfigQuestionFocus } from '../composables/useConfigQuestionFocus'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useConfigWorkspaceStore } from '../stores/config-workspace'
import { useJobStore } from '../stores/jobs'
import { useSessionStore } from '../stores/session'
import '../styles/session-config.css'
import '../styles/import-exam.css'

const props = withDefaults(defineProps<{
  workspaceHydrating?: boolean
  editorSaver?: (sessionId: number, request: ConfigEditorSaveRequest) => Promise<ConfigEditorSaveResponse>
  editorLoader?: (sessionId: number) => Promise<ConfigEditorResponse>
  generationSubmitter?: (sessionId: number, request: ConfigGenerationRequest) => Promise<JobResponse>
  generationLoader?: (sessionId: number, requestToken: string) => Promise<JobResponse>
  requestAbandoner?: (sessionId: number, requestToken: string) => Promise<void>
  templateReadinessLoader?: (sessionId: number) => Promise<RegionReadiness>
}>(), {
  workspaceHydrating: false,
  editorSaver: saveConfigEditor,
  editorLoader: fetchConfigEditor,
  generationSubmitter: submitConfigGeneration,
  generationLoader: fetchConfigGenerationJobByToken,
  requestAbandoner: abandonConfigGenerationRequest,
  templateReadinessLoader: fetchRegionReadiness,
})

const sessionStore = useSessionStore()
const route = useRoute()
const curriculumScope = useCurriculumScopeStore()
const { requestQuestionFocus } = useConfigQuestionFocus()
const configStore = useConfigWorkspaceStore()
const jobStore = useJobStore()
const workspace = ref<HTMLElement | null>(null)
const pageHeader = computed(() => workspace.value?.querySelector<HTMLElement>('.page-header') ?? null)
const pageHeaderHeight = ref(0)
const pageLoading = computed(() => sessionStore.loadState === 'loading' || props.workspaceHydrating)
useResizeObserver(pageHeader, () => {
  pageHeaderHeight.value = pageHeader.value?.getBoundingClientRect().height ?? 0
})
const { confirm } = useConfirm()
const requestedStage = ref(new URLSearchParams(window.location.search).get('stage'))
type StageId = 'draft' | 'source' | 'generation' | 'editor' | 'template' | 'import'
const activePanel = ref<'source' | 'editor'>('source')
const sourceStage = ref<'draft' | 'source' | 'generation'>('draft')
const transitionName = ref<'fx-stage-forward' | 'fx-stage-back'>('fx-stage-forward')
const pendingStageFocus = ref<'draft' | 'source' | 'generation' | null>(null)
const structureQuestion = ref('')
const regenerationSubmitting = ref(false)
const activeRegenerationMode = ref<'batched' | null>(null)
const regenerationMessage = ref('')
const regenerationError = ref('')
const inlineRegenerationJobId = ref<number | null>(null)
const rubricInputValid = ref(true)
const saveFailureReason = ref('')
const scoreReviewRequiredQuestions = ref(new Set<string>())
const scoreReviewSatisfiedQuestions = ref(new Set<string>())
const templatePresent = ref(false)
const templateReady = ref(false)
const importDone = ref(false)
let templateLoadGeneration = 0

const draftKind = ref<SessionKind>('scan')
watch([() => route.query.kind, () => sessionStore.selectedSessionId], ([kind, sessionId]) => {
  if (sessionId === null) draftKind.value = kind === 'zhixue_import' ? 'zhixue_import' : 'scan'
}, { immediate: true })
const isImportSession = computed(
  () => (sessionStore.currentSession?.kind ?? draftKind.value) === 'zhixue_import',
)
const importVolumeLabel = computed(() => curriculumScope.volumes.find(
  volume => volume.id === sessionStore.currentSession?.curriculum_volume_id,
)?.label ?? '暂不归类')
async function reviewImportQuestion(questionId: string): Promise<void> {
  await selectStage('source')
  await nextTick()
  requestQuestionFocus(questionId)
}

const saving = computed(() => configStore.saveStatus === 'saving')
const saveUnknown = computed(() => configStore.saveStatus === 'unknown')
const submissionPending = computed(() => configStore.hasPendingSubmission)
const configJobActive = computed(() => {
  const current = configStore.jobId === null ? null : jobStore.jobs[configStore.jobId]
  return current?.job_type === 'config_generation'
    && current.payload.session_id === configStore.sessionId
    && !['succeeded', 'failed', 'cancelled'].includes(current.status)
})
const inlineRegenerationJob = computed(() => inlineRegenerationJobId.value === null
  ? null
  : jobStore.jobs[inlineRegenerationJobId.value] ?? null)
const regenerationBusy = computed(() => regenerationSubmitting.value
  || configJobActive.value || submissionPending.value)
const canRegenerateBatched = computed(() => configStore.canGenerate
  && blockingQualityQuestionIds.value.length > 0)
const templateReadinessTrigger = computed(() => {
  const current = configStore.jobId === null ? null : jobStore.jobs[configStore.jobId]
  if (current?.job_type !== 'config_generation'
    || current.payload.session_id !== configStore.sessionId) return ''
  return `${current.id}:${current.status}:${String(current.result.mapping_status ?? '')}`
})
const editorIssues = computed(() => [
  ...(configStore.editor?.issues ?? []),
  ...configStore.serverIssues,
])
const blockingIssues = computed(() => (configStore.editor?.issues ?? [])
  .some((issue) => issue.severity === 'error'))
const blockingQualityQuestionIds = computed(() => {
  const knownQuestionIds = [...scoringQuestions.value]
    .sort((left, right) => right.length - left.length || left.localeCompare(right))
  const result: string[] = []
  for (const issue of editorIssues.value) {
    if (issue.code !== 'quality_blocking') continue
    const message = issue.message.trim()
    for (const questionId of knownQuestionIds) {
      const prefix = `[质量检查-阻断] ${questionId}`
      if (message === prefix || message.startsWith(`${prefix} `)
        || message.startsWith(`${prefix}/`)) {
        if (!result.includes(questionId)) result.push(questionId)
        break
      }
    }
  }
  return result
})
const saveNeeded = computed(() => configStore.hasDirtyEditor)
const pendingScoreReviewQuestions = computed(() => new Set(
  [...scoreReviewRequiredQuestions.value]
    .filter((questionId) => scoringQuestions.value.includes(questionId)
      && !scoreReviewSatisfiedQuestions.value.has(questionId)),
))
const saveBlocked = computed(() => blockingIssues.value || !rubricInputValid.value
  || pendingScoreReviewQuestions.value.size > 0)
const solutionQuestionTypes = new Set(['proof', 'calculation', 'comprehensive'])
const scoringQuestions = computed(() => [...new Set(
  configStore.effectiveEditorRows
    .filter((row) => solutionQuestionTypes.has(row.question_type))
    .map((row) => row.question_id),
)])
const structureEditable = computed(() => scoringQuestions.value.length > 0 && !isImportSession.value)
const structureCommands = computed(() => configStore.editorCommands.filter(
  (command): command is Extract<ConfigEditorCommand, { kind: 'replace_question_structure' }> =>
    command.kind === 'replace_question_structure',
))
const structureBlockedQuestionIds = computed(() => {
  const solutionIds = new Set(scoringQuestions.value)
  if (solutionIds.size === 0) return []
  const questionByRow = new Map((configStore.editor?.rows ?? [])
    .map((row) => [row.row_id, row.question_id]))
  const blocked = new Set<string>()
  for (const edit of configStore.editorEdits) {
    const touchesStructure = Object.entries(edit).some(([field, value]) => (
      field !== 'row_id' && field !== 'score' && field !== 'core_goal' && value !== undefined
    ))
    if (!touchesStructure) continue
    const questionId = questionByRow.get(edit.row_id)
    if (questionId !== undefined && solutionIds.has(questionId)) blocked.add(questionId)
  }
  return [...blocked]
})
const reviewQuestionIds = computed(() => scoringQuestions.value
  .filter((questionId) => pendingScoreReviewQuestions.value.has(questionId)))
function structureRowsFor(questionId: string) {
  return configStore.effectiveEditorRows.filter((row) => row.question_id === questionId)
}
function structureCommandFor(questionId: string) {
  return configStore.editorCommands.find(
    (command): command is Extract<ConfigEditorCommand, { kind: 'replace_question_structure' }> =>
      command.kind === 'replace_question_structure' && command.question_id === questionId,
  )
}
function syncStructureQuestion(): void {
  if (structureQuestion.value && !scoringQuestions.value.includes(structureQuestion.value)) {
    structureQuestion.value = ''
  }
  if (!structureQuestion.value && reviewQuestionIds.value.length > 0) {
    structureQuestion.value = reviewQuestionIds.value[0]!
  }
}
watch([scoringQuestions, reviewQuestionIds], syncStructureQuestion)
watch(() => configStore.editor?.revision, () => {
  structureQuestion.value = ''
  syncStructureQuestion()
})
const templateAction = computed(() => templateReady.value ? '查看已确认版本'
  : templatePresent.value ? '继续标定' : '准备样卷')
const templateSummary = computed(() => templateReady.value
  ? '题框已确认，可查看正式版本。'
  : templatePresent.value ? '样卷已上传，题框标定尚未确认。'
    : '尚未上传样卷，请准备双页 PDF 后开始标定。')
const activeStage = computed<StageId>(() => activePanel.value === 'editor'
  ? 'editor'
  : sourceStage.value)

watch([() => configStore.phase, pageLoading], ([phase, loading]) => {
  if (loading || requestedStage.value !== null) return
  if (phase === 'editor') {
    if (isImportSession.value) {
      activePanel.value = 'source'
      sourceStage.value = 'generation'
      return
    }
    if (activePanel.value !== 'editor') transitionName.value = 'fx-stage-forward'
    activePanel.value = 'editor'
    return
  }
  if (activePanel.value !== 'source') transitionName.value = 'fx-stage-back'
  activePanel.value = 'source'
  sourceStage.value = phase === 'draft' && isImportSession.value && sessionStore.currentSession
    ? 'source' : phase
}, { immediate: true })

watch(
  [() => configStore.editor?.configured === true, pageLoading],
  ([, loading]) => {
    if (loading) return
    const stage = requestedStage.value
    if (stage === null || !['draft', 'source', 'generation', 'editor'].includes(stage)) return
    if (stage === 'editor' && !configStore.editor?.configured) return
    requestedStage.value = null
    void selectStage(stage as Exclude<StageId, 'template'>)
  },
  { immediate: true },
)

async function selectStage(stage: StageId): Promise<void> {
  if (!sessionStore.currentSession) stage = 'draft'
  if (stage === 'generation' && !configStore.source && configStore.jobId === null
    && configStore.pendingJobRequestToken === null) stage = 'source'
  if (stage === 'import') {
    const sessionId = sessionStore.currentSession?.id
    if (sessionId !== undefined && configStore.editor?.configured) {
      window.location.assign(`/sessions/${sessionId}/import`)
    }
    return
  }
  if (stage === 'template') {
    const sessionId = sessionStore.currentSession?.id
    if (sessionId !== undefined && configStore.editor?.configured) {
      window.location.assign(`/sessions/${sessionId}/regions`)
    }
    return
  }
  if (stage === 'editor') {
    if (!configStore.editor?.configured) return
    transitionName.value = 'fx-stage-forward'
    activePanel.value = 'editor'
    await nextTick()
    document.querySelector<HTMLElement>('#rubric-ledger-title')?.focus()
    return
  }
  if (configStore.source) void configStore.loadSourceDuplicates()
  transitionName.value = 'fx-stage-back'
  const panelChanging = activePanel.value !== 'source'
  sourceStage.value = stage
  pendingStageFocus.value = stage
  activePanel.value = 'source'
  if (!panelChanging) {
    await nextTick()
    focusPendingStage()
  }
}

function focusPendingStage(): void {
  const stage = pendingStageFocus.value
  if (stage === null) return
  pendingStageFocus.value = null
  const target = document.querySelector<HTMLElement>(
    stage === 'draft' ? '#session-draft-title'
      : stage === 'source' ? '#config-source-stage'
        : '#config-generation-stage',
  )
  target?.focus({ preventScroll: true })
  target?.scrollIntoView?.({ behavior: 'smooth', block: 'start' })
}

watch([
  () => sessionStore.currentSession?.id ?? null,
  () => configStore.editor?.revision ?? '',
  templateReadinessTrigger,
], async ([sessionId]) => {
  const generation = ++templateLoadGeneration
  templatePresent.value = false
  templateReady.value = false
  importDone.value = false
  if (sessionId === null) return
  if (sessionStore.currentSession?.kind === 'zhixue_import') {
    try {
      const state = await fetchScoreImportState(sessionId)
      if (generation !== templateLoadGeneration
        || sessionStore.currentSession?.id !== sessionId) return
      importDone.value = state.has_results
    } catch { /* keep the conservative not-imported state */ }
    return
  }
  try {
    const readiness = await props.templateReadinessLoader(sessionId)
    if (generation !== templateLoadGeneration
      || sessionStore.currentSession?.id !== sessionId) return
    templatePresent.value = readiness.template_present
    templateReady.value = readiness.template_ready
  } catch { /* keep the conservative not-started state without exposing details */ }
}, { immediate: true })

async function confirmSourceUpload(): Promise<boolean> {
  if (!configStore.hasDirtyEditor) return true
  return confirm({
    title: '替换试卷？',
    message: '替换试卷会在新文件接收成功后清除尚未保存的评分依据修改。',
    confirmLabel: '替换',
    danger: true,
  })
}

function sameValue(left: unknown, right: unknown): boolean {
  return JSON.stringify(left) === JSON.stringify(right)
}

function editorReflectsRequest(
  response: ConfigEditorResponse,
  request: ConfigEditorSaveRequest,
): boolean {
  if (request.edits.length === 0 && request.commands.length === 0) {
    return true
  }
  if (response.revision === request.revision) return false
  if (request.commands.length > 0) {
    return request.commands.every(command => {
      if (command.kind !== 'replace_question_structure' || !command.sync_evidence) return false
      const rows = response.rows.filter(row => row.question_id === command.question_id)
      const wanted = command.parts.flatMap(part => part.steps.map(step => ({ part_id: part.part_id, ...step })))
      return rows.length === wanted.length && wanted.every(step => rows.some(row =>
        row.part_id === step.part_id && row.step_id === step.step_id && row.score === step.score
        && row.core_goal === step.core_goal && row.evidence?.operation_id === command.sync_evidence?.operation_id))
    }) && request.edits.every(edit => {
      const row = response.rows.find(item => item.row_id === edit.row_id)
      if (!row) return request.commands.some(command => command.question_id
        === configStore.editor?.rows.find(item => item.row_id === edit.row_id)?.question_id)
      return Object.entries(edit).every(([field, value]) => field === 'row_id'
        || sameValue(row[field as keyof typeof row], value))
    })
  }
  const rows = new Map(response.rows.map((row) => [row.row_id, row]))
  return request.edits.every((edit) => {
    const row = rows.get(edit.row_id)
    if (!row) return false
    return Object.entries(edit).every(([field, value]) => field === 'row_id'
      || sameValue(row[field as keyof typeof row], value))
  })
}

async function saveEditor(): Promise<void> {
  if (configStore.sessionId === null || !saveNeeded.value || saveBlocked.value
    || configJobActive.value || !configStore.beginSave()) return
  const sessionId = configStore.sessionId
  const request = configStore.buildSaveRequest()
  const context = configStore.captureEditorContext()
  saveFailureReason.value = ''
  try {
    const response = await props.editorSaver(sessionId, request)
    if (!configStore.isEditorContextCurrent(context)) return
    confirmSavedScoreReviews(request)
    configStore.replaceWithAuthoritativeEditor(response)
  } catch (error) {
    if (!configStore.isEditorContextCurrent(context)) return
    saveFailureReason.value = error instanceof ApiError && error.status === 422
      ? '服务器未通过评分依据检查，请查看具体问题。'
      : error instanceof ApiError && error.status !== null && error.status >= 500
        ? '服务器保存评分依据时出错，请稍后重试；不是分值已自动恢复。'
        : '保存请求未完成，请检查连接后重试。'
    if (error instanceof ApiError
      && (error.code === 'config_revision_conflict' || error.status === 409)) {
      configStore.markConflict()
    } else if (isAmbiguousWriteError(error)) {
      try {
        const authoritative = await props.editorLoader(sessionId)
        if (!configStore.isEditorContextCurrent(context)) return
        if (editorReflectsRequest(authoritative, request)) {
          confirmSavedScoreReviews(request)
          configStore.replaceWithReconciledEditor(authoritative)
        } else if (authoritative.revision === request.revision) {
          configStore.noteSaveFailed()
        } else {
          configStore.markConflict()
        }
      } catch {
        if (configStore.isEditorContextCurrent(context)) configStore.noteSaveUnknown()
      }
    } else if (configStore.recordServerIssues(error)) {
      configStore.noteSaveFailed()
    } else {
      configStore.noteSaveFailed()
    }
  }
}

async function reloadLatestEditor(): Promise<void> {
  const sessionId = configStore.sessionId
  if (sessionId === null) return
  const context = configStore.captureEditorContext()
  try {
    const response = await props.editorLoader(sessionId)
    if (configStore.isEditorContextCurrent(context)) configStore.setEditor(response)
  } catch {
    if (configStore.isEditorContextCurrent(context)) configStore.noteSaveFailed()
  }
}

function queueCommand(command: ConfigEditorCommand): void {
  configStore.addEditorCommand(command)
  if (command.kind === 'replace_question_structure') {
    scoreReviewSatisfiedQuestions.value = new Set([
      ...scoreReviewSatisfiedQuestions.value,
      command.question_id,
    ])
    structureQuestion.value = ''
  }
}

function scoreReviewStorageKey(sessionId: number): string {
  return `config-score-review-required:${sessionId}`
}

function replaceScoreReviewRequirements(next: Set<string>): void {
  scoreReviewRequiredQuestions.value = next
  const sessionId = sessionStore.currentSession?.id
  if (sessionId === undefined) return
  try {
    if (next.size > 0) {
      window.localStorage.setItem(scoreReviewStorageKey(sessionId), JSON.stringify([...next]))
    } else {
      window.localStorage.removeItem(scoreReviewStorageKey(sessionId))
    }
  } catch { /* storage availability must not block editing */ }
}

function loadScoreReviewRequirements(sessionId: number | null): void {
  scoreReviewSatisfiedQuestions.value = new Set()
  if (sessionId === null) {
    scoreReviewRequiredQuestions.value = new Set()
    return
  }
  try {
    const stored = JSON.parse(window.localStorage.getItem(scoreReviewStorageKey(sessionId)) ?? '[]')
    scoreReviewRequiredQuestions.value = new Set(
      Array.isArray(stored) ? stored.filter((value): value is string => typeof value === 'string') : [],
    )
  } catch {
    scoreReviewRequiredQuestions.value = new Set()
  }
}

function confirmSavedScoreReviews(request: ConfigEditorSaveRequest): void {
  const savedQuestionIds = new Set(request.commands
    .filter((command) => command.kind === 'replace_question_structure')
    .map((command) => command.question_id))
  if (savedQuestionIds.size === 0) return
  replaceScoreReviewRequirements(new Set(
    [...scoreReviewRequiredQuestions.value]
      .filter((questionId) => !savedQuestionIds.has(questionId)),
  ))
  scoreReviewSatisfiedQuestions.value = new Set(
    [...scoreReviewSatisfiedQuestions.value]
      .filter((questionId) => !savedQuestionIds.has(questionId)),
  )
}

let inlineRegenerationContext: {
  jobId: number
  generationContext: number
  sessionId: number
  previousScoreReviewRequirements: Set<string> | null
} | null = null
const loadedInlineRegenerationJobs = new Set<number>()

function attachInlineRegeneration(
  next: JobResponse,
  generationContext: number,
  sessionId: number,
  previousScoreReviewRequirements: Set<string> | null = null,
): void {
  jobStore.track(next)
  if (!configStore.attachJob(next.id, generationContext)) return
  inlineRegenerationJobId.value = next.id
  inlineRegenerationContext = {
    jobId: next.id,
    generationContext,
    sessionId,
    previousScoreReviewRequirements,
  }
  regenerationMessage.value = '被拦题目重新分析已经开始，当前正式评分依据继续保留。'
}

async function abandonMissingRegeneration(
  sessionId: number,
  requestToken: string,
): Promise<void> {
  try {
    await props.requestAbandoner(sessionId, requestToken)
    configStore.clearGenerationSubmissionPending()
    activeRegenerationMode.value = null
    regenerationError.value = '服务器确认未收到这次请求，可以再次提交。'
  } catch {
    regenerationError.value = '原请求可能仍在到达服务器，当前继续锁定。请稍后再试。'
  }
}

async function regenerateBlockedEditor(): Promise<void> {
  const targetedQuestionIds = blockingQualityQuestionIds.value
  if (!canRegenerateBatched.value) return
  await regenerateEditorQuestions(targetedQuestionIds, false)
}

async function regenerateSelectedScoringQuestion(questionId: string): Promise<void> {
  await regenerateEditorQuestions([questionId], true)
}

async function regenerateEditorQuestions(
  targetedQuestionIds: string[],
  requireManualScoreReview: boolean,
): Promise<void> {
  if (regenerationBusy.value || saving.value
    || configStore.sessionId === null) return
  if (targetedQuestionIds.length === 0) return
  if (configStore.hasDirtyEditor && !await confirm({
    title: '重新分析选中题目？',
    message: `评分依据还有未保存修改。${targetedQuestionIds.join('、')} 重新分析成功后会发布新版本，未保存修改不会保留。`,
    confirmLabel: '继续',
    danger: true,
  })) return

  const sessionId = configStore.sessionId
  const generationContext = configStore.captureGenerationContext()
  const requestToken = createClientRequestToken()
  const generationJobs = Object.values(jobStore.jobs)
    .filter((record) => record.job_type === 'config_generation'
      && record.payload.session_id === sessionId
      && String(record.payload.curriculum_volume_id ?? '').trim())
  const generationJob = generationJobs
    .sort((left, right) => right.id - left.id)[0]
  const curriculumVolumeId = String(
    generationJob?.payload?.curriculum_volume_id ?? '',
  ).trim()
  if (!curriculumVolumeId) {
    regenerationError.value = '缺少题库科目选择，无法重新生成。请先用“分析并入库”生成评分依据。'
    return
  }

  let request: ConfigGenerationRequest
  try {
    request = {
      ...configStore.sourceRequest('batched', true, curriculumVolumeId),
      client_request_token: requestToken,
    }
  } catch {
    regenerationError.value = '当前试卷来源信息不完整，无法安全地只重试这道题。请刷新页面后再试。'
    return
  }
  request.regenerate_question_ids = [...targetedQuestionIds]
  request.base_revision = configStore.editor?.revision
  request.sync_to_question_bank = true
  request.curriculum_volume_id = curriculumVolumeId
  regenerationSubmitting.value = true
  try {
    const preview = await fetchConfigGenerationPreview(sessionId, request)
    if (!await confirm({ title: '确认重新分析？',
      message: `预计 ${preview.analysis_request_estimate} 次分析请求。${chapterTypeCostNote(preview)}分析后补关联不超过 ${preview.link_plan?.request_limit ?? 0} 次；仍缺分类时六册缺项补打不超过 ${preview.link_plan?.classification_request_limit ?? 0} 次。将使用配置的模型，按服务商计费；失败或结果不确定时不自动追加请求。`, confirmLabel: '重新分析' })) return
    if (preview.planned_requests) request.chapter_type_authorization = { ...preview, confirmed: true, request_limit: preview.planned_requests }
    if (preview.link_plan) request.link_authorization = { ...preview.link_plan, confirmed: true }
  } catch { regenerationError.value = '费用预估暂时无法读取，请重试；尚未提交分析。'; return }
  finally { regenerationSubmitting.value = false }
  if (configStore.captureGenerationContext() !== generationContext || configStore.sessionId !== sessionId) return
  if (!configStore.markJobSubmissionPending(requestToken, 'generate', 'batched')) return
  const previousScoreReviewRequirements = new Set(scoreReviewRequiredQuestions.value)
  if (requireManualScoreReview) {
    replaceScoreReviewRequirements(new Set([
      ...scoreReviewRequiredQuestions.value,
      ...targetedQuestionIds,
    ]))
    scoreReviewSatisfiedQuestions.value = new Set(
      [...scoreReviewSatisfiedQuestions.value]
        .filter((questionId) => !targetedQuestionIds.includes(questionId)),
    )
  }
  activeRegenerationMode.value = 'batched'
  regenerationSubmitting.value = true
  regenerationMessage.value = `正在提交 ${targetedQuestionIds.join('、')} 的重新分析任务…`
  regenerationError.value = ''
  try {
    const next = await props.generationSubmitter(sessionId, request)
    attachInlineRegeneration(
      next,
      generationContext,
      sessionId,
      requireManualScoreReview ? previousScoreReviewRequirements : null,
    )
    if (requireManualScoreReview) {
      regenerationMessage.value = `${targetedQuestionIds.join('、')} 已开始单题重试；完成后请逐项重新赋分。`
    }
  } catch (error) {
    if (isAmbiguousWriteError(error)) {
      regenerationMessage.value = '请求结果未知，正在核对这一次任务…'
      try {
        const reconciled = await props.generationLoader(sessionId, requestToken)
        attachInlineRegeneration(
          reconciled,
          generationContext,
          sessionId,
          requireManualScoreReview ? previousScoreReviewRequirements : null,
        )
      } catch (reconciliationError) {
        regenerationMessage.value = ''
        if (isAuthoritativeNotFoundError(
          reconciliationError,
          'config_generation_job_not_found',
        )) {
          await abandonMissingRegeneration(sessionId, requestToken)
          if (requireManualScoreReview) {
            replaceScoreReviewRequirements(previousScoreReviewRequirements)
          }
        } else {
          regenerationError.value = '任务结果仍无法确认。为避免重复调用模型，当前保持锁定，请稍后再试。'
        }
      }
    } else {
      configStore.clearGenerationSubmissionPending()
      if (requireManualScoreReview) {
        replaceScoreReviewRequirements(previousScoreReviewRequirements)
      }
      activeRegenerationMode.value = null
      regenerationMessage.value = ''
      regenerationError.value = '重新分析没有开始，当前正式评分依据未改变，可以再次提交。'
    }
  } finally {
    regenerationSubmitting.value = false
  }
}

watch(
  () => {
    const current = inlineRegenerationJob.value
    if (current === null) return ''
    return `${current.id}:${current.status}:${String(current.result.outcome ?? '')}`
  },
  async () => {
    const current = inlineRegenerationJob.value
    const context = inlineRegenerationContext
    if (current === null || context === null || current.id !== context.jobId) return
    if (current.status === 'queued') {
      regenerationMessage.value = '重新生成正在等待开始，当前正式评分依据继续保留。'
      return
    }
    if (current.status === 'running' || current.status === 'paused') {
      regenerationMessage.value = '重新生成正在进行，当前正式评分依据继续保留。'
      return
    }
    if (current.status === 'failed') {
      if (context.previousScoreReviewRequirements !== null) {
        replaceScoreReviewRequirements(context.previousScoreReviewRequirements)
      }
      activeRegenerationMode.value = null
      regenerationMessage.value = ''
      regenerationError.value = '重新分析失败，当前正式评分依据仍然保留，可以再次提交。'
      return
    }
    if (current.status === 'cancelled') {
      if (context.previousScoreReviewRequirements !== null) {
        replaceScoreReviewRequirements(context.previousScoreReviewRequirements)
      }
      activeRegenerationMode.value = null
      regenerationMessage.value = '重新生成已取消，当前正式评分依据仍然保留。'
      return
    }
    if (current.status !== 'succeeded') return
    if (current.result.outcome !== 'complete') {
      if (context.previousScoreReviewRequirements !== null) {
        replaceScoreReviewRequirements(context.previousScoreReviewRequirements)
      }
      activeRegenerationMode.value = null
      regenerationMessage.value = '题目分析只完成了一部分，当前正式评分依据未替换；可以再次提交失败题。'
      return
    }
    if (loadedInlineRegenerationJobs.has(current.id)) return
    loadedInlineRegenerationJobs.add(current.id)
    regenerationMessage.value = '新评分依据已生成，正在更新当前编辑区…'
    try {
      const replaced = await configStore.reloadEditorForGeneration(
        context.generationContext,
        props.editorLoader,
      )
      if (replaced && configStore.sessionId === context.sessionId) {
        activeRegenerationMode.value = null
        regenerationMessage.value = '新评分依据已更新，请继续核对。'
        regenerationError.value = ''
      }
    } catch {
      activeRegenerationMode.value = null
      regenerationMessage.value = ''
      regenerationError.value = '新评分依据已生成，但暂时无法读取；当前正式版本仍保留，可以稍后重新加载。'
    }
  },
)

watch(
  () => sessionStore.currentSession?.id ?? null,
  (sessionId) => {
    loadScoreReviewRequirements(sessionId)
    structureQuestion.value = ''
    inlineRegenerationJobId.value = null
    inlineRegenerationContext = null
    activeRegenerationMode.value = null
    regenerationMessage.value = ''
    regenerationError.value = ''
  },
  { immediate: true },
)
</script>

<template>
  <article
    ref="workspace"
    class="session-config-view config-workspace"
    :class="{ 'import-workspace': isImportSession }"
    :style="{ '--config-page-header-height': `${pageHeaderHeight}px` }"
  >
    <PageHeader title="考试配置">
      <template
        v-if="isImportSession && sessionStore.currentSession && !pageLoading && sessionStore.loadState !== 'error'"
        #meta
      >
        <div class="import-exam-chip">
          <div class="import-exam-chip__line">
            <span class="import-exam-chip__name" :title="sessionStore.currentSession.name">{{ sessionStore.currentSession.name }}</span>
            <StatusBadge tone="neutral" label="已有成绩导入" />
          </div>
          <span class="import-exam-chip__meta">{{ importVolumeLabel }} · {{ sessionStore.currentSession.exam_date || '未记录日期' }}</span>
        </div>
      </template>
      <template
        v-if="!pageLoading && sessionStore.loadState !== 'error'"
        #actions
      >
        <ConfigStageRail
          :phase="configStore.phase"
          :active-stage="activeStage"
          :session-ready="sessionStore.currentSession !== null"
          :source-ready="configStore.sourceId !== null && configStore.sourceRevision !== null"
          :generation-submitted="configStore.jobId !== null"
          :editor-ready="configStore.editor?.configured === true"
          :template-present="templatePresent"
          :template-ready="templateReady"
          :import-session="isImportSession"
          :import-done="importDone"
          @select="selectStage"
        />
      </template>
    </PageHeader>

    <StatePanel
      v-if="pageLoading"
      class="session-config-view__state"
      kind="loading"
      :title="sessionStore.loadState === 'loading' ? '正在读取考试列表…' : '正在读取考试配置…'"
     
    />
    <StatePanel
      v-else-if="sessionStore.loadState === 'error'"
      class="session-config-view__state"
      kind="error"
      title="考试列表暂时无法读取，尚未改变任何考试。"
     
      retry-label="重新加载考试列表"
      @retry="sessionStore.initialize()"
    />
    <template v-else>
      <div id="config-intake-status-slot" />
      <StatePanel v-if="sessionStore.sessions.length === 0 && !isImportSession" kind="empty" title="还没有考试" description="先创建草稿。" />
      <Transition :name="transitionName" mode="out-in" @after-enter="focusPendingStage">
        <section v-if="activePanel === 'source'" key="source" class="config-workspace__panel" aria-label="试卷准备">
          <div id="config-source-stage" tabindex="-1">
            <div class="config-intake-bar" :class="{ 'config-intake-bar--import': isImportSession }">
              <SessionDraftPanel v-model:kind="draftKind" :import-layout="isImportSession" @continue="selectStage('source')" />
              <ConfigSourceUpload
                v-if="sessionStore.currentSession"
                :import-layout="isImportSession"
                :session-id="sessionStore.currentSession.id"
                :source="configStore.source"
                :before-upload="confirmSourceUpload"
                @uploaded="configStore.acceptUploadedSource"
              />
            </div>
            <template v-if="sessionStore.currentSession">
              <QuestionBlockReview
                v-if="configStore.source"
                :source="configStore.source"
                :decisions="configStore.decisions"
                :asset-decisions="configStore.assetDecisions"
                :question-states="configStore.questionStates"
                :duplicates="configStore.sourceDuplicates"
                :duplicates-unavailable="configStore.duplicatesUnavailable"
                @update:decisions="configStore.updateDecisions"
                @update:asset-decisions="configStore.updateAssetDecisions"
              />
              <div v-if="configStore.source && !isImportSession" id="config-curriculum-volume-slot" />
            </template>
          </div>
          <div
            v-if="sessionStore.currentSession && (configStore.source || configStore.pendingJobRequestToken !== null || configStore.jobId !== null)"
            id="config-generation-stage"
            tabindex="-1"
          >
            <ConfigGenerationPanel
              :session-name="sessionStore.currentSession.name"
              :curriculum-volume-id="sessionStore.currentSession.curriculum_volume_id"
              :import-layout="isImportSession"
              @continue="selectStage(isImportSession ? 'import' : 'editor')"
              @review="reviewImportQuestion"
            />
          </div>
          <div v-if="isImportSession" id="import-action-slot" class="import-action-slot" />
        </section>
        <section
          v-else-if="sessionStore.currentSession && configStore.editor?.configured"
          key="editor"
          class="config-editor config-workspace__panel"
          aria-label="评分依据工作区"
        >
          <p
            v-if="regenerationMessage && !saveBlocked"
            class="rubric-ledger__regeneration-note"
            role="status"
          >
            {{ regenerationMessage }}
          </p>
          <RubricEditorTable
            :rows="configStore.effectiveEditorRows"
            :total-score="configStore.effectiveTotalScore"
            :original-scores="isImportSession"
            :issues="editorIssues"
            :disabled="saving || configJobActive || submissionPending"
            :show-regeneration-actions="saveBlocked"
            :can-regenerate-batched="canRegenerateBatched"
            :regeneration-busy="regenerationBusy"
            :regeneration-mode="activeRegenerationMode"
            :regeneration-submitting="regenerationSubmitting"
            :regeneration-question-ids="blockingQualityQuestionIds"
            :regeneration-message="regenerationMessage"
            :regeneration-error="regenerationError"
            :structure-editable="structureEditable"
            v-model:structure-question="structureQuestion"
            :structure-commands="structureCommands"
            :structure-blocked-question-ids="structureBlockedQuestionIds"
            :review-question-ids="reviewQuestionIds"
            @edit="configStore.updateEditor"
            @validity="rubricInputValid = $event"
            @regenerate="regenerateBlockedEditor"
            @revert-structure="configStore.removeStructureCommand"
          >
            <template #structure="{ questionId }">
              <ScoringUnitEditor
                :question-id="questionId"
                :rows="structureRowsFor(questionId)"
                :command="structureCommandFor(questionId)"
                :score-review-required="pendingScoreReviewQuestions.has(questionId)"
                :disabled="saving || configJobActive || submissionPending"
                @command="queueCommand"
                @retry="regenerateSelectedScoringQuestion"
                @close="structureQuestion = ''"
              />
              <p class="config-editor__refine-note">AI 只重试选中一题，完成后需重新确认赋分。</p>
              <p v-if="regenerationError" class="config-editor__refine-error" role="alert">{{ regenerationError }}</p>
            </template>
          </RubricEditorTable>

          <div class="config-editor__save-bar">
            <span v-if="saveBlocked" class="config-editor__save-state is-blocked">
              需先处理阻断问题
            </span>
            <span v-else-if="saveNeeded" class="config-editor__save-state">
              有未保存修改
            </span>
            <span v-else-if="saving" class="config-editor__save-state">正在保存…</span>
            <div class="config-editor__save-actions">
              <a
                v-if="isImportSession"
                class="config-editor__next-link"
                :href="`/sessions/${sessionStore.currentSession.id}/import`"
              >导入成绩 →</a>
              <template v-else>
                <a
                  class="config-editor__next-link"
                  :href="`/sessions/${sessionStore.currentSession.id}/regions`"
                  :title="templateSummary"
                >样卷题框 · {{ templateAction }} →</a>
                <a
                  v-if="templateReady"
                  class="config-editor__next-link"
                  :href="`/sessions/${sessionStore.currentSession.id}/grading-run`"
                >批改执行 →</a>
              </template>
              <AppButton
                type="button"
                variant="primary"
                name="保存评分依据"
                class="config-editor__save-primary"
                :disabled="!saveNeeded || saveBlocked || saving || saveUnknown || configJobActive || submissionPending"
                @click="saveEditor"
              >{{ saving ? '正在保存…' : '保存评分依据' }}</AppButton>
            </div>
          </div>
          <ConfigSaveResult
            :status="configStore.saveStatus === 'saving' ? 'idle' : configStore.saveStatus"
            :mapping-status="configStore.mappingStatus"
            :failure-reason="saveFailureReason"
            :issues="configStore.serverIssues"
            @reload="reloadLatestEditor"
          />
        </section>
      </Transition>
    </template>
  </article>
</template>

<style scoped>
.session-config-view p { margin: 0; }
.session-config-view__state { margin: 0 var(--page-inset-x); }
.config-workspace__panel { min-width: 0; }
</style>
