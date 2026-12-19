<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { RouterLink } from 'vue-router'
import ExamReferenceBadge from '../question-bank/ExamReferenceBadge.vue'
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { subscribeTaskUpdates, TERMINAL_JOB_STATUSES } from '../../api/jobs'
import { exportsApi } from '../../api/exports'

import {
  trainingApi,
  trainingTargetLabelForKey,
  type LossStepMatching,
  type PersonalizedPaperInstance,
  type PersonalizedPaperBatch,
  type PersonalizedRecommendationDraft,
  type PersonalizedRecommendationItem,
  type PersonalizedRecommendationStudent,
  type TrainingDiagnosis,
  type TrainingPaperDiagnosis,
  type TrainingDraftKeyStepMatchesResponse,
  type TrainingEvidenceReference,
  type TrainingExamScopeRequest,
  type TrainingQuestionSourceFilters,
  type TrainingStage,
  type TrainingStudentScopeRequest,
} from '../../api/training'
import { isEntranceQuestion, questionBankApi, skillLeafLabel, type QuestionBankListItem } from '../../api/question-bank'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { difficultyLevel, vContentChange } from '../../lib/utils'
import { moveInList } from '../../features/training/list-navigation'
import { moveNavigationFocus } from '../../lib/navigation-focus'
import { formatClassName } from '../../utils/class-label'
import { useJobStore } from '../../stores/jobs'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import type { StepProgressStep } from '../design-system/StepProgress.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import TrainingScanBatchPanel from './TrainingScanBatchPanel.vue'
import QuestionPreviewDialog from './QuestionPreviewDialog.vue'
import type { InitialFocus, ReturnPhase } from '../../features/training/training-return'
import { DEFAULT_RECENT_HANDOUT_DAYS, questionSourceSummary, validPaperQuestionCount } from '../../features/training/paper-selection-session'
import { estimatedTimeLabel } from '../../features/training/training-papers'
import {
  clearPaperDraftSession,
  loadPaperDraftSession,
  savePaperDraftSession,
} from '../../features/training/paper-draft-session'

const props = defineProps<{
  initialDraftId?: string
  initialFocus?: InitialFocus
  initialStep?: 'review' | 'print'
  skipRestore?: boolean
  diagnosis: TrainingDiagnosis | TrainingPaperDiagnosis | null
  scope: TrainingStudentScopeRequest
  examScope: TrainingExamScopeRequest
  purpose?: 'training' | 'handout'
  maxQuestionsPerSkill?: number
  maxWrittenQuestions?: number
  recentActivityCount?: number
  recentHandoutDays?: number
  sourceFilters?: TrainingQuestionSourceFilters
  maxConsolidationQuestions?: number | null
  maxUnmeasuredQuestions?: number | null
  lossStepMatching?: LossStepMatching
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
  discarded: []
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
function canIssuePaper(student: PersonalizedRecommendationStudent): boolean {
  return student.items.length > 0 && student.selection_mode !== 'maintenance_fallback'
}
const eligiblePaperCount = computed(() => draft.value?.students.filter(canIssuePaper).length ?? 0)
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
  if (!draftId || !draft.value?.students.some(student => student.items.some(item => item.estimated_minutes == null))) return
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

const reviewNotesOpen = ref(false)
const batchNotes = computed(() => {
  const current = draft.value
  if (!current) return []
  const studentNotes = new Set(current.students.flatMap(student => student.warnings))
  return current.warnings.filter(note => !studentNotes.has(note))
})
const missingQuestionCount = computed(() => selectedDraftStudent.value?.shortages.reduce(
  (sum, shortage) => sum + Number(shortage.missing_count || 0), 0,
) ?? 0)
const reviewLayout = ref<'directory' | 'continuous'>('directory')
const reviewPurposes = [
  { value: 'all', label: '全部' },
  { value: 'remediation', label: '补弱' },
  { value: 'consolidation', label: '巩固' },
  { value: 'new', label: '新练习' },
] as const
const reviewPurpose = ref<(typeof reviewPurposes)[number]['value']>('all')
const selectedReviewItemId = ref('')
const reviewBody = ref<HTMLElement | null>(null)
const reviewItems = computed(() => {
  const items = selectedDraftStudent.value?.items ?? []
  return reviewPurpose.value === 'all' ? items
    : items.filter(item => (item.practice_purpose ?? 'remediation') === reviewPurpose.value)
})
const reviewPosition = computed(() => {
  const index = reviewItems.value.findIndex(item => item.item_id === selectedReviewItemId.value)
  return reviewItems.value.length ? Math.max(index, 0) : -1
})
const currentReviewItem = computed(() => reviewItems.value[reviewPosition.value] ?? null)
const displayedReviewItems = computed(() => reviewLayout.value === 'continuous' ? reviewItems.value
  : currentReviewItem.value ? [currentReviewItem.value] : [])
const pendingItemEdit = shallowRef<{
  studentId: string
  item: PersonalizedRecommendationItem
  action: 'replace' | 'exclude'
} | null>(null)
const pendingEditReason = ref('')
const pendingEditInput = ref<HTMLInputElement | null>(null)
const directory = ref<HTMLElement | null>(null)
const reviewPositions = new Map<string, { purpose: typeof reviewPurpose.value; item: string; top: number }>()
watch(() => draft.value?.draft_id, () => reviewPositions.clear())
let editTrigger: HTMLElement | null = null

watch([() => draft.value?.draft_id, () => selectedDraftStudent.value?.student_id], ([draftId, id], [previousDraftId, previousId]) => {
  if (previousId && draftId === previousDraftId) {
    reviewPositions.set(previousId, { purpose: reviewPurpose.value, item: selectedReviewItemId.value, top: directory.value?.scrollTop ?? 0 })
  }
  const saved = id ? reviewPositions.get(id) : undefined
  reviewPurpose.value = saved?.purpose ?? 'all'
  selectedReviewItemId.value = saved?.item ?? ''
  pendingItemEdit.value = null
  void nextTick(() => {
    if (directory.value) directory.value.scrollTop = saved?.top ?? 0
    if (currentReviewItem.value) void showReviewItem(currentReviewItem.value)
    else if (reviewBody.value) reviewBody.value.scrollTop = 0
  })
})

async function showReviewItem(item: PersonalizedRecommendationItem): Promise<void> {
  selectedReviewItemId.value = item.item_id
  await nextTick()
  const body = reviewBody.value
  if (!body) return
  if (reviewLayout.value === 'directory') {
    const list = directory.value
    const current = list?.querySelector('[aria-pressed="true"]')
    if (list && current) {
      const viewport = list.getBoundingClientRect()
      const row = current.getBoundingClientRect()
      if (row.top < viewport.top) list.scrollTop += row.top - viewport.top
      else if (row.bottom > viewport.bottom) list.scrollTop += row.bottom - viewport.bottom
    }
    const material = body.querySelector('.personalized-match__material')
    if (material) material.scrollTop = 0
    return
  }
  const match = Array.from(body.querySelectorAll<HTMLElement>('[data-review-item]')).find(row => row.dataset.reviewItem === item.item_id)
  body.scrollTop = match ? body.scrollTop + match.getBoundingClientRect().top - body.getBoundingClientRect().top : 0
}

function moveReview(offset: number): void {
  const item = reviewItems.value[reviewPosition.value + offset]
  if (item) void showReviewItem(item)
}

function setReviewLayout(layout: typeof reviewLayout.value): void {
  reviewLayout.value = layout
  if (currentReviewItem.value) void showReviewItem(currentReviewItem.value)
}

function setReviewPurpose(purpose: typeof reviewPurpose.value): void {
  reviewPurpose.value = purpose
  if (currentReviewItem.value) void showReviewItem(currentReviewItem.value)
}

function requestItemEdit(studentId: string, item: PersonalizedRecommendationItem, action: 'replace' | 'exclude', event: Event): void {
  editTrigger = event.currentTarget instanceof HTMLElement ? event.currentTarget : null
  pendingEditReason.value = editReason.value
  pendingItemEdit.value = { studentId, item, action }
}

function confirmItemEdit(): void {
  const pending = pendingItemEdit.value
  pendingItemEdit.value = null
  if (pending) {
    editReason.value = pendingEditReason.value
    void editItem(pending.studentId, pending.item, pending.action)
  }
}

function restoreItemEditFocus(event: Event): void {
  const target = editTrigger?.isConnected ? editTrigger : reviewBody.value
  if (target) {
    event.preventDefault()
    target.focus({ preventScroll: true })
  }
  editTrigger = null
}

function focusItemEditReason(event: Event): void {
  if (!pendingEditInput.value) return
  event.preventDefault()
  pendingEditInput.value.focus()
}

const questionSources = shallowRef(new Map<number, QuestionBankListItem>())
const questionSourcesIncomplete = ref(false)
const questionSourcesReload = ref(0)
const questionSourceKey = computed(() => {
  if (viewStep.value !== 'review') return ''
  const ids = displayedReviewItems.value.map(item => item.question_id)
  return [...new Set(ids)].sort((left, right) => left - right).join(',')
})
watch([questionSourceKey, questionSourcesReload], async ([key], _, onCleanup) => {
  questionSources.value = new Map()
  questionSourcesIncomplete.value = false
  if (!key) return

  const controller = new AbortController()
  onCleanup(() => controller.abort())
  const ids = key.split(',').map(Number)
  const requests = []
  // The question bank returns at most 100 questions per page.
  for (let start = 0; start < ids.length; start += 100) {
    const questionIds = ids.slice(start, start + 100)
    requests.push(questionBankApi.listQuestions({ questionIds, pageSize: questionIds.length }, controller.signal))
  }
  const results = await Promise.allSettled(requests)
  if (controller.signal.aborted) return

  const sources = new Map<number, QuestionBankListItem>()
  for (const result of results) {
    if (result.status !== 'fulfilled') continue
    for (const question of result.value.items) sources.set(question.id, question)
  }
  questionSources.value = sources
  questionSourcesIncomplete.value = sources.size < ids.length
}, { immediate: true })

const selectedTargetLabels = computed(() => {
  const labels = new Map(targetOptions.value.map((item) => [item.key, item.label]))
  return selectedTargets.value.map((key) => labels.get(key) ?? key)
})
const selectedTargetsAreGoverned = computed(() => selectedTargets.value.every((key) => (
  key.startsWith('kp_') || key.startsWith('ki_') || key.startsWith('sk_')
)))

const supplementLimits = computed(() => ({
  max_unmeasured_questions: props.paperMode === 'shared' ? 0 : props.purpose === 'handout' ? props.maxUnmeasuredQuestions ?? props.questionCount : props.maxUnmeasuredQuestions ?? 0,
  max_consolidation_questions: props.paperMode === 'shared' ? 0 : props.maxConsolidationQuestions ?? (props.purpose === 'handout' ? props.questionCount : 0),
}))
const lossStepMatching = computed(() => props.purpose === 'handout' && props.paperMode !== 'shared'
  ? props.lossStepMatching ?? 'preferred'
  : 'preferred')

const recentHandoutDays = computed(() => props.recentHandoutDays ?? DEFAULT_RECENT_HANDOUT_DAYS)
const canGenerate = computed(() => (
  Boolean(props.diagnosis)
  && !props.disabled
  && state.value !== 'loading'
  && state.value !== 'editing'
  && !discardingDraft.value
  && validPaperQuestionCount(props.purpose ?? 'training', props.questionCount)
  && Number.isInteger(props.maxQuestionsPerSkill ?? 1) && (props.maxQuestionsPerSkill ?? 1) >= (props.purpose === 'handout' ? 1 : 0) && (props.maxQuestionsPerSkill ?? 1) <= props.questionCount
  && Number.isInteger(props.maxWrittenQuestions ?? 2) && (props.maxWrittenQuestions ?? 2) >= 0 && (props.maxWrittenQuestions ?? 2) <= props.questionCount
  && Number.isInteger(props.recentActivityCount ?? 3) && (props.recentActivityCount ?? 3) >= 0
  && Number.isSafeInteger(recentHandoutDays.value) && recentHandoutDays.value >= 0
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
  lossStepMatching: lossStepMatching.value,
  purpose: props.purpose ?? 'training',
  maxQuestionsPerSkill: props.maxQuestionsPerSkill ?? 1,
  maxWrittenQuestions: props.maxWrittenQuestions ?? 2,
  recentActivityCount: props.recentActivityCount ?? 3,
  recentHandoutDays: recentHandoutDays.value,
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
let restoreRequest = 0
watch(() => props.initialDraftId, id => {
  restoreRequest++
  restoreFailed.value = false
  if (restoring) {
    restoring = false
    state.value = 'idle'
  }
  if (id && draft.value && id !== draft.value.draft_id) {
    draft.value = null
    paperInstances.value = []
    paperBatch.value = null
    state.value = 'idle'
  }
})
const restoreFailed = ref(false)
async function restoreDraft(): Promise<void> {
  if (props.skipRestore || restoring || draft.value || state.value !== 'idle') return
  const stored = props.initialDraftId ? { draftId: props.initialDraftId } : loadPaperDraftSession()
  if (!stored) return
  const request = ++restoreRequest
  restoring = true
  restoreFailed.value = false
  state.value = 'loading'
  try {
    const restored = await trainingApi.getPersonalizedDraft(stored.draftId)
    if (!componentActive || request !== restoreRequest) return
    const [instances, batches] = await Promise.all([
      trainingApi.listPaperInstances(stored.draftId),
      trainingApi.listPaperBatches(stored.draftId),
    ])
    if (!componentActive || request !== restoreRequest) return
    draft.value = restored
    paperInstances.value = instances
    paperBatch.value = batches[0] ?? null
    selectedDraftStudentId.value = restored.students[0]?.student_id ?? ''
    state.value = 'ready'
    await Promise.resolve()
    viewStep.value = props.initialStep ?? (instances.some(instance => instance.status === 'frozen') ? 'scan' : 'review')
    actionMessage.value = ''
  } catch {
    if (!componentActive || request !== restoreRequest) return
    state.value = 'idle'
    restoreFailed.value = true
  } finally {
    if (request === restoreRequest) restoring = false
  }
}

const gapReasons = [
  ['missing_criteria', '缺训练判定点'],
  ['beyond_progress', '含未教内容'],
  ['difficulty', '超出难度范围'],
  ['recent', '近期做过原题'],
  ['recent_handout', '近期已导出讲义排除'],
  ['quota', '受解答题或同型上限限制'],
] as const

const visibleGapReasons = computed(() => {
  const gap = selectedDraftStudent.value?.gap_breakdown
  return gapReasons.flatMap(([key, label]) => {
    const count = gap?.[key] ?? 0
    return count > 0 ? [{ key, label, count, unit: key === 'recent_handout' ? '道' : '题' }] : []
  })
})
const stalledTargets = computed(() => selectedDraftStudent.value?.targets
  .filter(target => target.repeated_stall && target.display_name)
  .map(target => skillLeafLabel(target.display_name ?? '')) ?? [])

const uncoveredGroups = computed(() => {
  const groups = new Map<string, string[]>()
  for (const item of selectedDraftStudent.value?.coverage?.uncovered ?? []) {
    const label = item.reason === 'capacity' ? '有合适题，本卷未排入'
      : item.reason === 'no_candidate' ? '当前条件下无合适题' : '其他未覆盖目标'
    const names = groups.get(label) ?? []
    names.push(skillLeafLabel(item.display_name))
    groups.set(label, names)
  }
  return Array.from(groups, ([label, names]) => ({ label, names }))
})
const recentExclusionLabel = computed(() => {
  const count = Number(draft.value?.config.recent_activity_count)
  return count ? `排除最近 ${count} 次已批改${isHandout.value ? '考试' : '考试与训练'}原题` : '不排除近期原题'
})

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
  emit('discarded')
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
    if (props.initialDraftId && (restoring || draft.value?.draft_id === props.initialDraftId)) return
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
    if (!restoreFailed.value) void restoreDraft()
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
  if (item.match_label === '同小节同知识点') return item.match_label
  if (item.practice_purpose === 'new') return '新练习'
  if (item.practice_purpose === 'consolidation') return '巩固练习'
  if (item.practice_role === 'type_practice') return '同题型练习'
  if (item.selection_kind === 'task_matched') return item.match_label || '原小问任务匹配'
  if (item.match_level && item.match_label) return `匹配${item.match_level}级 · ${item.match_label}`
  return item.selection_kind === 'supplement' ? '补充练习' : stageLabel(item.stage)
}

function keyStepTagFor(studentId: string, item: PersonalizedRecommendationItem): string {
  const names = item.estimated_minutes != null
    ? item.step_match_names ?? []
    : (keyStepMatches.value[studentId]?.[String(item.question_id)] ?? []).map(entry => entry.name)
  return [...new Set(names.map(skillLeafLabel).filter(Boolean))].join('、')
}

function difficultySummary(items: PersonalizedRecommendationItem[]): string {
  const levels = items.map(item => difficultyLevel(item.difficulty) ?? 0)
  const basic = levels.filter(level => level >= 1 && level <= 5).length
  const six = levels.filter(level => level === 6).length
  const challenge = levels.filter(level => level >= 7).length
  return [basic && `1–5 级 ${basic} 题`, six && `6 级 ${six} 题`, challenge && `7 级及以上 ${challenge} 题`,
    `最高 ${Math.max(...items.map(item => item.difficulty))} 级`].filter(Boolean).join(' · ')
}

function compositionSummary(items: PersonalizedRecommendationItem[]): string {
  const counts = { remediation: 0, consolidation: 0, new: 0 }
  for (const item of items) counts[item.practice_purpose ?? 'remediation'] += 1
  const parts = [counts.remediation && `补弱 ${counts.remediation} 题`, counts.consolidation && `巩固 ${counts.consolidation} 题`,
    counts.new && `新练习 ${counts.new} 题`].filter(Boolean)
  if (parts.length === 1) return String(parts[0])
  return [`共 ${items.length} 题`, ...parts].join(' · ')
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

function sourceQuestionLabel(number: string): string {
  const question = number.trim()
  return !question || /第|题/.test(question) ? question : `第 ${question} 题`
}

function evidenceRefLabel(evidence: TrainingEvidenceReference): string {
  return [evidence.session_name, sourceQuestionLabel(String(evidence.question_id ?? '')),
    `得 ${evidence.score_awarded}/${evidence.full_score} 分`].filter(Boolean).join(' · ')
}

// 代表错题优先取本次考试，再按失分从高到低选取。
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

function reviewReason(item: PersonalizedRecommendationItem, hasEvidence: boolean, keySteps: string): string {
  if (item.match_label === '同小节同知识点') return '原题型只有一道题，练习共同知识点，作答不计入原题型的掌握度。'
  if (item.practice_purpose === 'new') {
    return item.target.diagnostic_check === true
      ? '用短题确认原卷的失分环节。'
      : '暂无直接作答记录，按适合的难度安排。'
  }
  const target = skillLeafLabel(item.target.display_name ?? '')
  if (target && item.relation?.relation_type === 'prerequisite') return `为「${target}」补先修。`
  if (target && item.relation?.relation_type === 'related') return `用相关题练习「${target}」。`
  const priority = item.target.practice_priority
  if (priority && (item.practice_purpose === 'remediation' || priority.pattern === 'improved')) {
    const focus = keySteps ? `本题练习${keySteps}。`
      : item.practice_role === 'type_practice' ? '按原题型练习，具体失分步骤待确认。' : ''
    return priority.reason + focus
  }
  if (item.practice_role === 'type_practice' && !keySteps) {
    return '按原题型补练，具体失分步骤待确认。'
  }
  if (hasEvidence) return item.evidence_confidence === 'sparse' ? '目前作答证据较少。' : ''
  if (item.selection_kind === 'supplement') return '按本次范围补充练习。'
  return props.diagnosis ? '暂无逐题作答记录。' : '逐题作答依据暂未载入。'
}

const reviewCards = computed(() => {
  const studentId = selectedDraftStudent.value?.student_id
  if (!studentId) return []
  return displayedReviewItems.value.map(item => {
    const refs = aggregateEvidenceRefs(evidenceRefsFor(studentId, item))
    const evidence = representativeEvidence(refs)
    const keySteps = keyStepTagFor(studentId, item)
    return {
      item,
      keySteps,
      reason: reviewReason(item, evidence !== null, keySteps),
      evidence,
      otherEvidence: refs.filter(ref => ref !== evidence),
    }
  })
})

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
      max_questions_per_skill: props.maxQuestionsPerSkill || (props.paperMode === 'shared' ? 1 : undefined),
      max_written_questions: props.maxWrittenQuestions ?? 2,
      recent_activity_count: props.recentActivityCount ?? 3,
      recent_handout_days: recentHandoutDays.value,
      ...props.sourceFilters,
      difficulty_max: difficultyMax.value,
      paper_mode: props.paperMode ?? 'individual',
      remediation_only: props.paperMode !== 'shared',
      loss_step_matching: lossStepMatching.value,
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

const handoutFormat = ref<'pdf' | 'docx'>('docx')
watch(() => draft.value?.draft_id, () => { handoutFormat.value = 'docx' })
const handoutCount = computed(() => {
  const students = draft.value?.students ?? []
  return effectivePaperMode.value === 'shared' ? Number(Boolean(students[0]?.items.length))
    : students.filter(student => student.items.length > 0).length
})
const skipsEmptyHandouts = computed(() => Boolean(draft.value?.config.remediation_only) && effectivePaperMode.value === 'individual')
const handoutBlockedByEmpty = computed(() => !skipsEmptyHandouts.value && (draft.value?.students.some(student => !student.items.length) ?? false))
const printRows = computed(() => (draft.value?.students ?? []).map(student => ({
  student,
  instances: isHandout.value ? [] : instancesForStudent(student.student_id),
  failure: isHandout.value ? undefined : paperBatch.value?.failures.find(item => item.student_id === student.student_id),
})))

function printStatus({ student, instances, failure }: (typeof printRows.value)[number]) {
  if (isHandout.value) {
    if (student.items.length) return { tone: 'success', label: '可导出' } as const
    return { tone: 'warning', label: skipsEmptyHandouts.value ? '无题，导出时跳过' : '无题，需调整' } as const
  }
  if (failure) return { tone: 'warning', label: '生成失败' } as const
  if (instances.some(item => item.status === 'frozen')) return { tone: 'success', label: '可打印' } as const
  return canIssuePaper(student) ? { tone: 'neutral', label: '待生成 PDF' } as const
    : { tone: 'warning', label: '当前不可出卷' } as const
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
  const studentIds = current.students.filter(canIssuePaper).map(student => student.student_id)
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
  const excludeCurrent = action === 'exclude' && studentId === selectedDraftStudent.value?.student_id
    && currentReviewItem.value?.item_id === item.item_id
  const oldPosition = reviewPosition.value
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
    if (excludeCurrent && studentId === selectedDraftStudent.value?.student_id) {
      selectedReviewItemId.value = reviewItems.value[Math.min(oldPosition, reviewItems.value.length - 1)]?.item_id ?? ''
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
      <fieldset v-else-if="targetOptions.length" class="personalized-targets"><legend>已选目标</legend><span v-for="(target, index) in selectedTargetLabels" :key="target">{{ trainingTargetLabelForKey(diagnosis, selectedTargets[index] ?? '') }} · {{ skillLeafLabel(target) }}</span><p v-if="!selectedTargets.length">请在知识结构中选择目标。</p></fieldset>
      <p v-else class="training-empty is-compact app-notice">当前范围暂无可用掌握证据。</p>
      <AppButton variant="primary" data-testid="generate-personalized-draft" :disabled="!canGenerate"
        :loading="state === 'loading'" loading-label="正在生成并核对草稿" @click="generate">生成个性化草稿</AppButton>
    </section></details>
    <p v-if="errorMessage" class="training-feedback is-warning app-notice" role="alert">{{ errorMessage }}</p>
    <StatePanel v-if="initialDraftId && !draft && state === 'loading'" kind="loading" compact title="正在打开草稿与出卷记录" />
    <StatePanel v-if="restoreFailed && !draft && state === 'idle'" kind="error" compact
      title="暂时无法打开草稿，保存记录仍保留" retry-label="重新打开草稿" @retry="restoreDraft" />

    <template v-if="draft">

      <section v-show="viewStep === 'review'" class="draft-review" aria-label="审核题目">
        <header class="personalized-draft-toolbar">
          <strong>{{ effectivePaperMode === 'shared' ? `共同试题 · ${draft.students.length} 人` : `${draft.students.length} 份个人草稿` }}</strong>
          <AppButton variant="ghost" size="small" aria-haspopup="dialog" @click="reviewNotesOpen = true">配题说明</AppButton>
          <div class="app-segmented review-layout-toggle" role="group" aria-label="审核布局">
            <button type="button" :aria-pressed="reviewLayout === 'directory'" @click="setReviewLayout('directory')">目录定位</button>
            <button type="button" :aria-pressed="reviewLayout === 'continuous'" @click="setReviewLayout('continuous')">连续审阅</button>
          </div>
          <template v-if="canDiscardDraft || discardingDraft">
            <AppButton v-if="!confirmDiscard" class="is-danger" variant="ghost" data-testid="discard-paper-draft"
              @click="confirmDiscard = true">放弃草稿</AppButton>
            <template v-else>
              <span>放弃后不再自动恢复，出卷设置保留。</span>
              <AppButton variant="secondary" data-testid="confirm-discard-paper-draft" :loading="discardingDraft"
                loading-label="正在放弃草稿" @click="discardDraft">确认放弃</AppButton>
              <AppButton variant="ghost" :disabled="discardingDraft" @click="confirmDiscard = false">取消</AppButton>
            </template>
          </template>
          <FeedbackBanner v-if="actionMessage" role="status" tone="info" :description="actionMessage" />
          <AppButton variant="primary" :disabled="!eligiblePaperCount || Boolean(paperBusy) || discardingDraft"
            @click="viewStep = 'print'">{{ isHandout ? '去导出讲义' : hasPrintablePapers ? '查看打印试卷' : '审核完成，去出卷' }}</AppButton>
        </header>
        <template v-if="selectedDraftStudent">
          <div class="review-overview">
            <div class="review-summary">
              <strong>{{ effectivePaperMode === 'shared' ? '共同试题' : selectedDraftStudent.student_name || selectedDraftStudent.student_code || selectedDraftStudent.student_id }}</strong>
              <span v-if="effectivePaperMode === 'individual'">{{ compositionSummary(selectedDraftStudent.items) }}</span>
              <span v-else>{{ selectedDraftStudent.items.length }} 题</span>
              <span v-if="estimatedTimeLabel(selectedDraftStudent.estimated_minutes)">{{ estimatedTimeLabel(selectedDraftStudent.estimated_minutes) }}</span>
              <StatusBadge v-if="selectedDraftStudent.selection_mode !== 'mastery_targeted'"
                :tone="selectedDraftStudent.selection_mode === 'maintenance_fallback' ? 'warning' : 'info'"
                :label="selectedDraftStudent.selection_mode === 'maintenance_fallback' ? '保守复习' : '教师固定选题'" />
              <span v-if="selectedDraftStudent.coverage?.uncovered.length" class="review-gap">{{ selectedDraftStudent.coverage.uncovered.length }} 个失分{{ targetLabel }}未覆盖</span>
              <span v-else-if="selectedDraftStudent.coverage?.loss_target_count">已覆盖全部 {{ selectedDraftStudent.coverage.covered_count }} 个失分{{ targetLabel }}</span>
              <span v-if="missingQuestionCount" class="review-gap">距题量上限少 {{ missingQuestionCount }} 题</span>
              <div v-if="selectedDraftStudent.items.length" class="app-segmented review-purpose-filter" role="group" aria-label="题目用途">
                <button v-for="purpose in reviewPurposes" :key="purpose.value" type="button"
                  :aria-pressed="reviewPurpose === purpose.value" @click="setReviewPurpose(purpose.value)">{{ purpose.label }}</button>
              </div>
            </div>
            <div v-if="stalledTargets.length" class="review-stalled-targets">
              <StatusBadge tone="danger" label="反复卡点 · 建议面批" />
              <span>{{ stalledTargets.join('、') }}</span>
            </div>
            <div v-if="visibleGapReasons.length" class="review-gap-reasons" aria-label="配题缺口原因">
              <span v-for="reason in visibleGapReasons" :key="reason.key">{{ reason.label }} {{ reason.count }} {{ reason.unit }}</span>
              <RouterLink v-if="selectedDraftStudent.gap_breakdown?.missing_criteria"
                to="/question-bank?tab=todo" class="review-repair-link">去题库补齐资料</RouterLink>
            </div>
            <div v-if="draft.config.assembly_source || effectivePaperMode === 'shared'" class="review-notices">
              <p v-if="draft.config.assembly_source" class="personalized-shared-note">班级组卷 · 全班：{{ (draft.config.assembly_source as { title?: string }).title }}。换题请返回班级组卷调整后重新生成。</p>
              <p v-else-if="effectivePaperMode === 'shared'" class="personalized-shared-note">换题需调整设置后重新生成。</p>
            </div>
            <FeedbackBanner v-if="questionSourcesIncomplete" tone="warning"
              description="部分题库题面未能载入，草稿中仍可查看已保存的文字。"
              action-label="重试载入" @action="questionSourcesReload++" />
          </div>

          <div class="personalized-workbench" :class="`is-${reviewLayout}`">
            <nav class="personalized-student-list" :aria-label="effectivePaperMode === 'shared' ? '同卷学生列表' : '一人一卷学生列表'">
              <header><strong>{{ effectivePaperMode === 'shared' ? '共同练习学生' : '学生草稿' }}</strong><span>{{ draft.students.length }} 人</span></header>
              <div class="review-scroll" @keydown="moveInList($event, 'button[aria-pressed]')">
                <button class="app-choice-mark" v-for="student in draft.students" :key="student.student_id" type="button"
                  :tabindex="selectedDraftStudent.student_id === student.student_id ? 0 : -1"
                  :aria-pressed="selectedDraftStudent.student_id === student.student_id" @click="selectedDraftStudentId = student.student_id">
                  <strong>{{ student.student_name || student.student_code || student.student_id }}</strong>
                  <small>{{ [formatClassName(student.class_id), student.student_code].filter(Boolean).join(' · ') }}</small>
                  <span>{{ instancesForStudent(student.student_id)[0]?.status === 'frozen' ? '已出卷' : instancesForStudent(student.student_id).length ? '待审核' : `${student.items.length} 题草稿` }}</span>
                </button>
              </div>
            </nav>
            <nav v-if="reviewLayout === 'directory'" class="review-directory" aria-label="题目目录">
              <header><strong>题目目录</strong><span>{{ reviewItems.length }} 题</span></header>
              <ol ref="directory" class="review-scroll" v-content-change="selectedDraftStudent.student_id + ':' + reviewPurpose"
                @keydown="moveInList($event, 'button[aria-pressed]')">
                <template v-for="(item, index) in reviewItems" :key="item.item_id">
                  <li v-if="item.knowledge_section && (index === 0 || reviewItems[index - 1]?.knowledge_section?.title !== item.knowledge_section.title)"
                    class="review-directory__section">{{ skillLeafLabel(item.knowledge_section.title) }}</li>
                  <li>
                    <button class="app-choice-mark" type="button" :aria-pressed="currentReviewItem?.item_id === item.item_id"
                      :tabindex="currentReviewItem?.item_id === item.item_id ? 0 : -1" @click="showReviewItem(item)">
                      <span class="review-directory__number">{{ item.item_order }}</span>
                      <span class="review-directory__label">
                        <strong>{{ skillLeafLabel(item.primary_skill_name || item.matched_name) }}</strong>
                        <small>{{ reviewPurposes.find(purpose => purpose.value === (item.practice_purpose ?? 'remediation'))?.label }} · {{ item.difficulty }} 级<span v-if="item.locked"> · 已锁定</span></small>
                      </span>
                    </button>
                  </li>
                </template>
              </ol>
            </nav>
            <section class="review-reader" aria-label="草稿题面">
              <nav v-if="reviewLayout === 'continuous' && reviewItems.length" class="review-jumps" aria-label="题号跳转" @keydown="moveNavigationFocus($event, 'button')">
                <AppButton v-for="item in reviewItems" :key="item.item_id" variant="secondary" size="small"
                  :aria-label="`跳到第 ${item.item_order} 题`" :aria-pressed="item.item_id === currentReviewItem?.item_id"
                  @click="showReviewItem(item)">{{ item.item_order }}</AppButton>
              </nav>
              <div ref="reviewBody" v-content-change="selectedDraftStudent.student_id + ':' + (reviewLayout === 'directory' ? currentReviewItem?.item_id : reviewPurpose)" class="review-reader__body review-scroll" :tabindex="reviewLayout === 'continuous' ? 0 : -1">
                <StatePanel v-if="!displayedReviewItems.length" kind="empty" compact
                  :title="selectedDraftStudent.items.length ? '该类练习暂无题目。' : '该学生的草稿暂无题目。'">
                  <template v-if="selectedDraftStudent.items.length" #actions>
                    <AppButton variant="secondary" size="small" @click="setReviewPurpose('all')">查看全部题目</AppButton>
                  </template>
                </StatePanel>
                <ol v-else class="personalized-match-list">
                  <template v-for="({ item, keySteps, reason, evidence, otherEvidence }, index) in reviewCards" :key="item.item_id">
                    <li v-if="reviewLayout === 'continuous' && item.knowledge_section && (index === 0 || displayedReviewItems[index - 1]?.knowledge_section?.title !== item.knowledge_section.title)"
                      class="personalized-section-heading">{{ skillLeafLabel(item.knowledge_section.title) }}</li>
                    <li class="personalized-match" :data-review-item="item.item_id"
                      :class="{ 'entrance-question-card': isEntranceQuestion(item.exam_reference) }">
                      <header class="personalized-match__head question-heading">
                          <strong class="question-number">第 {{ item.item_order }} 题</strong>
                          <span v-if="isEntranceQuestion(item.exam_reference)" class="entrance-question-source">中考真题</span>
                          <span class="personalized-stage-badge" :class="`is-${item.stage}`">{{ itemLabel(item) }}</span>
                          <StatusBadge v-if="item.locked" tone="success" label="已锁定" />
                          <span class="question-meta">难度 {{ item.difficulty ?? '待定' }} · {{ item.criterion_point_count }} 个判定点</span>
                          <div class="question-actions">
                            <QuestionAnswerPreview caption="答案" :title="`第 ${item.item_order} 题`"
                              :load-question="signal => questionBankApi.getAnswerPreview(item.question_id, signal)" />
                            <AppButton size="small" aria-haspopup="dialog" variant="preview"
                              @click="openPreview(item.question_id, `第 ${item.item_order} 题预览`)">预览</AppButton>
                            <template v-if="effectivePaperMode !== 'shared'">
                              <AppButton size="small" variant="ghost" :disabled="state === 'editing' || discardingDraft"
                                @click="editItem(selectedDraftStudent.student_id, item, item.locked ? 'unlock' : 'lock')">{{ item.locked ? '解锁' : '锁定' }}</AppButton>
                              <AppButton size="small" variant="ghost" aria-haspopup="dialog" :disabled="item.locked || state === 'editing' || discardingDraft"
                                @click="requestItemEdit(selectedDraftStudent.student_id, item, 'replace', $event)">替换</AppButton>
                              <AppButton size="small" class="is-danger" variant="ghost" aria-haspopup="dialog" :disabled="item.locked || state === 'editing' || discardingDraft"
                                @click="requestItemEdit(selectedDraftStudent.student_id, item, 'exclude', $event)">排除</AppButton>
                            </template>
                          </div>
                      </header>
                      <div class="personalized-match__material question-reading" :tabindex="reviewLayout === 'directory' ? 0 : undefined">
                        <ExamReferenceBadge :assessment="item.exam_reference" />
                        <QuestionContentRenderer class="personalized-match__stem"
                          :blocks="questionSources.get(item.question_id)?.rich_content?.question_blocks"
                          :fallback="questionSources.get(item.question_id)?.question_text || item.question_text"
                          empty-label="草稿中暂无题干，请预览原题。" image-alt="题目配图" fallback-tables />
                        <div class="question-heading question-meta">
                          <span class="personalized-stage-badge">{{ skillLeafLabel(item.primary_skill_name || item.matched_name) }}</span>
                          <span v-if="keySteps" class="key-step-match-tag">对应卡点 · {{ keySteps }}</span>
                          <StatusBadge v-if="item.repeated_stall" tone="danger" label="反复卡点 · 建议面批" />
                          <span v-if="item.mastery_level_label" class="review-water-level">{{ item.mastery_level_label }}</span>
                          <span v-if="estimatedTimeLabel(item.estimated_minutes)">{{ estimatedTimeLabel(item.estimated_minutes) }}</span>
                        </div>
                        <details class="personalized-match__evidence">
                          <summary>推荐理由</summary>
                          <div class="personalized-evidence-body">
                            <p v-if="reason" class="personalized-evidence-lead">{{ reason }}</p>
                            <dl v-if="evidence || item.source_paper" class="personalized-evidence-facts">
                              <div v-if="evidence" class="personalized-evidence-row">
                                <dt>作答依据</dt>
                                <dd class="personalized-evidence-ref">
                                  <span>{{ evidenceRefLabel(evidence) }}</span>
                                  <AppButton v-if="evidence.bank_question_id" size="small" aria-haspopup="dialog" variant="preview"
                                    @click="openPreview(evidence.bank_question_id, '作答原题')">预览原题</AppButton>
                                </dd>
                              </div>
                              <div v-if="item.source_paper" class="personalized-evidence-row">
                                <dt>来源</dt>
                                <dd>{{ item.source_paper }}<span v-if="item.question_number"> · {{ sourceQuestionLabel(item.question_number) }}</span></dd>
                              </div>
                            </dl>
                            <details v-if="otherEvidence.length" class="personalized-evidence-extra">
                              <summary>另 {{ otherEvidence.length }} 道作答记录</summary>
                              <ul class="personalized-evidence-list">
                                <li v-for="ref in otherEvidence" :key="`${ref.session_id}-${ref.question_id}`" class="personalized-evidence-ref">
                                  <span>{{ evidenceRefLabel(ref) }}</span>
                                  <AppButton v-if="ref.bank_question_id" size="small" aria-haspopup="dialog" variant="preview"
                                    @click="openPreview(ref.bank_question_id, '作答原题')">预览原题</AppButton>
                                </li>
                              </ul>
                            </details>
                            <details v-if="item.part_assessment && item.part_assessment.parts.length > 1" class="personalized-evidence-extra">
                              <summary>小问难度</summary>
                              <ul class="personalized-evidence-list">
                                <li v-for="(part, partIndex) in item.part_assessment.parts" :key="part.part_id">
                                  {{ part.label || `第 ${partIndex + 1} 问` }} · {{ part.difficulty ?? '暂无' }}
                                  <strong v-if="part.direct_keys.includes(item.matched_key)">（本次重点）</strong>
                                </li>
                              </ul>
                            </details>
                          </div>
                        </details>
                      </div>
                      <footer v-if="reviewLayout === 'directory'" class="personalized-item-actions">
                        <div class="review-reader__steps">
                          <AppButton size="small" variant="secondary" :disabled="reviewPosition <= 0" @click="moveReview(-1)">上一题</AppButton>
                          <AppButton size="small" variant="secondary" :disabled="reviewPosition >= reviewItems.length - 1" @click="moveReview(1)">下一题</AppButton>
                        </div>
                      </footer>
                    </li>
                  </template>
                </ol>
              </div>
            </section>
          </div>
        </template>
      </section>

      <section v-show="viewStep === 'print'" class="personalized-print" :aria-label="isHandout ? '讲义导出' : '训练卷打印'">
        <div class="print-content">
          <header class="print-heading">
            <h3>{{ isHandout ? '导出名单' : '打印名单' }}</h3>
            <p v-if="isHandout">
              {{ handoutCount }} 份<span v-if="handoutCount > 1"> · 打包为 ZIP</span><span v-if="effectivePaperMode === 'shared'"> · 小组讲义</span>
            </p>
            <p v-else-if="paperBatch">成功 {{ paperBatch.succeeded_count }} / {{ paperBatch.requested_count }} 人</p>
            <p v-else-if="hasPrintablePapers">{{ paperInstances.filter(item => item.status === 'frozen').length }} 份 PDF 试卷已就绪</p>
            <p v-else>{{ eligiblePaperCount }} 份实名{{ effectivePaperMode === 'shared' ? '同题' : '个人' }}训练卷</p>
          </header>

          <div class="print-table-wrap">
            <table class="app-table print-table">
              <thead><tr>
                <th scope="col">{{ isHandout && effectivePaperMode === 'shared' ? '共同练习学生' : '学生' }}</th>
                <th scope="col">班级</th><th scope="col" class="is-num">实际题量</th><th scope="col">状态</th>
              </tr></thead>
              <tbody>
                <template v-for="row in printRows" :key="row.student.student_id">
                  <tr>
                    <th scope="row">{{ row.student.student_name || row.student.student_code || row.student.student_id }}</th>
                    <td>{{ formatClassName(row.student.class_id) }}</td>
                    <td class="is-num">{{ row.student.items.length }} 题</td>
                    <td><StatusBadge v-bind="printStatus(row)" /></td>
                  </tr>
                  <tr v-if="row.failure"><td colspan="4" class="print-row-warning">{{ paperFailureReason(row.failure.error_code) }}</td></tr>
                  <tr v-if="row.instances.length" class="print-row-files">
                    <td colspan="4">
                      <details>
                        <summary :aria-label="`${row.student.student_name || row.student.student_code}的试卷文件（${row.instances.length}）`">试卷文件（{{ row.instances.length }}）</summary>
                        <div v-for="instance in row.instances" :key="instance.paper_instance_id" class="paper-file">
                          <span>第 {{ instance.series_version }} 次出卷 · {{ instance.created_at?.slice(0, 10) || '已保存' }} · {{ instance.question_count }} 题 · {{ instance.pages.length }} 页</span>
                          <StatusBadge :tone="instance.status === 'frozen' ? 'success' : 'warning'" :label="instance.status === 'frozen' ? '可打印' : '待生成 PDF'" />
                          <AppButton v-if="instance.downloads.frozen_pdf" variant="secondary" size="small" :disabled="Boolean(paperBusy)"
                            @click="downloadPaper(instance, 'frozen_pdf')">下载 PDF 试卷</AppButton>
                          <AppButton v-if="instance.downloads.review_docx" variant="secondary" size="small" :disabled="Boolean(paperBusy)"
                            @click="downloadPaper(instance, 'review_docx')">下载 DOCX</AppButton>
                          <p v-if="instance.formula_fallbacks?.length" class="formula-note">{{ instance.formula_fallbacks.length }} 处公式已保留原式或题图，打印前请预览核对。</p>
                        </div>
                      </details>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>

          <template v-if="isHandout">
            <div class="print-format">
              <span>文件格式</span>
              <div class="app-segmented" role="group" aria-label="讲义格式">
                <button type="button" :disabled="handoutActive || Boolean(paperBusy)" :aria-pressed="handoutFormat === 'docx'"
                  @click="handoutFormat = 'docx'">Word · 可编辑</button>
                <button type="button" :disabled="handoutActive || Boolean(paperBusy)" :aria-pressed="handoutFormat === 'pdf'"
                  @click="handoutFormat = 'pdf'">PDF · 直接打印</button>
              </div>
              <p>题目在前，答案和解析在后。</p>
            </div>
            <FeedbackBanner v-if="handoutBlockedByEmpty" tone="warning"
              description="名单里有空讲义，请先返回审核核对题量。" />
            <FeedbackBanner v-else-if="!eligiblePaperCount" tone="warning"
              description="当前暂无可导出的讲义，请返回审核核对。" />
            <p v-if="handoutJob && handoutActive" class="print-state" role="status">正在导出讲义 · {{ Math.round(handoutJob.progress * 100) }}%</p>
            <FeedbackBanner v-else-if="handoutJob?.status === 'failed'" tone="error"
              :description="handoutJob.error || '讲义导出失败，可在任务中心查看原因。'" />
          </template>
          <template v-else>
            <p class="print-state">训练卷生成实名 PDF，可在打印后回收答卷。</p>
            <div v-if="paperBatch" class="print-batch-actions">
              <AppButton v-if="paperBatch.status === 'creating'" variant="secondary" :loading="paperCancelBusy"
                loading-label="正在停止未开始的出卷" @click="cancelPaperBatch">
                停止未开始的出卷
              </AppButton>
              <AppButton v-if="paperBatchNeedsContinuation || paperBatch.failures.length" variant="secondary" :disabled="Boolean(paperBusy)"
                :loading="paperBusy === 'batch-retry'" loading-label="正在处理原批次"
                @click="retryFailedPaperBatch">{{ paperBatchResumeLabel }}</AppButton>
            </div>
            <details v-if="hasPrintablePapers" class="print-more">
              <summary>其他导出与重新出卷</summary>
              <AppButton v-if="paperBatch?.downloads.bundle" variant="secondary" :disabled="Boolean(paperBusy)" @click="downloadBatch('bundle')">下载 DOCX 版 ZIP</AppButton>
              <AppButton variant="secondary" :disabled="Boolean(paperBusy) || !eligiblePaperCount || discardingDraft"
                :loading="paperBusy === 'batch'" loading-label="正在逐人生成 PDF"
                @click="createPaperBatch">重新生成全部 PDF</AppButton>
            </details>
          </template>
          <FeedbackBanner v-if="actionMessage" role="status" tone="info" :description="actionMessage" />
        </div>

        <footer class="print-actions">
          <AppButton variant="ghost" @click="viewStep = 'review'">返回审核题目</AppButton>
          <div>
            <template v-if="isHandout">
              <AppButton :variant="handoutJob?.result.download_url ? 'secondary' : 'primary'"
                :data-testid="handoutFormat === 'pdf' ? 'export-handout' : 'export-handout-docx'"
                :disabled="Boolean(paperBusy) || handoutActive || !eligiblePaperCount || handoutBlockedByEmpty || discardingDraft"
                :loading="paperBusy === 'handout' || handoutActive" loading-label="正在导出讲义"
                @click="exportHandout(handoutFormat)">
                导出 {{ handoutCount }} 份 {{ handoutFormat === 'pdf' ? 'PDF' : 'Word' }}
              </AppButton>
              <AppButton v-if="handoutJob?.result.download_url" variant="primary" :disabled="Boolean(paperBusy)" @click="downloadHandout">
                {{ handoutJob.result.format === 'zip' ? '下载讲义 ZIP' : '下载讲义' }}
              </AppButton>
            </template>
            <template v-else>
              <AppButton v-if="hasPrintablePapers" :variant="paperBatch?.downloads.frozen_bundle ? 'secondary' : 'primary'"
                @click="viewStep = 'scan'">回收答卷并批改</AppButton>
              <AppButton v-if="paperBatch?.downloads.frozen_bundle" variant="primary" :disabled="Boolean(paperBusy)"
                @click="downloadBatch('frozen_bundle')">下载试卷 PDF ZIP</AppButton>
              <AppButton v-else-if="!hasPrintablePapers" variant="primary"
                :disabled="Boolean(paperBusy) || paperBatch?.status === 'creating' || !eligiblePaperCount || discardingDraft"
                :loading="paperBusy === 'batch' || paperBatch?.status === 'creating'" loading-label="正在逐人生成 PDF" @click="createPaperBatch">
                生成 {{ eligiblePaperCount }} 份 PDF 试卷
              </AppButton>
            </template>
          </div>
        </footer>
      </section>
      <section v-if="!isHandout && hasPrintablePapers" v-show="viewStep === 'scan'" class="personalized-scan"><TrainingScanBatchPanel ref="returnPanel" :instances="paperInstances" :initial-focus="initialFocus" @focus-consumed="emit('focusConsumed')" @progress-change="scanProgress = $event" @open-draft="openNextDraft" /></section>
    </template>
    <FeedbackBanner v-else-if="actionMessage" role="status" tone="info" :description="actionMessage" />
    <AppDialog v-if="draft" v-model:open="reviewNotesOpen" title="配题说明">
      <div class="review-notes">
        <section v-if="selectedDraftStudent">
          <h3>{{ selectedDraftStudent.student_name || selectedDraftStudent.student_code || selectedDraftStudent.student_id }} · 本份试卷</h3>
          <dl>
            <template v-if="selectedDraftStudent.items.length">
              <dt>难度分布</dt><dd>{{ difficultySummary(selectedDraftStudent.items) }}</dd>
            </template>
            <template v-if="selectedDraftStudent.coverage">
              <dt>失分{{ targetLabel }}</dt><dd>已覆盖 {{ selectedDraftStudent.coverage.covered_count }} / {{ selectedDraftStudent.coverage.loss_target_count }} 个</dd>
            </template>
            <template v-for="group in uncoveredGroups" :key="group.label">
              <dt>{{ group.label }}</dt><dd>{{ group.names.join('、') }}</dd>
            </template>
            <template v-if="missingQuestionCount">
              <dt>缺题</dt><dd>
                <p v-if="selectedDraftStudent.shortages.length === 1 && selectedDraftStudent.shortages[0]?.stage === 'direct'">本卷已配 {{ selectedDraftStudent.items.length }} 题，距上限少 {{ missingQuestionCount }} 题。</p>
                <template v-else>
                  <p v-for="shortage in selectedDraftStudent.shortages" :key="String(shortage.stage)">{{ stageLabel(shortageStage(shortage)) }}少 {{ Number(shortage.missing_count || 0) }} 题</p>
                </template>
              </dd>
            </template>
          </dl>
        </section>
        <section v-if="selectedDraftStudent?.warnings.length">
          <h3>该生选题记录</h3>
          <ul><li v-for="note in selectedDraftStudent.warnings" :key="note">{{ note }}</li></ul>
        </section>
        <section>
          <h3>整批出卷设置</h3>
          <dl>
            <dt>题量上限</dt><dd>{{ draft.config.question_count != null ? draft.config.question_count + ' 题' : '草稿未记录' }}</dd>
            <template v-if="draft.config.difficulty_max != null"><dt>难度上限</dt><dd>{{ draft.config.difficulty_max }} 级</dd></template>
            <template v-if="draft.config.adaptive_training_quota || draft.config.max_questions_per_skill != null">
              <dt>同一{{ targetLabel }}</dt><dd>{{ draft.config.adaptive_training_quota ? '按个人失分数安排 1–3 道' : '最多 ' + draft.config.max_questions_per_skill + ' 道' }}</dd>
            </template>
            <template v-if="draft.config.max_written_questions != null"><dt>解答题</dt><dd>最多 {{ draft.config.max_written_questions }} 道</dd></template>
            <template v-if="effectivePaperMode === 'individual' && draft.config.max_unmeasured_questions != null"><dt>新练习</dt><dd>{{ draft.config.max_unmeasured_questions ? '最多 ' + draft.config.max_unmeasured_questions + ' 道' : '不安排' }}</dd></template>
            <template v-if="effectivePaperMode === 'individual' && draft.config.max_consolidation_questions != null"><dt>巩固题</dt><dd>{{ draft.config.max_consolidation_questions ? '最多 ' + draft.config.max_consolidation_questions + ' 道' : '不安排' }}</dd></template>
            <template v-if="draft.config.recent_activity_count != null"><dt>近期原题</dt><dd>{{ recentExclusionLabel }}</dd></template>
            <template v-if="typeof draft.config.recent_handout_days === 'number'">
              <dt>近期已导出讲义</dt><dd>{{ draft.config.recent_handout_days ? `排除最近 ${draft.config.recent_handout_days} 天` : '可复用讲义原题' }}</dd>
            </template>
            <template v-if="isHandout && effectivePaperMode === 'individual' && draft.config.loss_step_matching">
              <dt>失分步骤</dt><dd>{{ draft.config.loss_step_matching === 'preferred' ? '优先匹配' : '必须匹配' }}</dd>
            </template>
            <template v-if="draftSourceSummary"><dt>题目来源</dt><dd>{{ draftSourceSummary }}</dd></template>
          </dl>
        </section>
        <section v-if="batchNotes.length">
          <h3>整批数据说明</h3>
          <ul><li v-for="note in batchNotes" :key="note">{{ note }}</li></ul>
        </section>
      </div>
    </AppDialog>
    <AppDialog :open="pendingItemEdit !== null"
      :title="pendingItemEdit ? `${pendingItemEdit.action === 'replace' ? '替换' : '排除'}第 ${pendingItemEdit.item.item_order} 题` : '调整题目'"
      @update:open="open => { if (!open) pendingItemEdit = null }" @open-auto-focus="focusItemEditReason" @close-auto-focus="restoreItemEditFocus">
      <label class="review-reason-field">
        <span>调整原因</span>
        <input ref="pendingEditInput" v-model.trim="pendingEditReason" class="app-input" :placeholder="fallbackEditReason" maxlength="500">
      </label>
      <template #footer>
        <AppButton variant="secondary" @click="pendingItemEdit = null">取消</AppButton>
        <AppButton variant="primary" @click="confirmItemEdit">{{ pendingItemEdit?.action === 'exclude' ? '确认排除' : '确认替换' }}</AppButton>
      </template>
    </AppDialog>
    <QuestionPreviewDialog :question-id="previewQuestionId" :title="previewTitle" @close="closePreview" />
  </section>
</template>

<style scoped>
.personalized-draft{min-width:0;background:var(--color-bg-surface);border:1px solid var(--color-border-default);border-radius:var(--radius-panel);padding:var(--space-5)}
.personalized-draft.is-external-setup{border:0;padding:0;background:transparent}
.personalized-draft h3,.personalized-draft p{margin:0}
.draft-review {
  display: flex;
  flex-direction: column;
  min-height: 430px;
  height: var(--draft-panel-height, auto);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-panel);
  background: var(--color-bg-surface);
  overflow: hidden;
}
.personalized-draft-toolbar, .review-summary {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2) var(--space-3);
  padding: var(--space-2) var(--space-4);
  font-size: var(--font-size-dense);
}
.personalized-draft-toolbar { border-bottom: 1px solid var(--color-border-subtle); }
.review-layout-toggle, .review-purpose-filter { margin-inline-start: auto; }
.review-summary > span { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.review-overview { flex: none; border-bottom: 1px solid var(--color-border-subtle); }
.review-overview > .feedback-banner { margin: 0 var(--space-4) var(--space-2); }
.review-notices:not(:empty) {
  display: flex;
  gap: var(--space-2) var(--space-4);
  align-items: start;
  flex-wrap: wrap;
  padding: 0 var(--space-4) var(--space-2);
  max-height: 120px;
  overflow: auto;
}
.personalized-shared-note { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.review-summary > .review-gap { color: var(--color-warning); }
.review-gap-reasons, .review-stalled-targets {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-1) var(--space-3);
  padding: 0 var(--space-4) var(--space-2);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}
.review-repair-link { color: var(--color-accent); text-decoration: underline; }
.review-water-level { padding: 1px var(--space-2); border: 1px solid var(--color-border-subtle); border-radius: var(--radius-sm); }
.review-notes { display: grid; gap: var(--space-4); }
.review-notes h3 { margin: 0 0 var(--space-2); font-size: var(--font-size-dense); }
.review-notes dl { display: grid; grid-template-columns: max-content minmax(0, 1fr); gap: var(--space-1) var(--space-3); margin: 0; }
.review-notes dt { color: var(--color-text-secondary); }
.review-notes dd { margin: 0; }
.review-notes ul { margin: var(--space-1) 0 0; padding-left: var(--space-4); list-style: disc; }
.review-notes li + li { margin-top: var(--space-1); }
.personalized-edit-reason { display: grid; grid-template-columns: 80px minmax(0,1fr); gap: var(--space-3); align-items: center; margin: var(--space-3) 0; font-size: var(--font-size-dense); }
.review-reason-field { display: grid; gap: var(--space-2); }
.review-reason-field input { width: 100%; min-width: 0; }
.personalized-workbench {
  display: grid;
  grid-template-columns: clamp(150px, 13vw, 190px) clamp(198px, 18vw, 254px) minmax(0, 1fr);
  flex: 1;
  min-height: 0;
}
.personalized-workbench.is-continuous { grid-template-columns: clamp(150px, 13vw, 190px) minmax(0, 1fr); }
.personalized-student-list, .review-directory, .review-reader { display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.review-directory, .review-reader { border-left: 1px solid var(--color-border-subtle); }
.personalized-student-list header, .review-directory header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-3);
  border-bottom: 1px solid var(--color-border-subtle);
  font-size: var(--font-size-dense);
}
.personalized-student-list header span, .review-directory header span { color: var(--color-text-secondary); }
.review-scroll { flex: 1; min-height: 0; overflow: auto; overscroll-behavior: contain; }
.review-directory ol { list-style: none; margin: 0; padding: 0; }
.personalized-student-list button, .review-directory button {
  display: grid;
  width: 100%;
  gap: var(--space-1);
  padding: var(--space-2) var(--space-3);
  border: 0;
  border-bottom: 1px solid var(--color-border-subtle);
  background: var(--color-bg-surface);
  text-align: left;
  color: var(--color-text-primary);
  font: inherit;
  font-size: var(--font-size-dense);
  cursor: pointer;
  overflow-wrap: anywhere;
}
.personalized-student-list button:hover, .review-directory button:hover { background: var(--color-bg-subtle); }
.personalized-student-list button[aria-pressed="true"], .review-directory button[aria-pressed="true"] {
  color: var(--color-accent-hover);
  background: var(--color-bg-selected);
}
.personalized-student-list button:focus-visible, .review-directory button:focus-visible, .review-reader__body:focus-visible,
.personalized-match__material:focus-visible { outline-offset: -2px; }
.personalized-student-list small, .personalized-student-list button > span, .review-directory small,
.review-directory__number, .review-directory__section { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.review-directory__section {
  padding: var(--space-2) var(--space-3);
  background: var(--color-bg-subtle);
  overflow-wrap: anywhere;
}
.review-directory button { grid-template-columns: 2ch minmax(0, 1fr); align-items: baseline; gap: var(--space-2); }
.review-directory__number { text-align: right; font-variant-numeric: tabular-nums; }
.review-directory__label { display: grid; min-width: 0; }
.review-jumps { display: flex; flex: none; gap: var(--space-1); padding: var(--space-2) var(--space-3); overflow-x: auto; border-bottom: 1px solid var(--color-border-subtle); }
.review-jumps > button[aria-pressed="true"] { color: var(--color-accent-active); background: var(--color-bg-selected); border-color: var(--color-accent); }
.review-reader__body > .state-panel { margin: var(--space-4); }
.personalized-match-list { list-style: none; padding: 0; margin: 0; }
.is-directory .review-reader__body { overflow: hidden; }
.is-directory .personalized-match-list, .is-directory .personalized-match { display: flex; flex-direction: column; height: 100%; min-height: 0; }
.is-directory .personalized-match__material { flex: 1; min-height: 0; overflow: auto; }
.is-continuous .personalized-match { border-bottom: 1px solid var(--color-border-subtle); }
.personalized-match__material { padding: 0 var(--space-4) var(--space-3); min-width: 0; }
.personalized-match__head { flex: none; padding: var(--space-3) var(--space-4) var(--space-1); }
.is-continuous .personalized-match__head .question-number { color: var(--color-accent); }
.key-step-match-tag {
  min-width: 0;
  padding: 2px var(--space-2);
  border-radius: var(--radius-tag);
  background: var(--color-warning-subtle);
  color: var(--color-warning);
  font-weight: var(--font-weight-medium);
  overflow-wrap: anywhere;
}
.personalized-stage-badge { padding: 2px var(--space-2); border-radius: var(--radius-tag); font-size: var(--font-size-caption); background: var(--color-accent-subtle); color: var(--color-accent); }
.personalized-stage-badge.is-prerequisite { background: var(--color-warning-subtle); color: var(--color-warning); }
.personalized-stage-badge.is-transfer { background: var(--color-ai-subtle); color: var(--color-ai); }
.personalized-match__stem { padding: var(--space-2) 0; }
.personalized-item-actions {
  display: flex;
  flex: none;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  padding: var(--space-2) var(--space-4);
  background: var(--color-bg-surface);
}
.is-directory .personalized-item-actions { border-top: 1px solid var(--color-border-subtle); }
.review-reader__steps { display: flex; gap: var(--space-2); margin-inline-start: auto; }
.personalized-match__evidence {
  margin-top: var(--space-2);
  font-size: var(--font-size-dense);
  border-top: 1px solid var(--color-border-subtle);
}
.personalized-match__evidence summary {
  width: fit-content;
  margin-inline-start: auto;
  padding-block: var(--space-2);
  color: var(--color-accent);
  cursor: pointer;
  font-weight: var(--font-weight-semibold);
}
.personalized-evidence-body {
  display: grid;
  gap: var(--space-2);
  padding: var(--space-3) var(--space-4);
  border-inline-start: 2px solid var(--color-accent);
  border-radius: var(--radius-control);
  background: var(--color-accent-subtle);
  color: var(--color-text-primary);
  line-height: var(--line-height-body);
  overflow-wrap: anywhere;
}
.personalized-evidence-lead { font-size: var(--font-size-body); font-weight: var(--font-weight-semibold); }
.personalized-evidence-facts { display: grid; gap: var(--space-2); margin: 0; }
.personalized-evidence-row {
  display: grid;
  grid-template-columns: 4em minmax(0, 1fr);
  align-items: baseline;
  gap: var(--space-2);
}
.personalized-evidence-row dt { color: var(--color-accent-active); font-weight: var(--font-weight-semibold); }
.personalized-evidence-row dd { margin: 0; }
.personalized-evidence-ref { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-1) var(--space-2); }
.personalized-evidence-extra summary { padding-block: var(--space-1); }
.personalized-evidence-list { display: grid; gap: var(--space-1); margin: 0; padding-inline-start: var(--space-4); }
.personalized-draft .personalized-skill-note { margin-top: var(--space-2); color: var(--color-text-secondary); font-weight: var(--font-weight-semibold); font-size: var(--font-size-caption); }
.personalized-section-heading {
  padding: var(--space-2) var(--space-4);
  background: var(--color-bg-subtle);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
}
.personalized-print {
  width: min(100%, 940px);
  margin-inline: auto;
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-panel);
  background: var(--color-bg-surface);
}
.print-content { display: grid; gap: var(--space-3); padding: var(--space-4) var(--space-5); }
.print-heading, .print-format, .print-actions, .print-actions > div, .paper-file, .print-batch-actions { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2) var(--space-3); }
.print-heading h3 { font-size: var(--font-size-h2); }
.print-heading p, .print-format p, .print-state, .paper-file span { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.print-table-wrap { min-width: 0; overflow: auto; }
.print-table th, .print-table td { overflow-wrap: anywhere; }
.print-table thead { position: sticky; top: 0; z-index: 1; background: var(--color-bg-subtle); }
@media (min-width: 1120px) {
  .personalized-print { display: flex; flex-direction: column; max-height: var(--draft-panel-height); }
  .print-content { display: flex; flex-direction: column; min-height: 0; overflow: auto; }
  .print-content > :not(.print-table-wrap), .print-actions { flex: none; }
  .print-table-wrap { min-height: 110px; }
}
.print-format { border-block-end: 1px solid var(--color-border-subtle); padding-block: var(--space-2); }
.print-actions { justify-content: space-between; border-top: 1px solid var(--color-border-subtle); padding: var(--space-2) var(--space-5); }
.print-row-warning, .formula-note { color: var(--color-warning); font-size: var(--font-size-caption); }
.formula-note { flex-basis: 100%; }
.print-row-files details, .print-more { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.print-row-files summary, .print-more summary { cursor: pointer; }
.paper-file { padding-block-start: var(--space-2); }
.print-more button { margin: var(--space-2) var(--space-2) 0 0; }
.personalized-settings{padding:var(--space-3);margin-bottom:var(--space-4)}.personalized-settings summary{cursor:pointer}
.personalized-targets{display:flex;flex-wrap:wrap;gap:var(--space-3);margin-bottom:var(--space-3);border:1px solid var(--color-border-default);font-size:var(--font-size-dense)}
@media (max-width: 900px) {
  .draft-review { height: auto; }
  .personalized-workbench, .personalized-workbench.is-continuous { grid-template-columns: minmax(0, 1fr); }
  .personalized-student-list .review-scroll { display: flex; }
  .personalized-student-list button { min-width: 145px; }
  .review-directory, .review-reader { border-left: 0; border-top: 1px solid var(--color-border-subtle); }
  .review-directory .review-scroll { max-height: 210px; }
  .is-directory .personalized-match-list, .is-directory .personalized-match { height: auto; }
}
</style>
