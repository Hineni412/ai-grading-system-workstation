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
import { MessageSquarePlus, MessageSquareText, Sparkles, Undo2 } from '@lucide/vue'
import { useScoreAutosave } from '../components/config/score-assist/autosave'
import { useScoreReview } from '../components/config/score-assist/review'
import ScoreNotePanel from '../components/config/score-assist/ScoreNotePanel.vue'
import ScoreMargin from '../components/config/score-assist/ScoreMargin.vue'
import ScoreComparison from '../components/config/score-assist/ScoreComparison.vue'
import ConfigQuestionDialog from '../components/config/ConfigQuestionDialog.vue'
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
import { useConfirm } from '../composables/useConfirm'
import { useConfigQuestionFocus } from '../composables/useConfigQuestionFocus'
import {
  confirmExamAnalysis, configMappingStatus, generationConfigSaved, editableGenerationId, useConfigWorkspaceStore,
} from '../stores/config-workspace'
import { useJobStore } from '../stores/jobs'
import { useSessionStore } from '../stores/session'
import '../styles/session-config.css'
import '../styles/import-exam.css'
import '../styles/score-assist.css'
import '../styles/score-comparison.css'

const props = withDefaults(defineProps<{
  workspaceHydrating?: boolean
  editorSaver?: (sessionId: number, request: ConfigEditorSaveRequest) => Promise<ConfigEditorSaveResponse>
  editorLoader?: (sessionId: number, signal?: AbortSignal, evidenceOperationId?: string, draftJobId?: number) => Promise<ConfigEditorResponse>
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
const { requestQuestionFocus } = useConfigQuestionFocus()
const configStore = useConfigWorkspaceStore()
const jobStore = useJobStore()
const workspace = ref<HTMLElement | null>(null)
const pageHeader = computed(() => workspace.value?.querySelector<HTMLElement>('.page-header') ?? null)
const pageHeaderHeight = ref(0)
const saveBar = ref<HTMLElement | null>(null)
const saveBarHeight = ref(60)
useResizeObserver(saveBar, () => {
  if (saveBar.value?.offsetHeight) saveBarHeight.value = saveBar.value.offsetHeight
})
const pageLoading = computed(() => sessionStore.loadState === 'loading' || props.workspaceHydrating)
useResizeObserver(pageHeader, () => {
  pageHeaderHeight.value = pageHeader.value?.getBoundingClientRect().height ?? 0
})
const { confirm } = useConfirm()
const requestedStage = ref(new URLSearchParams(window.location.search).get('stage'))
type StageId = 'draft' | 'source' | 'generation' | 'editor' | 'template' | 'import'
const activePanel = ref<'source' | 'editor'>('source')
const sourceStage = ref<'draft' | 'source' | 'generation'>('draft')
// 同场考试来回核对时保留两栏的滚动、文件选择和未应用的表单，不提前加载未访问的步骤。
const rubricInputValid = ref(true)
const rubricTable = ref<InstanceType<typeof RubricEditorTable> | null>(null)
const questionReview = ref<InstanceType<typeof QuestionBlockReview> | null>(null)
const sourceVisited = ref(false)
const editorVisited = ref(false)
let editorScroll = 0
const transitionName = ref<'fx-stage-forward' | 'fx-stage-back'>('fx-stage-forward')
const pendingStageFocus = ref<'draft' | 'source' | 'generation' | 'editor' | null>(null)
const structureQuestion = ref('')
const structureChanged = ref(false)
watch(structureQuestion, () => { structureChanged.value = false })
const localEditPending = computed(() => !rubricInputValid.value || structureChanged.value)

function locateLocalEdit(): void {
  if (structureChanged.value) {
    workspace.value?.querySelector<HTMLElement>('.scoring-unit-editor__header h3')?.focus()
  } else {
    rubricTable.value?.focusInvalidField()
  }
}
const regenerationSubmitting = ref(false)
const activeRegenerationMode = ref<'batched' | null>(null)
const regenerationMessage = ref('')
const regenerationError = ref('')
const inlineRegenerationJobId = ref<number | null>(null)
const scoreReviewRequiredQuestions = ref(new Set<string>())
const scoreReviewSatisfiedQuestions = ref(new Set<string>())
const templateReadiness = ref<RegionReadiness | null>(null)
const importDone = ref(false)
let templateLoadGeneration = 0

const draftKind = ref<SessionKind>('scan')
watch([() => route.query.kind, () => sessionStore.selectedSessionId], ([kind, sessionId]) => {
  if (sessionId === null) draftKind.value = kind === 'zhixue_import' ? 'zhixue_import' : 'scan'
}, { immediate: true })
const isImportSession = computed(
  () => (sessionStore.currentSession?.kind ?? draftKind.value) === 'zhixue_import',
)
const previewId = ref('')
const paperInfoOpen = ref(false)
const compactIntake = computed(() => !isImportSession.value && Boolean(configStore.source?.questions.length))
const linkedSource = computed(() => {
  const { editor, source } = configStore
  return editor?.configured && source && editor.session_id === source.session_id
    && editor.source?.sha256_prefix === source.sha256_prefix ? source : null
})
const modifiedRowIds = computed(() => new Set(configStore.editorEdits.map(edit => edit.row_id)))

async function reviewQuestion(questionId?: string): Promise<void> {
  previewId.value = ''
  await selectStage('source')
  await nextTick()
  if (questionId) requestQuestionFocus(questionId)
}

async function inspectScoring(questionId: string): Promise<void> {
  await selectStage('editor')
  await nextTick()
  await rubricTable.value?.focusQuestion(questionId)
}

const saving = computed(() => configStore.saveStatus === 'saving')
const submissionPending = computed(() => configStore.hasPendingSubmission)
const generationJob = computed(() => {
  const current = configStore.jobId === null ? null : jobStore.jobs[configStore.jobId]
  return current?.job_type === 'config_generation'
    && current.payload.session_id === configStore.sessionId
    && configStore.sessionId === sessionStore.currentSession?.id ? current : null
})
const configJobActive = computed(() => generationJob.value !== null
  && !['succeeded', 'failed', 'cancelled'].includes(generationJob.value.status))
const scoringJobActive = computed(() => configJobActive.value && generationJob.value?.result.classification_running !== true)
// A suspended tab or a silently stalled event stream can miss the terminal update.
watch(() => configJobActive.value ? generationJob.value : null, (job, _, onCleanup) => {
  if (!job) return
  const reconcile = () => { void jobStore.refresh(job.id) }
  const resume = () => { if (document.visibilityState === 'visible') reconcile() }
  const timer = window.setInterval(reconcile, 5000)
  document.addEventListener('visibilitychange', resume)
  onCleanup(() => {
    window.clearInterval(timer)
    document.removeEventListener('visibilitychange', resume)
  })
}, { immediate: true })
const editorRefreshing = ref(false)
const editorLoadError = ref(false)
const reloadingLatestEditor = ref(false)
const latestEditorLoadError = ref(false)
const editorReloadPending = computed(() => editorRefreshing.value || editorLoadError.value || reloadingLatestEditor.value)
const editorNextLinksDisabled = computed(() => configStore.hasPendingEditorSave || editorReloadPending.value || localEditPending.value)
const editorLocked = computed(() => scoringJobActive.value || submissionPending.value || editorRefreshing.value || editorLoadError.value)
const inlineRegenerationJob = computed(() => inlineRegenerationJobId.value === null
  ? null
  : jobStore.jobs[inlineRegenerationJobId.value] ?? null)
const regenerationBusy = computed(() => regenerationSubmitting.value
  || editorLocked.value || reloadingLatestEditor.value)
const canRegenerateBatched = computed(() => configStore.canGenerateQuestions(blockingQualityQuestionIds.value))
const generationMappingStatus = computed(() => {
  const job = generationJob.value
  return job && generationConfigSaved(job) ? configMappingStatus(job.result.mapping_status) : null
})
const templateReadinessTrigger = computed(() => {
  const current = generationJob.value
  if (current === null || !generationConfigSaved(current)) return ''
  return `${current.id}:${generationMappingStatus.value ?? ''}`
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
const scoringDraft = computed(() => configStore.editor?.revision.startsWith('scoring-draft:') === true)
const saveNeeded = computed(() => scoringDraft.value || configStore.hasDirtyEditor)
const pendingScoreReviewQuestions = computed(() => new Set(
  [...scoreReviewRequiredQuestions.value]
    .filter((questionId) => scoringQuestions.value.includes(questionId)
      && !scoreReviewSatisfiedQuestions.value.has(questionId)),
))
const saveBlocked = computed(() => (!scoringDraft.value && blockingIssues.value) || !rubricInputValid.value
  || pendingScoreReviewQuestions.value.size > 0)
const solutionQuestionTypes = new Set(['proof', 'calculation', 'comprehensive'])
const scoringQuestions = computed(() => [...new Set(
  configStore.effectiveEditorRows
    .filter((row) => solutionQuestionTypes.has(row.question_type))
    .map((row) => row.question_id),
)])
const structureEditable = computed(() => scoringQuestions.value.length > 0 && !isImportSession.value && !scoringDraft.value)
const structureCommands = computed(() => configStore.editorCommands.filter(
  (command): command is Extract<ConfigEditorCommand, { kind: 'replace_question_structure' }> =>
    command.kind === 'replace_question_structure',
))
const appliedSuggestions = ref(false)
const scoreTools = computed(() => !isImportSession.value && !scoringDraft.value && !!configStore.editor?.rows.length)
const scoreBusy = computed(() => scoringJobActive.value || editorReloadPending.value
  || (submissionPending.value && !configStore.autoSavingScores) || pageLoading.value)
const autoEnabled = computed(() => scoreTools.value && !scoreBusy.value && !saveBlocked.value
  && !structureQuestion.value && !appliedSuggestions.value)
const { edit: editScore, status: autoStatus, revision: scoreRevision, flush: flushScores,
  pending: scorePending } = useScoreAutosave(autoEnabled, props.editorSaver, props.editorLoader)
const review = useScoreReview({
  host: workspace, valid: rubricInputValid, flush: flushScores, applied: appliedSuggestions,
  unavailable: computed(() => !scoreTools.value || scoreBusy.value || !!structureQuestion.value
    || !!configStore.editorCommands.length || saveBlocked.value || configStore.saveStatus === 'conflict'),
})
const noteMode = computed(() => scoreTools.value && review.open && !appliedSuggestions.value && !structureQuestion.value)

async function followScoringLink(event: MouseEvent) {
  if (!scorePending.value || !autoEnabled.value || !scoreTools.value) return
  const link = event.currentTarget as HTMLAnchorElement
  event.preventDefault()
  if (await flushScores() && !editorNextLinksDisabled.value && link.hasAttribute('href')) window.location.assign(link.href)
}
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
const publishedMappingStatus = computed(() => {
  if (configStore.saveStatus === 'success' || configStore.saveStatus === 'unchanged') return configStore.mappingStatus
  return generationMappingStatus.value
})
const templatePresent = computed(() => templateReadiness.value?.template_present
  ?? (publishedMappingStatus.value === 'refreshed' ? true : undefined))
const templateReady = computed(() => templateReadiness.value?.template_ready ?? false)
const needsTemplateReconfirmation = computed(() => publishedMappingStatus.value === 'refreshed'
  || publishedMappingStatus.value === 'reconfirm_required'
  || ((configStore.reconciledSave || templateReadinessTrigger.value !== '') && templatePresent.value === true))
const templateAction = computed(() => {
  if (templateReady.value) return '查看已确认版本'
  if (templatePresent.value === false || (templatePresent.value === undefined
    && publishedMappingStatus.value === 'not_present')) return '准备样卷'
  if (needsTemplateReconfirmation.value) return '重新确认题框'
  return templatePresent.value ? '继续标定' : '查看题框状态'
})
const templateSummary = computed(() => {
  switch (templateAction.value) {
    case '查看已确认版本': return '题框已确认，可查看正式版本。'
    case '准备样卷': return '尚未上传样卷，请准备双页 PDF 后开始标定。'
    case '重新确认题框': return '请在样卷题框页核对并确认题框。'
    case '继续标定': return '样卷已上传，题框标定尚未确认。'
    default: return '请在样卷题框页查看当前状态。'
  }
})
const templateNotice = computed(() => {
  if (isImportSession.value) return ''
  if (templateAction.value === '准备样卷') return '接下来请准备样卷。'
  if (templateAction.value === '重新确认题框') return '接下来请重新确认题框。'
  if (templateAction.value === '查看题框状态') return '题框状态待核对，可打开样卷题框页查看。'
  return ''
})
const activeStage = computed<StageId>(() => activePanel.value === 'editor'
  ? 'editor'
  : sourceStage.value)
const hasGeneration = computed(() => Boolean(configStore.source || configStore.jobId !== null
  || configStore.pendingJobRequestToken !== null))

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

// 先根据恢复结果确定步骤。直接进入赋分时，不挂载隐藏的整卷拆题预览。
watch([() => sessionStore.currentSession?.id, activePanel, pageLoading], ([id, panel, loading], previous) => {
  if (loading || id !== previous?.[0]) {
    sourceVisited.value = false
    editorVisited.value = false
    editorScroll = 0
    rubricInputValid.value = true
  }
  if (loading) return
  if (panel === 'source') sourceVisited.value = true
  else editorVisited.value = true
}, { immediate: true })

async function selectStage(stage: StageId): Promise<void> {
  if (!sessionStore.currentSession) stage = 'draft'
  if (stage === 'template' && scorePending.value && autoEnabled.value && !await flushScores()) return
  if ((editorNextLinksDisabled.value || scoringDraft.value) && (stage === 'template' || stage === 'import')) return
  if (stage === 'generation' && !hasGeneration.value && !configStore.editor?.configured) stage = 'source'
  if (stage === 'import') {
    const sessionId = sessionStore.currentSession?.id
    if (sessionId !== undefined && configStore.editor?.configured && !editorReloadPending.value) {
      window.location.assign(`/sessions/${sessionId}/import`)
    }
    return
  }
  if (stage === 'template') {
    const sessionId = sessionStore.currentSession?.id
    if (sessionId !== undefined && configStore.editor?.configured && !editorReloadPending.value) {
      window.location.assign(`/sessions/${sessionId}/regions`)
    }
    return
  }
  if (stage === 'editor') {
    if (!configStore.editor?.configured && !configStore.hasPendingEditorSave) return
    if (activePanel.value === 'editor') editorScroll = 0
    transitionName.value = 'fx-stage-forward'
    pendingStageFocus.value = 'editor'
    activePanel.value = 'editor'
    await nextTick()
    focusPendingStage()
    return
  }
  if (activePanel.value === 'editor') {
    editorScroll = workspace.value?.closest('.main-workspace')?.scrollTop ?? 0
  }
  if (configStore.source) void configStore.loadSourceDuplicates()
  transitionName.value = 'fx-stage-back'
  if (stage === 'draft') paperInfoOpen.value = true
  sourceStage.value = stage
  pendingStageFocus.value = stage
  activePanel.value = 'source'
  await nextTick()
  focusPendingStage()
}

function focusPendingStage(): void {
  const stage = pendingStageFocus.value
  if (stage === null) return
  const target = workspace.value?.querySelector<HTMLElement>(
    stage === 'draft' ? '#session-draft-name'
      : stage === 'source' ? '.config-source'
        : stage === 'generation' ? '#config-generation-stage' : '#rubric-ledger-title',
  )
  if (!target) return
  pendingStageFocus.value = null
  target.focus({ preventScroll: true })
  if (stage === 'editor') {
    workspace.value?.closest('.main-workspace')?.scrollTo({ top: editorScroll, behavior: 'instant' })
  } else {
    const section = stage === 'generation' ? target : workspace.value?.querySelector('#config-source-stage')
    section?.scrollIntoView({ behavior: 'instant', block: 'start' })
  }
}

async function chooseVolume(): Promise<void> {
  await selectStage('draft')
  workspace.value?.querySelector<HTMLElement>('#session-draft-curriculum')?.focus()
}

async function reviewAsset(): Promise<void> {
  await selectStage('source')
  await questionReview.value?.focusUnassignedAsset()
}

const currentSessionId = computed(() => sessionStore.currentSession?.id ?? null)
watch([currentSessionId, () => configStore.editor?.revision, activePanel], () => { previewId.value = '' })
watch([currentSessionId, () => configStore.source?.source_id], () => { paperInfoOpen.value = false })
watch([currentSessionId,
  () => configStore.editor?.revision ?? '',
  templateReadinessTrigger,
  () => configStore.saveStatus === 'success' ? configStore.editor : null,
  pageLoading,
], async ([sessionId, revision, publication, savedEditor, loading], previous) => {
  if (previous && sessionId === previous[0] && revision === previous[1]
    && publication === previous[2] && savedEditor === null && loading === previous[4]) return
  const generation = ++templateLoadGeneration
  templateReadiness.value = null
  if (sessionId === null || loading) return
  if (isImportSession.value) return
  try {
    const readiness = await props.templateReadinessLoader(sessionId)
    if (generation !== templateLoadGeneration || currentSessionId.value !== sessionId
      || readiness.session_id !== sessionId) return
    templateReadiness.value = readiness
  } catch { /* Keep the known publication result when the readiness check is unavailable. */ }
}, { immediate: true })

watch([currentSessionId, () => configStore.editor?.revision ?? '', templateReadinessTrigger, pageLoading],
  async ([sessionId, , , loading], _previous, onCleanup) => {
    importDone.value = false
    if (sessionId === null || loading || !isImportSession.value) return
    let current = true
    onCleanup(() => { current = false })
    try {
      const state = await fetchScoreImportState(sessionId)
      if (current && currentSessionId.value === sessionId) importDone.value = state.has_results
    } catch { /* keep the conservative not-imported state */ }
  }, { immediate: true })

async function confirmSourceUpload(): Promise<boolean> {
  if (configStore.hasPendingEditorSave) return false
  if (!configStore.hasDirtyEditor && !localEditPending.value) return true
  return confirm({
    title: '替换试卷？',
    message: '替换试卷会在新文件接收成功后清除尚未保存的评分依据修改。',
    confirmLabel: '替换',
    danger: true,
  })
}

async function saveEditor(): Promise<void> {
  if (scoringJobActive.value || editorReloadPending.value
    || (!configStore.hasPendingEditorSave && (!saveNeeded.value || saveBlocked.value || structureChanged.value))) return
  await configStore.saveEditorChanges(props.editorSaver, props.editorLoader)
}

async function checkEditorSave(): Promise<void> {
  await configStore.checkEditorSave(props.editorLoader)
}

async function reloadLatestEditor(): Promise<void> {
  const sessionId = configStore.sessionId
  if (sessionId === null || editorRefreshing.value || reloadingLatestEditor.value) return
  const context = configStore.captureEditorContext()
  reloadingLatestEditor.value = true
  latestEditorLoadError.value = false
  try {
    const response = await props.editorLoader(sessionId)
    if (configStore.isEditorContextCurrent(context)) configStore.acceptLatestEditor(response)
  } catch {
    if (configStore.isEditorContextCurrent(context)) latestEditorLoadError.value = true
  } finally {
    reloadingLatestEditor.value = false
  }
}

watch(() => configStore.saveStatus, () => { latestEditorLoadError.value = false })
watch(() => configStore.editor?.revision, () => {
  if (activePanel.value !== 'editor') editorScroll = 0
})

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

function confirmSavedScoreReviews(questionIds: string[]): void {
  const savedQuestionIds = new Set(questionIds)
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
  previousScoreReviewRequirements: Set<string> | null
} | null = null

function attachInlineRegeneration(
  next: JobResponse,
  generationContext: number,
  previousScoreReviewRequirements: Set<string> | null = null,
): void {
  jobStore.track(next)
  if (!configStore.attachJob(next.id, generationContext)) return
  inlineRegenerationJobId.value = next.id
  inlineRegenerationContext = {
    jobId: next.id,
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
  if (regenerationBusy.value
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
  const editorContext = configStore.captureEditorContext()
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
      ...configStore.sourceRequest('batched', true, curriculumVolumeId, targetedQuestionIds),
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
    if (!await confirmExamAnalysis(sessionId, request, '重新分析')) return
  } catch (error) {
    regenerationError.value = error instanceof ApiError && error.code === 'config_source_invalid'
      ? error.message : '费用预估暂时无法读取，尚未提交分析。'
    return
  }
  finally { regenerationSubmitting.value = false }
  if (configStore.captureGenerationContext() !== generationContext || !configStore.isEditorContextCurrent(editorContext)) return
  if (!configStore.markJobSubmissionPending(requestToken, 'generate', 'batched', undefined, editorContext)) return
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

const publishedGenerationJobId = computed(() => editableGenerationId(generationJob.value))
let editorLoadId = 0
async function loadPublishedEditor(): Promise<void> {
  const jobId = publishedGenerationJobId.value
  if (jobId === null || pageLoading.value || configStore.hasPendingEditorSave || editorRefreshing.value) return
  const loadId = ++editorLoadId
  const inline = inlineRegenerationContext?.jobId === jobId ? inlineRegenerationContext : null
  editorRefreshing.value = true
  editorLoadError.value = false
  try {
    const loader = generationJob.value?.result.scoring_draft_available === true
      ? (sessionId: number) => props.editorLoader(sessionId, undefined, undefined, jobId)
      : props.editorLoader
    const loaded = await configStore.reloadEditorForGeneration(jobId, loader)
    if (loadId !== editorLoadId || publishedGenerationJobId.value !== jobId) return
    if (inline !== null) {
      activeRegenerationMode.value = null
      regenerationMessage.value = loaded ? '新评分依据已更新，请继续核对。' : ''
      regenerationError.value = ''
    }
  } catch {
    if (loadId !== editorLoadId || publishedGenerationJobId.value !== jobId) return
    editorLoadError.value = true
    if (inline !== null) {
      activeRegenerationMode.value = null
      regenerationMessage.value = ''
    }
  } finally {
    if (loadId === editorLoadId) editorRefreshing.value = false
  }
}

watch([publishedGenerationJobId, pageLoading, () => configStore.hasPendingEditorSave], ([jobId, loading, savePending]) => {
  editorLoadId += 1
  editorRefreshing.value = false
  editorLoadError.value = false
  if (jobId !== null && !loading && !savePending) void loadPublishedEditor()
}, { immediate: true })

watch(
  () => {
    const current = inlineRegenerationJob.value
    if (current === null) return ''
    return `${current.id}:${current.status}:${String(current.result.outcome ?? '')}:${generationConfigSaved(current)}`
  },
  () => {
    const current = inlineRegenerationJob.value
    const context = inlineRegenerationContext
    if (current === null || context === null || current.id !== context.jobId) return
    if (current.status === 'queued') {
      regenerationMessage.value = '重新生成正在等待开始，当前正式评分依据继续保留。'
      return
    }
    if (current.status === 'running' || current.status === 'paused') {
      regenerationMessage.value = generationConfigSaved(current)
        ? '新评分依据已保存，正在处理样卷题框…'
        : '重新生成正在进行，当前正式评分依据继续保留。'
      return
    }
    if (current.result.outcome === 'stale') {
      activeRegenerationMode.value = null
      regenerationMessage.value = '本场评分依据已更新，原任务已结束。'
      regenerationError.value = ''
      return
    }
    if (!generationConfigSaved(current)) {
      if (context.previousScoreReviewRequirements !== null) {
        replaceScoreReviewRequirements(context.previousScoreReviewRequirements)
      }
      activeRegenerationMode.value = null
      regenerationError.value = current.status === 'failed'
        ? '重新分析失败，当前评分依据仍可用。请到「分析并入库」查看进度和后续操作。' : ''
      regenerationMessage.value = current.status === 'cancelled' ? '重新生成已取消，当前评分依据仍可用。'
        : current.status === 'succeeded' ? '题目分析只完成了一部分。请到「分析并入库」处理剩余题目。' : ''
      return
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

watch([() => configStore.hasPendingEditorSave, pageLoading], ([pending, loading]) => {
  if (pending && !loading) {
    activePanel.value = 'editor'
  } else if (!loading && !configStore.editor?.configured && activePanel.value === 'editor') {
    activePanel.value = 'source'
    sourceStage.value = configStore.phase === 'editor' ? 'source' : configStore.phase
  }
}, { immediate: true })

watch([() => configStore.savedStructureQuestionIds, pageLoading], ([questionIds, loading]) => {
  if (!loading && configStore.sessionId === currentSessionId.value) confirmSavedScoreReviews(questionIds)
}, { immediate: true })
</script>

<template>
  <article
    ref="workspace"
    class="session-config-view config-workspace"
    :class="{ 'import-workspace': isImportSession }"
    :style="{ '--config-page-header-height': `${pageHeaderHeight}px`, '--config-save-height': `${saveBarHeight}px` }"
  >
    <PageHeader title="考试配置">
      <template
        v-if="sessionStore.currentSession && !pageLoading && sessionStore.loadState !== 'error'"
        #meta
      >
        <span class="page-header__text import-exam-name" :title="sessionStore.currentSession.name">{{ sessionStore.currentSession.name }}</span>
        <span v-if="sessionStore.currentSession.exam_date" class="import-exam-date">{{ sessionStore.currentSession.exam_date }}</span>
        <StatusBadge v-if="isImportSession" tone="neutral" label="已有成绩导入" />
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
          :scoring-draft="scoringDraft"
          :editor-dirty="configStore.hasDirtyEditor || localEditPending"
          :editor-next-blocked="scoringDraft || editorNextLinksDisabled"
          :pending-editor-save="configStore.hasPendingEditorSave"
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
      <Transition :name="transitionName" @after-enter="focusPendingStage">
        <section v-if="sourceVisited" v-show="activePanel === 'source'" :key="currentSessionId ?? 'draft'" class="config-workspace__panel" aria-label="试卷准备">
          <div id="config-intake-status-slot" class="config-notice-row" />
          <div id="config-source-stage" tabindex="-1">
            <div class="config-intake-bar" :class="{ 'config-intake-bar--import': isImportSession, 'config-intake-bar--compact': compactIntake && !paperInfoOpen }">
              <AppButton v-if="compactIntake" size="small" variant="disclosure"
                :aria-expanded="paperInfoOpen" @click="paperInfoOpen = !paperInfoOpen">试卷信息</AppButton>
              <SessionDraftPanel v-show="!compactIntake || paperInfoOpen" v-model:kind="draftKind" :import-layout="isImportSession" @continue="selectStage('source')" />
              <ConfigSourceUpload
                v-if="sessionStore.currentSession"
                :key="sessionStore.currentSession.id"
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
                ref="questionReview"
                :source="configStore.source"
                :decisions="configStore.decisions"
                :asset-decisions="configStore.assetDecisions"
                :question-scores="linkedSource && !isImportSession ? configStore.effectiveQuestionScores : undefined"
                @score="inspectScoring"
                :question-states="configStore.questionStates"
                :duplicates="configStore.sourceDuplicates"
                :duplicates-unavailable="configStore.duplicatesUnavailable"
                @update:decisions="configStore.updateDecisions"
                @update:asset-decisions="configStore.updateAssetDecisions"
                @scan-saved="configStore.acceptScanRevision"
              />
              <div v-if="configStore.source && !isImportSession" id="config-generation-actions-slot" />
            </template>
          </div>
          <div
            v-if="sessionStore.currentSession && activePanel === 'source' && (hasGeneration || sourceStage === 'generation')"
            id="config-generation-stage"
            tabindex="-1"
          >
            <StatePanel v-if="!hasGeneration" kind="empty" compact
              title="当前没有可供分析的试卷来源"
              description="可以继续使用已有评分依据。要重新分析，请先上传试卷和参考答案。">
              <template #actions>
                <AppButton size="small" @click="selectStage('source')">上传与拆题</AppButton>
                <AppButton size="small" @click="selectStage(isImportSession ? 'import' : 'editor')"
                  :disabled="isImportSession && editorNextLinksDisabled">{{ isImportSession ? '导入成绩' : '查看本场赋分' }}</AppButton>
              </template>
            </StatePanel>
            <ConfigGenerationPanel v-else
              :curriculum-volume-id="sessionStore.currentSession.curriculum_volume_id"
              :import-layout="isImportSession"
              :template-notice="templateNotice"
              :editor-refreshing="editorRefreshing"
              :editor-load-error="editorLoadError"
              @continue="selectStage(isImportSession ? 'import' : 'editor')"
              @review="reviewQuestion"
              @choose-volume="chooseVolume"
              @review-asset="reviewAsset"
              @reload-editor="loadPublishedEditor"
            />
          </div>
          <div v-if="isImportSession" id="import-action-slot" class="import-action-slot" />
        </section>
      </Transition>
      <Transition :name="transitionName" @after-enter="focusPendingStage">
        <section
          v-if="editorVisited && sessionStore.currentSession && (configStore.editor?.configured || configStore.hasPendingEditorSave)"
          v-show="activePanel === 'editor'"
          :key="sessionStore.currentSession.id"
          class="config-editor config-workspace__panel score-review"
          :class="{ 'assist-open': noteMode }"
          :data-step="noteMode ? review.stage : 'idle'"
          aria-label="评分依据工作区"
        >
          <div v-if="editorLoadError && publishedGenerationJobId !== null && !configStore.hasPendingEditorSave"
            class="config-save-result config-save-result--conflict app-notice" role="alert">
            <span>新评分依据已保存，暂时无法读取。</span>
            <AppButton name="重新读取评分依据" @click="loadPublishedEditor">重新读取评分依据</AppButton>
          </div>
          <p
            v-else-if="editorRefreshing || (regenerationMessage && !saveBlocked)"
            class="rubric-ledger__regeneration-note"
            role="status"
          >
            {{ editorRefreshing ? '正在读取新评分依据…' : regenerationMessage }}
          </p>
          <p v-if="scoringDraft" class="app-notice" role="status">评分草稿。核对各题和步骤的分值后，点击「保存评分依据」用于本场批改。</p>
          <RubricEditorTable
            v-if="configStore.editor?.configured"
            ref="rubricTable"
            :revision="scoreRevision"
            :can-preview="!isImportSession"
            :modified-row-ids="modifiedRowIds"
            @preview="previewId = $event"
            :rows="configStore.effectiveEditorRows"
            :total-score="configStore.effectiveTotalScore"
            :original-scores="isImportSession"
            :issues="editorIssues"
            :disabled="editorLocked && !configStore.autoSavingScores"
            :taking-notes="noteMode"
            @annotate="review.atRow"
            @annotate-group="review.startGroup"
            :show-regeneration-actions="saveBlocked && !scoringDraft"
            :can-regenerate-batched="canRegenerateBatched"
            :regeneration-busy="regenerationBusy"
            :regeneration-mode="activeRegenerationMode"
            :regeneration-submitting="regenerationSubmitting"
            :regeneration-question-ids="blockingQualityQuestionIds"
            :regeneration-message="regenerationMessage"
            :regeneration-error="regenerationError"
            :structure-editable="structureEditable && !noteMode && !configStore.autoSavingScores"
            v-model:structure-question="structureQuestion"
            :structure-commands="structureCommands"
            :structure-blocked-question-ids="structureBlockedQuestionIds"
            :review-question-ids="reviewQuestionIds"
            @edit="editScore"
            @validity="rubricInputValid = $event"
            @regenerate="regenerateBlockedEditor"
            @revert-structure="configStore.removeStructureCommand"
          >
            <template #toolbar>
              <button v-if="scoreTools && !structureQuestion && !appliedSuggestions" type="button"
                class="nbtn score-trigger" :aria-expanded="noteMode" :disabled="scoreBusy" @click="review.toggle">
                <Sparkles :size="15" />{{ review.busy ? '正在生成建议' : 'AI 修改' }}
                <b v-if="review.notes.length">{{ review.notes.length }}</b>
              </button>
              <span v-if="appliedSuggestions" class="score-draft-label">
                已应用 {{ review.chosen.length }} 项，待保存{{ review.needsBank ? '并同步题库' : '' }}
                <button v-if="review.canUndo && !structureQuestion" type="button" class="nbtn text" @click="review.undo">
                  <Undo2 :size="14" />撤销本轮修改
                </button>
              </span>
              <span v-else-if="autoStatus" class="score-save-status" role="status">{{ autoStatus }}</span>
            </template>
            <template #outline="{ row }"><i v-if="noteMode && review.count(row)" class="outline-dot" /></template>
            <template #groupAction="{ row, objective }">
              <button v-if="noteMode && (review.stage === 'notes' || review.count(row))" type="button"
                class="nbtn group-pin" :class="{filled:review.count(row)}" @click="review.startGroup(row)">
                <MessageSquareText v-if="review.count(row)" :size="13"/><MessageSquarePlus v-else :size="13"/>
                {{ review.count(row) ? review.count(row) + (review.stage === 'notes' ? ' 条批注' : ' 处建议')
                  : objective ? '整组批注' : '整问批注' }}
              </button>
            </template>
            <template #margin="{ row }"><ScoreMargin v-if="noteMode" :row="row" /></template>
            <template #notes><ScoreNotePanel v-if="noteMode" /></template>
            <template #structure="{ questionId }">
              <ScoringUnitEditor
                :question-id="questionId"
                :rows="structureRowsFor(questionId)"
                :command="structureCommandFor(questionId)"
                :score-review-required="pendingScoreReviewQuestions.has(questionId)"
                :disabled="editorLocked"
                @command="queueCommand"
                @dirty="structureChanged = $event"
                @retry="regenerateSelectedScoringQuestion"
                @close="structureQuestion = ''"
              />
              <div class="config-notice-row config-editor__refine-notices">
                <p class="config-editor__refine-note app-notice">AI 只重试选中一题，完成后需重新确认赋分。</p>
                <p v-if="regenerationError" class="config-editor__refine-error app-notice" role="alert">{{ regenerationError }}</p>
              </div>
            </template>
          </RubricEditorTable>
          <ScoreComparison v-if="noteMode && review.showCompare && review.currentItem && activePanel === 'editor'" />

          <div ref="saveBar" class="config-editor__save-bar">
            <ConfigSaveResult
              :status="(saveNeeded || localEditPending) && ['success', 'unchanged'].includes(configStore.saveStatus) ? 'idle' : configStore.saveStatus"
              :template-notice="templateNotice"
              :bank-saved="configStore.bankSaved"
              :receipt-missing="configStore.evidenceReceiptMissing"
              :failure-reason="configStore.saveFailureReason"
              :reloading="reloadingLatestEditor"
              :reload-error="latestEditorLoadError"
              :issues="configStore.serverIssues"
              @check="checkEditorSave"
              @continue="saveEditor"
              @reload="reloadLatestEditor"
              @close="configStore.stopUnconfirmedEvidenceSave"
            />
            <div v-if="configStore.editor?.configured" class="config-editor__save-actions">
              <AppButton v-if="linkedSource && !isImportSession" class="config-editor__back" size="small" variant="ghost"
                @click="reviewQuestion(rubricTable?.detailQuestionId)">← 回到拆题</AppButton>
              <a
                v-if="isImportSession"
                class="config-editor__next-link"
                role="link"
                :aria-disabled="editorNextLinksDisabled || undefined"
                :href="editorNextLinksDisabled ? undefined : `/sessions/${sessionStore.currentSession.id}/import`"
              >导入成绩 →</a>
              <template v-else-if="!scoringDraft">
                <a
                  class="config-editor__next-link"
                  role="link"
                  :aria-disabled="editorNextLinksDisabled || undefined"
                  :href="editorNextLinksDisabled ? undefined : `/sessions/${sessionStore.currentSession.id}/regions`"
                  :title="templateSummary"
                  @click="followScoringLink"
                >样卷题框 · {{ templateAction }} →</a>
                <a
                  v-if="templateReady"
                  class="config-editor__next-link"
                  role="link"
                  :aria-disabled="editorNextLinksDisabled || undefined"
                  :href="editorNextLinksDisabled ? undefined : `/sessions/${sessionStore.currentSession.id}/grading-run`"
                  @click="followScoringLink"
                >考试批改 →</a>
              </template>
              <AppButton
                type="button"
                variant="primary"
                name="保存评分依据"
                class="config-editor__save-primary"
                :disabled="!saveNeeded || saveBlocked || structureChanged || editorLocked || reloadingLatestEditor"
                :loading="saving"
                loading-label="正在保存评分依据"
                @click="saveEditor"
              >保存评分依据</AppButton>
              <span v-if="saving" class="sr-only" role="status">正在保存评分依据。</span>
              <AppButton v-else-if="!configStore.hasPendingEditorSave && localEditPending" size="small" @click="locateLocalEdit">
                {{ structureChanged ? `返回 ${structureQuestion} 应用修改` : '定位待修正的评分项' }}
              </AppButton>
              <span v-else-if="!configStore.hasPendingEditorSave && saveBlocked" class="config-editor__save-state is-blocked" role="status">
                {{ pendingScoreReviewQuestions.size ? `还有 ${pendingScoreReviewQuestions.size} 题需确认赋分` : '请先处理保存检查提示' }}
              </span>
              <span v-else-if="!configStore.hasPendingEditorSave && saveNeeded" class="config-editor__save-state" role="status">
                有未保存修改
              </span>
            </div>
          </div>
        </section>
      </Transition>
    </template>
    <ConfigQuestionDialog v-if="previewId && currentSessionId !== null" :session-id="currentSessionId"
      :question-id="previewId" :source="linkedSource" :decisions="configStore.assetDecisions"
      @close="previewId = ''" @review="reviewQuestion" />
  </article>
</template>

<style scoped>
.session-config-view p { margin: 0; }
.session-config-view__state { margin: 0 var(--page-inset-x); }
.config-workspace__panel { min-width: 0; }
</style>
