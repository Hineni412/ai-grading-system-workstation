<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption, Checkbox as TCheckbox } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, onMounted, ref, watch } from 'vue'

import {
  abandonConfigGenerationRequest,
  createClientRequestToken,
  fetchConfigEditor,
  fetchConfigGenerationPreview,
  fetchConfigGenerationJobByToken,
  fetchConfigGenerationQuestionStates,
  retryConfigGeneration,
  submitConfigGeneration,
  type ConfigEditorResponse,
  type ConfigGenerationRequest,
  type GenerationMode,
} from '../../api/config-workspace'
import { chapterTypeJobSummary, type JobResponse } from '../../api/jobs'
import { isAmbiguousWriteError, isAuthoritativeNotFoundError } from '../../api/errors'
import {
  chapterTypeCostNote,
  type CurriculumCatalog,
  type CurriculumVolume,
  type KnowledgeLinkAuthorization,
} from '../../api/question-bank'
import { inferCurriculumVolumeId } from '../../domain/curriculum-volume-selection'
import {
  useConfigWorkspaceStore,
  type ConfigGenerationSummary,
} from '../../stores/config-workspace'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useJobStore } from '../../stores/jobs'
import { useConfigQuestionFocus } from '../../composables/useConfigQuestionFocus'
import { useConfirm } from '../../composables/useConfirm'
import AppButton from '../design-system/AppButton.vue'
import { taskDetail } from '../shell/task-center-format'
import { Info, Check, LoaderCircle, CircleAlert, CircleCheck } from '@lucide/vue'

const props = withDefaults(defineProps<{
  sessionName?: string
  curriculumVolumeId?: string | null
  importLayout?: boolean
  submitter?: (sessionId: number, request: ConfigGenerationRequest) => Promise<JobResponse>
  retryer?: (
    sessionId: number,
    jobId: number,
    questionIds: string[],
    requestToken: string,
    confirmUncertainRetry?: boolean,
    localOnly?: boolean,
    linkAuthorization?: KnowledgeLinkAuthorization,
  ) => Promise<JobResponse>
  editorLoader?: (sessionId: number) => Promise<ConfigEditorResponse>
  generationLoader?: (sessionId: number, requestToken: string) => Promise<JobResponse>
  requestAbandoner?: (sessionId: number, requestToken: string) => Promise<void>
  curriculumLoader?: () => Promise<CurriculumCatalog>
}>(), {
  sessionName: '',
  submitter: submitConfigGeneration,
  retryer: retryConfigGeneration,
  editorLoader: fetchConfigEditor,
  generationLoader: fetchConfigGenerationJobByToken,
  requestAbandoner: abandonConfigGenerationRequest,
})
const emit = defineEmits<{
  continue: []
  review: [questionId: string]
}>()

const configStore = useConfigWorkspaceStore()
const jobStore = useJobStore()
const curriculumScope = useCurriculumScopeStore()
const { confirm } = useConfirm()
const submitting = ref(false)
const requestError = ref('')
const editorError = ref('')
const selectedFailed = ref<string[]>([])
const curriculum = computed(() => curriculumScope.catalog)
const selectedVolumeId = ref('')
const volumeManuallyChanged = ref(false)
const curriculumLoading = computed(() => ['idle', 'loading'].includes(curriculumScope.loadState))
const curriculumError = computed(() => curriculumScope.loadState === 'error'
  ? '教材目录暂时无法读取，请重试。当前不会调用题目分析模型。' : '')
const volumeTeleportTarget = ref<HTMLElement | null>(null)
const intakeTeleportTarget = ref<HTMLElement | null>(null)
const actionSlotTarget = ref<HTMLElement | null>(null)
const editorLoads = new Set<number>()
const submissionUnknown = computed(() => configStore.pendingJobRequestToken !== null)
const workspacePending = computed(() => configStore.hasPendingSubmission)
const generationAvailable = computed(() => configStore.canGenerate)
const selectedVolume = computed<CurriculumVolume | null>(() =>
  curriculum.value?.volumes.find((item) => item.id === selectedVolumeId.value) ?? null)
const generationBlockReason = computed(() => {
  if (workspacePending.value) return '正在核对上一项请求，请稍候。'
  const source = configStore.source
  if (source === null || source.questions.length === 0) return '请先上传并完成试卷拆题。'
  const resolved = new Set(configStore.assetDecisions.map((item) => item.candidate_id))
  const uncertainIds = source.assets === undefined
    ? (source.ambiguous_assets ?? []).map((item) => item.candidate_id)
    : source.assets.filter((item) => item.assignment_state === 'uncertain')
      .map((item) => item.asset_id)
  const unresolved = uncertainIds.filter((item) => !resolved.has(item)).length
  if (unresolved > 0) return `还有 ${unresolved} 张黄色图片没有归属，请先拖到题目或答案区域。`
  if (curriculumLoading.value) return '正在读取教材目录。'
  if (curriculumError.value) return curriculumError.value
  if (selectedVolume.value === null) return '请先选择这份试卷对应的教材册别。'
  if (!generationAvailable.value) return '拆题结果尚未达到整卷生成条件。'
  return ''
})

// 默认册别：优先顶部全局教学学期（需在已加载目录中），全局未选时再按考试名推断。
function resolveDefaultVolumeId(sessionName: string): string {
  if (props.importLayout && curriculum.value?.volumes.some(item => item.id === props.curriculumVolumeId)) {
    return props.curriculumVolumeId!
  }
  const globalId = curriculumScope.selectedVolumeId
  if (globalId !== null && curriculum.value?.volumes.some((item) => item.id === globalId)) {
    return globalId
  }
  return inferCurriculumVolumeId(sessionName, curriculum.value?.volumes ?? []) || ''
}

async function loadCurriculum(): Promise<void> {
  await curriculumScope.initialize(props.curriculumLoader)
  if (!volumeManuallyChanged.value) {
    selectedVolumeId.value = resolveDefaultVolumeId(props.sessionName)
  }
}

onMounted(() => {
  volumeTeleportTarget.value = document.querySelector<HTMLElement>('#config-curriculum-volume-slot')
  intakeTeleportTarget.value = document.querySelector<HTMLElement>('#config-intake-status-slot')
  actionSlotTarget.value = document.querySelector<HTMLElement>('#import-action-slot')
  void loadCurriculum()
})

// 未在本面板手动改过册别时，跟随顶部全局教学学期。
watch(
  () => curriculumScope.selectedVolumeId,
  (volumeId) => {
    if (volumeManuallyChanged.value) return
    if (volumeId === null) {
      selectedVolumeId.value = ''
      return
    }
    if (curriculum.value?.volumes.some((item) => item.id === volumeId)) {
      selectedVolumeId.value = volumeId
    }
  },
)

// 切换考试时按挂载时的既有逻辑重新推断册别，并恢复跟随全局学期。
watch(
  () => props.sessionName,
  (sessionName) => {
    volumeManuallyChanged.value = false
    if (curriculum.value !== null) {
      selectedVolumeId.value = resolveDefaultVolumeId(sessionName)
    }
  },
)

const job = computed(() => configStore.jobId === null ? null : jobStore.jobs[configStore.jobId] ?? null)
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
const passedStateCount = computed(() => questionStates.value.filter((item) => item.state === 'passed').length)
const redStateCount = computed(() => questionStates.value.filter((item) => ['blocked', 'failed'].includes(item.state)).length)
const outcome = computed(() => job.value?.result.outcome === 'partial'
  ? 'partial' : job.value?.result.outcome === 'complete' ? 'complete' : '')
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
  job.value?.result.retryable === true
  || (
    job.value?.result.retryable !== false
    && failedBatches.value.length > 0
    && job.value?.payload.generation_mode !== 'whole_document'
  )
))
const questionBankSyncRequested = computed(
  () => job.value?.payload.sync_to_question_bank === true
    || job.value?.result.question_bank_sync_requested === true,
)
const questionBankSyncState = computed(() => {
  const value = job.value?.result.question_bank_sync_state
  return typeof value === 'string' ? value : ''
})
const intakeBlocked = computed(() =>
  job.value?.result.exam_intake_complete === false
  || ['partial', 'failed', 'intake_failed'].includes(questionBankSyncState.value),
)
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
const canResumeIntake = computed(() => terminal.value && intakeBlocked.value
  && failedBatches.value.length === 0 && generatedCount.value > 0
  && generatedCount.value === totalQuestionCount.value && retryable.value)
const intakeLinkPlan = computed(() => {
  const value = job.value?.result.intake_link_plan
  return (value && typeof value === 'object') ? value as Record<string, number> : null
})
const intakeFailedSourceRefs = computed(() => {
  const value = job.value?.result.exam_intake_failed_source_refs
  if (Array.isArray(value)) {
    return value.filter((id): id is string => typeof id === 'string' && /^Q?\d+$/.test(id))
  }
  return intakeQuestionIds.value
})
const intakePendingCount = computed(() => intakeFailedSourceRefs.value.length)
const questionBankSyncCopy = computed(() => {
  if (!questionBankSyncRequested.value) return ''
  const failedIds = Array.isArray(job.value?.result.exam_intake_failed_question_ids)
    ? job.value.result.exam_intake_failed_question_ids.filter(
      (item): item is string => typeof item === 'string' && item.length > 0,
    )
    : []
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
const completeSuccess = computed(() => job.value !== null
  && job.value.status === 'succeeded' && outcome.value === 'complete')
const publishedConfigPresent = computed(() => configStore.editor?.configured === true)
const sourceDiffersFromPublishedConfig = computed(() => {
  if (!publishedConfigPresent.value || configStore.source === null) return false
  return configStore.editor?.source?.sha256_prefix !== configStore.source.sha256_prefix
})
const safeDetail = computed(() => {
  const current = job.value
  if (current === null || terminal.value) return ''
  if (current.stage === 'question_bank_intake' && current.detail.trim() === 'complete') {
    return '题目记录已导入，正在保存标签与判定资料。'
  }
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
  if (active.value && pending > 0) parts.push(`${pending} 题待完成`)
  if (intakeBlocked.value && intakePendingCount.value > 0) parts.push(`${intakePendingCount.value} 题入库资料待补齐`)
  return parts.join(' · ')
})

async function completeIntakeMaterials(): Promise<void> {
  const plan = intakeLinkPlan.value
  if (plan === null || !canResumeIntake.value || submitting.value || workspacePending.value) return
  const names = intakeFailedSourceRefs.value.map((id) => `第 ${id.replace(/^Q/, '')} 题`).join('、')
  if (!await confirm({
    title: '补齐入库资料？',
    message: `${names || '部分题目'}将补关联不超过 ${plan.request_limit} 次、六册缺项补打不超过 ${plan.classification_request_limit} 次，按服务商计费；已有分析不重做，结果未知时不会自动重发。`,
    confirmLabel: '补齐入库资料',
  })) return
  await retrySelected(true, false, { ...plan, confirmed: true } as KnowledgeLinkAuthorization)
}
const importDetailsVisible = computed(() => {
  if (job.value === null) {
    return publishedConfigPresent.value
      || !!syncError.value || !!editorError.value || !!requestError.value || submissionUnknown.value
  }
  const status = job.value.status
  const terminalStatuses = ['succeeded', 'failed', 'cancelled'].includes(status)
  return (
    (terminal.value && !!questionBankSyncCopy.value && !intakeBlocked.value && !completeSuccess.value)
    || !!chapterTypeSummary.value
    || intakeBlocked.value
    || localJsonRepairs.value.length > 0
    || localStructureRepairs.value.length > 0
    || !!retainedSummary.value
    || (terminal.value && outcome.value === 'complete' && taxonomyReviewCount.value > 0)
    || (terminal.value && outcome.value === 'partial' && uncertainQuestionIds.value.length > 0)
    || (terminalStatuses && outcome.value === 'partial' && failedBatches.value.length > 0)
    || (terminalStatuses && outcome.value === 'partial' && failedBatches.value.length === 0 && scoreAllocationPending.value && !intakeBlocked.value)
    || (['failed', 'cancelled'].includes(status) && outcome.value === 'complete')
    || (status === 'failed' && outcome.value !== 'partial' && outcome.value !== 'complete')
    || !!syncError.value || !!editorError.value || !!requestError.value || submissionUnknown.value
  )
})
function scrollToGeneration(): void {
  document.getElementById('config-generation-stage')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
}
const mappingNotice = computed(() => {
  if (job.value?.status !== 'succeeded' || outcome.value !== 'complete') return ''
  if (job.value.result.mapping_status === 'refreshed') {
    return '样卷映射已刷新。'
  }
  if (job.value.result.mapping_status === 'reconfirm_required') {
    return '样卷映射需要回到旧入口重新确认。'
  }
  if (job.value.result.mapping_status === 'not_present') {
    return '当前考试没有样卷映射。'
  }
  return ''
})

function safeCount(value: unknown): number {
  return Number.isSafeInteger(value) && Number(value) >= 0 ? Number(value) : 0
}

function failureCategoryCopy(category: string): string {
  if (category === 'model_transport') return '模型服务或网络请求失败'
  if (category === 'service_config') return '分析服务设置有误（密钥、权限或参数），请检查模型配置'
  if (category === 'model_response_parse') return '模型已返回，但 JSON 无法解析'
  if (category === 'model_output_contract') return '模型已返回，但题目结构不符合约定'
  if (category === 'evidence_granularity_insufficient') return '模型已返回，但评分点粒度不足'
  if (category === 'local_validation') return '模型已返回，但本地业务校验未通过'
  if (category === 'duplicate_content_uncertain') return '题库存在相同题干的带图题，图片内容需人工核对'
  if (category === 'duplicate_analysis_missing') return '题库已有相同题目，但已存分析缺失或无法复用'
  return '模型请求或结果处理失败'
}

function statusCopy(value: JobResponse): string {
  if (value.cancel_requested && (value.status === 'queued' || value.status === 'running')) {
    return '已请求取消'
  }
  if (value.status === 'queued') return '等待开始'
  if (value.status === 'running') {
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
  return outcome.value === 'partial' ? '评分标准生成失败' : props.importLayout ? '题目资料已入库' : '评分依据已生成'
}

function continueToEditor(): void {
  emit('continue')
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

async function refreshQuestionStates(): Promise<void> {
  if (configStore.sessionId === null || job.value === null) return
  try {
    configStore.setQuestionStates(await fetchConfigGenerationQuestionStates(
      configStore.sessionId,
      job.value.id,
    ))
  } catch { /* keep the last durable projection */ }
}

async function restartAnalysis(): Promise<void> {
  prepareFreshGeneration()
  await startGeneration('batched')
}

function prepareFreshGeneration(): void {
  const current = job.value
  if (current === null || !terminal.value || workspacePending.value) return
  configStore.detachJob(current.id)
  requestError.value = ''
  editorError.value = ''
  selectedFailed.value = []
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

async function startGeneration(requestedMode: GenerationMode = 'batched'): Promise<void> {
  if (!configStore.canGenerate || submitting.value || active.value || workspacePending.value
    || configStore.sessionId === null) return
  if (selectedVolume.value === null) {
    requestError.value = '请先选择这份试卷对应的年级和上下册；选择前不会调用模型。'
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
  const requestToken = createClientRequestToken()
  const request: ConfigGenerationRequest = {
    ...configStore.sourceRequest(requestedMode, true, selectedVolume.value.id),
    client_request_token: requestToken,
  }
  submitting.value = true
  try {
    const preview = await fetchConfigGenerationPreview(sessionId, request)
    if (!await confirm({ title: '确认分析并入库？',
      message: `首次分析最多 ${preview.analysis_request_estimate} 次请求，实际按题型和内容分批。${chapterTypeCostNote(preview)}入库发现缺细项知识点、关键步骤或分类时，补关联不超过 ${preview.link_plan?.request_limit ?? 0} 次、六册缺项补打不超过 ${preview.link_plan?.classification_request_limit ?? 0} 次。将使用配置的模型，按服务商计费；失败或结果不确定时不自动追加请求。`, confirmLabel: '开始分析' })) return
    if (preview.planned_requests) request.chapter_type_authorization = { ...preview, confirmed: true, request_limit: preview.planned_requests }
    if (preview.link_plan) request.link_authorization = { ...preview.link_plan, confirmed: true }
  } catch { requestError.value = '费用预估暂时无法读取，请重试；尚未提交分析。'; return }
  finally { submitting.value = false }
  if (configStore.captureGenerationContext() !== context || configStore.sessionId !== sessionId) return
  if (!configStore.markJobSubmissionPending(requestToken, 'generate', requestedMode)) return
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
  const resumeIntakeLocally = resumeComplete && canResumeIntake.value
  const ids = resumeComplete
    ? []
    : confirmUncertainRetry
      ? uncertainQuestionIds.value
      : [...new Set(selectedBatches.flatMap((item) => item.question_ids))]
  if (!resumeComplete && ids.length === 0) return
  const context = configStore.captureGenerationContext()
  const authoritativeTotal = includedSourceQuestionCount.value
    || safeCount(current.result.total_questions)
  const authoritativeIncomplete = Math.min(
    authoritativeTotal,
    safeCount(current.result.failed_count) + uncertainCount.value,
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
      confirmUncertainRetry, resumeIntakeLocally, linkAuthorization,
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

async function reloadEditor(current: JobResponse): Promise<void> {
  if (editorLoads.has(current.id)) return
  editorLoads.add(current.id)
  editorError.value = ''
  const context = configStore.captureGenerationContext()
  try {
    await configStore.reloadEditorForGeneration(context, props.editorLoader)
  } catch {
    editorLoads.delete(current.id)
    editorError.value = '评分依据已生成，但暂时无法读取。生成结果仍保留，可以重新读取。'
  }
}

const chapterTypeSummary = computed(() => chapterTypeJobSummary(job.value, jobStore.jobs))

watch(job, (current, previous) => {
  if (current?.id !== previous?.id) selectedFailed.value = []
  if (current?.status === 'succeeded' && current.result.outcome === 'complete') {
    void reloadEditor(current)
  }
}, { immediate: true })
watch(
  () => job.value === null ? '' : `${job.value.id}:${job.value.status}:${job.value.updated_at}`,
  () => { void refreshQuestionStates() },
  { immediate: true },
)
</script>

<template>
  <section class="config-generation" :class="{ 'import-generation': importLayout, 'config-generation--has-job': job !== null }" aria-labelledby="config-generation-title">
    <header class="config-generation__header">
      <h2 id="config-generation-title" :class="{ 'sr-only': importLayout || completeSuccess }">分析并入库</h2>
      <span v-if="importLayout && job !== null && !completeSuccess" class="config-generation__scope">{{ selectedVolume?.label }} · {{ totalQuestionCount || includedSourceQuestionCount }} 题</span>
    </header>

    <div v-if="!importLayout || importDetailsVisible" class="config-generation__body" :class="{ 'import-details-panel': importLayout }">
      <h2 v-if="importLayout" class="import-details-panel__title">分析结果</h2>
    <p
      v-if="job === null && publishedConfigPresent"
      class="config-generation__candidate-note"
      role="status"
    >
      {{ sourceDiffersFromPublishedConfig ? '当前上传的是新的候选试卷。' : '当前正式评分依据仍然有效。' }}
      <template v-if="importLayout">新的判定依据完整成功后才替换正式版，之后继续导入已有成绩。</template>
      <template v-else>新评分依据完整成功后才替换正式版；替换后需重新确认样卷题框和扫描预检。</template>
    </p>

    <div v-if="!importLayout && job === null" class="config-generation__flow" role="note">
      <strong>先分析并完整入库，再为本场赋分。</strong>
      <span>系统会按题分析标签和详细判定点并写入题库。只有全部题目入库成功后，才会给本场考试挂分。入库失败时会留下失败类别和题号。</span>
    </div>

    <Teleport v-if="!importLayout" :to="volumeTeleportTarget ?? 'body'" :disabled="volumeTeleportTarget === null">
      <div
        v-if="!importLayout || job === null || (terminal && redStateCount > 0 && retryable && !canResumeIntake)"
        class="config-generation__console"
        role="group"
        aria-labelledby="config-generation-volume-title"
      >
        <label v-if="!importLayout || job === null" class="config-generation__console-volume">
          <span id="config-generation-volume-title">选择教材册别</span>
          <TSelect v-select-input class="app-select" v-model="selectedVolumeId" :disabled="curriculumLoading || active" @change="requestError = ''; volumeManuallyChanged = true">
            <TOption value="" label="请选择" />
            <TOption v-for="volume in curriculum?.volumes ?? []" :key="volume.id" :value="volume.id" :label="volume.label" :title="[volume.label, volume.textbook_version].filter(Boolean).join(' · ')" />
          </TSelect>
        </label>
        <span v-if="curriculumError" role="alert">
          {{ curriculumError }}
          <AppButton variant="secondary" @click="loadCurriculum">重试读取教材</AppButton>
        </span>
        <span v-if="!importLayout" class="config-generation__console-count">分析通过 {{ passedStateCount }} 题 · {{ redStateCount }} 题需处理<template v-if="intakeBlocked && intakePendingCount > 0"> · {{ intakePendingCount }} 题入库资料待补齐</template></span>
        <span
          v-if="job === null && reusablePreviewCount > 0"
          class="config-generation__console-reuse"
        >{{ reusablePreviewCount }} 题复用题库分析</span>
        <AppButton
          v-if="job === null"
          name="开始生成"
          variant="primary"
          class="config-generation__primary"
          :disabled="!generationAvailable || curriculumLoading || selectedVolume === null || submitting || workspacePending"
          @click="startGeneration()"
        >{{ submitting ? '正在提交…' : '开始分析并入库' }}</AppButton>
        <AppButton
          v-else-if="terminal && redStateCount > 0 && retryable && !canResumeIntake"
          variant="primary"
          class="config-generation__primary"
          :disabled="submitting || workspacePending"
          @click="retryRedQuestions"
        >重试红灯题</AppButton>
      </div>
    </Teleport>

    <p
      v-if="terminal && questionBankSyncCopy && !intakeBlocked && !completeSuccess"
      class="config-generation__retained"
      role="status"
    >
      {{ questionBankSyncCopy }}
    </p>

    <template v-if="job === null">
      <p
        v-if="generationBlockReason && !importLayout"
        class="config-generation__blocking-reason"
        role="status"
      >{{ generationBlockReason }}</p>
    </template>

    <div v-else class="config-generation__job" :class="{ 'config-generation__job--success': completeSuccess, 'config-generation__job--blocked': intakeBlocked }" aria-live="polite">
      <div class="config-generation__work">
      <template v-if="!importLayout">
      <div v-if="completeSuccess" class="config-generation__success" role="status">
        <Check class="config-generation__success-icon" aria-hidden="true" />
        <span class="config-generation__success-copy">
          评分依据已生成<template v-if="intakeSummaryCopy"> · {{ intakeSummaryCopy }}</template> · {{ passedStateCount }} 通过 · {{ redStateCount }} 需处理
        </span>
        <AppButton
          name="进入评分标准编辑"
          variant="primary"
          class="config-generation__primary"
          @click="continueToEditor"
        >检查本场赋分</AppButton>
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
          v-if="canResumeIntake && intakeLinkPlan" name="补齐入库资料" variant="primary" size="small"
          :disabled="submitting || workspacePending" @click="completeIntakeMaterials">补齐入库资料</AppButton>
        <AppButton
          v-else-if="canResumeIntake" name="继续入库并赋分" variant="primary" size="small"
          :disabled="submitting || workspacePending" @click="retrySelected(true)">继续保存入库资料</AppButton>
        <AppButton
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
      <details v-if="chapterTypeSummary?.chapters.length" class="config-generation__retained">
        <summary>{{ chapterTypeSummary.note }}</summary>
        <div v-for="chapter in chapterTypeSummary.chapters" :key="chapter.label">
          <p>{{ chapter.label }}已整理题型 · 新增 {{ chapter.newTypeCount }} 类 · 本次处理 {{ chapter.questionCount }} 题 · 待归类 {{ chapter.unclassifiedCount }} 题</p>
          <p v-for="type in chapter.types" :key="type.name">{{ type.name }} · {{ type.questionCount }} 题</p>
        </div>
      </details>
      <p v-else-if="chapterTypeSummary" class="config-generation__retained" role="status">{{ chapterTypeSummary.note }}</p>
      <Teleport :to="intakeTeleportTarget ?? 'body'" :disabled="importLayout || intakeTeleportTarget === null">
      <div v-if="intakeBlocked" class="config-generation__partial config-generation__intake-alert" role="alert">
        <dl class="config-generation__intake-counts">
          <div><dt>题目记录</dt><dd>{{ job.result.question_bank_imported_count ?? 0 }} / {{ totalQuestionCount }} 题</dd></div>
          <div><dt>标签已保存</dt><dd :class="{ 'is-incomplete': safeCount(job.result.question_bank_tagged_count) < totalQuestionCount }">{{ job.result.question_bank_tagged_count ?? 0 }} / {{ totalQuestionCount }} 题</dd></div>
          <div><dt>判定资料已保存</dt><dd :class="{ 'is-incomplete': safeCount(job.result.question_bank_evidence_count) < totalQuestionCount }">{{ job.result.question_bank_evidence_count ?? 0 }} / {{ totalQuestionCount }} 题</dd></div>
        </dl>
        <p class="config-generation__intake-reason">
          <template v-if="intakeFailedSourceRefs.length > 0"><AppButton v-for="id in intakeFailedSourceRefs" :key="id" type="button" variant="ghost" size="small" @click="locateQuestion(id)">第 {{ id.replace(/^Q/, '') }} 题</AppButton>的入库资料尚未完成。</template>
          <template v-else>仍有题目的入库资料未保存完整。</template>补齐后才能继续{{ importLayout ? '导入成绩' : '本场赋分' }}。
        </p>
        <details v-if="questionBankSyncCopy" class="config-generation__intake-details"><summary>查看具体原因</summary><p>{{ questionBankSyncCopy }}</p></details>
        <template v-if="canResumeIntake">
          <div class="config-generation__resume">
            <span v-if="intakeLinkPlan">复用已保存的分析；缺细项知识点、关键步骤或分类的题按确认上限补齐，会产生费用。</span>
            <span v-else>复用已保存的分析，无需再次调用模型。</span>
          </div>
        </template>
      </div>
      </Teleport>
      <p v-if="mappingNotice && !importLayout" class="config-generation__mapping" role="status">{{ mappingNotice }}</p>
      <p v-if="localJsonRepairs.length > 0" class="config-generation__retained" role="status">
        本地程序已修复 {{ localJsonRepairs.length }} 个批次的 JSON（{{ localJsonRepairs.map((item) => item.batch_id).join('、') }}），未产生额外模型请求。
      </p>
      <p v-if="localStructureRepairs.length > 0" class="config-generation__retained" role="status">
        模型已返回；本地程序已统一 {{ localStructureRepairs.length }} 个批次的题号、小问号或步骤号（{{ localStructureRepairs.map((item) => item.batch_id).join('、') }}），无需重试，也未产生额外模型请求。
      </p>
      <p v-if="retainedSummary" class="config-generation__retained">
        <strong>上一轮已成功 {{ retainedSummary.succeededQuestions }} 题</strong>
        / 共 {{ retainedSummary.totalQuestions }} 题；
        当前恢复任务：{{ statusCopy(job) }}。
      </p>

      <p
        v-if="terminal && outcome === 'complete' && taxonomyReviewCount > 0"
        class="config-generation__retained"
        role="status"
      >
        其中 {{ taxonomyReviewCount }} 道题的知识标签需要稍后重试或人工归并；评分依据不受影响，未知词尚未写入正式标签。
      </p>
      <AppButton
        v-if="terminal && outcome === 'complete' && !completeSuccess && !importLayout"
        name="进入评分标准编辑"
        variant="primary"
        class="config-generation__primary"
        @click="continueToEditor"
      >{{ importLayout ? '导入成绩' : '检查本场赋分' }}</AppButton>

      <div
        v-if="terminal && outcome === 'partial' && uncertainQuestionIds.length > 0"
        class="config-generation__partial"
      >
        <p>
          <strong>已完成 {{ generatedCount }} / {{ totalQuestionCount }} 道题。</strong>
          {{ uncertainQuestionIds.join('、') }} 的请求发生超时或连接中断，本机无法确认最终结果。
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
          <strong>失败 {{ failedCount }} 道题</strong>，已成功 {{ generatedCount }} 道题。
          <template v-if="retryable">已通过批次保存在本机；失败题补齐并完整入库后才会统一赋分。</template>
        </p>
        <fieldset v-if="retryable">
          <legend>选择要重试的失败批次</legend>
          <TCheckbox v-for="batch in failedBatches" :key="batch.batch_id" :checked="selectedFailed.includes(batch.batch_id)" @change="checked => selectedFailed = checked ? [...selectedFailed, batch.batch_id] : selectedFailed.filter(value => value !== batch.batch_id)" :value="batch.batch_id" :aria-label="`选择失败批次 ${batch.batch_id}`">

            <span>
              {{ batch.batch_id }}（{{ batch.question_ids.join('、') }}）：
              {{ failureCategoryCopy(batch.category) }}
              <small v-if="batch.error">{{ batch.error }}</small>
            </span>
          </TCheckbox>
        </fieldset>
        <div class="config-generation__failure-actions">
          <AppButton v-if="retryable" name="重试所选批次" variant="primary" :disabled="submitting || workspacePending || selectedFailed.length === 0" @click="retrySelected()">
            重试所选失败题
          </AppButton>
          <AppButton name="重新分析全部题目" variant="secondary" :disabled="submitting || workspacePending" @click="restartAnalysis">
            重新分析全部题目
          </AppButton>
        </div>
      </div>

      <div v-if="['succeeded', 'failed', 'cancelled'].includes(job.status) && outcome === 'partial' && failedBatches.length === 0 && scoreAllocationPending && !intakeBlocked" class="config-generation__partial">
        <p>
          <strong>
            {{ totalQuestionCount || generatedCount }} 道题
            <template v-if="totalBatchCount">、共 {{ totalBatchCount }} 个批次</template>
            的生成结果已经保存在本机。
          </strong>
          <template v-if="scoreAllocationFailed">本地统一配分没有成功；没有发布评分依据。</template>
          <template v-else>尚未完成统一配分。</template>
        </p>
        <p v-if="scoreAllocationError" class="config-generation__error" role="alert">
          <strong>{{ failureCategoryCopy(scoreAllocationFailureCategory) }}</strong>：
          {{ scoreAllocationError }}
        </p>
        <AppButton name="重新进行统一配分" variant="primary" :disabled="submitting || workspacePending" @click="retrySelected(true)">
          重新进行统一配分
        </AppButton>
      </div>

      <div v-if="['failed', 'cancelled'].includes(job.status) && outcome === 'complete'" class="config-generation__partial">
        <p>全部批次已保存，继续时只在本地配分，不调用模型。</p>
        <AppButton name="继续统一配分" variant="primary" :disabled="submitting || workspacePending" @click="retrySelected(true)">
          继续统一配分
        </AppButton>
      </div>
      <p
        v-if="job.status === 'failed' && outcome !== 'partial' && outcome !== 'complete'"
        class="config-generation__error"
        role="alert"
      >
        <strong>评分标准生成失败。</strong>
        <span v-if="failureDetail">{{ failureDetail }}</span>
        模型请求、返回格式或本地处理没有完成，因此没有发布任何新评分标准。
      </p>

      <AppButton
        v-if="job.status === 'failed' && outcome !== 'partial' && outcome !== 'complete'"
        name="重新生成"
        variant="primary"
        class="config-generation__primary"
        :disabled="submitting || workspacePending"
        @click="startGeneration()"
      >重新生成</AppButton>
      </div>
    </div>

    <div v-if="syncError" class="config-generation__warning" role="alert">
      <span>任务状态暂时无法更新，已保留上次进度。</span>
      <AppButton name="重新同步" variant="secondary" @click="configStore.jobId !== null && jobStore.refresh(configStore.jobId)">重新同步</AppButton>
    </div>
    <div v-if="editorError" class="config-generation__warning" role="alert">
      <span>{{ editorError }}</span>
      <AppButton v-if="job" name="重新读取评分依据" variant="secondary" @click="reloadEditor(job)">重新读取评分依据</AppButton>
    </div>
    <div v-if="requestError || submissionUnknown" class="config-generation__error" role="alert">
      <span>{{ requestError || '有一次生成类请求的结果尚未确认。' }}</span>
      <AppButton
        v-if="submissionUnknown"
        name="重新核对生成任务"
        variant="secondary"
        :disabled="submitting"
        @click="reconcileUnknownSubmission"
      >重新核对</AppButton>
    </div>
    </div>

    <Teleport :to="actionSlotTarget ?? 'body'" :disabled="actionSlotTarget === null">
    <footer v-if="importLayout" class="import-sticky-bar import-action-bar">
      <progress v-if="active" class="import-action-bar__progress" :value="progress" max="1" aria-label="分析与入库进度" />
      <div class="import-sticky-bar__body">
        <template v-if="job === null">
          <p class="import-sticky-bar__status">
            <span class="import-scope-row__count"><strong>{{ includedSourceQuestionCount }}</strong> 道题</span>
            <label class="import-scope-row__volume">
              <span>教材册别</span>
              <TSelect v-select-input class="app-select" v-model="selectedVolumeId" :disabled="curriculumLoading || active" @change="requestError = ''; volumeManuallyChanged = true">
                <TOption value="" label="请选择" />
                <TOption v-for="volume in curriculum?.volumes ?? []" :key="volume.id" :value="volume.id" :label="volume.label" :title="[volume.label, volume.textbook_version].filter(Boolean).join(' · ')" />
              </TSelect>
            </label>
            <span v-if="reusablePreviewCount > 0" class="import-scope-row__reuse">{{ reusablePreviewCount }} 题复用题库分析</span>
            <span v-if="curriculumError" role="alert">{{ curriculumError }}
              <AppButton variant="secondary" size="small" @click="loadCurriculum">重试读取教材</AppButton>
            </span>
          </p>
          <p class="import-sticky-bar__sub" :class="{ 'is-warning': generationBlockReason }">
            <Info v-if="!generationBlockReason" aria-hidden="true" />{{ generationBlockReason || '开始后先显示费用预估，确认后才发送模型请求' }}
          </p>
        </template>
        <template v-else-if="active">
          <p class="import-sticky-bar__status">
            <LoaderCircle class="config-generation__state-icon--running" aria-hidden="true" />
            <strong>{{ statusCopy(job) }}</strong>
            <span>{{ questionStatusCopy }}</span>
            <span>{{ Math.round(progress * 100) }}%</span>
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
        <template v-else-if="completeSuccess || (terminal && outcome === 'complete')">
          <p class="import-sticky-bar__status is-success">
            <CircleCheck aria-hidden="true" />
            <span>{{ totalQuestionCount }} 道题已分析并入库 · 判定依据已生成</span>
          </p>
          <p class="import-sticky-bar__sub">分析通过 {{ passedStateCount }} · 已入库 {{ safeCount(job.result.question_bank_imported_count) }} · 复用分析 {{ analysisReusedIds.length }} · 需处理 {{ redStateCount }}</p>
        </template>
        <template v-else>
          <p class="import-sticky-bar__status is-warning">
            <CircleAlert aria-hidden="true" />
            <span>分析未全部完成</span>
            <a href="" @click.prevent="scrollToGeneration">查看原因</a>
          </p>
        </template>
      </div>
      <div class="import-sticky-bar__actions">
        <AppButton v-if="active && job && !job.cancel_requested" name="取消生成" variant="ghost" :disabled="workspacePending" @click="jobStore.cancel(job.id)">取消任务</AppButton>
        <AppButton
          v-if="job === null"
          name="开始生成"
          variant="primary"
          :disabled="!generationAvailable || curriculumLoading || selectedVolume === null || submitting || workspacePending"
          :loading="submitting"
          @click="startGeneration()"
        >开始分析并入库</AppButton>
        <AppButton
          v-else-if="canResumeIntake && intakeLinkPlan"
          name="补齐入库资料"
          variant="primary"
          :disabled="submitting || workspacePending"
          @click="completeIntakeMaterials"
        >补齐入库资料</AppButton>
        <AppButton
          v-else-if="canResumeIntake"
          name="继续入库并赋分"
          variant="primary"
          :disabled="submitting || workspacePending"
          @click="retrySelected(true)"
        >继续保存入库资料</AppButton>
        <AppButton
          v-else-if="!intakeBlocked && (completeSuccess || (terminal && outcome === 'complete'))"
          name="进入评分标准编辑"
          variant="primary"
          @click="continueToEditor"
        >下一步：导入成绩</AppButton>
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
.config-generation__flow { display: grid; gap: 2px; margin: var(--space-2) 0 0; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__flow strong { color: var(--color-text-primary); font-weight: var(--font-weight-medium); }
.config-generation__blocking-reason { margin: var(--space-2) 0 0; color: var(--color-warning); font-size: var(--font-size-caption); }
.config-generation__volume,
.config-generation__metadata { margin: 0 0 var(--space-3); padding: var(--space-3) var(--space-4); border: var(--border-width) solid var(--border); border-radius: var(--radius-control); background: var(--card); }
.config-generation__volume { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); color: var(--color-text-secondary); }
.config-generation__metadata { display: grid; grid-template-columns: minmax(0, 1fr) minmax(16rem, 0.65fr) auto; align-items: end; gap: var(--space-3); }
.config-generation__metadata--volume { margin-block: var(--space-4); }
.config-generation__volume-ready { align-self: end; padding-block: var(--space-2); color: var(--color-success); font-weight: var(--font-weight-medium); }
.config-generation__metadata p { margin: var(--space-1) 0 0; color: var(--color-text-secondary); }
.config-generation__metadata label { display: grid; gap: var(--space-1); }
.config-generation__metadata .app-select { --app-control-height: var(--control-height-default); }
.config-generation__link { min-height: auto; padding: 0; border: 0; background: transparent; color: var(--color-accent); }
.config-generation__candidate-note { margin: var(--space-2) 0 0; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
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
.config-generation__console { position: sticky; z-index: 7; bottom: 0; display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-2); margin-block-start: var(--space-3); padding: var(--space-2) var(--space-3); border: var(--border-width) solid var(--color-border-default); border-radius: var(--radius-control); background: color-mix(in srgb, var(--color-bg-surface) 94%, transparent); box-shadow: 0 -4px 16px color-mix(in srgb, var(--color-accent-active) 8%, transparent); backdrop-filter: blur(8px); }
.config-generation__console-volume { display: inline-flex; align-items: center; gap: var(--space-2); font-size: var(--font-size-caption); font-weight: var(--font-weight-medium); }
.config-generation__console-volume .app-select { --app-control-height: var(--control-height-default); max-width: 180px; }
.config-generation__console-count { margin-inline-start: auto; color: var(--color-text-secondary); font-size: var(--font-size-caption); white-space: nowrap; }
.config-generation__console-reuse { color: var(--color-accent); font-size: var(--font-size-caption); white-space: nowrap; }
.config-generation__job p { margin: 0 0 var(--space-3); color: var(--color-text-secondary); }
.config-generation__job .config-generation__retained { padding: var(--space-3); border-radius: var(--radius-control); background: var(--color-success-subtle); color: var(--color-text-primary); }
.config-generation__partial { padding-block: var(--space-3); border-block-start: var(--border-width) solid var(--color-border-subtle); }
.config-generation__intake-alert { margin-block-start: var(--space-4); padding: 0; border: 0; color: var(--color-text-primary); }
.config-generation__intake-alert p { margin: 0 0 var(--space-3); line-height: 1.6; }
.config-generation__intake-counts { display: flex; flex-wrap: wrap; gap: var(--space-6); margin: 0 0 var(--space-4); padding-block: var(--space-3); border-block: var(--border-width) solid var(--color-border-subtle); }
.config-generation__intake-counts > div { display: grid; gap: var(--space-1); }
.config-generation__intake-counts dt { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__intake-counts dd { margin: 0; font-size: var(--font-size-body); font-variant-numeric: tabular-nums; }
.config-generation__job .config-generation__intake-reason { color: var(--color-text-primary); font-size: var(--font-size-dense); }
.config-generation__intake-details { margin-block-end: var(--space-4); color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__intake-details summary { width: fit-content; cursor: pointer; }
.config-generation__intake-details p { margin-block-start: var(--space-2); max-width: 70ch; }
.config-generation__resume { display: flex; flex-wrap: wrap; align-items: center; gap: var(--space-3); }
.config-generation__resume span { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.config-generation__body:not(.import-details-panel) { display: contents; }
.import-generation .config-generation__intake-counts { display: grid; gap: 0; margin-block: 0 var(--space-4); padding: 0; border: 0; }
.import-generation .config-generation__intake-counts > div { display: flex; align-items: baseline; justify-content: space-between; gap: var(--space-5); padding-block: var(--space-3); border-block-end: var(--border-width) solid var(--color-border-subtle); }
.import-generation .config-generation__intake-counts dt { font-size: var(--font-size-dense); }
.import-generation .config-generation__intake-counts dd { flex: none; font-size: var(--font-size-dense); font-weight: var(--font-weight-medium); }
.import-generation .config-generation__intake-counts .is-incomplete { color: var(--color-warning); }
.import-generation .config-generation__intake-reason .app-button { min-height: var(--control-height-small); padding-inline: 0; color: var(--color-accent); text-decoration: underline; text-underline-offset: 3px; }
.import-generation .config-generation__intake-details p { overflow-wrap: anywhere; }
.import-generation .config-generation__resume { align-items: flex-start; flex-direction: column; gap: var(--space-2); }
@keyframes generation-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .config-generation__state-icon--running { animation: none; } }
.config-generation__partial fieldset { display: flex; flex-wrap: wrap; gap: var(--space-3); margin: 0 0 var(--space-3); padding: var(--space-3); border: var(--border-width) solid var(--color-border-subtle); border-radius: var(--radius-control); }
.config-generation__partial label { display: inline-flex; align-items: center; gap: var(--space-2); }
.config-generation__warning,
.config-generation__error { margin: var(--space-3) 0 0; padding: var(--space-3) var(--space-4); }
.config-generation__warning { display: flex; align-items: center; justify-content: space-between; gap: var(--space-3); border-radius: var(--radius-control); background: var(--color-warning-subtle); }
.config-generation__error { border-radius: var(--radius-control); background: var(--color-danger-subtle); color: var(--color-danger); }
@media (max-width: 820px) {
  .config-generation__metadata { grid-template-columns: 1fr; align-items: stretch; }
}
</style>
