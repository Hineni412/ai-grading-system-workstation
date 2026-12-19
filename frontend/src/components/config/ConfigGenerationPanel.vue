<script setup lang="ts">
import { preferredScrollBehavior } from '../../lib/utils'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, onMounted, ref, shallowRef, watch } from 'vue'
import { createReusableTemplate } from '@vueuse/core'

import {
  abandonConfigGenerationRequest,
  createClientRequestToken,
  fetchConfigGenerationJobByToken,
  fetchConfigGenerationPreview,
  fetchConfigGenerationQuestionStates,
  retryConfigGeneration,
  submitConfigGeneration,
  type ConfigGenerationRequest,
} from '../../api/config-workspace'
import { chapterTypeJobSummary, type JobResponse } from '../../api/jobs'
import { ApiError, isAmbiguousWriteError, isAuthoritativeNotFoundError } from '../../api/errors'
import {
  chapterTypeCostNote,
  type CurriculumCatalog,
  type KnowledgeLinkAuthorization,
} from '../../api/question-bank'
import {
  authorizeExamLinks,
  duplicateReanalysisNote,
  confirmExamAnalysis,
  examScoreNote,
  exampleReviewNote,
  originalScoreOption,
  type ExamAnalysisPreview,
  generationConfigSaved,
  publishedGenerationId,
  useConfigWorkspaceStore,
  type ConfigGenerationSummary,
} from '../../stores/config-workspace'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useJobStore } from '../../stores/jobs'
import { useConfigQuestionFocus } from '../../composables/useConfigQuestionFocus'
import { useConfirm } from '../../composables/useConfirm'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import ConfigAnalysisFailureReview from './ConfigAnalysisFailureReview.vue'
import { taskDetail } from '../shell/task-center-format'
import { Check, LoaderCircle, CircleAlert, CircleCheck } from '@lucide/vue'

const props = withDefaults(defineProps<{
  curriculumVolumeId?: string | null
  importLayout?: boolean
  templateNotice?: string
  editorRefreshing?: boolean
  editorLoadError?: boolean
  submitter?: (sessionId: number, request: ConfigGenerationRequest) => Promise<JobResponse>
  retryer?: (
    sessionId: number,
    jobId: number,
    questionIds: string[],
    requestToken: string,
    confirmUncertainRetry?: boolean,
    localOnly?: boolean,
    linkAuthorization?: KnowledgeLinkAuthorization,
    continueUnsent?: boolean,
    reanalyzeDuplicateIds?: string[],
  ) => Promise<JobResponse>
  generationLoader?: (sessionId: number, requestToken: string) => Promise<JobResponse>
  requestAbandoner?: (sessionId: number, requestToken: string) => Promise<void>
  curriculumLoader?: () => Promise<CurriculumCatalog>
}>(), {
  submitter: submitConfigGeneration,
  retryer: retryConfigGeneration,
  generationLoader: fetchConfigGenerationJobByToken,
  requestAbandoner: abandonConfigGenerationRequest,
})
const emit = defineEmits<{
  continue: []
  review: [questionId: string]
  chooseVolume: []
  reviewAsset: []
  reloadEditor: []
}>()

const configStore = useConfigWorkspaceStore()
const jobStore = useJobStore()
const curriculumScope = useCurriculumScopeStore()
const { confirm } = useConfirm()
const submitting = ref(false)
const requestError = ref('')
const selectedFailed = ref<string[]>([])
const openFailureBatch = ref<string | null>(null)
const intakeDetailOpen = ref(false)
const curriculumLoading = computed(() => ['idle', 'loading'].includes(curriculumScope.loadState))
const curriculumError = computed(() => curriculumScope.loadState === 'error'
  ? '教材目录暂时无法读取，请重试。当前不会调用题目分析模型。' : '')
const consoleTeleportTarget = ref<HTMLElement | null>(null)
const intakeTeleportTarget = ref<HTMLElement | null>(null)
const actionSlotTarget = ref<HTMLElement | null>(null)
const submissionUnknown = computed(() => configStore.pendingJobRequestToken !== null)
const workspacePending = computed(() => configStore.hasPendingSubmission)
const generationAvailable = computed(() => configStore.canGenerate)
const analysisVolumeId = computed(() => curriculumScope.volumes.find(
  volume => volume.id === props.curriculumVolumeId,
)?.id ?? null)
const missingVolumeMessage = '请在上方选择并保存「所属教学学期」。'
const missingAssetMessage = '所选题目仍有图片待核对，请先指定图片归属。'
const generationBlockReason = computed(() => {
  if (configStore.hasPendingEditorSave) {
    return props.importLayout ? '请先完成上一项保存。' : '请先回到本场赋分处理评分依据保存。'
  }
  if (workspacePending.value) return '正在核对上一项请求，请稍候。'
  const source = configStore.source
  if (source === null || source.questions.length === 0) return '请先上传并完成试卷拆题。'
  const resolved = new Set(configStore.assetDecisions.map((item) => item.candidate_id))
  const uncertainIds = source.assets === undefined
    ? (source.ambiguous_assets ?? []).map((item) => item.candidate_id)
    : source.assets.filter((item) => item.assignment_state === 'uncertain')
      .map((item) => item.asset_id)
  const unresolved = uncertainIds.filter((item) => !resolved.has(item)).length
  if (unresolved > 0 && !generationAvailable.value) return missingAssetMessage
  if (curriculumLoading.value) return '正在读取教材目录。'
  if (curriculumError.value) return curriculumError.value
  if (analysisVolumeId.value === null) return missingVolumeMessage
  if (!generationAvailable.value) return '拆题结果尚未达到整卷生成条件。'
  return ''
})

function loadCurriculum(): Promise<void> {
  return curriculumScope.initialize(props.curriculumLoader)
}

onMounted(() => {
  consoleTeleportTarget.value = document.querySelector<HTMLElement>('#config-generation-actions-slot')
  intakeTeleportTarget.value = document.querySelector<HTMLElement>('#config-intake-status-slot')
  actionSlotTarget.value = document.querySelector<HTMLElement>('#import-action-slot')
  void loadCurriculum()
})

const job = computed(() => configStore.jobId === null ? null : jobStore.jobs[configStore.jobId] ?? null)
const [DefineAnalysisFees, AnalysisFees] = createReusableTemplate()
const retryAnalysis = ref(true)
const retryLinks = ref(true)
function requestLimits(plan: ExamAnalysisPreview) {
  const attempts = retryLinks.value ? 3 : 1
  return {
    analysis: plan.analysis_request_estimate * (retryAnalysis.value ? 3 : 1),
    links: plan.link_plan.request_limit * attempts,
    catalog: plan.link_plan.classification_request_limit * attempts,
  }
}
const estimateRetry = ref(0)
const estimateError = ref('')
const estimateInput = computed(() => {
  const sessionId = configStore.sessionId
  const volume = analysisVolumeId.value
  if (job.value || sessionId === null || !generationAvailable.value || !volume) return null
  return { sessionId, request: configStore.sourceRequest('batched', true, volume) }
})
const estimate = shallowRef<ExamAnalysisPreview | null>(null)
const limits = computed(() => estimate.value && requestLimits(estimate.value))
watch([estimateInput, estimateRetry], async ([input], _, onCleanup) => {
  estimate.value = null
  estimateError.value = ''
  if (!input) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const plan = await fetchConfigGenerationPreview(input.sessionId, input.request, controller.signal)
    if (!controller.signal.aborted) estimate.value = plan
  } catch (error) {
    if (!controller.signal.aborted) estimateError.value = error instanceof ApiError
      ? error.message : '费用预估暂时无法读取。'
  }
}, { immediate: true, flush: 'sync' })
const reanalysisIds = computed(() => estimateInput.value?.request.decisions
  ?.filter(item => !item.excluded && item.bank_match === 'reanalyze').map(item => item.question_id) ?? [])
const failureSource = computed(() => {
  const source = configStore.source
  const payload = job.value?.payload
  return source && payload?.source_id === source.source_id && payload.source_revision === source.source_revision
    ? source : null
})
const syncError = computed(() => configStore.jobId === null
  ? null : jobStore.syncErrors[configStore.jobId] ?? null)
const progress = computed(() => Math.min(1, Math.max(0, job.value?.progress ?? 0)))
const questionStates = computed(() => {
  const states = new Map(configStore.questionStates.map((item) => [item.question_id, item]))
  return (configStore.source?.questions ?? []).map((question) => states.get(question.question_id) ?? {
    question_id: question.question_id,
    state: 'pending' as const,
    reason: '',
    retryable: false,
  })
})
const passedStateCount = computed(() => questionStates.value.filter(
  (item) => item.state === 'passed' || item.reason === 'question_bank_intake',
).length)
const redStateCount = computed(() => questionStates.value.filter((item) => ['blocked', 'failed'].includes(item.state)).length)
const outcome = computed(() => {
  const result = job.value?.result.outcome
  return result === 'partial' || result === 'complete' || result === 'stale' ? result : ''
})
interface FailedBatch {
  batch_id: string
  question_ids: string[]
  category: string
  error: string
}
interface LocalJsonRepair {
  batch_id: string
  question_ids: string[]
}
const failedBatches = computed<FailedBatch[]>(() => {
  const raw = job.value?.result.failed_batches
  if (!Array.isArray(raw)) return []
  return raw.flatMap((item) => {
    if (typeof item !== 'object' || item === null || Array.isArray(item)) return []
    const value = item as Record<string, unknown>
    if (typeof value.batch_id !== 'string' || !Array.isArray(value.question_ids)) return []
    const ids = value.question_ids.filter((qid): qid is string => typeof qid === 'string' && qid.length > 0)
    return ids.length > 0 ? [{
      batch_id: value.batch_id,
      question_ids: ids,
      category: typeof value.category === 'string' ? value.category : '',
      error: typeof value.error === 'string' ? value.error : '',
    }] : []
  })
})
const uncertainQuestionIds = computed<string[]>(() => {
  const raw = job.value?.result.uncertain_question_ids
  if (!Array.isArray(raw)) return []
  return [...new Set(raw.filter(
    (item): item is string => typeof item === 'string' && item.trim().length > 0,
  ).map((item) => item.trim()))]
})
const notSentIds = computed<string[]>(() => {
  const ids = job.value?.result.not_sent_question_ids
  return Array.isArray(ids) ? ids.filter((id): id is string => typeof id === 'string') : []
})
const firstBatchPending = computed<string[]>(() => {
  const ids = job.value?.result.first_batch_pending_ids
  return Array.isArray(ids) ? ids.filter((id): id is string => typeof id === 'string') : []
})
const uncertainRetryAvailable = computed(() => (
  job.value?.result.uncertain_retry_available === true
  || (
    job.value?.result.uncertain_retry_available !== false
    && uncertainQuestionIds.value.length > 0
    && job.value?.payload.generation_mode !== 'whole_document'
  )
))
const uncertainCount = computed(() => Math.max(
  safeCount(job.value?.result.uncertain_count),
  uncertainQuestionIds.value.length,
))
const localJsonRepairs = computed<LocalJsonRepair[]>(() => {
  const raw = job.value?.result.local_json_repairs
  if (!Array.isArray(raw)) return []
  return raw.flatMap((item) => {
    if (typeof item !== 'object' || item === null || Array.isArray(item)) return []
    const value = item as Record<string, unknown>
    if (typeof value.batch_id !== 'string' || !Array.isArray(value.question_ids)) return []
    const ids = value.question_ids.filter((qid): qid is string => typeof qid === 'string' && qid.length > 0)
    return [{ batch_id: value.batch_id, question_ids: ids }]
  })
})
const localStructureRepairs = computed<LocalJsonRepair[]>(() => {
  const raw = job.value?.result.local_structure_repairs
  if (!Array.isArray(raw)) return []
  return raw.flatMap((item) => {
    if (typeof item !== 'object' || item === null || Array.isArray(item)) return []
    const value = item as Record<string, unknown>
    if (typeof value.batch_id !== 'string' || !Array.isArray(value.question_ids)) return []
    const ids = value.question_ids.filter((qid): qid is string => typeof qid === 'string' && qid.length > 0)
    return [{ batch_id: value.batch_id, question_ids: ids }]
  })
})
const scoreAllocationPending = computed(
  () => job.value?.result.score_allocation_pending === true,
)
const scoreAllocationFailed = computed(
  () => job.value?.result.score_allocation_failed === true,
)
const scoreAllocationError = computed(() => {
  const value = job.value?.result.score_allocation_error
  return typeof value === 'string' ? value : ''
})
const scoreAllocationFailureCategory = computed(() => {
  const value = job.value?.result.score_allocation_failure_category
  return typeof value === 'string' ? value : ''
})
const retryable = computed(() => (
  outcome.value !== 'stale' && (job.value?.result.retryable === true || (
    job.value?.result.retryable !== false
    && failedBatches.value.length > 0
    && job.value?.payload.generation_mode !== 'whole_document'
  ))
))
const questionBankSyncRequested = computed(
  () => job.value?.payload.sync_to_question_bank === true
    || job.value?.result.question_bank_sync_requested === true,
)
const questionBankSyncState = computed(() => {
  const value = job.value?.result.question_bank_sync_state
  return typeof value === 'string' ? value : ''
})
const scoringDraftAvailable = computed(() => job.value?.result.scoring_draft_available === true && !props.importLayout)
const intakeBlocked = computed(() =>
  !scoringDraftAvailable.value && job.value?.result.config_saved !== true && (job.value?.result.exam_intake_complete === false
    || ['partial', 'failed', 'intake_failed'].includes(questionBankSyncState.value)),
)
const noBankRecordsSaved = computed(() => intakeBlocked.value
  && safeCount(job.value?.result.question_bank_imported_count) === 0)
const analysisReusedIds = computed(() => {
  const raw = job.value?.result.analysis_reused_question_ids
  if (!Array.isArray(raw)) return []
  return [...new Set(raw.filter(
    (item): item is string => typeof item === 'string' && /^Q\d+$/.test(item),
  ))]
})
const reusablePreviewCount = computed(() => {
  const excluded = new Set(
    configStore.decisions
      .filter((decision) => decision.excluded)
      .map((decision) => decision.question_id),
  )
  return new Set(configStore.sourceDuplicates
    .filter((item) => item.kind === 'exact_reusable' && !excluded.has(item.question_id))
    .map((item) => item.question_id)).size
})
const intakeSummaryCopy = computed(() => {
  const reused = analysisReusedIds.value.length
  const imported = safeCount(job.value?.result.question_bank_imported_count)
  if (reused === 0 && imported === 0) return ''
  return `已入库 ${imported} 题 · 复用分析 ${reused} 题`
})
const intakeQuestionIds = computed(() => {
  const value = job.value?.result.exam_intake_failed_question_ids
  return Array.isArray(value) ? value.filter((id): id is string => typeof id === 'string' && /^Q\d+$/.test(id)) : []
})
const canResumeIntake = computed(() => terminal.value && (
  (job.value?.result.classification_deferred === true && intakeFailedSourceRefs.value.length > 0)
  || (intakeBlocked.value && failedBatches.value.length === 0 && generatedCount.value > 0
    && generatedCount.value === totalQuestionCount.value && retryable.value)
))
const legacyIntake = computed(() => canResumeIntake.value && !Array.isArray(job.value?.result.intake_question_notes))
const intakeNotes = computed(() => {
  const rows = job.value?.result.intake_question_notes
  if (!Array.isArray(rows)) return []
  return rows.filter((row): row is { question_id: string, kind: string, reason: string } =>
    row && typeof row.question_id === 'string' && typeof row.kind === 'string' && typeof row.reason === 'string')
})
const supplementalNotes = computed(() => intakeNotes.value.filter(row => row.kind === 'supplemental'))
const uncertainLinks = computed(() => intakeNotes.value.filter(row => row.kind === 'uncertain'))
const intakeLinkPlan = computed(() => {
  if (legacyIntake.value) return null
  const value = job.value?.result.intake_link_plan
  return (value && typeof value === 'object') ? value as Record<string, number> : null
})
const intakeFailedSourceRefs = computed(() => {
  const pending = job.value?.result.classification_pending_source_refs
  const value = Array.isArray(pending) && pending.length ? pending : job.value?.result.exam_intake_failed_source_refs
  if (Array.isArray(value)) {
    return value.filter((id): id is string => typeof id === 'string' && /^Q?\d+$/.test(id))
  }
  return intakeQuestionIds.value
})
const intakePendingCount = computed(() => intakeFailedSourceRefs.value.length)
const intakeErrorText = computed(() => typeof job.value?.result.exam_intake_error === 'string'
  ? job.value.result.exam_intake_error : '')
const intakeDetailQuestions = computed(() => {
  const questions = failureSource.value?.questions ?? []
  const ids = intakeFailedSourceRefs.value.map((ref) =>
    questions.find((question) => question.question_id.replace(/^Q/, '') === ref.replace(/^Q/, ''))?.question_id)
  return [...new Set(ids.filter((id): id is string => Boolean(id)))]
})
const intakeQuestionDescriptions = computed(() => {
  if (intakeNotes.value.length) return Object.fromEntries(intakeNotes.value.map(row => [row.question_id, row.reason]))
  if (job.value?.result.exam_intake_category !== 'required_analysis_incomplete') return {}
  const reasons = new Map([...intakeErrorText.value.matchAll(/(?:^|；)第\s*(\d+)\s*题[：:]\s*([^；。]+)/g)]
    .map((match) => [match[1]!, match[2]!.replace('缺attributes', '旧记录标记了分类待办，可先免费核对')]))
  return Object.fromEntries(intakeDetailQuestions.value.flatMap((id) => {
    const reason = reasons.get(id.replace(/^Q/, ''))
    return reason ? [[id, reason]] : []
  }))
})
const questionBankSyncCopy = computed(() => {
  if (!questionBankSyncRequested.value) return ''
  if (props.importLayout) {
    if (['blocked', 'submission_failed'].includes(questionBankSyncState.value)) {
      return '题库任务未启动。请查看本场任务的失败原因后继续。'
    }
    if (!intakeBlocked.value) return ''
    if (noBankRecordsSaved.value) {
      return '题目记录尚未写入题库，因此标签和判定资料也还未写入。接续入库时会沿用本机已保存的分析。'
    }
    return '接续入库时会保留已写入的资料，并补齐缺项。'
  }
  const failedIds = intakeFailedSourceRefs.value
  const intakeError = typeof job.value?.result.exam_intake_error === 'string'
    ? job.value.result.exam_intake_error
    : ''
  if (questionBankSyncState.value === 'ready') {
    const imported = safeCount(job.value?.result.question_bank_imported_count)
    return `题库判定点已完整入库（${imported} 题）。本场分数只写在这场考试的评分依据上，不会写回题库。`
  }
  if (questionBankSyncState.value === 'ready_for_config_link') {
    const imported = safeCount(job.value?.result.question_bank_imported_count)
    const tagged = safeCount(job.value?.result.question_bank_tagged_count)
    return `试卷已先收入题库，共入库 ${imported} 题、已有完整标签 ${tagged} 题；统一赋分修正成功后只补齐评分配置关联，不会重复建卷或重复打标签。`
  }
  if (questionBankSyncState.value === 'partial' || questionBankSyncState.value === 'failed') {
    const imported = safeCount(job.value?.result.question_bank_imported_count)
    const tagged = safeCount(job.value?.result.question_bank_tagged_count)
    const failedText = failedIds.length > 0 ? `未通过题目：${failedIds.join('、')}。` : ''
    return `${intakeError || '题库入库未完整成功，当前不能赋分、标定题框或开始批改。'} ${failedText}当前入库 ${imported} 题、已有完整标签 ${tagged} 题；只可继续处理缺失项。`
  }
  if (questionBankSyncState.value === 'intake_failed') {
    return intakeError || '题目分析结果已保存在本机，但试卷暂时未能写入题库；当前不能赋分。重试时会按同一来源继续入库，不会重新分析已完成题目。'
  }
  if (questionBankSyncState.value === 'queued') {
    return '评分依据已发布，题库入库与 AI 打标签任务已经排队。'
  }
  if (questionBankSyncState.value === 'running') {
    return '正在把分析结果写入题库判定点。'
  }
  if (questionBankSyncState.value === 'submission_failed'
    || questionBankSyncState.value === 'blocked') {
    return '题库任务没有启动；请回到本页查看失败原因后再继续，不能跳过入库直接赋分。'
  }
  if (outcome.value === 'partial' && uncertainQuestionIds.value.length > 0) {
    return '题目分析尚未全部确认；处理结果不确定的题目后才会入库。入库未完整成功前不能赋分。'
  }
  if (outcome.value === 'partial') {
    return '题目分析尚未全部通过；补齐失败题后才会入库。入库未完整成功前不能赋分。'
  }
  return '将先完整写入题库判定点，成功后才为本场考试赋分。'
})
const totalQuestionCount = computed(() => safeCount(job.value?.result.total_questions))
const totalBatchCount = computed(() => safeCount(job.value?.result.total_batch_count))
const generatedCount = computed(() => safeCount(job.value?.result.generated_questions))
const failedCount = computed(() => safeCount(job.value?.result.failed_count))
const taxonomyReviewCount = computed(() => (
  safeCount(job.value?.result.taxonomy_review_count)
))
const includedSourceQuestionCount = computed(() => {
  const source = configStore.source
  if (source === null) return 0
  const excluded = new Set(
    configStore.decisions
      .filter((decision) => decision.excluded)
      .map((decision) => decision.question_id),
  )
  return source.questions.filter((question) => !excluded.has(question.question_id)).length
})
const retainedSummary = computed<ConfigGenerationSummary | null>(() => {
  const stored = configStore.generationSummary
  if (stored === null || totalQuestionCount.value > 0) return null
  const total = includedSourceQuestionCount.value || stored.totalQuestions
  const failed = Math.min(total, stored.failedQuestions)
  return {
    totalQuestions: total,
    succeededQuestions: Math.max(0, total - failed),
    failedQuestions: failed,
  }
})
const active = computed(() => job.value !== null
  && !['succeeded', 'failed', 'cancelled'].includes(job.value.status))
const terminal = computed(() => job.value !== null
  && ['succeeded', 'failed', 'cancelled'].includes(job.value.status))
const waitingForCancel = computed(() => job.value?.cancel_requested === true
  && (job.value.status === 'queued' || job.value.status === 'running'))
const completeSuccess = computed(() => publishedGenerationId(job.value) !== null)
const updatedSelectedQuestions = computed(() => job.value?.payload.mode === 'regenerate_questions'
  || job.value?.payload.resume_regenerate_questions === true)
const publicationPending = computed(() => !completeSuccess.value && outcome.value === 'complete'
  && (job.value?.status === 'failed' || job.value?.status === 'cancelled'))
const publishedConfigPresent = computed(() => configStore.editor?.configured === true)
const sourceDiffersFromPublishedConfig = computed(() => {
  if (!publishedConfigPresent.value || configStore.source === null) return false
  return configStore.editor?.source?.sha256_prefix !== configStore.source.sha256_prefix
})
const safeDetail = computed(() => {
  const current = job.value
  if (current === null || terminal.value) return ''
  if (current.stage === 'question_bank_intake' && current.detail.trim() === 'complete') {
    return '正在核对题库写入结果。'
  }
  if (props.importLayout && current.stage === 'question_analysis'
    && /^正在分析题目：\d+\/\d+。$/.test(current.detail.trim())) {
    return '正在为本卷整理标签和判定资料。'
  }
  if (current.stage === 'classification_completion') return current.detail
  if (current.stage === 'question_bank_links' || current.stage === 'knowledge_link') {
    return '正在补关联与缺项分类'
  }
  return taskDetail(current)
})
const failureDetail = computed(() => {
  const current = job.value
  return current?.error ? taskDetail({ ...current, detail: current.error }) : ''
})
const questionStatusCopy = computed(() => {
  const total = totalQuestionCount.value || includedSourceQuestionCount.value
  const parts = [`分析通过 ${passedStateCount.value}/${total} 题`]
  if (redStateCount.value > 0) parts.push(`${redStateCount.value} 题需处理`)
  const pending = Math.max(0, total - passedStateCount.value - redStateCount.value)
  if (notSentIds.value.length) parts.push(`尚未发送 ${notSentIds.value.length} 题`)
  else if (active.value && pending > 0) parts.push(`${pending} 题待完成`)
  if (intakeBlocked.value && intakePendingCount.value > 0) parts.push(`${intakePendingCount.value} 题入库资料待补齐`)
  return parts.join(' · ')
})

const uncertainLinkPlan = computed(() => {
  const value = job.value?.result.intake_uncertain_link_plan
  return value && typeof value === 'object' ? value as Record<string, number> : null
})

async function completeIntakeMaterials(): Promise<void> {
  const pending = intakeLinkPlan.value
  const unknown = uncertainLinkPlan.value
  const uncertainIds = job.value?.result.intake_uncertain_link_question_ids
  if ((!pending && !unknown) || !canResumeIntake.value || submitting.value || workspacePending.value) return
  if (unknown && (!Array.isArray(uncertainIds) || !uncertainIds.length)) return
  const unknownRefs = uncertainLinks.value.map(row => row.question_id)
  const safeRefs = job.value?.result.intake_link_source_refs
  const pendingRefs = Array.isArray(safeRefs) ? safeRefs : intakeFailedSourceRefs.value.filter(id => !unknownRefs.includes(id))
  const risk = unknown ? `${unknownRefs.join('、')} 上次未收到回答，重发可能重复计费。系统会在额度内分小批，每批最多等待原超时时间的两倍，最长 20 分钟。` : ''
  const scope = pending && pendingRefs.length ? `${pendingRefs.join('、')} 继续补齐资料。` : ''
  const authorization: KnowledgeLinkAuthorization = {
    confirmed: true, completion_version: 1,
    question_count: (pending?.question_count ?? 0) + (unknown?.question_count ?? 0),
    request_limit: (pending?.request_limit ?? 0) + (unknown?.request_limit ?? 0),
    classification_request_limit: (pending?.classification_request_limit ?? 0) + (unknown?.classification_request_limit ?? 0),
    ...(unknown && Array.isArray(uncertainIds) ? { uncertain_question_ids: uncertainIds } : {}),
    ...(unknown && pending ? { include_pending_links: true } : {}),
  }
  let includeUnknown = true
  let retryTimeouts = !unknown
  if (await confirm({ title: '继续补齐入库资料？', confirmLabel: '继续补齐',
    option: pending && unknown ? {
      label: '一并重发上次未收到回答的题', checked: true,
      onChange: (checked) => { includeUnknown = checked },
    } : !unknown ? {
      label: `补关联和查六册词表时，超时后每批最多重试 2 次。含重试上限分别为 ${authorization.request_limit * 3} 和 ${(authorization.classification_request_limit ?? 0) * 3} 次。超时请求也可能计费。`,
      checked: true, onChange: (checked) => { retryTimeouts = checked },
    } : undefined,
    message: `${scope}${risk}补关联最多 ${authorization.request_limit} 次，随后仅为有需要的题自动查六册词表，最多 ${authorization.classification_request_limit} 次，按实际请求计费。` })) {
    const selected = !includeUnknown && pending ? { ...pending, confirmed: true } as KnowledgeLinkAuthorization : authorization
    await retrySelected(true, false, retryTimeouts ? { ...selected, retry_timeouts_twice: true } : selected)
  }
}
const importDetailsVisible = computed(() => {
  if (job.value === null) {
    return publishedConfigPresent.value
      || !!syncError.value || props.editorLoadError || !!requestError.value || submissionUnknown.value
  }
  const status = job.value.status
  const terminalStatuses = ['succeeded', 'failed', 'cancelled'].includes(status)
  return (
    (terminal.value && !!questionBankSyncCopy.value && !intakeBlocked.value && !completeSuccess.value)
    || supplementalNotes.value.length > 0
    || canResumeIntake.value
    || !!chapterTypeSummary.value
    || intakeBlocked.value
    || localJsonRepairs.value.length > 0
    || localStructureRepairs.value.length > 0
    || !!retainedSummary.value
    || (terminal.value && outcome.value === 'complete' && taxonomyReviewCount.value > 0)
    || (terminal.value && outcome.value === 'partial' && uncertainQuestionIds.value.length > 0)
    || (terminalStatuses && outcome.value === 'partial' && failedBatches.value.length > 0)
    || (terminalStatuses && outcome.value === 'partial' && failedBatches.value.length === 0 && scoreAllocationPending.value && !intakeBlocked.value)
    || publicationPending.value
    || (status === 'failed' && !outcome.value)
    || !!syncError.value || props.editorLoadError || !!requestError.value || submissionUnknown.value
  )
})
function scrollToGeneration(): void {
  document.getElementById('config-generation-stage')?.scrollIntoView({ behavior: preferredScrollBehavior(), block: 'start' })
}

function safeCount(value: unknown): number {
  return Number.isSafeInteger(value) && Number(value) >= 0 ? Number(value) : 0
}

function failureCategoryCopy(category: string): string {
  if (category === 'model_transport') return '模型服务或网络请求失败'
  if (category === 'service_config') return '分析服务设置有误（密钥、权限或参数），请检查模型配置'
  if (category === 'model_response_parse') return '模型已返回，但回复无法读取'
  if (category === 'model_output_contract') return '模型已返回，但题目结构不符合约定'
  if (['first_batch_rejected', 'channel_paused', 'not_sent'].includes(category)) return '尚未发送'
  if (category === 'cancelled') return '任务已取消'
  if (category === 'missing_result') return '本批已收到回复，但没有返回本题'
  if (category === 'incomplete_response') return '模型返回不完整，需要核对'
  if (category === 'local_storage') return '本机未能保存模型回执'
  if (category === 'evidence_granularity_insufficient') return props.importLayout
    ? '模型已返回，但判定资料不够具体' : '模型已返回，但评分点粒度不足'
  if (category === 'local_validation') return '模型已返回，但本地业务校验未通过'
  if (category === 'duplicate_content_uncertain') return '题库存在相同题干的带图题，图片内容需人工核对'
  if (category === 'duplicate_analysis_missing') return '题库已有相同题目，但已存分析缺失或无法复用'
  return '模型请求或结果处理失败'
}

function failureSeverity(category: string): 'error' | 'review' | 'pending' {
  if (['first_batch_rejected', 'channel_paused', 'not_sent'].includes(category)) return 'pending'
  if (['duplicate_content_uncertain', 'incomplete_response', 'cancelled'].includes(category)) return 'review'
  return 'error'
}

const failureTones = { error: 'error', review: 'warning', pending: 'neutral' } as const

function failureStageCopy(category: string): string {
  if (failureSeverity(category) === 'pending') return '发送前'
  if (['model_transport', 'service_config', 'model_request'].includes(category)) return '请求模型'
  if (['model_response_parse', 'missing_result', 'incomplete_response'].includes(category)) return '读取模型回复'
  if (category === 'local_storage') return '保存本机回执'
  if (category === 'cancelled') return '任务中止'
  if (['duplicate_content_uncertain', 'duplicate_analysis_missing'].includes(category)) return '核对题库资料'
  return '校验题目分析'
}

function failureQuestionLabel(batch: FailedBatch): string {
  return '第 ' + batch.question_ids.map((id) => id.replace(/^Q(?=\d+$)/, '')).join('、') + ' 题'
}

function statusCopy(value: JobResponse): string {
  if (value.result.outcome === 'stale') return '本场评分依据已更新，原任务已结束'
  if (value.cancel_requested && (value.status === 'queued' || value.status === 'running')) {
    return '已请求取消'
  }
  if (value.status === 'queued') return '等待开始'
  if (value.status === 'running') {
    if (generationConfigSaved(value)) return props.importLayout
      ? '正在整理入库结果' : '评分依据已保存，正在处理样卷题框'
    if (value.stage === 'classification_completion') return '正在查六册词表'
    if (value.stage === 'question_bank_links' || value.stage === 'knowledge_link') return '正在补齐入库资料'
    if (['question_bank_intake', 'question_bank_analysis_adoption'].includes(value.stage)) return '正在保存入库资料'
    if (value.stage === 'question_analysis') return '正在分析题目'
    if (value.progress >= 0.97) return props.importLayout ? '正在整理入库结果' : '正在整理本场评分依据'
    return '正在准备题目分析'
  }
  if (value.status === 'paused') return '生成已暂停'
  if (value.status === 'cancelled') return '已取消'
  if (intakeBlocked.value) return props.importLayout ? '入库未完成' : '入库未完成，尚未赋分'
  if (outcome.value === 'partial' && uncertainQuestionIds.value.length > 0) {
    return '部分题目等待处理'
  }
  if (value.status === 'failed') return '生成失败'
  if (props.importLayout) return outcome.value === 'partial' ? '分析未全部完成' : '题目资料已入库'
  return outcome.value === 'partial' ? '评分标准生成失败' : '评分依据已生成'
}

function continueToEditor(): void {
  if ((completeSuccess.value || scoringDraftAvailable.value) && publishedConfigPresent.value && !props.editorRefreshing && !props.editorLoadError
    && !configStore.hasPendingEditorSave) emit('continue')
}

const { requestQuestionFocus } = useConfigQuestionFocus()

function locateQuestion(questionId: string): void {
  if (props.importLayout) {
    emit('review', questionId)
    return
  }
  requestQuestionFocus(questionId)
}

async function retryRedQuestions(): Promise<void> {
  selectedFailed.value = failedBatches.value
    .filter((batch) => batch.question_ids.some((id) => questionStates.value
      .some((item) => item.question_id === id && ['blocked', 'failed'].includes(item.state))))
    .map((batch) => batch.batch_id)
  await retrySelected()
}

async function abandonMissingRequest(
  sessionId: number,
  requestToken: string,
  confirmedMessage: string,
): Promise<void> {
  try {
    await props.requestAbandoner(sessionId, requestToken)
    configStore.clearGenerationSubmissionPending()
    requestError.value = confirmedMessage
  } catch {
    requestError.value = '原请求可能仍在到达服务器，当前继续锁定。请稍后再次核对。'
  }
}

async function startGeneration(): Promise<void> {
  if (!configStore.canGenerate || submitting.value || active.value || workspacePending.value
    || configStore.sessionId === null) return
  const volumeId = analysisVolumeId.value
  const input = estimateInput.value
  const plan = estimate.value
  const initial = job.value === null
  if (initial && (!input || !plan)) return
  if (volumeId === null) {
    requestError.value = missingVolumeMessage
    return
  }
  if (configStore.hasDirtyEditor && !await confirm({
    title: '开始新一轮完整生成？',
    message: '评分依据还有未保存修改。新一轮完整生成成功后会用新结果替换当前正式版本，未保存修改不会保留。',
    confirmLabel: '继续',
    danger: true,
  })) return
  const context = configStore.captureGenerationContext()
  const sessionId = configStore.sessionId
  const editorContext = configStore.captureEditorContext()
  const requestToken = createClientRequestToken()
  const request: ConfigGenerationRequest = {
    ...(input?.request ?? configStore.sourceRequest('batched', true, volumeId)),
    client_request_token: requestToken,
  }
  submitting.value = true
  try {
    if (initial && plan) {
      if (!props.importLayout) {
        const { analysis, links, catalog } = requestLimits(plan)
        if (!await confirm({
          title: '发送前确认', confirmLabel: '确认发送',
          message: `共 ${plan.link_plan.question_count} 道题，首次分析最多 ${analysis} 次，补关联最多 ${links} 次，查六册词表最多 ${catalog} 次。${exampleReviewNote(plan)}${chapterTypeCostNote(plan)}${examScoreNote}按实际请求计费。`,
          option: originalScoreOption(request),
        })) return
        request.score_allocation_request_limit = request.use_printed_scores ? 1 : 0
      }
      if (input !== estimateInput.value || plan !== estimate.value) return
      request.retry_analysis_transient_errors = retryAnalysis.value
      authorizeExamLinks(request, plan, retryLinks.value)
    } else if (!await confirmExamAnalysis(sessionId, request, '重新生成', !props.importLayout)) return
  } catch (error) {
    requestError.value = error instanceof ApiError && error.code === 'config_source_invalid'
      ? error.message : '费用预估暂时无法读取，尚未提交分析。'
    return
  }
  finally { submitting.value = false }
  if (configStore.captureGenerationContext() !== context || !configStore.isEditorContextCurrent(editorContext)) return
  if (!configStore.markJobSubmissionPending(requestToken, 'generate', 'batched', undefined, editorContext)) return
  submitting.value = true
  requestError.value = ''
  try {
    const next = await props.submitter(sessionId, request)
    jobStore.track(next)
    configStore.attachJob(next.id, context)
  } catch (error) {
    if (isAmbiguousWriteError(error)) {
      requestError.value = '生成请求结果未知，正在核对任务记录…'
      try {
        const reconciled = await props.generationLoader(sessionId, requestToken)
        jobStore.track(reconciled)
        configStore.attachJob(reconciled.id, context)
        requestError.value = ''
      } catch (reconciliationError) {
        if (isAuthoritativeNotFoundError(reconciliationError, 'config_generation_job_not_found')) {
          await abandonMissingRequest(
            sessionId, requestToken, '服务器确认未收到这次请求，可以重新提交。',
          )
        } else {
          requestError.value = '生成请求结果未知，尚未找到可确认的任务。为避免重复生成，请稍后重新核对。'
        }
      }
    } else {
      configStore.clearGenerationSubmissionPending()
      requestError.value = '服务器已拒绝生成请求；当前试卷与核对结果已保留，可以修正后重试。'
    }
  } finally {
    submitting.value = false
  }
}

async function reconcileUnknownSubmission(): Promise<void> {
  const sessionId = configStore.sessionId
  const requestToken = configStore.pendingJobRequestToken
  if (sessionId === null || requestToken === null || submitting.value) return
  const context = configStore.captureGenerationContext()
  submitting.value = true
  requestError.value = '正在核对服务器任务记录…'
  try {
    const reconciled = await props.generationLoader(sessionId, requestToken)
    jobStore.track(reconciled)
    configStore.attachJob(reconciled.id, context, configStore.generationSummary ?? undefined)
    requestError.value = ''
  } catch (error) {
    if (isAuthoritativeNotFoundError(error, 'config_generation_job_not_found')) {
      await abandonMissingRequest(
        sessionId, requestToken, '服务器确认未收到这次请求，可以重新提交。',
      )
    } else {
      requestError.value = '仍未找到可确认的任务。为避免重复生成，当前保持锁定，请稍后再次核对。'
    }
  } finally {
    submitting.value = false
  }
}

async function retrySelected(
  resumeComplete = false,
  confirmUncertainRetry = false,
  linkAuthorization?: KnowledgeLinkAuthorization,
): Promise<void> {
  const current = job.value
  if (current === null || submitting.value || workspacePending.value
    || configStore.sessionId === null) return
  const selectedBatches = failedBatches.value.filter((item) => selectedFailed.value.includes(item.batch_id))
  const ids = resumeComplete
    ? []
    : confirmUncertainRetry
      ? uncertainQuestionIds.value
      : [...new Set(selectedBatches.flatMap((item) => item.question_ids))]
  if (!resumeComplete && ids.length === 0) return
  const redo = selectedBatches.filter(batch => batch.category === 'duplicate_analysis_missing')
    .flatMap(batch => batch.question_ids).filter(id => ids.includes(id))
  const unconfirmed = redo.filter(id => !configStore.decisions.some(item => item.question_id === id && item.bank_match === 'reanalyze'))
  if (unconfirmed.length) {
    requestError.value = `请在 ${unconfirmed.join('、')} 的题卡选择「按本卷材料重新分析这道题」。`
    locateQuestion(unconfirmed[0]!)
    return
  }
  const continueUnsent = !confirmUncertainRetry && firstBatchPending.value.length > 0
    && firstBatchPending.value.every(id => ids.includes(id)) && notSentIds.value.length > 0
  if (confirmUncertainRetry && !await confirm({
    title: '重发没有收到回答的题目？', confirmLabel: '确认重发',
    message: `${ids.join('、')} 上次请求没有可靠返回。这次只重发这些题，最多 ${ids.length} 次，原请求也可能计费。`,
  })) return
  if (!resumeComplete && !confirmUncertainRetry) {
    const oldQuestions = redo.length ? `${redo.join('、')} 的旧分析无法复用，将按本卷材料重新分析。` : ''
    const continuation = continueUnsent
      ? `首批全部通过并保存后，继续首次分析尚未发送的 ${notSentIds.value.length} 题，最多 ${notSentIds.value.length} 次。`
      : ''
    if (!await confirm({ title: '确认处理所选题目？',
      message: `${oldQuestions}${ids.join('、')} 先采用可恢复的本地返回。仍需模型时本次最多 ${ids.length} 次请求，按服务商计费。缺少可对应的原返回时会重新分析所选题。${continuation}`,
      confirmLabel: '确认处理' })) return
  }
  const context = configStore.captureGenerationContext()
  const authoritativeTotal = includedSourceQuestionCount.value
    || safeCount(current.result.total_questions)
  const authoritativeIncomplete = Math.min(
    authoritativeTotal,
    safeCount(current.result.failed_count) + notSentIds.value.length + uncertainCount.value,
  )
  const retainedSummary: ConfigGenerationSummary = {
    totalQuestions: authoritativeTotal,
    succeededQuestions: Math.max(0, authoritativeTotal - authoritativeIncomplete),
    failedQuestions: authoritativeIncomplete,
  }
  const requestToken = createClientRequestToken()
  if (!configStore.markJobSubmissionPending(requestToken, 'retry', null, retainedSummary)) return
  submitting.value = true
  requestError.value = ''
  try {
    const next = await props.retryer(
      configStore.sessionId, current.id, ids, requestToken,
      confirmUncertainRetry, resumeComplete, linkAuthorization, continueUnsent, redo.length ? redo : undefined,
    )
    jobStore.track(next)
    configStore.attachJob(next.id, context, retainedSummary)
  } catch (error) {
    if (isAmbiguousWriteError(error)) {
      requestError.value = '重试请求结果未知，正在核对这一次任务…'
      try {
        const reconciled = await props.generationLoader(configStore.sessionId, requestToken)
        jobStore.track(reconciled)
        configStore.attachJob(reconciled.id, context, retainedSummary)
        requestError.value = ''
      } catch (reconciliationError) {
        if (isAuthoritativeNotFoundError(reconciliationError, 'config_generation_job_not_found')) {
          await abandonMissingRequest(
            configStore.sessionId, requestToken,
            '服务器确认未收到这次请求，可以重新提交。',
          )
        } else {
          requestError.value = '重试请求结果仍无法确认。为避免重复生成，请稍后重新核对。'
        }
      }
    } else {
      configStore.clearGenerationSubmissionPending()
      requestError.value = '重试请求未提交成功，已有成功结果和失败题选择均已保留。'
    }
  } finally {
    submitting.value = false
  }
}

const localRecoveryJob = computed(() => {
  const current = job.value
  if (!current || !terminal.value || current.status === 'cancelled' || !failureSource.value
    || outcome.value === 'stale' || scoringDraftAvailable.value || configStore.hasDirtyEditor
    || (current.payload.local_only === true && !current.payload.link_authorization)) return null
  const savedBatch = failedBatches.value.some(batch => ![
    'local_validation', 'duplicate_analysis_missing', 'duplicate_content_uncertain',
    'not_sent', 'first_batch_rejected',
  ].includes(batch.category))
  const recoverable = savedBatch || canResumeIntake.value || uncertainQuestionIds.value.length > 0
    || publicationPending.value || (scoreAllocationPending.value && failedBatches.value.length === 0)
  return recoverable ? current.id : null
})
let attemptedRecovery: number | null = null
watch([localRecoveryJob, submitting, workspacePending], ([id, busy, pending]) => {
  if (id === null || busy || pending || attemptedRecovery === id) return
  attemptedRecovery = id
  void retrySelected(true)
}, { immediate: true })

const chapterTypeSummary = computed(() => chapterTypeJobSummary(job.value, jobStore.jobs))

watch(job, (current, previous) => {
  if (current?.id === previous?.id) return
  selectedFailed.value = []
  openFailureBatch.value = null
  intakeDetailOpen.value = false
}, { immediate: true })
watch(
  [() => configStore.sessionId, () => job.value?.id, () => job.value?.status, () => job.value?.updated_at],
  async ([sessionId, jobId], _, onCleanup) => {
    if (sessionId === null || jobId === undefined) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    try {
      const states = await fetchConfigGenerationQuestionStates(sessionId, jobId, controller.signal)
      if (!controller.signal.aborted && configStore.sessionId === sessionId && configStore.jobId === jobId) {
        configStore.setQuestionStates(states)
      }
    } catch { /* keep the last durable projection */ }
  },
  { immediate: true },
)
</script>

<template>
  <DefineAnalysisFees>
    <div v-if="estimateInput" class="config-generation__fees">
      <template v-if="estimate && limits">
        <p v-if="estimate.duplicate_reanalysis_question_ids.length">{{ duplicateReanalysisNote(estimate.duplicate_reanalysis_question_ids, retryAnalysis ? 3 : 1) }}</p>
        <p v-if="reanalysisIds.length">按本卷重新分析 {{ reanalysisIds.join('、') }}，其他可复用题沿用已有分析。</p>
        <template v-if="importLayout">
          <p>按实际请求计费，重试也可能计费。首次分析最多 {{ limits.analysis }} 次，补关联最多 {{ limits.links }} 次，查六册词表最多 {{ limits.catalog }} 次。{{ exampleReviewNote(estimate) }}{{ chapterTypeCostNote(estimate) }}</p>
          <label><input v-model="retryAnalysis" type="checkbox"> 首次分析遇到超时或临时服务错误（含 HTTP 520），每批最多重试 2 次</label>
          <label v-if="estimate.link_plan.request_limit"><input v-model="retryLinks" type="checkbox"> 补关联和查六册词表遇到超时，每批最多重试 2 次</label>
        </template>
        <div v-else class="config-generation__plan">
          <div class="config-generation__summary">
            <div class="config-generation__limits" aria-live="polite">
              <strong>请求上限</strong>
              <span>首次分析 <b>{{ limits.analysis }}</b>次</span>
              <span>补关联 <b>{{ limits.links }}</b>次</span>
              <span>查六册词表 <b>{{ limits.catalog }}</b>次</span>
              <span v-if="estimate.example_review_request_limit">范例比对 <b>{{ estimate.example_review_request_limit }}</b>次</span>
              <span v-if="estimate.planned_requests">整理题型预计另加 <b>{{ estimate.planned_requests }}</b> 次</span>
            </div>
            <p>
              共 {{ includedSourceQuestionCount }} 题<template v-if="reusablePreviewCount">，{{ reusablePreviewCount }} 题复用题库分析</template>
              <template v-if="publishedConfigPresent"> · {{ sourceDiffersFromPublishedConfig ? '候选试卷的评分依据' : '新版' }}完整生成后才替换正式版，需重新确认样卷题框和扫描预检。</template>
              <template v-else> · 分析完成后可核对本场赋分。</template>
            </p>
          </div>
          <div class="config-generation__retry">
            <div class="config-generation__options">
              <strong>自动重试</strong>
              <label><input v-model="retryAnalysis" type="checkbox"> 首次分析超时或临时错误</label>
              <label v-if="estimate.link_plan.request_limit"><input v-model="retryLinks" type="checkbox"> 补关联或查表超时</label>
            </div>
            <div class="config-generation__cost">
              <span v-if="retryAnalysis || (estimate.link_plan.request_limit && retryLinks)">每批最多重试 2 次。按实际请求计费，重试也可能计费。</span>
              <span v-else>已关闭自动重试，按实际请求计费。</span>
              <AppHelpTooltip label="计费说明">
                <p>请求上限已包含所选重试。首次分析可在超时或临时服务错误（含 HTTP 520）时重试。补关联和查六册词表仅在超时时重试。</p>
                <p v-if="estimate.example_review_request_limit">{{ exampleReviewNote(estimate) }}</p>
                <p v-if="estimate.planned_requests">{{ chapterTypeCostNote(estimate) }}</p>
              </AppHelpTooltip>
            </div>
          </div>
        </div>
      </template>
      <p v-else-if="estimateError" role="alert">{{ estimateError }} <AppButton variant="secondary" @click="estimateRetry++">重新读取费用预估</AppButton></p>
      <p v-else role="status">正在读取费用预估…</p>
    </div>
  </DefineAnalysisFees>
  <section class="config-generation" :class="{ 'import-generation': importLayout, 'config-generation--has-job': job !== null }" aria-labelledby="config-generation-title">
    <header class="config-generation__header">
      <h2 id="config-generation-title" :class="{ 'sr-only': importLayout || job === null || completeSuccess }">分析并入库</h2>
      <span v-if="importLayout && job !== null && !completeSuccess" class="config-generation__scope">{{ totalQuestionCount || includedSourceQuestionCount }} 题</span>
    </header>

    <div v-if="!importLayout || importDetailsVisible" class="config-generation__body" :class="{ 'import-details-panel': importLayout }">
      <h2 v-if="importLayout" class="import-details-panel__title">分析结果</h2>
    <div v-if="job === null && importLayout" class="config-notice-row config-generation__prep-notices">
      <p v-if="publishedConfigPresent" class="app-notice" role="status">
        {{ sourceDiffersFromPublishedConfig ? '当前上传的是新的候选试卷。' : '当前正式评分依据仍然有效。' }}
        新的判定依据完整成功后才替换正式版，之后继续导入已有成绩。
      </p>
    </div>

    <Teleport v-if="!importLayout" :to="consoleTeleportTarget ?? 'body'" :disabled="job === null || consoleTeleportTarget === null">
      <div
        class="config-generation__console"
        :class="{ 'config-generation__console--setup': job === null }"
        role="group"
        aria-label="分析并入库操作"
      >
        <span v-if="curriculumError" role="alert">
          {{ curriculumError }}
          <AppButton variant="secondary" @click="loadCurriculum">重试读取教材</AppButton>
        </span>
        <span v-if="job === null && generationBlockReason && generationBlockReason !== curriculumError"
          class="config-generation__blocking-reason app-notice" role="status">
          {{ generationBlockReason }}
          <AppButton v-if="generationBlockReason === missingVolumeMessage" size="small"
            @click="emit('chooseVolume')">选择教学学期</AppButton>
          <AppButton v-else-if="generationBlockReason === missingAssetMessage" size="small"
            @click="emit('reviewAsset')">定位待核对图片</AppButton>
        </span>
        <span v-if="job || passedStateCount || redStateCount" class="config-generation__console-count">
          分析通过 {{ passedStateCount }} 题<template v-if="redStateCount"> · {{ redStateCount }} 题需处理</template><template v-if="intakeBlocked && intakePendingCount > 0"> · {{ intakePendingCount }} 题入库资料待补齐</template>
        </span>
        <AnalysisFees v-if="job === null" />
        <AppButton
          v-if="job === null"
          name="开始生成"
          variant="primary"
          :disabled="!estimate || submitting || workspacePending"
          :loading="submitting"
          loading-label="正在提交分析任务"
          @click="startGeneration()"
        >开始分析并入库</AppButton>
        <AppButton
          v-else-if="terminal && redStateCount > 0 && retryable && !canResumeIntake && !scoringDraftAvailable"
          variant="primary"
          class="config-generation__primary"
          :disabled="submitting || workspacePending"
          @click="retryRedQuestions"
        >重试红灯题</AppButton>
      </div>
    </Teleport>

    <p
      v-if="terminal && questionBankSyncCopy && !intakeBlocked && !completeSuccess"
      class="config-generation__retained app-notice"
      role="status"
    >
      {{ questionBankSyncCopy }}
    </p>

    <div v-if="job !== null" class="config-generation__job" :class="{ 'config-generation__job--success': completeSuccess, 'config-generation__job--blocked': intakeBlocked }" aria-live="polite">
      <div class="config-generation__work">
      <template v-if="!importLayout">
      <div v-if="completeSuccess || scoringDraftAvailable" class="config-generation__success" role="status">
        <Check class="config-generation__success-icon" aria-hidden="true" />
        <span class="config-generation__success-copy">
          <template v-if="scoringDraftAvailable">评分步骤已就绪，核对分值后保存。</template><template v-else>评分依据已保存</template><template v-if="intakeSummaryCopy"> · {{ intakeSummaryCopy }}</template>
        </span>
        <AppButton
          name="进入评分标准编辑"
          variant="primary"
          class="config-generation__primary"
          :disabled="!publishedConfigPresent || editorRefreshing || editorLoadError || configStore.hasPendingEditorSave"
          @click="continueToEditor"
        >{{ scoringDraftAvailable ? '编辑本场赋分' : '检查本场赋分' }}</AppButton>
      </div>
      <div v-else class="config-generation__status-line">
        <LoaderCircle v-if="active" class="config-generation__state-icon config-generation__state-icon--running" aria-hidden="true" />
        <CircleAlert v-else class="config-generation__state-icon" aria-hidden="true" />
        <div class="config-generation__status-copy">
          <strong>{{ statusCopy(job) }}</strong>
          <span>{{ questionStatusCopy }}</span>
        </div>
        <span v-if="active" class="config-generation__percentage">{{ Math.round(progress * 100) }}%</span>
        <AppButton
          v-if="canResumeIntake && (intakeLinkPlan || uncertainLinkPlan)" name="补齐入库资料" variant="primary" size="small"
          :disabled="submitting || workspacePending" @click="completeIntakeMaterials()">补齐入库资料</AppButton>
        <AppButton
          v-else-if="canResumeIntake" name="继续入库并赋分" variant="primary" size="small"
          :disabled="submitting || workspacePending" @click="retrySelected(true)">{{ legacyIntake || uncertainLinks.length ? '核对本地记录（免费）' : '继续保存入库资料' }}</AppButton>
        <AppButton class="is-danger"
          v-if="active && !job.cancel_requested"
          name="取消生成"
          variant="ghost"
          size="small"
          :disabled="workspacePending"
          @click="jobStore.cancel(job.id)"
        >取消任务</AppButton>
      </div>
      <progress v-if="active" class="config-generation__progress" :value="progress" max="1" aria-label="分析与入库进度" />
      <p v-if="waitingForCancel" class="config-generation__stage-detail">已收到取消请求，正在等待已发出的请求返回；当前任务尚未取消。</p>
      <p v-else-if="safeDetail" class="config-generation__stage-detail">{{ safeDetail }}</p>
      </template>
      <Teleport :to="intakeTeleportTarget ?? 'body'" :disabled="importLayout || intakeTeleportTarget === null">
      <div v-if="supplementalNotes.length" class="config-generation__retained app-notice" role="status">
        <p>以下题目可稍后在题库补判，不影响导入成绩。</p>
        <p v-for="row in supplementalNotes" :key="row.question_id">第 {{ row.question_id.replace(/^Q/, '') }} 题 · {{ row.reason }}</p>
      </div>
      <p v-if="job.result.classification_running === true" class="app-notice" role="status">
        正在后台补分类，可继续{{ importLayout ? '导入成绩' : '本场赋分' }}。
      </p>
      <p v-else-if="(scoringDraftAvailable || completeSuccess) && intakeFailedSourceRefs.length" class="app-notice" role="status">
        {{ intakeFailedSourceRefs.join('、') }} 的分类记录待核对，不影响{{ importLayout ? '导入成绩' : '赋分和批改' }}。
        <span v-for="row in intakeNotes.filter(note => ['invalid', 'uncertain', 'saved', 'unsent'].includes(note.kind))" :key="row.question_id">
          {{ row.question_id }} · {{ row.reason }}
        </span>
        <AppButton v-if="canResumeIntake && (intakeLinkPlan || uncertainLinkPlan)" name="补齐入库资料"
          variant="secondary" size="small" :disabled="submitting || workspacePending"
          @click="completeIntakeMaterials()">补齐入库资料</AppButton>
        <AppButton v-if="canResumeIntake" name="核对本地记录" variant="secondary" size="small"
          :disabled="submitting || workspacePending" @click="retrySelected(true)">核对本地记录（免费）</AppButton>
      </p>
      <div v-else-if="intakeBlocked" class="config-generation__partial config-generation__intake-alert" role="alert">
        <p v-if="importLayout && generatedCount > 0" class="config-generation__intake-reason">
          分析已通过 {{ generatedCount }} / {{ totalQuestionCount }} 题，结果已保存在本机。下方统计写入题库的题数。
        </p>
        <dl class="config-generation__intake-counts">
          <div><dt>{{ importLayout ? '题库题目记录' : '题目记录' }}</dt><dd>{{ job.result.question_bank_imported_count ?? 0 }} / {{ totalQuestionCount }} 题</dd></div>
          <div><dt>标签已保存</dt><dd :class="{ 'is-incomplete': safeCount(job.result.question_bank_tagged_count) < totalQuestionCount }">{{ job.result.question_bank_tagged_count ?? 0 }} / {{ totalQuestionCount }} 题</dd></div>
          <div><dt>判定资料已保存</dt><dd :class="{ 'is-incomplete': safeCount(job.result.question_bank_evidence_count) < totalQuestionCount }">{{ job.result.question_bank_evidence_count ?? 0 }} / {{ totalQuestionCount }} 题</dd></div>
        </dl>
        <p class="config-generation__intake-reason">
          <template v-if="importLayout && noBankRecordsSaved">本次还没有题目写入题库。</template>
          <template v-else-if="intakeFailedSourceRefs.length > 0"><AppButton v-for="id in intakeFailedSourceRefs" :key="id" type="button" variant="ghost" size="small" @click="locateQuestion(id)">第 {{ id.replace(/^Q/, '') }} 题</AppButton>的入库资料尚未完成。</template>
          <template v-else>仍有题目的入库资料未保存完整。</template>补齐后才能继续{{ importLayout ? '导入成绩' : '本场赋分' }}。
        </p>
        <div v-if="intakeErrorText || questionBankSyncCopy" class="config-generation__intake-details">
          <AppButton variant="disclosure" size="small" class="app-notice-trigger" data-tone="error" :aria-expanded="intakeDetailOpen"
            @click="intakeDetailOpen = !intakeDetailOpen">{{ intakeDetailOpen ? '收起入库原因' : '查看具体原因' }}</AppButton>
          <Transition name="fx-disclosure">
            <div v-if="intakeDetailOpen">
              <ConfigAnalysisFailureReview v-if="intakeDetailQuestions.length" :key="job.id"
                :source="failureSource" :question-ids="intakeDetailQuestions"
                :asset-decisions="configStore.assetDecisions"
                :description="intakeErrorText || questionBankSyncCopy" :question-descriptions="intakeQuestionDescriptions"
                category="保存入库资料" tone="error" />
              <p v-else class="config-generation__intake-detail app-notice app-notice-detail" data-tone="error">{{ intakeErrorText || questionBankSyncCopy }}</p>
            </div>
          </Transition>
        </div>
        <template v-if="canResumeIntake">
          <div v-if="uncertainLinks.length" class="config-generation__resume">
            <span>{{ uncertainLinks.map(row => row.question_id).join('、') }} 的知识关联没有收到可靠回答。</span>
            </div>
          <div class="config-generation__resume">
            <span v-if="intakeLinkPlan || uncertainLinkPlan">复用已保存的分析；缺细项知识点、关键步骤或分类的题按确认上限补齐，会产生费用。</span>
            <span v-else>复用已保存的分析，无需再次调用模型。</span>
          </div>
        </template>
      </div>
      </Teleport>
      <div class="config-notice-row config-generation__notes">
        <details v-if="chapterTypeSummary?.chapters.length" class="config-generation__retained app-notice">
          <summary>{{ chapterTypeSummary.note }}</summary>
          <div v-for="chapter in chapterTypeSummary.chapters" :key="chapter.label">
            <p>{{ chapter.label }}已整理题型 · 新增 {{ chapter.newTypeCount }} 类 · 本次处理 {{ chapter.questionCount }} 题 · 待归类 {{ chapter.unclassifiedCount }} 题</p>
            <p v-for="type in chapter.types" :key="type.name">{{ type.name }} · {{ type.questionCount }} 题</p>
          </div>
        </details>
        <p v-else-if="chapterTypeSummary" class="config-generation__retained app-notice" role="status">{{ chapterTypeSummary.note }}</p>
        <p v-if="completeSuccess && templateNotice && !importLayout" class="app-notice" role="status">{{ templateNotice }}</p>
        <p v-if="localJsonRepairs.length > 0" class="config-generation__retained app-notice" role="status">
          本地程序已修复 {{ localJsonRepairs.length }} 个批次的 JSON（{{ localJsonRepairs.map((item) => item.batch_id).join('、') }}），未产生额外模型请求。
        </p>
        <p v-if="localStructureRepairs.length > 0" class="config-generation__retained app-notice" role="status">
          模型已返回；本地程序已统一 {{ localStructureRepairs.length }} 个批次的题号、小问号或步骤号（{{ localStructureRepairs.map((item) => item.batch_id).join('、') }}），无需重试，也未产生额外模型请求。
        </p>
        <p v-if="retainedSummary" class="config-generation__retained app-notice">
          <strong>上一轮已成功 {{ retainedSummary.succeededQuestions }} 题</strong>
          / 共 {{ retainedSummary.totalQuestions }} 题；
          当前恢复任务：{{ statusCopy(job) }}。
        </p>
        <p v-if="terminal && outcome === 'complete' && taxonomyReviewCount > 0" class="config-generation__retained app-notice" role="status">
          其中 {{ taxonomyReviewCount }} 道题的知识标签需要稍后重试或人工归并；评分依据不受影响，未知词尚未写入正式标签。
        </p>
      </div>
      <div
        v-if="terminal && outcome === 'partial' && uncertainQuestionIds.length > 0"
        class="config-generation__partial config-generation__uncertain"
      >
        <p>
          <strong>已完成 {{ generatedCount }} / {{ totalQuestionCount }} 道题。</strong>
          {{ uncertainQuestionIds.join('、') }} 的请求已发出，本机尚未收到可用的分析结果。
        </p>
        <p>
          这次请求可能已经在模型服务端完成。已有成功题目均保存在本机；确认后只会重新分析
          {{ uncertainQuestionIds.join('、') }}，但极端情况下可能产生一次重复调用费用。
        </p>
        <AppButton
          v-if="uncertainRetryAvailable"
          name="确认重新分析结果不确定题"
          variant="primary"
          :disabled="submitting || workspacePending"
          @click="retrySelected(false, true)"
        >确认重新分析 {{ uncertainQuestionIds.join('、') }}</AppButton>
      </div>

      <div v-if="['succeeded', 'failed', 'cancelled'].includes(job.status) && outcome === 'partial' && failedBatches.length > 0" class="config-generation__partial">
        <p>
          本次共 {{ totalQuestionCount }} 道题
          <template v-if="totalBatchCount">，分为 {{ totalBatchCount }} 个批次</template>；
          <strong :class="{ 'config-generation__confirmed-error': failedCount > 0 }">{{ importLayout ? '分析失败' : '失败' }} {{ failedCount }} 道题</strong>，{{ importLayout ? '分析通过' : '已成功' }} {{ generatedCount }} 道题。
          <template v-if="notSentIds.length">尚未发送 {{ notSentIds.length }} 题（{{ notSentIds.join('、') }}）。</template>
          <template v-if="retryable && !importLayout">已通过的题已保存在本机。补齐剩余题的评分步骤后可核对本场赋分。</template>
          <template v-else-if="retryable && !intakeBlocked">已通过的分析保存在本机。补齐失败题后继续入库。</template>
        </p>
        <component :is="retryable ? 'fieldset' : 'div'" class="config-generation__failure-list">
          <legend v-if="retryable">选择要重试的失败批次</legend>
          <div v-for="batch in failedBatches" :key="batch.batch_id" class="config-generation__failure-batch">
            <div class="config-generation__failure-row">
              <TCheckbox v-if="retryable" :disabled="batch.category === 'first_batch_rejected' && firstBatchPending.length > 0"
                :checked="selectedFailed.includes(batch.batch_id)" :value="batch.batch_id"
                :aria-label="'选择失败批次 ' + batch.batch_id + ' ' + failureQuestionLabel(batch)"
                @change="checked => selectedFailed = checked ? [...selectedFailed, batch.batch_id] : selectedFailed.filter(value => value !== batch.batch_id)">
                <strong>{{ failureQuestionLabel(batch) }}</strong>
              </TCheckbox>
              <strong v-else>{{ failureQuestionLabel(batch) }}</strong>
              <span class="config-generation__failure-category" :data-severity="failureSeverity(batch.category)">
                {{ failureCategoryCopy(batch.category) }}
              </span>
              <AppButton variant="disclosure" size="small" class="app-notice-trigger"
                :data-tone="failureTones[failureSeverity(batch.category)]"
                :aria-expanded="openFailureBatch === batch.batch_id"
                :aria-label="(openFailureBatch === batch.batch_id ? '收起' : '查看详情') + ' ' + failureQuestionLabel(batch)"
                @click="openFailureBatch = openFailureBatch === batch.batch_id ? null : batch.batch_id">
                {{ openFailureBatch === batch.batch_id ? '收起' : '查看详情' }}
              </AppButton>
            </div>
            <Transition name="fx-disclosure">
              <ConfigAnalysisFailureReview v-if="openFailureBatch === batch.batch_id"
                :key="job.id + ':' + batch.batch_id" :source="failureSource" :question-ids="batch.question_ids"
                :asset-decisions="configStore.assetDecisions"
                :description="batch.error" :category="failureStageCopy(batch.category)" :tone="failureTones[failureSeverity(batch.category)]"
                :job-id="failureSeverity(batch.category) === 'pending' ? undefined : job.id"
                :session-id="configStore.sessionId ?? undefined" />
            </Transition>
          </div>
        </component>
        <div class="config-generation__failure-actions">
          <AppButton v-if="retryable" name="重试所选批次" variant="primary" :disabled="submitting || workspacePending || selectedFailed.length === 0" @click="retrySelected()">
            重试所选失败题
          </AppButton>
        </div>
      </div>

      <p v-if="scoringDraftAvailable && scoreAllocationFailed" class="app-notice">{{ scoreAllocationError || '自动配分未能满足本卷约束。' }}请在「本场赋分」核对。</p>
      <div v-if="!scoringDraftAvailable && !importLayout && terminal && outcome === 'partial' && failedBatches.length === 0 && scoreAllocationPending && !intakeBlocked" class="config-generation__partial">
        <p>
          <strong>
            {{ totalQuestionCount || generatedCount }} 道题
            <template v-if="totalBatchCount">、共 {{ totalBatchCount }} 个批次</template>
            的生成结果已经保存在本机。
          </strong>
          <template v-if="scoreAllocationFailed">本地统一配分没有成功；没有发布评分依据。</template>
          <template v-else>尚未完成统一配分。</template>
        </p>
        <p v-if="scoreAllocationError" class="config-generation__error app-notice" role="alert">
          <strong>{{ failureCategoryCopy(scoreAllocationFailureCategory) }}</strong>：
          {{ scoreAllocationError }}
        </p>
        <AppButton name="重新进行统一配分" variant="primary" :disabled="submitting || workspacePending" @click="retrySelected(true)">
          重新进行统一配分
        </AppButton>
      </div>

      <div v-if="publicationPending && !importLayout" class="config-generation__partial">
        <p>分析结果已保存。本场评分依据待发布，可继续完成本地发布。</p>
        <AppButton name="继续发布评分依据" variant="primary" :disabled="submitting || workspacePending" @click="retrySelected(true)">
          继续发布评分依据
        </AppButton>
      </div>
      <p
        v-if="job.status === 'failed' && !completeSuccess && !outcome"
        class="config-generation__error app-notice"
        role="alert"
      >
        <strong>评分标准生成失败。</strong>
        <span v-if="failureDetail">{{ failureDetail }}</span>
        模型请求、返回格式或本地处理没有完成，因此没有发布任何新评分标准。
      </p>

      <AppButton
        v-if="job.status === 'failed' && !completeSuccess && !outcome"
        name="重新生成"
        variant="primary"
        class="config-generation__primary"
        :disabled="submitting || workspacePending"
        @click="startGeneration()"
      >重新生成</AppButton>
      </div>
    </div>

    <div class="config-notice-row config-generation__alerts">
      <div v-if="syncError" class="config-generation__warning app-notice" role="alert">
        <span>任务状态暂时无法更新，已保留上次进度。</span>
        <AppButton name="重新同步" variant="secondary" @click="configStore.jobId !== null && jobStore.refresh(configStore.jobId)">重新同步</AppButton>
      </div>
      <div v-if="editorLoadError" class="config-generation__warning app-notice" role="alert">
        <span>{{ scoringDraftAvailable ? '评分草稿暂时无法读取。' : '评分依据已保存，暂时无法读取。' }}</span>
        <AppButton name="重新读取评分依据" variant="secondary" @click="emit('reloadEditor')">重新读取评分依据</AppButton>
      </div>
      <div v-if="requestError || submissionUnknown" class="config-generation__error app-notice" role="alert">
        <span>{{ requestError || '有一次生成类请求的结果尚未确认。' }}</span>
        <AppButton
          v-if="submissionUnknown"
          name="重新核对生成任务"
          variant="secondary"
          :disabled="submitting"
          @click="reconcileUnknownSubmission"
        >重新核对</AppButton>
        <AppButton v-else-if="requestError && localRecoveryJob !== null && !canResumeIntake"
          variant="secondary" :disabled="submitting || workspacePending" @click="retrySelected(true)">重试本地恢复（免费）</AppButton>
      </div>
    </div>
    </div>

    <Teleport :to="actionSlotTarget ?? 'body'" :disabled="actionSlotTarget === null">
    <footer v-if="importLayout" class="import-sticky-bar import-action-bar">
      <progress v-if="active" class="import-action-bar__progress" :value="progress" max="1" aria-label="分析与入库进度" />
      <div class="import-sticky-bar__body">
        <template v-if="job === null">
          <p class="import-sticky-bar__status">
            <span class="import-scope-row__count"><strong>{{ includedSourceQuestionCount }}</strong> 道题</span>
            <span v-if="reusablePreviewCount > 0" class="import-scope-row__reuse">{{ reusablePreviewCount }} 题复用题库分析</span>
            <span v-if="curriculumError" role="alert">{{ curriculumError }}
              <AppButton variant="secondary" size="small" @click="loadCurriculum">重试读取教材</AppButton>
            </span>
          </p>
          <p v-if="generationBlockReason && generationBlockReason !== curriculumError" class="import-sticky-bar__sub is-warning">
            {{ generationBlockReason }}
            <AppButton v-if="generationBlockReason === missingVolumeMessage" size="small" @click="emit('chooseVolume')">选择教学学期</AppButton>
            <AppButton v-else-if="generationBlockReason === missingAssetMessage" size="small" @click="emit('reviewAsset')">定位待核对图片</AppButton>
          </p>
          <AnalysisFees />
        </template>
        <template v-else-if="active">
          <p class="import-sticky-bar__status">
            <LoaderCircle class="config-generation__state-icon--running" aria-hidden="true" />
            <strong>{{ statusCopy(job) }}</strong>
            <span>{{ questionStatusCopy }}</span>
            <span>任务进度 {{ Math.round(progress * 100) }}%</span>
          </p>
          <p class="import-sticky-bar__sub">{{ waitingForCancel ? '已收到取消请求，正在等待已发出的请求返回；当前任务尚未取消。' : safeDetail }}</p>
        </template>
        <template v-else-if="intakeBlocked">
          <p class="import-sticky-bar__status is-warning">
            <CircleAlert aria-hidden="true" />
            <span>入库资料未完成，补齐后才能导入成绩</span>
            <a href="" @click.prevent="scrollToGeneration">查看原因</a>
          </p>
        </template>
        <template v-else-if="completeSuccess">
          <p class="import-sticky-bar__status is-success">
            <CircleCheck aria-hidden="true" />
            <span v-if="updatedSelectedQuestions">所选 {{ totalQuestionCount }} 道题的判定依据已更新</span>
            <span v-else>{{ totalQuestionCount }} 道题已分析并入库 · 判定依据已生成</span>
          </p>
          <p v-if="!updatedSelectedQuestions" class="import-sticky-bar__sub">分析通过 {{ passedStateCount }} · 已入库 {{ safeCount(job.result.question_bank_imported_count) }} · 复用分析 {{ analysisReusedIds.length }} · 需处理 {{ redStateCount }}</p>
        </template>
        <p v-else-if="publicationPending" class="import-sticky-bar__status is-warning">
          <CircleAlert aria-hidden="true" />分析结果已保存，判定资料待发布
        </p>
        <p v-else-if="outcome === 'stale'" class="import-sticky-bar__status">{{ statusCopy(job) }}</p>
        <template v-else>
          <p class="import-sticky-bar__status is-warning">
            <CircleAlert aria-hidden="true" />
            <span>分析未全部完成</span>
            <a href="" @click.prevent="scrollToGeneration">查看原因</a>
          </p>
        </template>
      </div>
      <div class="import-sticky-bar__actions">
        <AppButton class="is-danger" v-if="active && job && !job.cancel_requested" name="取消生成" variant="ghost" :disabled="workspacePending" @click="jobStore.cancel(job.id)">取消任务</AppButton>
        <AppButton
          v-if="job === null"
          name="开始生成"
          variant="primary"
          :disabled="!estimate || submitting || workspacePending"
          :loading="submitting"
          @click="startGeneration()"
        >开始分析并入库</AppButton>
        <AppButton
          v-else-if="!completeSuccess && canResumeIntake && (intakeLinkPlan || uncertainLinkPlan)"
          name="补齐入库资料"
          variant="primary"
          :disabled="submitting || workspacePending"
          @click="completeIntakeMaterials()"
        >补齐入库资料</AppButton>
        <AppButton
          v-else-if="!completeSuccess && canResumeIntake"
          name="继续保存入库资料"
          variant="primary"
          :disabled="submitting || workspacePending"
          @click="retrySelected(true)"
        >{{ legacyIntake || uncertainLinks.length ? '核对本地记录（免费）' : '继续保存入库资料' }}</AppButton>
        <AppButton
          v-else-if="completeSuccess"
          name="下一步：导入成绩"
          variant="primary"
          :disabled="!publishedConfigPresent || editorRefreshing || editorLoadError || configStore.hasPendingEditorSave"
          @click="continueToEditor"
        >下一步：导入成绩</AppButton>
        <AppButton
          v-else-if="publicationPending"
          name="继续发布判定资料"
          variant="primary"
          :disabled="submitting || workspacePending"
          @click="retrySelected(true)"
        >继续发布判定资料</AppButton>
        <AppButton
          v-else-if="terminal && redStateCount > 0 && retryable"
          variant="primary"
          :disabled="submitting || workspacePending"
          @click="retryRedQuestions"
        >重试红灯题</AppButton>
        <AppButton v-else-if="active" variant="primary" disabled>分析进行中…</AppButton>
      </div>
    </footer>
    </Teleport>
  </section>
</template>

<style scoped>
.config-generation { min-width: 0; margin-block-start: var(--space-4); }
.config-generation__header { display: flex; align-items: center; gap: var(--space-3); }
.config-generation__header h2 { margin: 0; font-size: var(--font-size-h3); line-height: var(--line-height-tight); }
.config-generation__scope { margin-inline-start: auto; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__prep-notices { margin-block-start: var(--space-2); color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__prep-notices > p { margin: 0; }
.config-generation__blocking-reason { color: var(--color-warning); font-size: var(--font-size-caption); }
.config-generation__metadata { margin: 0 0 var(--space-3); padding: var(--space-3) var(--space-4); border: var(--border-width) solid var(--border); border-radius: var(--radius-control); background: var(--card); }
.config-generation__metadata { display: grid; grid-template-columns: minmax(0, 1fr) minmax(16rem, 0.65fr) auto; align-items: end; gap: var(--space-3); }
.config-generation__metadata p { margin: var(--space-1) 0 0; color: var(--color-text-secondary); }
.config-generation__metadata label { display: grid; gap: var(--space-1); }
.config-generation__metadata .app-select { --app-control-height: var(--control-height-default); }
.config-generation__link { min-height: auto; padding: 0; border: 0; background: transparent; color: var(--color-accent); }
.config-generation__failure-actions { display: flex; flex-wrap: wrap; gap: var(--space-3); }
.config-generation__partial button:not(.app-button),
.config-generation__warning button:not(.app-button) { min-height: var(--control-height-default); padding-inline: var(--space-4); border: var(--border-width) solid var(--border); border-radius: var(--radius-control); background: var(--card); color: var(--color-text-primary); }
.config-generation__primary { border-color: var(--color-accent); background: var(--color-accent); color: var(--color-primary-foreground); font-weight: var(--font-weight-medium); }
.config-generation__primary:hover:not(:disabled) { background: var(--color-accent-hover); }
button:disabled { cursor: not-allowed; opacity: var(--opacity-disabled); }
.config-generation__job { margin-block-start: var(--space-4); padding-block-start: var(--space-4); border-block-start: var(--border-width) solid var(--color-border-subtle); }
.config-generation__status-line { display: flex; align-items: center; gap: var(--space-3); }
.config-generation__status-copy { display: grid; flex: 1; gap: var(--space-1); min-width: 0; }
.config-generation__status-copy strong { font-size: var(--font-size-body); font-weight: var(--font-weight-semibold); }
.config-generation__status-copy > span { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__state-icon { width: 22px; height: 22px; flex: none; color: var(--color-warning); }
.config-generation__state-icon--running { color: var(--color-accent); animation: generation-spin 1.2s linear infinite; }
.config-generation__percentage { color: var(--color-accent); font-size: var(--font-size-dense); font-variant-numeric: tabular-nums; }
.config-generation__progress { display: block; appearance: none; width: 100%; height: 5px; margin-block: var(--space-4) var(--space-2); overflow: hidden; border: 0; border-radius: var(--radius-control); background: var(--color-bg-subtle); color: var(--color-accent); }
.config-generation__progress::-webkit-progress-bar { background: var(--color-bg-subtle); }
.config-generation__progress::-webkit-progress-value { border-radius: var(--radius-control); background: var(--color-accent); }
.config-generation__progress::-moz-progress-bar { border-radius: var(--radius-control); background: var(--color-accent); }
.config-generation__job .config-generation__stage-detail { margin: 0; font-size: var(--font-size-caption); line-height: var(--line-height-body); }
.config-generation__job--success { padding-block-start: var(--space-3); }
.config-generation__success { display: flex; flex-wrap: wrap; width: 100%; align-items: center; gap: var(--space-2); }
.config-generation__success-icon { width: 20px; height: 20px; flex: none; color: var(--color-success); }
.config-generation__success-copy { flex: 1 1 12rem; color: var(--color-text-primary); font-size: var(--font-size-dense); }
.config-generation__success .config-generation__primary { flex-shrink: 0; margin-inline-start: auto; }
.config-generation__console { position: sticky; z-index: 7; bottom: 0; display: flex; flex-wrap: wrap; align-items: center; inline-size: fit-content; max-inline-size: 100%; gap: var(--space-2); margin-block-start: var(--space-3); margin-inline-start: auto; padding: var(--space-2) var(--space-3); border: var(--border-width) solid var(--color-border-default); border-radius: var(--radius-control); background: color-mix(in srgb, var(--color-bg-surface) 94%, transparent); box-shadow: 0 -4px 16px color-mix(in srgb, var(--color-accent-active) 8%, transparent); backdrop-filter: blur(8px); }
.config-generation__console-count { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__fees { display: grid; gap: var(--space-1); max-inline-size: 64ch; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__fees p { margin: 0; }
.config-generation:not(.import-generation, .config-generation--has-job) { margin-block-start: var(--space-2); }
.config-generation__console--setup {
  container-type: inline-size;
  inline-size: 100%;
  gap: var(--space-2) var(--space-5);
  margin-block-start: 0;
  padding: var(--space-2) var(--space-4);
  background: var(--color-bg-surface);
  box-shadow: var(--shadow-raised);
}
.config-generation__console--setup > span { flex: 1 1 24rem; }
.config-generation__console--setup > .app-button { margin-inline-start: auto; }
.config-generation__console--setup .config-generation__fees {
  flex: 1 1 35rem;
  min-width: 0;
  max-inline-size: none;
  overflow-wrap: anywhere;
}
.config-generation__plan {
  display: grid;
  grid-template-columns: minmax(0, 1.13fr) minmax(0, 1fr);
  align-items: center;
  gap: var(--space-2) var(--space-5);
}
.config-generation__summary, .config-generation__retry { display: grid; align-content: center; gap: var(--space-1); }
.config-generation__retry {
  border-inline-start: 1px solid var(--color-border-default);
  padding-inline-start: clamp(12px, 2cqi, 40px);
}
.config-generation__limits, .config-generation__options, .config-generation__cost {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-1) clamp(12px, 1.6cqi, 32px);
}
.config-generation__plan strong, .config-generation__limits b {
  color: var(--color-text-primary);
  font-size: var(--font-size-dense);
  font-weight: var(--font-weight-semibold);
  font-variant-numeric: tabular-nums;
}
.config-generation__limits span { white-space: nowrap; }
.config-generation__limits b { margin-inline-end: 2px; font-size: var(--font-size-question); }
.config-generation__options label {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  min-height: var(--space-6);
  color: var(--color-text-primary);
  cursor: pointer;
}
.config-generation__options input { accent-color: var(--color-accent); }
.config-generation__cost { flex-wrap: nowrap; gap: var(--space-1); }
.config-generation__cost :deep(.app-icon-button[data-size="compact"]) { --app-control-height: var(--space-6); }
@container (max-width: 70rem) {
  .config-generation__plan { column-gap: var(--space-3); }
  .config-generation__retry { padding-inline-start: var(--space-3); }
  .config-generation__limits, .config-generation__options { column-gap: var(--space-2); }
}
@container (max-width: 53rem) {
  .config-generation__plan { grid-template-columns: minmax(0, 1fr); }
  .config-generation__retry { padding: 0; border: 0; }
  .config-generation__summary, .config-generation__retry { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-1) var(--space-3); }
}
@container (max-width: 35rem) {
  .config-generation__console--setup > .app-button { width: 100%; }
  .config-generation__options { align-items: start; flex-direction: column; }
}
.config-generation__job p { margin: 0 0 var(--space-3); color: var(--color-text-secondary); }
.config-generation__job .config-generation__retained { padding: var(--space-3); border-radius: var(--radius-control); background: var(--color-success-subtle); color: var(--color-text-primary); }
.config-generation__notes { margin-block-end: var(--space-3); }
.config-generation__job .config-generation__notes > p { margin: 0; }
.config-generation__notes > details[open] { flex-basis: 100%; }
.config-generation__partial { padding-block: var(--space-3); border-block-start: var(--border-width) solid var(--color-border-subtle); }
.config-generation__intake-alert { margin-block-start: var(--space-4); padding: 0; border: 0; color: var(--color-text-primary); }
.config-generation__intake-alert p { margin: 0 0 var(--space-3); line-height: 1.6; }
.config-generation__intake-counts { display: flex; flex-wrap: wrap; gap: var(--space-6); margin: 0 0 var(--space-4); padding-block: var(--space-3); border-block: var(--border-width) solid var(--color-border-subtle); }
.config-generation__intake-counts > div { display: grid; gap: var(--space-1); }
.config-generation__intake-counts dt { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__intake-counts dd { margin: 0; font-size: var(--font-size-body); font-variant-numeric: tabular-nums; }
.config-generation__job .config-generation__intake-reason { color: var(--color-text-primary); font-size: var(--font-size-dense); }
.config-generation__intake-details { margin-block-end: var(--space-4); color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__intake-details p { margin-block-start: var(--space-2); max-width: 70ch; }
.config-generation__job .config-generation__intake-detail { padding: var(--space-3); border-radius: var(--radius-control); color: var(--app-notice-ink); }
.config-generation__resume { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); }
.config-generation__resume span { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__body:not(.import-details-panel) { display: contents; }
.import-generation .config-generation__intake-counts { display: grid; gap: 0; margin-block: 0 var(--space-4); padding: 0; border: 0; }
.import-generation .config-generation__intake-counts > div { display: flex; align-items: baseline; justify-content: space-between; gap: var(--space-5); padding-block: var(--space-3); border-block-end: var(--border-width) solid var(--color-border-subtle); }
.import-generation .config-generation__intake-counts dt { font-size: var(--font-size-dense); }
.import-generation .config-generation__intake-counts dd { flex: none; font-size: var(--font-size-dense); font-weight: var(--font-weight-medium); }
.import-generation .config-generation__intake-counts .is-incomplete { color: var(--color-warning); }
.import-generation .config-generation__intake-reason .app-button { min-height: var(--control-height-small); padding-inline: 0; color: var(--color-accent); }
.import-generation .config-generation__intake-details p { overflow-wrap: anywhere; }
.import-generation .config-generation__resume { align-items: flex-start; flex-direction: column; gap: var(--space-2); }
@keyframes generation-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .config-generation__state-icon--running { animation: none; } }
.config-generation__failure-list {
  display: grid;
  gap: var(--space-2);
  margin: 0 0 var(--space-3);
  padding: var(--space-2);
  border: var(--border-width) solid var(--color-border-default);
  border-radius: var(--radius-control);
  min-inline-size: 0;
}
.config-generation__failure-list legend { padding-inline: var(--space-1); }
.config-generation__failure-batch + .config-generation__failure-batch {
  border-block-start: var(--border-width) solid var(--color-border-subtle);
}
.config-generation__failure-row {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--space-3);
  padding: var(--space-2) var(--space-3);
}
.config-generation__failure-category { color: var(--color-text-secondary); }
.config-generation__failure-category[data-severity=error],
.config-generation__job .config-generation__confirmed-error { color: var(--color-danger); }
.config-generation__failure-category[data-severity=review],
.config-generation__job .config-generation__uncertain > p:first-child { color: var(--color-warning); }
.config-generation__warning,
.config-generation__error { margin: var(--space-3) 0 0; padding: var(--space-1) var(--space-2); font-size: var(--font-size-dense); }
.config-generation__warning { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); border-radius: var(--radius-control); background: var(--color-warning-subtle); }
.config-generation__alerts { margin-block-start: var(--space-3); }
.config-generation__alerts > .app-notice { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); margin: 0; }
.config-generation__error { border-radius: var(--radius-control); background: var(--color-danger-subtle); }
.config-generation__error,
.config-generation__job .config-generation__error { color: var(--color-danger); }
@media (max-width: 820px) {
  .config-generation__metadata { grid-template-columns: 1fr; align-items: stretch; }
}
</style>
