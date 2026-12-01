<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import ExamReferenceBadge from '../question-bank/ExamReferenceBadge.vue'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { subscribeTaskUpdates, TERMINAL_JOB_STATUSES } from '../../api/jobs'
import { exportsApi } from '../../api/exports'

import {
  trainingApi,
  trainingTargetLabelForKey,
  type PersonalizedPaperInstance,
  type PersonalizedPaperBatch,
  type PersonalizedRecommendationDraft,
  type PersonalizedRecommendationItem,
  type TrainingDiagnosis,
  type TrainingPaperDiagnosis,
  type TrainingDraftKeyStepMatchesResponse,
  type TrainingEvidenceReference,
  type TrainingExamScopeRequest,
  type TrainingQuestionSourceFilters,
  type TrainingStage,
  type TrainingStudentScopeRequest,
} from '../../api/training'
import { isEntranceQuestion, knowledgeLeafLabel } from '../../api/question-bank'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { difficultyLevel } from '../../lib/utils'
import { useJobStore } from '../../stores/jobs'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import type { StepProgressStep } from '../design-system/StepProgress.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import TrainingScanBatchPanel from './TrainingScanBatchPanel.vue'
import QuestionPreviewDialog from './QuestionPreviewDialog.vue'
import type { InitialFocus, ReturnPhase } from '../../features/training/training-return'
import { questionSourceSummary } from '../../features/training/paper-selection-session'
import {
  clearPaperDraftSession,
  loadPaperDraftSession,
  savePaperDraftSession,
} from '../../features/training/paper-draft-session'

const props = defineProps<{
  initialDraftId?: string
  initialFocus?: InitialFocus
  skipRestore?: boolean
  diagnosis: TrainingDiagnosis | TrainingPaperDiagnosis | null
  scope: TrainingStudentScopeRequest
  examScope: TrainingExamScopeRequest
  purpose?: 'training' | 'handout'
  maxQuestionsPerSkill?: number
  maxWrittenQuestions?: number
  recentActivityCount?: number
  sourceFilters?: TrainingQuestionSourceFilters
  maxConsolidationQuestions?: number | null
  maxUnmeasuredQuestions?: number | null
  questionCount: number
  excludeCurrentExamOriginals: boolean
  paperMode?: 'individual' | 'shared'
  targetKeys?: string[]
  scopeKeys?: string[]
  disabled?: boolean
  externalSetup?: boolean
  expectedMinutes?: number
  difficultyMin?: number
  difficultyMax?: number
  curriculumVolumeId?: string | null
  groupScopeKeys?: string[]
  trainingIntent?: 'remediation' | 'challenge'
  teachingProgressChapterId?: string
}>()
const emit = defineEmits<{
  stageChange: [stage: 'diagnosis' | 'draft' | 'wps' | 'scan']
  stateChange: [state: RequestState]
  contextChange: [context: { mode: 'individual' | 'shared'; studentCount: number; questionCount: number; difficultyMax: number; purpose: 'training' | 'handout' } | null]
  workspaceChange: [value: { steps: StepProgressStep[]; current: string; revision: number } | null]
  focusConsumed: []
}>()

type RequestState = 'idle' | 'loading' | 'ready' | 'error' | 'editing'

const difficultyMax = ref(props.difficultyMax ?? 8)
const selectedTargets = ref<string[]>([])
const editReason = ref('教师根据课堂安排调整推荐草稿')
const fallbackEditReason = '教师调整推荐草稿'
const state = ref<RequestState>('idle')
const draft = ref<PersonalizedRecommendationDraft | null>(null)
const draftSourceSummary = computed(() => questionSourceSummary(draft.value?.config ?? {}))
const selectedDraftStudentId = ref('')
const confirmDiscard = ref(false)
const discardingDraft = ref(false)
const errorMessage = ref('')
const actionMessage = ref('')
const paperInstances = ref<PersonalizedPaperInstance[]>([])
const returnPanel = ref<InstanceType<typeof TrainingScanBatchPanel> | null>(null)
function focusReturnPoint() { void returnPanel.value?.focusPending() }
const jobs = useJobStore()
const handoutJobId = ref<number | null>(null)
const handoutJob = computed(() => {
  if (!draft.value) return null
  const submitted = handoutJobId.value === null ? undefined : jobs.jobs[handoutJobId.value]
  if (submitted?.payload.draft_id === draft.value.draft_id) return submitted
  return Object.values(jobs.jobs).filter(job => job.job_type === 'personalized_handout_export'
    && job.payload.draft_id === draft.value?.draft_id).sort((a, b) => b.id - a.id)[0] ?? null
})
const handoutActive = computed(() => !!handoutJob.value && !TERMINAL_JOB_STATUSES.has(handoutJob.value.status))
const viewStep = ref<'review' | 'print' | 'scan'>('review')
const scanSection = ref<'scan' | 'judge' | 'publish' | null>(null)
const scanProgress = ref<{ received: number; total: number; completed: boolean; phase: ReturnPhase | null }>({ received: 0, total: 0, completed: false, phase: null })
const effectivePaperMode = computed(() => (draft.value?.config.paper_mode ?? props.paperMode ?? 'individual') === 'shared' ? 'shared' : 'individual')
const eligiblePaperCount = computed(() => draft.value?.students.filter(student => student.items.length > 0 && student.selection_mode !== 'maintenance_fallback').length ?? 0)
const hasPrintablePapers = computed(() => paperInstances.value.some(instance => instance.status === 'frozen'))
const allPapersReady = computed(() => {
  const current = draft.value
  if (!current?.students.length) return false
  return current.students.every(student => paperInstances.value.some(instance => instance.student_id === student.student_id && instance.status === 'frozen' && instance.draft_revision === current.revision))
})
const RETURN_PHASE_ORDER = ['scan', 'judge', 'publish'] as const
function returnStepStatus(id: (typeof RETURN_PHASE_ORDER)[number]): 'done' | 'in_progress' | 'todo' {
  const progress = scanProgress.value
  if (progress.completed || progress.phase === 'done') return 'done'
  const phase = progress.phase
  if (phase === null) return id === 'scan' && progress.received > 0 ? 'in_progress' : 'todo'
  const position = RETURN_PHASE_ORDER.indexOf(phase)
  const index = RETURN_PHASE_ORDER.indexOf(id)
  if (index < position) return 'done'
  if (index === position) return phase === 'scan' && progress.received === 0 ? 'todo' : 'in_progress'
  return 'todo'
}
const workspaceSteps = computed<StepProgressStep[]>(() => [
  { id: 'review', label: '审核题目', status: paperInstances.value.length || handoutJob.value?.status === 'succeeded' ? 'done' : 'in_progress', available: !discardingDraft.value },
  { id: 'print', label: isHandout.value ? '导出讲义' : '打印试卷', status: allPapersReady.value || handoutJob.value?.status === 'succeeded' ? 'done' : paperBatch.value || viewStep.value === 'print' ? 'in_progress' : 'todo', available: Boolean(draft.value) && !discardingDraft.value },
  ...(!isHandout.value ? [
    { id: 'scan', label: '回收批改', status: returnStepStatus('scan'), available: hasPrintablePapers.value },
    { id: 'judge', label: '判定复核', status: returnStepStatus('judge'), available: hasPrintablePapers.value },
    { id: 'publish', label: '更新掌握度', status: returnStepStatus('publish'), available: hasPrintablePapers.value },
  ] : []),
])
function selectWorkspaceStep(id: string): void {
  if (discardingDraft.value) return
  if (id === 'review' || id === 'print') { viewStep.value = id; return }
  if ((id === 'scan' || id === 'judge' || id === 'publish') && hasPrintablePapers.value) {
    viewStep.value = 'scan'
    scanSection.value = id
    void returnPanel.value?.focusStage(id === 'judge' ? 'review' : id)
  }
}
watch(viewStep, value => { if (value !== 'scan') scanSection.value = null })
const keyStepMatches = ref<TrainingDraftKeyStepMatchesResponse['students']>({})
let keyStepController: AbortController | null = null
watch(() => draft.value?.draft_id, async (draftId) => {
  viewStep.value = 'review'; scanProgress.value = { received: 0, total: 0, completed: false, phase: null }; scanSection.value = null; confirmDiscard.value = false
  keyStepController?.abort()
  keyStepMatches.value = {}
  if (!draftId) return
  const active = new AbortController()
  keyStepController = active
  try {
    const response = await trainingApi.getPersonalizedDraftKeyStepMatches(draftId, active.signal)
    if (!active.signal.aborted) keyStepMatches.value = response.students
  } catch { /* 标签只作说明；接口失败不影响草稿。 */ }
})
watch(draft, value => emit('contextChange', value ? {
  mode: effectivePaperMode.value, studentCount: value.students.length,
  questionCount: Number(value.config.question_count ?? props.questionCount), difficultyMax: Number(value.config.difficulty_max ?? difficultyMax.value),
  purpose: value.config.purpose === 'handout' ? 'handout' : 'training',
} : null))
const isHandout = computed(() => (draft.value?.config.purpose ?? props.purpose ?? 'training') === 'handout')
watch(() => isHandout.value && viewStep.value === 'print' ? draft.value?.draft_id : undefined, id => {
  if (id) void jobs.refreshTracked(reference => reference.jobType === 'personalized_handout_export')
})
let componentActive = true
onBeforeUnmount(() => { componentActive = false; keyStepController?.abort() })
const paperBusy = ref('')
// 整卷体积上限对教师不可见：固定取最大档，硬上限（题量/判定点/图片/页数）仍会拦截。
const PAPER_CONTEXT_WINDOW = 128000
const paperBatch = ref<PersonalizedPaperBatch | null>(null)
const settledPaperCount = computed(() => (paperBatch.value?.succeeded_count ?? 0) + (paperBatch.value?.failed_count ?? 0))
const paperBatchNeedsContinuation = computed(() => !!paperBatch.value && !paperBatch.value.downloads.manifest)
const paperBatchResumeLabel = computed(() => {
  const batch = paperBatch.value
  if (!batch) return ''
  if (!paperBatchNeedsContinuation.value) return `只重试失败的 ${batch.failures.length} 人`
  if (settledPaperCount.value < batch.requested_count) return '继续原批次'
  return batch.succeeded_count ? '完成原批次打包' : '保存原批次结果'
})
const currentStep = computed(() => {
  if (viewStep.value !== 'scan') return viewStep.value
  if (scanSection.value) return scanSection.value
  if (props.initialFocus) return props.initialFocus === 'review' ? 'judge' : props.initialFocus
  const phase = scanProgress.value.phase
  if (phase === 'done') return 'publish'
  if (phase === 'scan' || phase === 'judge' || phase === 'publish') return phase
  return 'scan'
})
watch([workspaceSteps, currentStep, () => draft.value?.revision], () => {
  emit('workspaceChange', draft.value ? { steps: workspaceSteps.value, current: currentStep.value, revision: draft.value.revision } : null)
}, { immediate: true })
const paperCancelBusy = ref(false)
let paperActionGeneration = 0
let paperStatusRead: AbortController | undefined
let pendingPaperRead: { draftId: string; batchId?: string } | undefined

function stopPaperStatusRead(): void {
  pendingPaperRead = undefined
  paperStatusRead?.abort()
  paperStatusRead = undefined
}

function acceptPaperBatch(batch: PersonalizedPaperBatch): void {
  paperBatch.value = batch
  if (!batch.downloads.manifest) return
  const updatedIds = new Set(batch.items.map(item => item.paper_instance_id))
  paperInstances.value = [...batch.items, ...paperInstances.value.filter(item => !updatedIds.has(item.paper_instance_id))]
}

async function refreshPaperBatch(draftId: string, batchId?: string): Promise<void> {
  pendingPaperRead = { draftId, batchId }
  if (paperStatusRead) return
  const request = new AbortController()
  paperStatusRead = request
  try {
    while (pendingPaperRead && !request.signal.aborted) {
      const { draftId, batchId } = pendingPaperRead
      pendingPaperRead = undefined
      try {
        const batch = batchId ? await trainingApi.getPaperBatch(batchId, request.signal)
          : (await trainingApi.listPaperBatches(draftId, request.signal)).find(item => item.status === 'creating')
        if (!batch || request.signal.aborted || draft.value?.draft_id !== draftId) continue
        const current = paperBatch.value
        if (current?.batch_run_id === batch.batch_run_id && current.status === 'cancelled'
          && batch.status === 'creating' && paperBusy.value !== 'batch-retry') continue
        acceptPaperBatch(batch)
      } catch { /* 提交结果或下次重新读取仍可恢复本批。 */ }
    }
  } finally { if (paperStatusRead === request) paperStatusRead = undefined }
}

watch(() => {
  if (isHandout.value || !draft.value) return null
  if (paperBusy.value === 'batch' || paperBusy.value === 'batch-retry') return draft.value.draft_id
  const batch = paperBatch.value
  return viewStep.value === 'print' && (batch?.status === 'creating' || (batch?.status === 'cancelled' && !batch.downloads.manifest))
    ? draft.value.draft_id : null
}, (draftId, _, onCleanup) => {
  if (!draftId) return
  const unsubscribe = subscribeTaskUpdates(updates => {
    const batch = paperBatch.value
    if (updates === null) {
      const knownBatch = (batch?.status === 'creating' || batch?.status === 'cancelled' || paperBusy.value === 'batch-retry') ? batch : null
      void refreshPaperBatch(draftId, knownBatch?.batch_run_id)
      return
    }
    const changed = updates.find(update => update[0] === 'paper-batch' && (
      update[1] === draftId || (update[1] === '' && update[2] === batch?.batch_run_id)
    ))
    if (changed?.[0] === 'paper-batch') void refreshPaperBatch(draftId, changed[2])
  })
  onCleanup(() => { unsubscribe(); stopPaperStatusRead() })
})

const typeMode = computed(() => props.diagnosis?.target_kind === 'type')
const targetLabel = computed(() => (typeMode.value ? '题型' : props.diagnosis?.target_kind === 'knowledge' ? '知识点' : props.diagnosis?.target_kind === 'mixed' ? '训练目标' : '关键步骤'))
const targetOptions = computed(() => {
  const options = new Map<string, string>()
  for (const weak of (props.diagnosis?.students ?? []).flatMap((student) => student.weak_points)) {
    if (weak.knowledge_key && weak.knowledge_point.trim()) {
      options.set(weak.knowledge_key, weak.knowledge_point.trim())
    }
  }
  return [...options].map(([key, label]) => ({ key, label })).sort((left, right) => (
    left.label.localeCompare(right.label, 'zh-CN')
  ))
})
const selectedDraftStudent = computed(() => draft.value?.students.find(
  (student) => student.student_id === selectedDraftStudentId.value,
) ?? draft.value?.students[0] ?? null)
const selectedTargetLabels = computed(() => {
  const labels = new Map(targetOptions.value.map((item) => [item.key, item.label]))
  return selectedTargets.value.map((key) => labels.get(key) ?? key)
})
const selectedTargetsAreGoverned = computed(() => selectedTargets.value.every((key) => (
  key.startsWith('kp_') || key.startsWith('ki_') || key.startsWith('sk_')
)))

const supplementLimits = computed(() => ({
  max_unmeasured_questions: props.paperMode === 'shared' ? 0 : props.purpose === 'handout' ? props.maxUnmeasuredQuestions ?? props.questionCount : 4,
  max_consolidation_questions: props.paperMode === 'shared' || props.purpose !== 'handout' ? 0 : props.maxConsolidationQuestions ?? props.questionCount,
}))

const canGenerate = computed(() => (
  Boolean(props.diagnosis)
  && !props.disabled
  && state.value !== 'loading'
  && state.value !== 'editing'
  && !discardingDraft.value
  && Number.isInteger(props.questionCount)
  && (props.purpose === 'handout' ? props.questionCount >= 1 : props.questionCount >= 8 && props.questionCount <= 12)
  && Number.isInteger(props.maxQuestionsPerSkill ?? 1) && (props.maxQuestionsPerSkill ?? 1) >= 1 && (props.maxQuestionsPerSkill ?? 1) <= props.questionCount
  && Number.isInteger(props.maxWrittenQuestions ?? 2) && (props.maxWrittenQuestions ?? 2) >= 0 && (props.maxWrittenQuestions ?? 2) <= props.questionCount
  && Number.isInteger(props.recentActivityCount ?? 3) && (props.recentActivityCount ?? 3) >= 0
  && Object.values(supplementLimits.value).every(value => Number.isInteger(value) && value >= 0 && value <= props.questionCount)
  && Number.isInteger(difficultyMax.value)
  && difficultyMax.value >= 1
  && difficultyMax.value <= 10
  && (
    (props.scopeKeys?.length ?? 0) > 0
    || !targetOptions.value.length
    || selectedTargets.value.length > 0
  )
))
const workflowStage = computed<'diagnosis' | 'draft' | 'wps' | 'scan'>(() => {
  if (!draft.value) return 'diagnosis'
  if (paperInstances.value.some((item) => item.status === 'frozen')) return 'scan'
  if (paperBatch.value || paperInstances.value.length) return 'wps'
  return 'draft'
})
// 已生成训练卷或批次后不允许放弃草稿，避免丢失已生成卷的返回入口。
const canDiscardDraft = computed(() => (
  state.value !== 'loading'
  && state.value !== 'editing'
  && !discardingDraft.value
  && !paperInstances.value.length
  && !paperBatch.value
  && !paperBusy.value
  && !handoutJob.value
))

const requestSettings = computed(() => JSON.stringify({
  ...supplementLimits.value,
  purpose: props.purpose ?? 'training',
  maxQuestionsPerSkill: props.maxQuestionsPerSkill ?? 1,
  maxWrittenQuestions: props.maxWrittenQuestions ?? 2,
  recentActivityCount: props.recentActivityCount ?? 3,
  sourceFilters: props.sourceFilters,
  scope: props.scope,
  examScope: props.examScope,
  questionCount: props.questionCount,
  difficultyMax: difficultyMax.value,
  paperMode: props.paperMode ?? 'individual',
  targetKeys: [...(props.targetKeys ?? [])].sort(),
  scopeKeys: [...(props.scopeKeys ?? [])].sort(),
  excludeCurrentExamOriginals: props.excludeCurrentExamOriginals,
  curriculumVolumeId: props.curriculumVolumeId ?? null,
  groupScopeKeys: props.groupScopeKeys ?? [],
  teachingProgressChapterId: props.teachingProgressChapterId ?? '',
}))

function rememberDraft(draftId: string): void {
  savePaperDraftSession({ draftId })
}

let restoring = false
watch(() => props.initialDraftId, id => {
  if (id && draft.value && id !== draft.value.draft_id) {
    draft.value = null
    paperInstances.value = []
    paperBatch.value = null
    state.value = 'idle'
  }
})
async function restoreDraft(): Promise<void> {
  if (props.skipRestore || restoring || draft.value || state.value !== 'idle') return
  const stored = props.initialDraftId ? { draftId: props.initialDraftId } : loadPaperDraftSession()
  if (!stored) return
  restoring = true
  state.value = 'loading'
  try {
    const restored = await trainingApi.getPersonalizedDraft(stored.draftId)
    const [instances, batches] = await Promise.all([
      trainingApi.listPaperInstances(stored.draftId),
      trainingApi.listPaperBatches(stored.draftId),
    ])
    draft.value = restored
    paperInstances.value = instances
    paperBatch.value = batches[0] ?? null
    selectedDraftStudentId.value = restored.students[0]?.student_id ?? ''
    state.value = 'ready'
    await Promise.resolve()
    viewStep.value = instances.some(instance => instance.status === 'frozen') ? 'scan' : 'review'
    actionMessage.value = '已恢复保存的草稿，沿用当时的设置与题目；已生成试卷仍可查看。'
  } catch {
    state.value = 'idle'
    actionMessage.value = '保存的草稿暂时无法打开，保存记录仍保留，可再次尝试。'
  } finally {
    restoring = false
  }
}

function uncoveredNames(student: { coverage?: { uncovered?: Array<{ display_name: string; reason: string }> } }, reason: string): string {
  return (student.coverage?.uncovered ?? [])
    .filter(item => item.reason === reason)
    .map(item => knowledgeLeafLabel(item.display_name))
    .join('、')
}

async function discardDraft(): Promise<void> {
  const current = draft.value
  if (!current || !canDiscardDraft.value) return
  discardingDraft.value = true
  errorMessage.value = ''
  actionMessage.value = ''
  try {
    await trainingApi.dismissPersonalizedDraft(current.draft_id)
  } catch (error) {
    if (componentActive && draft.value?.draft_id === current.draft_id) {
      errorMessage.value = error instanceof ApiError && error.code === 'training_paper_already_printed'
        ? '这份训练卷已打印，草稿仍保留。'
        : '暂未确认放弃草稿。草稿及恢复入口仍保留，可再试一次。'
    }
    return
  } finally {
    discardingDraft.value = false
  }
  if (loadPaperDraftSession()?.draftId === current.draft_id) clearPaperDraftSession()
  if (!componentActive || draft.value?.draft_id !== current.draft_id) return
  draft.value = null
  selectedDraftStudentId.value = ''
  confirmDiscard.value = false
  paperInstances.value = []
  paperBusy.value = ''
  paperBatch.value = null
  handoutJobId.value = null
  paperActionGeneration += 1
  stopPaperStatusRead()
  state.value = 'idle'
  errorMessage.value = ''
  actionMessage.value = '已放弃该草稿，回到出卷设置；勾选与设置保持不变，可调整后重新生成。'
}

watch(workflowStage, (stage) => emit('stageChange', stage), { immediate: true })
watch(state, (nextState) => emit('stateChange', nextState), { immediate: true })
watch(() => props.difficultyMax, (value) => {
  if (value !== undefined) difficultyMax.value = value
})

watch(
  [requestSettings, () => JSON.stringify([...(props.scope.student_ids ?? [])].sort())],
  () => {
    // 草稿自带生成时的证据快照；重读同一批学生不清空草稿。
    if (props.initialDraftId && draft.value?.draft_id === props.initialDraftId) return
    // 设置变化仅取消旧请求回调，已保存草稿仍按编号恢复。
    draft.value = null
    selectedDraftStudentId.value = ''
    state.value = 'idle'
    errorMessage.value = ''
    actionMessage.value = ''
    paperInstances.value = []
    paperBusy.value = ''
    paperBatch.value = null
    handoutJobId.value = null
    paperActionGeneration += 1
    stopPaperStatusRead()
    selectedTargets.value = [...(props.targetKeys ?? [])]
  },
  { immediate: true },
)

watch(
  [requestSettings, () => props.diagnosis, () => props.initialDraftId],
  () => {
    void restoreDraft()
  },
  { immediate: true },
)

function stageLabel(stage: TrainingStage): string {
  return {
    direct: '直接巩固',
    prerequisite: '先修补强',
    transfer: '迁移应用',
  }[stage]
}

function itemLabel(item: PersonalizedRecommendationItem): string {
  if (item.practice_purpose === 'new') return '新练习'
  if (item.practice_purpose === 'consolidation') return '巩固练习'
  if (item.selection_kind === 'task_matched') return item.match_label || '原小问任务匹配'
  if (item.match_level && item.match_label) return `匹配${item.match_level}级 · ${item.match_label}`
  return item.selection_kind === 'supplement' ? '补充练习' : stageLabel(item.stage)
}

function keyStepTagFor(studentId: string, questionId: number | null | undefined): string {
  if (!questionId) return ''
  const matches = keyStepMatches.value[studentId]?.[String(questionId)] ?? []
  return matches.map(entry => entry.name).join('、')
}

function difficultySummary(items: PersonalizedRecommendationItem[]): string {
  const levels = items.map(item => difficultyLevel(item.difficulty) ?? 0)
  const basic = levels.filter(level => level >= 1 && level <= 5).length
  const six = levels.filter(level => level === 6).length
  const challenge = levels.filter(level => level >= 7).length
  return `1–5级 ${basic}题 · 6级 ${six}题 · 7级及以上 ${challenge}题 · 最高 ${Math.max(0, ...items.map(item => item.difficulty))}级`
}

function compositionSummary(items: PersonalizedRecommendationItem[]): string {
  const counts = { remediation: 0, consolidation: 0, new: 0 }
  for (const item of items) counts[item.practice_purpose ?? 'remediation'] += 1
  return `补弱 ${counts.remediation} 题 · 巩固 ${counts.consolidation} 题 · 新练习 ${counts.new} 题 ＝ ${items.length} 题`
}
function shortageExplanation(): string {
  if (!draft.value?.config.remediation_only || effectivePaperMode.value !== 'individual') return '可返回设置调整范围、题量或近期原题排除次数。'
  const config = draft.value.config
  const total = Number(config.question_count ?? props.questionCount)
  const limits = [
    { name: '新练习', count: Number(config.max_unmeasured_questions ?? 0) },
    { name: '巩固题', count: Number(config.max_consolidation_questions ?? 0) },
  ].filter(({ count }) => count < total)
    .map(({ name, count }) => `${name}最多 ${count} 题`)
  const limitText = limits.length ? limits.join('，') : '新练习和巩固共用总题数上限'
  return `优先补弱。${limitText}。题量不足保留缺口，可展开选题说明核对原因。`
}

function shortageStage(shortage: Record<string, unknown>): TrainingStage {
  const stage = String(shortage.stage ?? '')
  return stage === 'prerequisite' || stage === 'transfer' ? stage : 'direct'
}

function evidenceRefsFor(
  studentId: string,
  item: PersonalizedRecommendationItem,
): TrainingEvidenceReference[] {
  if (item.selection_kind === 'supplement') return []
  const stableKey = typeof item.target?.stable_key === 'string'
    ? item.target.stable_key
    : ''
  if (!stableKey) return []
  const profile = props.diagnosis?.students.find(
    (student) => student.student_id === studentId,
  )
  return profile?.weak_points.find(
    (weak) => weak.knowledge_key === stableKey,
  )?.source_question_refs ?? []
}

function evidenceRefLabel(evidence: TrainingEvidenceReference): string {
  const question = String(evidence.question_id ?? '').trim()
  const questionLabel = /第|题/.test(question) ? question : `第 ${question} 题`
  return `${evidence.session_name} · ${questionLabel} · 得 ${evidence.score_awarded}/${evidence.full_score} 分`
}

// 代表错题：优先本次考试，再按失分最重排序的第一条；
// 其余依据仍可在“全部依据”里逐条查看。
function representativeEvidence(
  refs: TrainingEvidenceReference[],
): TrainingEvidenceReference | null {
  if (!refs.length) return null
  return [...refs].sort((left, right) => {
    const leftCurrent = left.source_kind === 'current_exam' ? 0 : 1
    const rightCurrent = right.source_kind === 'current_exam' ? 0 : 1
    if (leftCurrent !== rightCurrent) return leftCurrent - rightCurrent
    return (right.full_score - right.score_awarded)
      - (left.full_score - left.score_awarded)
  })[0] ?? null
}

// 小题（如 Q10(P1)/Q10(P2)）聚合到题目层级展示：合计得分，
// 预览打开失分最重的那个小问对应的题库原题。
function aggregateEvidenceRefs(
  refs: TrainingEvidenceReference[],
): TrainingEvidenceReference[] {
  const byQuestion = new Map<string, TrainingEvidenceReference>()
  const worstPartLoss = new Map<string, number>()
  for (const ref of refs) {
    const baseQuestion = String(ref.question_id ?? '').replace(/\(P\d+\)\s*$/i, '')
    const key = `${ref.session_id}:${baseQuestion}`
    const loss = ref.full_score - ref.score_awarded
    const existing = byQuestion.get(key)
    if (!existing) {
      byQuestion.set(key, { ...ref, question_id: baseQuestion })
      worstPartLoss.set(key, loss)
      continue
    }
    existing.score_awarded += ref.score_awarded
    existing.full_score += ref.full_score
    if (ref.source_kind === 'current_exam') existing.source_kind = 'current_exam'
    if (loss > (worstPartLoss.get(key) ?? -1)) {
      existing.bank_question_id = ref.bank_question_id
      worstPartLoss.set(key, loss)
    }
  }
  return [...byQuestion.values()]
}

const previewQuestionId = ref<number | null>(null)
const previewTitle = ref('')

// 每个推荐题的错题依据展示：一道代表错题 + 可展开的完整列表。
const evidenceDisplay = computed(() => {
  const map = new Map<string, {
    representative: TrainingEvidenceReference | null
    refs: TrainingEvidenceReference[]
  }>()
  for (const student of draft.value?.students ?? []) {
    for (const item of student.items) {
      const refs = aggregateEvidenceRefs(evidenceRefsFor(student.student_id, item))
      map.set(`${student.student_id}:${item.item_id}`, {
        representative: representativeEvidence(refs),
        refs,
      })
    }
  }
  return map
})

function evidenceDisplayFor(
  studentId: string,
  item: PersonalizedRecommendationItem,
): { representative: TrainingEvidenceReference | null; refs: TrainingEvidenceReference[] } {
  return evidenceDisplay.value.get(`${studentId}:${item.item_id}`) ?? {
    representative: null,
    refs: [],
  }
}

function openPreview(questionId: number, title: string): void {
  previewTitle.value = title
  previewQuestionId.value = questionId
}

function closePreview(): void {
  previewQuestionId.value = null
  previewTitle.value = ''
}

function safeError(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    if (error.code === 'personalized_recommendation_revision_conflict') {
      return '草稿已有新修订，请重新打开这份草稿后再调整。'
    }
    if (error.code === 'personalized_recommendation_source_changed') {
      return '题目、关系或判定点已经变化，请重新生成草稿。'
    }
    if (error.code === 'personalized_paper_revision_conflict') {
      return '这份训练卷已在另一处发生变化，请刷新后再继续。'
    }
    if (error.code === 'personalized_paper_source_changed') {
      return '题目、关系或判定点已经变化，请重新生成草稿和训练卷。'
    }
    if (error.code === 'personalized_paper_invalid') {
      return '上传的 WPS 审核稿与本卷题目或顺序不一致，请使用这份试卷下载的审核稿。'
    }
  }
  return fallback
}

function acceptGeneratedDraft(value: PersonalizedRecommendationDraft): void {
  draft.value = value
  paperInstances.value = []
  selectedDraftStudentId.value = value.students[0]?.student_id ?? ''
  state.value = 'ready'
  errorMessage.value = ''
  actionMessage.value = isHandout.value
    ? '讲义草稿已生成并自动暂存，切页后返回会自动恢复；请核对题目后导出打印。'
    : '草稿已生成并自动暂存，切页后返回会自动恢复；尚未形成正式训练卷。'
  rememberDraft(value.draft_id)
}

async function generate(): Promise<void> {
  if (!canGenerate.value) return
  const submittedSettings = requestSettings.value
  state.value = 'loading'
  errorMessage.value = ''
  actionMessage.value = ''
  try {
    const generated = await trainingApi.createPersonalizedDraft({
      scope: props.scope,
      exam_scope: props.examScope,
      question_count: props.questionCount,
      purpose: props.purpose ?? 'training',
      max_questions_per_skill: props.maxQuestionsPerSkill ?? 1,
      max_written_questions: props.maxWrittenQuestions ?? 2,
      recent_activity_count: props.recentActivityCount ?? 3,
      ...props.sourceFilters,
      difficulty_max: difficultyMax.value,
      paper_mode: props.paperMode ?? 'individual',
      remediation_only: props.paperMode !== 'shared',
      ...supplementLimits.value,
      target_keys: selectedTargetsAreGoverned.value ? selectedTargets.value : [],
      scope_keys: (props.scopeKeys ?? []).filter((key) => key.startsWith('kp_') || key.startsWith('ki_')),
      target_names: selectedTargetsAreGoverned.value ? [] : selectedTargetLabels.value,
      exclude_current_exam_originals: props.excludeCurrentExamOriginals,
      curriculum_volume_id: props.curriculumVolumeId ?? null,
      teaching_progress_chapter_id: props.teachingProgressChapterId ?? '',
      ...(props.groupScopeKeys?.length ? { group_scope_keys: props.groupScopeKeys } : {}),
    })
    if (submittedSettings !== requestSettings.value) return
    acceptGeneratedDraft(generated)
  } catch (error) {
    if (submittedSettings !== requestSettings.value) return
    state.value = 'error'
    errorMessage.value = safeError(
      error,
      '个性化草稿暂时无法生成，当前选择已保留，请稍后重试。',
    )
  }
}

defineExpose({ generate, selectWorkspaceStep, focusReturnPoint })

async function openNextDraft(draftId: string): Promise<void> {
  if (state.value === 'loading' || state.value === 'editing') return
  state.value = 'loading'
  errorMessage.value = ''
  actionMessage.value = ''
  try {
    draft.value = await trainingApi.getPersonalizedDraft(draftId)
    selectedDraftStudentId.value = draft.value.students[0]?.student_id ?? ''
    const [instances, batches] = await Promise.all([
      trainingApi.listPaperInstances(draftId),
      trainingApi.listPaperBatches(draftId),
    ])
    paperInstances.value = instances
    paperBatch.value = batches[0] ?? null
    state.value = 'ready'
    actionMessage.value = '已打开下一轮草稿；请先审核，系统不会自动生成正式训练卷。'
    rememberDraft(draft.value.draft_id)
  } catch (error) {
    state.value = 'error'
    errorMessage.value = safeError(
      error,
      '下一轮草稿暂时无法打开，已发布的训练证据不受影响。',
    )
  }
}

function instancesForStudent(studentId: string): PersonalizedPaperInstance[] {
  return paperInstances.value
    .filter((item) => item.student_id === studentId)
    .sort((left, right) => right.series_version - left.series_version)
}

watch(() => handoutJob.value && `${handoutJob.value.id}:${handoutJob.value.status}`, () => {
  const job = handoutJob.value
  if (!componentActive || !job || !TERMINAL_JOB_STATUSES.has(job.status)) return
  if (job.status === 'succeeded') {
    const skipped = Number(job.result.skipped_student_count) || 0
    actionMessage.value = skipped
      ? `讲义已导出；${skipped} 名学生暂无可配补弱题，已跳过空卷。请下载后打印。`
      : '讲义已导出，请下载后打印；不会产生训练证据。'
  } else {
    errorMessage.value = job.error || (job.status === 'cancelled' ? '讲义导出已取消。' : '讲义导出未完成，请重新核对草稿来源后再导出。')
  }
})

async function exportHandout(format: 'docx' | 'pdf'): Promise<void> {
  const current = draft.value
  if (!current || !isHandout.value || paperBusy.value || handoutActive.value || discardingDraft.value) return
  paperBusy.value = 'handout'
  errorMessage.value = ''
  actionMessage.value = ''
  const submittedSettings = requestSettings.value
  const stillHere = () => componentActive && draft.value?.draft_id === current.draft_id && submittedSettings === requestSettings.value
  try {
    const job = await trainingApi.exportHandout(current.draft_id, {
      expected_revision: current.revision,
      format,
    })
    jobs.track(job, { announce: !stillHere() })
    if (stillHere()) handoutJobId.value = job.id
  } catch (error) {
    if (!stillHere()) return
    if (isAmbiguousWriteError(error) || (error instanceof ApiError && error.kind === 'contract')) errorMessage.value = '导出请求结果暂未确认，请先到任务中心查看。'
    else {
      errorMessage.value = safeError(error, '讲义暂时无法导出，请重新核对草稿来源。')
    }
  } finally { if (stillHere()) paperBusy.value = '' }
}

async function downloadHandout(): Promise<void> {
  const job = handoutJob.value
  if (!job?.result.download_url || paperBusy.value) return
  paperBusy.value = 'handout-download'
  try {
    const file = await exportsApi.downloadJobFile(job.id)
    const url = URL.createObjectURL(file.blob)
    const anchor = document.createElement('a')
    anchor.href = url; anchor.download = file.filename; anchor.click()
    URL.revokeObjectURL(url)
    await jobs.refresh(job.id)
    actionMessage.value = '讲义已下载，本机副本已删除；需要时可以再次导出。'
  } catch { errorMessage.value = '讲义暂时无法下载，请稍后重试。' }
  finally { paperBusy.value = '' }
}

async function createPaperBatch(): Promise<void> {
  const current = draft.value
  if (!current || paperBusy.value || isHandout.value || discardingDraft.value) return
  const studentIds = current.students
    .filter((student) => (
      student.items.length > 0
      && student.selection_mode !== 'maintenance_fallback'
    ))
    .map((student) => student.student_id)
  if (!studentIds.length) {
    errorMessage.value = '当前没有带有效证据的学生可批量出卷。'
    return
  }
  paperBusy.value = 'batch'
  errorMessage.value = ''
  actionMessage.value = ''
  const generation = ++paperActionGeneration
  const stillHere = () => componentActive && draft.value?.draft_id === current.draft_id && paperActionGeneration === generation
  try {
    const batch = await trainingApi.createPaperBatch(
      current.draft_id,
      {
        expected_draft_revision: current.revision,
        student_ids: studentIds,
        context_window_tokens: PAPER_CONTEXT_WINDOW,
        direct_freeze: true,
      },
    )
    if (!stillHere()) return
    stopPaperStatusRead()
    acceptPaperBatch(batch)
    viewStep.value = 'print'
    actionMessage.value = batch.status === 'cancelled'
      ? `批次已停止；已保留 ${batch.succeeded_count} 份完成卷，未开始学生可另行重试。`
      : !batch.succeeded_count
        ? `${batch.failed_count} 名学生都没有生成成功，原因见下方。`
        : batch.failed_count
          ? `已生成 ${batch.succeeded_count} 份实名 PDF 试卷，${batch.failed_count} 人失败，可保留成功卷后单独重试。`
          : `已生成 ${batch.succeeded_count} 份实名 PDF 试卷，下载 ZIP 后即可打印。`
  } catch (error) {
    if (stillHere()) errorMessage.value = safeError(error, '批量 PDF 试卷暂时无法生成；已有卷和推荐草稿均未改变。')
  } finally {
    if (stillHere()) paperBusy.value = ''
  }
}

async function cancelPaperBatch(): Promise<void> {
  if (!paperBatch.value || paperBatch.value.status !== 'creating' || paperCancelBusy.value) return
  const draftId = draft.value?.draft_id
  const batchId = paperBatch.value.batch_run_id
  paperCancelBusy.value = true
  try {
    const stopped = await trainingApi.cancelPaperBatch(batchId)
    if (!componentActive || draft.value?.draft_id !== draftId || paperBatch.value?.batch_run_id !== batchId || paperBatch.value.downloads.manifest) return
    acceptPaperBatch(stopped)
    if (stopped.status === 'cancelled') actionMessage.value = '已停止尚未开始的试卷。已开始的试卷收尾后会计入批次结果。'
  } catch {
    if (componentActive && draft.value?.draft_id === draftId) errorMessage.value = '批量停止请求暂未确认，请查看批次状态。'
  } finally {
    paperCancelBusy.value = false
  }
}

async function retryFailedPaperBatch(): Promise<void> {
  const batch = paperBatch.value
  const draftId = draft.value?.draft_id
  const continueBatch = paperBatchNeedsContinuation.value
  if (!batch || paperBusy.value || (!continueBatch && !batch.failures.length)) return
  const finishPackaging = continueBatch && settledPaperCount.value === batch.requested_count
  paperBusy.value = 'batch-retry'
  errorMessage.value = ''
  actionMessage.value = ''
  const generation = ++paperActionGeneration
  const stillHere = () => componentActive && draft.value?.draft_id === draftId && paperActionGeneration === generation
  try {
    const updated = await trainingApi.retryPaperBatch(
      batch.batch_run_id,
      continueBatch ? [] : batch.failures.map((item) => item.student_id),
      continueBatch,
    )
    if (!stillHere()) return
    stopPaperStatusRead()
    acceptPaperBatch(updated)
    actionMessage.value = finishPackaging
      ? '原批次结果已保存。'
      : updated.failed_count
      ? !updated.succeeded_count
        ? `重试后仍有 ${updated.failed_count} 名学生没有生成成功，原因见下方。`
        : `已保留成功卷；仍有 ${updated.failed_count} 名学生需要处理。`
      : '失败学生已补齐，成功卷没有重复生成。'
  } catch (error) {
    if (!stillHere()) return
    errorMessage.value = error instanceof ApiError && error.code === 'personalized_paper_batch_in_progress'
      ? '原批次还有试卷正在收尾，请稍后刷新批次，再重试需要处理的学生。'
      : safeError(error, '失败学生暂时无法重试；已完成卷保持不变。')
  } finally {
    if (stillHere()) paperBusy.value = ''
  }
}

const PAPER_FAILURE_REASONS: Record<string, string> = {
  PaperSourceChanged: '题目或判定点已更新，和草稿记录对不上。请回到“审核题目”换掉相关题目，或重新生成草稿。',
  PaperBudgetExceeded: '题量、判定点、图片或页数超过一次判定的上限。请减少题目后重试。',
  PaperRenderUnavailable: '本机排版没有成功（可能缺少排版资源或题目内容不支持）。',
  PaperRevisionConflict: '草稿在生成过程中被修改。请刷新页面后重试。',
  PaperInvalid: '试卷内容不完整，无法出卷。',
  PaperInstanceNotFound: '草稿或试卷记录找不到了。请刷新页面。',
  batch_cancelled: '停止时还没有开始制作，可重试。',
  batch_interrupted: '制作中断，可从原批次继续。',
  student_not_in_draft: '这名学生不在当前草稿里。',
}
function paperFailureReason(errorCode: string | null | undefined): string {
  if (errorCode && PAPER_FAILURE_REASONS[errorCode]) return PAPER_FAILURE_REASONS[errorCode]!
  return `未能生成（错误代码：${errorCode || '未知'}）。可重试；仍失败请把错误代码告诉维护者。`
}

async function downloadBatch(kind: 'bundle' | 'manifest' | 'frozen_bundle'): Promise<void> {
  const path = paperBatch.value?.downloads[kind]
  if (!path || paperBusy.value) return
  paperBusy.value = `batch-download:${kind}`
  try {
    const response = await trainingApi.downloadPaperArtifact(path)
    const url = URL.createObjectURL(response.blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = kind === 'bundle'
      ? '个性化训练卷-批量DOCX版.zip'
      : kind === 'frozen_bundle'
        ? '个性化训练卷-批量冻结PDF.zip'
        : '个性化训练卷-生成清单.json'
    anchor.click()
    URL.revokeObjectURL(url)
  } catch {
    errorMessage.value = '批量文件暂时无法下载，单人卷仍可分别下载。'
  } finally {
    paperBusy.value = ''
  }
}

async function downloadPaper(
  instance: PersonalizedPaperInstance,
  kind: 'review_docx' | 'frozen_pdf',
): Promise<void> {
  const path = instance.downloads[kind]
  if (!path) return
  paperBusy.value = `download:${instance.paper_instance_id}:${kind}`
  errorMessage.value = ''
  try {
    const response = await trainingApi.downloadPaperArtifact(path)
    const extension = kind === 'frozen_pdf' ? 'pdf' : 'docx'
    const url = URL.createObjectURL(response.blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `个性化训练卷-${instance.student_name || instance.student_code || instance.student_id}-V${instance.series_version}.${extension}`
    anchor.click()
    URL.revokeObjectURL(url)
  } catch {
    errorMessage.value = '文件暂时无法下载，请稍后重试；已保存的试卷仍然保留。'
  } finally {
    paperBusy.value = ''
  }
}

async function editItem(
  studentId: string,
  item: PersonalizedRecommendationItem,
  action: 'lock' | 'unlock' | 'exclude' | 'replace',
): Promise<void> {
  const current = draft.value
  if (!current || state.value === 'editing' || discardingDraft.value) return
  state.value = 'editing'
  errorMessage.value = ''
  actionMessage.value = ''
  try {
    const saved = await trainingApi.editPersonalizedDraft(
      current.draft_id,
      {
        expected_revision: current.revision,
        action,
        student_id: studentId,
        item_id: item.item_id,
        reason: editReason.value.trim() || fallbackEditReason,
      },
    )
    if (!componentActive || draft.value?.draft_id !== current.draft_id) return
    draft.value = saved
    state.value = 'ready'
    if (saved.needs_update && saved.revision === current.revision) {
      errorMessage.value = '题库资料暂不可用或已有变化，草稿仍保留。请核对题目来源后再调整。'
      return
    }
    actionMessage.value = {
      lock: '已锁定该题，替换或排除前需先解锁。',
      unlock: '已解锁该题。',
      exclude: '已排除该题。草稿保留这个空缺。',
      replace: '已替换为下一道满足同一规则的题目，并保留原题历史。',
    }[action]
  } catch (error) {
    if (!componentActive || draft.value?.draft_id !== current.draft_id) return
    state.value = 'error'
    errorMessage.value = safeError(
      error,
      '草稿调整未保存，原草稿保持不变。',
    )
  }
}
</script>

<template>
  <section :class="['personalized-draft', { 'is-external-setup': externalSetup }]" :aria-labelledby="externalSetup ? undefined : 'personalized-draft-title'" :aria-label="externalSetup ? '个性化训练草稿' : undefined">
    <header v-if="!externalSetup"><h3 id="personalized-draft-title">{{ effectivePaperMode === 'shared' ? '多人同题草稿' : '一人一卷草稿' }}</h3></header>
    <details v-if="!externalSetup" class="personalized-settings" :open="!draft"><summary>训练设置</summary><section>
      <label class="personalized-edit-reason">难度上限<input v-model.number="difficultyMax" class="app-input" type="number" min="1" max="10"></label>
      <fieldset v-if="targetOptions.length && targetKeys === undefined" class="personalized-targets"><legend>本次训练目标</legend><TCheckbox v-for="target in targetOptions" :key="target.key" :checked="selectedTargets.includes(target.key)" @change="checked => selectedTargets = checked ? [...selectedTargets, target.key] : selectedTargets.filter(value => value !== target.key)" :value="target.key">{{ trainingTargetLabelForKey(diagnosis, target.key) }} · {{ target.label }}</TCheckbox><p v-if="!selectedTargets.length">请勾选至少一个{{ typeMode ? '题型' : '知识点' }}。</p></fieldset>
      <fieldset v-else-if="targetOptions.length" class="personalized-targets"><legend>已选目标</legend><span v-for="(target, index) in selectedTargetLabels" :key="target">{{ trainingTargetLabelForKey(diagnosis, selectedTargets[index] ?? '') }} · {{ knowledgeLeafLabel(target) }}</span><p v-if="!selectedTargets.length">请在知识结构中选择目标。</p></fieldset>
      <p v-else class="training-empty is-compact app-notice">当前范围暂无可用掌握证据。</p>
      <AppButton variant="primary" data-testid="generate-personalized-draft" :disabled="!canGenerate" @click="generate">{{ state === 'loading' ? '正在生成并核对…' : '生成个性化草稿' }}</AppButton>
    </section></details>
    <p v-if="errorMessage" class="training-feedback is-warning app-notice" role="alert">{{ errorMessage }}</p>

    <template v-if="draft">

      <section v-show="viewStep === 'review'" class="draft-review">
        <div class="personalized-draft-toolbar">
          <strong>{{ effectivePaperMode === 'shared' ? `共同试题 · ${draft.students.length} 人` : `${draft.students.length} 份个人草稿` }}</strong>
          <AppHelpTooltip class="draft-data-notes" label="选题设置"><p>每卷 {{ draft.config.question_count ?? questionCount }} 题 · 难度 ≤ {{ draft.config.difficulty_max ?? difficultyMax }} 级 · 同{{ targetLabel }} ≤ {{ draft.config.max_questions_per_skill ?? maxQuestionsPerSkill ?? 1 }} 道 · 解答题 ≤ {{ draft.config.max_written_questions ?? maxWrittenQuestions ?? 2 }} 道 · 排除最近 {{ draft.config.recent_activity_count ?? recentActivityCount ?? 3 }} 次原题</p><p v-if="draftSourceSummary">题目来源 {{ draftSourceSummary }}</p></AppHelpTooltip>
          <AppHelpTooltip v-if="draft.warnings.length" class="draft-data-notes" :label="`数据说明（${draft.warnings.length}）`"><ul><li v-for="warning in draft.warnings" :key="warning">{{ warning }}</li></ul></AppHelpTooltip>
          <template v-if="canDiscardDraft || discardingDraft">
            <AppButton class="is-danger" v-if="!confirmDiscard" variant="ghost" data-testid="discard-paper-draft" @click="confirmDiscard = true">放弃草稿</AppButton>
            <template v-else>
              <span>放弃后不再自动恢复，出卷设置保留。</span>
              <AppButton variant="secondary" data-testid="confirm-discard-paper-draft" :disabled="discardingDraft" @click="discardDraft">{{ discardingDraft ? '正在放弃…' : '确认放弃' }}</AppButton>
              <AppButton variant="ghost" :disabled="discardingDraft" @click="confirmDiscard = false">取消</AppButton>
            </template>
          </template>
          <AppButton variant="primary" :disabled="!eligiblePaperCount || Boolean(paperBusy) || discardingDraft" @click="viewStep = 'print'">{{ isHandout ? '去导出讲义' : hasPrintablePapers ? '查看打印试卷' : '审核完成，去出卷' }}</AppButton>
        </div>
        <div class="personalized-workbench" :class="{ 'is-shared': effectivePaperMode === 'shared' }">
          <nav class="personalized-student-list" :aria-label="effectivePaperMode === 'shared' ? '同卷学生列表' : '一人一卷学生列表'"><header>{{ effectivePaperMode === 'shared' ? '共同练习学生' : '学生草稿' }} <span>{{ draft.students.length }} 人</span></header><button v-for="student in draft.students" :key="student.student_id" type="button" :class="{ 'is-selected': selectedDraftStudent?.student_id === student.student_id }" :aria-pressed="selectedDraftStudent?.student_id === student.student_id" @click="selectedDraftStudentId = student.student_id"><strong>{{ student.student_name || student.student_code || student.student_id }}</strong><small>{{ student.class_id }} · {{ student.student_code || '' }}</small><span>{{ instancesForStudent(student.student_id)[0]?.status === 'frozen' ? '已出卷' : instancesForStudent(student.student_id).length ? '待审核' : `${student.items.length} 题草稿` }}</span></button></nav>
          <template v-for="student in draft.students" :key="student.student_id"><article v-if="selectedDraftStudent?.student_id === student.student_id" class="personalized-student">
            <header><div><strong>{{ effectivePaperMode === 'shared' ? '共同试题' : student.student_name || student.student_code || student.student_id }}</strong><span>{{ student.items.length }} 题<span v-if="student.items.length"> · {{ difficultySummary(student.items) }}</span></span></div><StatusBadge :tone="student.selection_mode === 'maintenance_fallback' ? 'warning' : 'info'" :label="student.selection_mode === 'teacher_fixed_class' ? '教师固定选题' : student.selection_mode === 'maintenance_fallback' ? '保守复习' : '按掌握证据推荐'" /></header>
            <p v-if="effectivePaperMode === 'individual'" class="personalized-composition">{{ compositionSummary(student.items) }}</p>
            <div v-if="student.coverage" class="draft-coverage"><strong>覆盖 {{ student.coverage.covered_count }}/{{ student.coverage.loss_target_count }} 个失分{{ targetLabel }}</strong><details v-if="student.coverage.uncovered.length"><summary>{{ student.coverage.uncovered.length }} 个没放进</summary><p v-if="uncoveredNames(student, 'capacity')">这次没放进：{{ uncoveredNames(student, 'capacity') }}</p><p v-if="uncoveredNames(student, 'no_candidate')">题库暂无合适的题：{{ uncoveredNames(student, 'no_candidate') }}</p></details></div>
            <p v-if="draft.config.assembly_source" class="personalized-shared-note">班级组卷 · 全班：{{ (draft.config.assembly_source as {title?:string}).title }}。换题请返回班级组卷调整后重新生成。</p>
            <p v-else-if="effectivePaperMode === 'shared'" class="personalized-shared-note">换题需调整设置后重新生成。</p>
            <label v-if="effectivePaperMode !== 'shared' && student.items.length" class="personalized-action-reason">
              <span>调整原因</span>
              <input v-model.trim="editReason" class="app-input" :placeholder="fallbackEditReason" maxlength="500">
            </label>
            <ol class="personalized-match-list">
              <template v-for="(item, index) in student.items" :key="item.item_id">
              <li v-if="isHandout && item.knowledge_section && (index === 0 || student.items[index - 1]?.knowledge_section?.title !== item.knowledge_section.title)" class="personalized-section-heading">{{ item.knowledge_section.title }}</li>
              <li class="personalized-match" :class="{ 'is-entrance': isEntranceQuestion(item.exam_reference), 'is-exam-preferred': item.exam_reference?.status === 'matched' }">
                <p v-if="isHandout && item.primary_skill_name" class="personalized-skill-note">{{ targetLabel }}：{{ item.primary_skill_name }}</p>
                <div class="personalized-match__head"><strong>第 {{ item.item_order }} 题</strong><span class="personalized-stage-badge" :class="`is-${item.stage}`">{{ itemLabel(item) }}</span><span>{{ knowledgeLeafLabel(item.matched_name) }}</span><span v-if="keyStepTagFor(student.student_id, item.question_id)" class="key-step-match-tag" title="只作说明，不改变选题和排序">对应卡点：{{ keyStepTagFor(student.student_id, item.question_id) }}</span><span class="personalized-match__difficulty">难度 {{ item.difficulty }} · {{ item.criterion_point_count }} 个判定点</span></div>
                <ExamReferenceBadge :assessment="item.exam_reference" />
                <div class="personalized-match__stem"><QuestionContentRenderer :fallback="item.question_text || '旧草稿未包含题干，请预览原题。'" /></div>
                <div class="personalized-item-actions">
                  <AppButton size="small" aria-haspopup="dialog" variant="preview" @click="openPreview(item.question_id, '推荐题预览')">预览</AppButton>
                  <template v-if="effectivePaperMode !== 'shared'">
                    <AppButton size="small" variant="ghost" :disabled="state === 'editing' || discardingDraft" @click="editItem(student.student_id, item, item.locked ? 'unlock' : 'lock')">{{ item.locked ? '解锁' : '锁定' }}</AppButton>
                    <AppButton size="small" variant="ghost" :disabled="item.locked || state === 'editing' || discardingDraft" @click="editItem(student.student_id, item, 'replace')">替换</AppButton>
                    <AppButton size="small" class="is-danger" variant="ghost" :disabled="item.locked || state === 'editing' || discardingDraft" @click="editItem(student.student_id, item, 'exclude')">排除</AppButton>
                  </template>
                  <details class="personalized-match__evidence"><summary>推荐依据与来源</summary><p>{{ item.reason }}</p><p>{{ item.matched_name }}</p><p>{{ item.source_paper }} · 原卷第 {{ item.question_number }} 题<span v-if="item.difficulty_band"> · {{ { starter: '起步练习', consolidation: '巩固练习', stretch: '少量突破' }[item.difficulty_band] }}</span></p><p v-if="item.part_assessment">小问难度（1–10）：{{ item.part_assessment.parts.map((part, index) => `${part.label || `(${index + 1})`} ${part.difficulty ?? '暂无'}${part.direct_keys.includes(item.matched_key) ? ' · 本次目标' : ''}`).join('；') }}。按整题出卷。</p><p v-if="item.relation">已确认{{ item.relation.relation_type === 'prerequisite' ? '先修' : '相关' }}关系：{{ item.relation.rationale }}</p>
                    <strong>{{ item.practice_purpose === 'new' ? '新练习依据' : item.practice_purpose === 'consolidation' ? '巩固依据' : item.selection_kind === 'supplement' ? '补充依据' : '错题依据' }}</strong>
                    <template v-if="evidenceDisplayFor(student.student_id, item).refs.length"><div v-for="evidence in evidenceDisplayFor(student.student_id, item).refs" :key="`${evidence.session_id}-${evidence.question_id}-${evidence.bank_question_id}`"><span>{{ evidenceRefLabel(evidence) }}</span><AppButton size="small" aria-haspopup="dialog" v-if="evidence.bank_question_id" variant="preview" @click="openPreview(evidence.bank_question_id, '作答原题')">预览原题</AppButton></div></template><small v-else>{{ item.selection_kind === 'supplement' ? '范围内的新练习，不认定为已证实薄弱。' : !diagnosis ? '完整出卷依据尚未读取，请重试后查看逐题依据。' : '当前范围暂无逐题失分记录。' }}</small>
                  </details>
                </div>
              </li></template>
            </ol>
            <div v-if="student.shortages.length" class="personalized-shortages"><strong>{{ draft.config.remediation_only && effectivePaperMode === 'individual' ? `当前可配训练题 ${student.items.length} 题` : `尚未配齐，还缺 ${student.shortages.reduce((sum, item) => sum + (Number(item.missing_count) || 0), 0)} 题` }}</strong><p>{{ shortageExplanation() }}</p><details><summary>缺题详情</summary><p v-for="shortage in student.shortages" :key="String(shortage.stage)">{{ stageLabel(shortageStage(shortage)) }} · 距题量上限少 {{ Number(shortage.missing_count) || 0 }} 题</p></details></div>
            <AppHelpTooltip v-if="student.warnings.length" class="draft-data-notes" :label="`选题说明（${student.warnings.length}）`"><ul><li v-for="warning in student.warnings" :key="warning">{{ warning }}</li></ul></AppHelpTooltip>
          </article></template>
        </div>
      </section>

      <section v-show="viewStep === 'print'" class="personalized-print">
        <section v-if="isHandout" class="personalized-batch-panel" aria-label="讲义导出">
          <div><h3>{{ effectivePaperMode === 'shared' ? '小组讲义' : '一人一份讲义' }}</h3><p>题目在前，答案和解析在后。一次导出多份时打包下载。</p></div>
          <AppButton variant="primary" data-testid="export-handout" :disabled="Boolean(paperBusy) || handoutActive || !eligiblePaperCount || discardingDraft" @click="exportHandout('pdf')">{{ paperBusy === 'handout' || handoutActive ? '正在导出讲义…' : '导出 PDF（直接打印）' }}</AppButton>
          <AppButton variant="secondary" data-testid="export-handout-docx" :disabled="Boolean(paperBusy) || handoutActive || !eligiblePaperCount || discardingDraft" @click="exportHandout('docx')">导出 Word（可编辑）</AppButton>
          <p v-if="handoutJob && handoutActive" role="status">正在导出讲义 · {{ Math.round(handoutJob.progress * 100) }}%</p>
          <AppButton v-if="handoutJob?.result.download_url" variant="secondary" :disabled="Boolean(paperBusy)" @click="downloadHandout">{{ handoutJob.result.format === 'zip' ? '下载讲义 ZIP' : '下载讲义' }}</AppButton>
        </section>
        <section v-else class="personalized-batch-panel" aria-labelledby="personalized-batch-title">
          <div><h3 id="personalized-batch-title">{{ hasPrintablePapers ? `${paperBatch?.succeeded_count ?? paperInstances.filter(item => item.status === 'frozen').length} 份 PDF 试卷已就绪` : effectivePaperMode === 'shared' ? `生成 ${draft.students.length} 份实名同题卷` : `生成 ${draft.students.length} 份个人训练卷` }}</h3></div>
          <AppButton v-if="!hasPrintablePapers" variant="primary" :disabled="Boolean(paperBusy) || !eligiblePaperCount || discardingDraft" @click="createPaperBatch">{{ paperBusy === 'batch' ? '正在逐人生成 PDF…' : '生成全部 PDF 试卷（可直接打印）' }}</AppButton>
          <AppButton v-if="paperBatch?.downloads.frozen_bundle" variant="primary" :disabled="Boolean(paperBusy)" @click="downloadBatch('frozen_bundle')">下载试卷 PDF ZIP</AppButton>
          <AppButton v-if="hasPrintablePapers" variant="secondary" @click="viewStep = 'scan'">回收答卷并批改</AppButton>
          <AppButton v-if="paperBatch?.status === 'creating'" variant="secondary" :disabled="paperCancelBusy" @click="cancelPaperBatch">{{ paperCancelBusy ? '正在停止…' : '停止未开始学生' }}</AppButton>
          <div v-if="paperBatch" class="personalized-batch-result">
            <span>成功 {{ paperBatch.succeeded_count }} / {{ paperBatch.requested_count }} 人</span>
            <AppButton v-if="paperBatchNeedsContinuation || paperBatch.failures.length" variant="secondary" :disabled="Boolean(paperBusy)" @click="retryFailedPaperBatch">{{ paperBusy === 'batch-retry' ? '正在处理原批次…' : paperBatchResumeLabel }}</AppButton>
            <ul v-if="paperBatch.failures.length"><li v-for="failure in paperBatch.failures" :key="failure.student_id">{{ draft.students.find(student => student.student_id === failure.student_id)?.student_name || failure.student_id }}：{{ paperFailureReason(failure.error_code) }}</li></ul>
          </div>
          <details v-if="hasPrintablePapers" class="print-more"><summary>其他导出与重新出卷</summary><AppButton v-if="paperBatch?.downloads.bundle" variant="secondary" :disabled="Boolean(paperBusy)" @click="downloadBatch('bundle')">下载 DOCX 版 ZIP</AppButton><AppButton variant="secondary" :disabled="Boolean(paperBusy) || !eligiblePaperCount || discardingDraft" @click="createPaperBatch">{{ paperBusy === 'batch' ? '正在逐人生成 PDF…' : '重新生成全部 PDF' }}</AppButton></details>
        </section>
        <div v-if="!isHandout && paperInstances.length" class="paper-download-list"><header><strong>学生试卷</strong></header><template v-for="student in draft.students" :key="student.student_id"><article v-for="instance in instancesForStudent(student.student_id)" :key="instance.paper_instance_id"><div><strong>{{ student.student_name || student.student_code || student.student_id }}</strong><span>{{ instance.created_at?.slice(0, 10) || '已保存' }} · {{ instance.question_count }} 题 · {{ instance.pages.length }} 页</span></div><StatusBadge :tone="instance.status === 'frozen' ? 'success' : 'warning'" :label="instance.status === 'frozen' ? '可打印' : '待生成 PDF'" /><AppButton v-if="instance.downloads.frozen_pdf" variant="secondary" :disabled="Boolean(paperBusy)" @click="downloadPaper(instance, 'frozen_pdf')">下载 PDF 试卷</AppButton><AppButton v-if="instance.downloads.review_docx" variant="secondary" :disabled="Boolean(paperBusy)" @click="downloadPaper(instance, 'review_docx')">下载 DOCX</AppButton><p v-if="instance.formula_fallbacks?.length" class="formula-note">{{ instance.formula_fallbacks.length }} 处公式已保留原式或题图，打印前请预览核对。</p></article></template></div>
        <FeedbackBanner v-if="actionMessage" role="status" tone="info" :description="actionMessage" />
      </section>
      <section v-if="!isHandout && hasPrintablePapers" v-show="viewStep === 'scan'" class="personalized-scan"><TrainingScanBatchPanel ref="returnPanel" :instances="paperInstances" :initial-focus="initialFocus" @focus-consumed="emit('focusConsumed')" @progress-change="scanProgress = $event" @open-draft="openNextDraft" /></section>
    </template>
    <FeedbackBanner v-else-if="actionMessage" role="status" tone="info" :description="actionMessage" />
    <QuestionPreviewDialog :question-id="previewQuestionId" :title="previewTitle" @close="closePreview" />
  </section>
</template>

<style scoped>
.personalized-match.is-entrance{background:var(--color-entrance-surface)}
.personalized-match.is-exam-preferred{border-color:var(--color-accent)}
.personalized-draft{min-width:0;background:var(--color-bg-surface);border:1px solid var(--color-border-default);border-radius:var(--radius-panel);padding:var(--space-5)}
.personalized-draft.is-external-setup{border:0;padding:0;background:transparent}
.personalized-draft h3,.personalized-draft p{margin:0}
.personalized-draft-toolbar{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-3);margin-bottom:var(--space-4);font-size:var(--font-size-dense)}
.personalized-draft-toolbar>button:first-of-type{margin-left:auto}
.draft-data-notes{font-size:var(--font-size-dense);color:var(--color-text-secondary)}
.personalized-draft-toolbar .draft-data-notes{max-width:100%}
.personalized-edit-reason{display:grid;grid-template-columns:80px minmax(0,1fr);gap:var(--space-3);align-items:center;margin:var(--space-3) 0;font-size:var(--font-size-dense)}
.personalized-workbench{display:grid;grid-template-columns:200px minmax(0,1fr);align-items:start;gap:var(--space-5)}
.personalized-student-list{position:sticky;top:calc(var(--training-page-header-height, 0px) + var(--space-4));min-width:0;border:1px solid var(--color-border-default);border-radius:var(--radius-control);overflow:hidden}
.personalized-student-list header{display:flex;justify-content:space-between;gap:var(--space-2);padding:var(--space-3);background:var(--color-bg-subtle);font-size:var(--font-size-dense)}
.personalized-student-list header span{color:var(--color-text-muted)}
.personalized-student-list button{display:grid;gap:var(--space-1);width:100%;padding:var(--space-3);border:0;border-top:1px solid var(--color-border-subtle);background:var(--color-bg-surface);text-align:left;color:var(--color-text-primary);font:inherit;font-size:var(--font-size-dense);cursor:pointer}
.personalized-student-list button.is-selected{box-shadow:inset 3px 0 var(--color-accent);background:var(--color-accent-subtle)}
.personalized-student-list small,.personalized-student-list button>span{font-size:var(--font-size-caption);color:var(--color-text-secondary)}
.personalized-student{min-width:0}
.personalized-student>header{display:flex;justify-content:space-between;align-items:center;gap:var(--space-3);padding-bottom:var(--space-3)}
.personalized-student>header>div{display:flex;flex-wrap:wrap;align-items:baseline;gap:var(--space-3)}
.personalized-student>header span{font-size:var(--font-size-dense);color:var(--color-text-secondary)}
.personalized-shared-note{font-size:var(--font-size-caption);color:var(--color-text-muted);margin-bottom:var(--space-3)!important}
.personalized-action-reason {
  position: sticky;
  inset-block-start: var(--training-page-header-height, 0px);
  z-index: 2;
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  align-items: center;
  gap: var(--space-3);
  padding-block: var(--space-2);
  background: var(--color-bg-surface);
  font-size: var(--font-size-dense);
}
.personalized-action-reason .app-input { min-width: 0; }
.personalized-match-list{list-style:none;padding:0;margin:0}
.personalized-match{padding:var(--space-4) 0;border-top:1px solid var(--color-border-default)}
.personalized-match__head{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-2) var(--space-3);font-size:var(--font-size-dense)}
.personalized-match__head>span:not(.personalized-stage-badge){color:var(--color-text-secondary)}
.personalized-match__difficulty{margin-left:auto;font-size:var(--font-size-caption)}
.personalized-match__head>.key-step-match-tag{padding:1px 6px;border:1px dashed var(--color-warning);border-radius:var(--radius-sm);color:var(--color-warning);font-size:var(--font-size-caption);cursor:help}
.personalized-stage-badge{padding:2px var(--space-2);border-radius:var(--radius-tag);font-size:var(--font-size-caption);background:var(--color-accent-subtle);color:var(--color-accent)}
.personalized-stage-badge.is-prerequisite{background:var(--color-warning-subtle);color:var(--color-warning)}
.personalized-stage-badge.is-transfer{background:var(--color-ai-subtle);color:var(--color-ai)}
.personalized-match__stem{padding:var(--space-3) 0;font:var(--font-size-h3)/1.7 var(--font-family-document);white-space:pre-wrap;overflow-wrap:anywhere;max-height:180px;overflow:auto}
.personalized-item-actions{display:flex;flex-wrap:wrap;gap:var(--space-2);align-items:start}
.personalized-match__evidence{flex:1;min-width:200px;font-size:var(--font-size-caption);color:var(--color-text-secondary);margin-left:auto;padding:var(--space-2) 0}
.personalized-match__evidence summary{color:var(--color-accent);cursor:pointer;text-align:right}
.personalized-match__evidence[open]{flex-basis:100%;border-top:1px solid var(--color-border-subtle);padding-top:var(--space-3);line-height:var(--line-height-relaxed)}
.personalized-match__evidence p{margin:var(--space-2) 0}
.personalized-match__evidence>div{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-2)}
.personalized-composition,.personalized-skill-note{font-size:var(--font-size-caption);color:var(--color-text-muted);margin:var(--space-2) 0}.personalized-section-heading{list-style:none;font-size:var(--font-size-h3);font-weight:var(--font-weight-semibold);padding:var(--space-4) 0 var(--space-2);border-bottom:1px solid var(--color-border-default)}
.personalized-shortages{margin:var(--space-4) 0;padding:var(--space-4);border-radius:var(--radius-control);background:var(--color-warning-subtle);color:var(--color-warning);font-size:var(--font-size-dense)}
.personalized-shortages p{margin-top:var(--space-2);color:var(--color-text-secondary)}
.personalized-shortages details{margin-top:var(--space-3)}.personalized-shortages summary{cursor:pointer}
.personalized-batch-panel{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-3);padding:var(--space-5);border:1px solid var(--color-border-default);border-radius:var(--radius-panel);background:var(--color-bg-surface);box-shadow:var(--shadow-raised)}
.personalized-batch-panel>div:first-child{flex:1 1 300px}
.personalized-batch-panel h3{font-size:var(--font-size-h2);margin-bottom:var(--space-2)}
.personalized-batch-panel p,.personalized-batch-result{font-size:var(--font-size-dense);color:var(--color-text-secondary)}
.personalized-batch-result{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-3);flex-basis:100%;padding-top:var(--space-3);border-top:1px solid var(--color-border-subtle)}
.print-more{flex-basis:100%;font-size:var(--font-size-dense);color:var(--color-text-muted)}.print-more summary{cursor:pointer}.print-more button{margin:var(--space-3) var(--space-3) 0 0}
.paper-download-list{margin-top:var(--space-5);border:1px solid var(--color-border-default);border-radius:var(--radius-panel);overflow:hidden;background:var(--color-bg-surface)}
.paper-download-list>header{display:flex;justify-content:space-between;padding:var(--space-3) var(--space-4);border-bottom:1px solid var(--color-border-default);background:var(--color-bg-subtle);font-size:var(--font-size-dense)}
.paper-download-list header>span{font-size:var(--font-size-caption);color:var(--color-text-muted)}
.paper-download-list article{display:flex;flex-wrap:wrap;align-items:center;gap:var(--space-3);padding:var(--space-3) var(--space-4);border-bottom:1px solid var(--color-border-subtle)}
.paper-download-list article>div{display:flex;flex-wrap:wrap;align-items:baseline;gap:var(--space-3);flex:1 1 260px;font-size:var(--font-size-dense)}
.paper-download-list article>div span{color:var(--color-text-muted);font-size:var(--font-size-caption)}
.formula-note{flex-basis:100%;font-size:var(--font-size-caption);color:var(--color-warning)}
.draft-action-message{font-size:var(--font-size-dense);color:var(--color-text-secondary);margin-top:var(--space-3)!important}
.personalized-settings{padding:var(--space-3);margin-bottom:var(--space-4)}.personalized-settings summary{cursor:pointer}
.personalized-targets{display:flex;flex-wrap:wrap;gap:var(--space-3);margin-bottom:var(--space-3);border:1px solid var(--color-border-default);font-size:var(--font-size-dense)}
@media(max-width:760px){.personalized-workbench{grid-template-columns:minmax(0,1fr)}.personalized-student-list{display:flex;overflow:auto;position:static}.personalized-student-list header{display:none}.personalized-student-list button{flex:0 0 175px;border-right:1px solid var(--color-border-default);border-top:0}.personalized-student-list button.is-selected{box-shadow:inset 0 -3px var(--color-accent)}.personalized-match__head{gap:var(--space-2)}.personalized-match__difficulty{margin-left:0;flex-basis:100%}.personalized-batch-panel{padding:var(--space-4)}.personalized-batch-panel>button{flex:1 1 auto}.personalized-draft-toolbar>button:first-of-type{margin-left:0}.personalized-match__evidence{min-width:150px}}
</style>
