import { computed, ref, shallowRef } from 'vue'
import { defineStore } from 'pinia'
import { readLocalPreference, writeLocalPreference } from '../lib/local-preferences'

import { isPositiveInteger, requireSessionId } from '../api/validation'
import { ApiError, isAmbiguousWriteError } from '../api/errors'
import {
  fetchConfigWorkspace,
  fetchActiveConfigSource,
  fetchActiveSourceDuplicates,
  fetchConfigEditor,
  fetchConfigSource,
  fetchLatestConfigGenerationJob,
  fetchConfigGenerationPreview,
  QUESTION_TYPES,
  type ConfigGenerationRequest,
  type ConfigSourceDuplicateItem,
  type GenerationMode,
  type ConfigEditorCommand,
  type ConfigEditorRow,
  type ConfigEditorEdit,
  type ConfigEditorIssue,
  type ConfigEditorResponse,
  type ConfigEditorSaveRequest,
  type ConfigEditorSaveResponse,
  type ConfigMappingStatus,
  type ConfigSource,
  type ConfigQuestionGenerationState,
  type ConfigAmbiguousAssetDecision,
  type QuestionDecision,
} from '../api/config-workspace'
import { jobApi, TERMINAL_JOB_STATUSES, type JobResponse } from '../api/jobs'
import { useJobStore } from './jobs'
import { chapterTypeCostNote } from '../api/chapter-plan'
import { useConfirm } from '../composables/useConfirm'

export type ExamAnalysisPreview = Awaited<ReturnType<typeof fetchConfigGenerationPreview>>

export function authorizeExamLinks(request: ConfigGenerationRequest, preview: ExamAnalysisPreview, retryLinks: boolean): void {
  const { duplicate_reanalysis_question_ids: duplicateIds, example_review_request_limit: reviewLimit, ...chapterPlan } = preview
  request.example_review_request_limit = reviewLimit
  const plan = chapterPlan.link_plan
  request.reanalyze_duplicate_ids = duplicateIds
  if (chapterPlan.planned_requests) request.chapter_type_authorization = { ...chapterPlan, confirmed: true, request_limit: chapterPlan.planned_requests }
  request.link_authorization = { ...plan, confirmed: true, ...(retryLinks && plan.request_limit ? { retry_timeouts_twice: true } : {}) }
}

export function duplicateReanalysisNote(ids: string[], attempts: number): string {
  return ids.length ? `已确认同题但旧评分资料不可复用，共 ${ids.length} 题（${ids.join('、')}）。这些题将按本卷材料分析，最多 ${ids.length * attempts} 次请求，计入本次首次分析上限。` : ''
}

export const examScoreNote = '默认在本机配满 100 分，整题、小问和步骤都用整数。各题标分完整且含有效步骤分时保留原卷总分和步骤分，其余按卷面分值和作答任务分配。'

export function exampleReviewNote(plan: ExamAnalysisPreview): string {
  const limit = plan.example_review_request_limit
  return limit ? `未逐步标分的新解答题（含随卷答案）会自动匹配题库范例合批比对，最多增加 ${limit} 次请求。没有范例就跳过，比对失败沿用首轮结果，不重试。` : ''
}

export function originalScoreOption(request: ConfigGenerationRequest) {
  return {
    label: '按原卷标分赋分。保留原卷分值，标分完整时沿用原卷满分。缺少的分值最多请求模型 1 次。',
    checked: false,
    onChange: (checked: boolean) => { request.use_printed_scores = checked },
  }
}

export async function confirmExamAnalysis(
  sessionId: number, request: ConfigGenerationRequest, label: string, allocateScores = false,
): Promise<boolean> {
  const preview = await fetchConfigGenerationPreview(sessionId, request)
  const plan = preview.link_plan
  let retryTimeouts = true
  const { confirm } = useConfirm()
  const redo = request.decisions?.filter(item => !item.excluded && item.bank_match === 'reanalyze')
    .map(item => item.question_id) ?? []
  const redoScope = redo.length ? `按本卷材料重新分析 ${redo.join('、')}，其他可复用题沿用旧分析。` : ''
  const stages = `首次分析后自动补关联，最多 ${plan.request_limit} 次。仍缺分类时自动查六册词表，最多 ${plan.classification_request_limit} 次。`
  const options = allocateScores ? [originalScoreOption(request)] : []
  if (plan.request_limit) options.push({
    label: `补关联和查六册词表时，超时后每批最多重试 2 次。含重试上限分别为 ${plan.request_limit * 3} 和 ${plan.classification_request_limit * 3} 次。超时请求也可能计费。`,
    checked: true, onChange: (checked) => { retryTimeouts = checked },
  })
  const scoreScope = exampleReviewNote(preview) + (allocateScores ? examScoreNote : '')
  if (!await confirm({
    title: `确认${label}？`, confirmLabel: label,
    message: `${redoScope}${duplicateReanalysisNote(preview.duplicate_reanalysis_question_ids, 3)}本次共 ${plan.question_count} 道题，首次分析最多 ${preview.analysis_request_estimate} 次请求。每次超时后最多再试 2 次，含重试最多 ${preview.analysis_request_estimate * 3} 次。超时请求也可能计费。${stages}${chapterTypeCostNote(preview)}${scoreScope}按实际请求计费。`,
    options,
  })) return false
  if (allocateScores) request.score_allocation_request_limit = request.use_printed_scores ? 1 : 0
  request.retry_analysis_timeouts = true
  authorizeExamLinks(request, preview, retryTimeouts)
  return true
}

export const CONFIG_WORKSPACE_STORAGE_KEY = 'ai-grading:config-workspace:v1'
export type ConfigPhase = 'draft' | 'source' | 'generation' | 'editor'

export interface PersistedConfigWorkspace {
  expectedQuestionCount?: number
  sessionId: number
  phase: ConfigPhase
  sourceId: string | null
  sourceRevision: string | null
  jobId: number | null
  decisions: QuestionDecision[]
  assetDecisions?: ConfigAmbiguousAssetDecision[]
  generationSummary?: ConfigGenerationSummary
  pendingGenerationMode?: GenerationMode
  pendingJobRequestToken?: string
  pendingJobRequestKind?: 'generate' | 'retry' | 'refine'
  pendingEvidenceOperationId?: string
}

export interface ConfigGenerationSummary {
  totalQuestions: number
  succeededQuestions: number
  failedQuestions: number
}

export type ConfigSaveStatus = 'idle' | 'saving' | 'checking' | 'success' | 'unchanged'
  | 'conflict' | 'failure' | 'unknown' | 'newer_revision' | 'same_revision' | 'bank_saved'

export interface ConfigEditorContextToken {
  sessionId: number | null
  sourceRevision: string | null
  editorRevision: string | null
  generation: number
}

interface ConfigEditorSaveOperation {
  scoresOnly?: boolean
  context: ConfigEditorContextToken
  sessionId: number
  request: ConfigEditorSaveRequest
  evidenceOperationId?: string
}

// Match the default projected by the server when a teacher clears the custom rule.
const DEFAULT_FINAL_ANSWER_RULE = '一般解答题需要写出最终答或明确结论；未写答/结论不完整，酌情扣1分'

function evidenceOperationId(request: ConfigEditorSaveRequest): string | undefined {
  for (const command of request.commands) {
    if (command.kind === 'replace_question_structure' && command.sync_evidence) return command.sync_evidence.operation_id
  }
}

export function generationConfigSaved(job: JobResponse | null): boolean {
  // An obsolete task can still record that it published an earlier revision.
  return job !== null && job.result.outcome !== 'stale' && (job.result.config_saved === true
    || (job.result.config_saved === undefined && job.status === 'succeeded' && job.result.outcome === 'complete'))
}

export function publishedGenerationId(job: JobResponse | null): number | null {
  return job !== null && (TERMINAL_JOB_STATUSES.has(job.status) || job.result.classification_running === true)
    && generationConfigSaved(job) ? job.id : null
}

export function editableGenerationId(job: JobResponse | null): number | null {
  return job?.result.scoring_draft_available === true
    ? job.id : publishedGenerationId(job)
}

export function configMappingStatus(value: unknown): ConfigMappingStatus | null {
  return value === 'not_present' || value === 'refreshed' || value === 'reconfirm_required' ? value : null
}

function editorReflectsRequest(
  response: ConfigEditorResponse, request: ConfigEditorSaveRequest, originalRows: readonly ConfigEditorRow[],
): boolean {
  if (!response.configured || response.revision === request.revision) return false
  if (!request.commands.every(command => {
    if (command.kind !== 'replace_question_structure') return false
    const rows = response.rows.filter(row => row.question_id === command.question_id)
    const operationId = command.sync_evidence?.operation_id
    const parts = command.parts.flatMap(part => {
      const partId = part.part_id.trim()
      const savedPartId = command.parts.length === 1 && partId === 'P1' ? command.question_id
        : /^P\d+$/.test(partId) ? `${command.question_id}(${partId})` : partId
      return part.steps.map(step => ({ ...step, partId, savedPartId }))
    })
    return rows.length === parts.length && parts.every(step => rows.some(row =>
      (row.part_id === step.partId || row.part_id === step.savedPartId)
      && row.step_id === step.step_id.trim() && row.score === step.score
      && row.core_goal === step.core_goal.trim()
      && (operationId === undefined || row.evidence?.operation_id === operationId)))
  })) return false

  const rows = new Map(response.rows.map(row => [row.row_id, row]))
  const previousRows = new Map(originalRows.map(row => [row.row_id, row]))
  let hasVerifiableChange = request.commands.length > 0
  return request.edits.every(edit => {
    const row = rows.get(edit.row_id)
    return row !== undefined && Object.entries(edit).every(([field, value]) => {
      if (field === 'row_id' || field === 'suggested_score' || (value === null && field !== 'answer_only_max_score')) return true
      if (['choice', 'fill_blank'].includes(row.question_type)
        && (field === 'require_final_answer' || field === 'final_answer_rule')) return false
      let wanted = typeof value === 'string' ? value.trim()
        : Array.isArray(value) ? [...new Set(value.map(item => item.trim()).filter(Boolean))] : value
      if (field === 'final_answer_rule' && wanted === '') {
        wanted = DEFAULT_FINAL_ANSWER_RULE
      }
      const fieldKey = field as keyof ConfigEditorRow
      const matches = JSON.stringify(row[fieldKey]) === JSON.stringify(wanted)
      if (matches && JSON.stringify(previousRows.get(edit.row_id)?.[fieldKey]) !== JSON.stringify(wanted)) {
        hasVerifiableChange = true
      }
      return matches
    })
  }) && hasVerifiableChange
}

export type ConfigSourceLoader = (
  sessionId: number,
  sourceId: string,
  signal?: AbortSignal,
) => Promise<ConfigSource>

export interface ConfigWorkspaceHydrationDependencies {
  loadActiveSource: (sessionId: number) => Promise<ConfigSource>
  loadSource: ConfigSourceLoader
  loadJob: (jobId: number, signal?: AbortSignal) => Promise<JobResponse>
  loadLatestJob: typeof fetchLatestConfigGenerationJob
  loadEditor: typeof fetchConfigEditor
}

const phases = new Set<ConfigPhase>(['draft', 'source', 'generation', 'editor'])

function validSourceId(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{32}$/.test(value)
}

function validRevision(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= 256
}

function validDecision(value: unknown): value is QuestionDecision {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const item = value as Record<string, unknown>
  const allowedKeys = new Set([
    'question_id',
    'excluded',
    'question_type',
    'answer_confirmed',
    'answer_override',
    'bank_match',
    'bank_question_id',
  ])
  if (Object.keys(item).some((key) => !allowedKeys.has(key))) return false
  if (item.question_type !== undefined
    && !(QUESTION_TYPES as readonly string[]).includes(String(item.question_type))) return false
  if (item.answer_confirmed !== undefined && typeof item.answer_confirmed !== 'boolean') return false
  if (item.answer_override !== undefined && item.answer_override !== null
    && typeof item.answer_override !== 'string') return false
  if (item.bank_match !== undefined && item.bank_match !== null
    && !['same', 'different', 'reanalyze'].includes(String(item.bank_match))) return false
  if (item.bank_question_id !== undefined && item.bank_question_id !== null
    && (!Number.isInteger(item.bank_question_id)
      || (item.bank_question_id as number) <= 0)) return false
  if (item.bank_match === 'same'
    && (!Number.isInteger(item.bank_question_id)
      || (item.bank_question_id as number) <= 0)) return false
  return typeof item.question_id === 'string'
    && typeof item.excluded === 'boolean'
}

function safePersistedDecision(decision: QuestionDecision): QuestionDecision {
  // Legacy answer/type fields stay transient (they carry answer text); the
  // bank-match verdict is metadata and safe to persist across reload.
  const safe: QuestionDecision = {
    question_id: decision.question_id,
    excluded: decision.excluded,
  }
  if (decision.bank_match !== undefined) safe.bank_match = decision.bank_match
  if (decision.bank_question_id !== undefined) safe.bank_question_id = decision.bank_question_id
  return safe
}

function validAssetDecision(value: unknown): value is ConfigAmbiguousAssetDecision {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const item = value as Record<string, unknown>
  if (typeof item.candidate_id !== 'string' || !/^[AP][1-9]\d{0,3}$/.test(item.candidate_id)) return false
  if (item.action === 'ignore') {
    return Object.keys(item).sort().join(',') === 'action,candidate_id'
  }
  return item.action === 'bind'
    && Object.keys(item).sort().join(',') === 'action,asset_kind,candidate_id,question_id'
    && typeof item.question_id === 'string'
    && ['question', 'answer'].includes(String(item.asset_kind))
}

function validGenerationSummary(value: unknown): value is ConfigGenerationSummary {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const item = value as Record<string, unknown>
  if (Object.keys(item).sort().join(',') !== 'failedQuestions,succeededQuestions,totalQuestions') {
    return false
  }
  return [item.totalQuestions, item.succeededQuestions, item.failedQuestions]
    .every((count) => Number.isSafeInteger(count) && Number(count) >= 0)
    && Number(item.succeededQuestions) + Number(item.failedQuestions) <= Number(item.totalQuestions)
}

function parsePersisted(raw: string | null): PersistedConfigWorkspace | null {
  if (!raw) return null
  try {
    const value: unknown = JSON.parse(raw)
    if (typeof value !== 'object' || value === null || Array.isArray(value)) return null
    const item = value as Record<string, unknown>
    const requiredKeys = ['sessionId', 'phase', 'sourceId', 'sourceRevision', 'jobId', 'decisions']
    const allowedKeys = new Set([
      ...requiredKeys, 'generationSummary', 'pendingGenerationMode',
      'pendingJobRequestToken', 'pendingJobRequestKind',
      'assetDecisions', 'pendingEvidenceOperationId', 'expectedQuestionCount',
    ])
    if (!requiredKeys.every((key) => key in item)
      || Object.keys(item).some((key) => !allowedKeys.has(key))) return null
    if (!isPositiveInteger(item.sessionId) || typeof item.phase !== 'string'
      || !phases.has(item.phase as ConfigPhase)
      || (item.sourceId !== null && !validSourceId(item.sourceId))
      || (item.sourceRevision !== null && !validRevision(item.sourceRevision))
      || (item.jobId !== null && !isPositiveInteger(item.jobId))
      || !Array.isArray(item.decisions) || !item.decisions.every(validDecision)
      || ('assetDecisions' in item && (
        !Array.isArray(item.assetDecisions) || !item.assetDecisions.every(validAssetDecision)
      ))
      || ('pendingGenerationMode' in item
        && !['batched', 'per_question', 'whole_document', 'refine']
          .includes(String(item.pendingGenerationMode)))
      || ('pendingJobRequestToken' in item
        && !/^[0-9a-f]{32}$/.test(String(item.pendingJobRequestToken)))
      || ('pendingJobRequestKind' in item
        && !['generate', 'retry', 'refine'].includes(String(item.pendingJobRequestKind)))
      || ('pendingEvidenceOperationId' in item && (typeof item.pendingEvidenceOperationId !== 'string'
        || !/^[\w-]{1,100}$/.test(item.pendingEvidenceOperationId)))
      || ('generationSummary' in item && !validGenerationSummary(item.generationSummary))) return null
    if (('pendingJobRequestToken' in item) !== ('pendingJobRequestKind' in item)) return null
    if ((item.sourceId === null) !== (item.sourceRevision === null)) return null
    if ('expectedQuestionCount' in item && (!isPositiveInteger(item.expectedQuestionCount)
      || Number(item.expectedQuestionCount) > 500 || !item.sourceId)) return null
    if ('pendingGenerationMode' in item && item.pendingGenerationMode !== 'batched') {
      item.pendingGenerationMode = 'batched'
    }
    return item as unknown as PersistedConfigWorkspace
  } catch {
    return null
  }
}

function isNotFound(error: unknown): boolean {
  return error instanceof ApiError && error.kind === 'not_found'
}

function isSourceChanged(error: unknown): boolean {
  return error instanceof ApiError && error.status === 409
    && error.code === 'config_source_changed'
}

const editableIssueFields = new Set([
  'score',
  'core_goal',
  'equivalent_rules',
  'standard_answer',
  'accepted_answers',
  'answer_only_max_score',
  'require_final_answer',
  'required_elements',
  'deduction_rules',
  'part_deduction_rules',
  'equation_policy',
  'final_answer_rule',
])

function safeServerIssue(value: unknown): value is ConfigEditorIssue {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return false
  const issue = value as Record<string, unknown>
  if (Object.keys(issue).sort().join(',') !== 'code,field,message,row_id,severity') return false
  if (typeof issue.code !== 'string' || !/^[a-z][a-z0-9_]{0,99}$/.test(issue.code)
    || (issue.severity !== 'error' && issue.severity !== 'warning')
    || (issue.row_id !== null && (typeof issue.row_id !== 'string'
      || issue.row_id.length < 1 || issue.row_id.length > 256 || /[\\/\u0000-\u001f]/.test(issue.row_id)))
    || typeof issue.field !== 'string' || !/^[a-z][a-z0-9_]{0,99}$/.test(issue.field)
    || typeof issue.message !== 'string' || issue.message.length < 1 || issue.message.length > 2_000
    || /[\u0000-\u0008\u000b\u000c\u000e-\u001f]/.test(issue.message)
    || /(?:[a-z]:[\\/]|\\\\|file:\/\/|\/(?:home|users|tmp|var)\/|traceback)/i.test(issue.message)) {
    return false
  }
  return true
}

function jobBelongsTo(job: JobResponse, sessionId: number, candidate: PersistedConfigWorkspace): boolean {
  if (job.job_type !== 'config_generation' || job.payload.session_id !== sessionId) return false
  if ('source_id' in job.payload && job.payload.source_id !== candidate.sourceId) return false
  if ('source_revision' in job.payload && job.payload.source_revision !== candidate.sourceRevision) return false
  return true
}


export const useConfigWorkspaceStore = defineStore('config-workspace', () => {
  const sessionId = ref<number | null>(null)
  const phase = ref<ConfigPhase>('draft')
  const sourceId = ref<string | null>(null)
  const sourceRevision = ref<string | null>(null)
  const jobId = ref<number | null>(null)
  const decisions = ref<QuestionDecision[]>([])
  const assetDecisions = ref<ConfigAmbiguousAssetDecision[]>([])
  // 原卷和已发布评分依据按版本整份替换，教师的改动保存在独立的编辑列表中。
  const source = shallowRef<ConfigSource | null>(null)
  const teacherCount = ref<{ sourceId: string; revision: string; count: number } | null>(null)
  const expectedQuestionCount = computed(() => teacherCount.value?.sourceId === sourceId.value
    && teacherCount.value?.revision === sourceRevision.value ? teacherCount.value?.count : undefined)

  function setExpectedQuestionCount(count: number): void {
    teacherCount.value = sourceId.value && sourceRevision.value && isPositiveInteger(count) && count <= 500
      ? { sourceId: sourceId.value, revision: sourceRevision.value, count } : null
    generationContext += 1
    persistSafeIndex()
  }
  const questionStates = ref<ConfigQuestionGenerationState[]>([])
  const editor = shallowRef<ConfigEditorResponse | null>(null)
  const editorEdits = ref<ConfigEditorEdit[]>([])
  const editorCommands = ref<ConfigEditorCommand[]>([])
  const serverIssues = ref<ConfigEditorIssue[]>([])
  const editorDirty = ref(false)
  const saveOperation = shallowRef<ConfigEditorSaveOperation | null>(null)
  const pendingEvidenceOperationId = ref<string | null>(null)
  const saveStatus = ref<ConfigSaveStatus>('idle')
  const saveFailureReason = ref('')
  const bankSaved = ref(false)
  const evidenceReceiptMissing = ref(false)
  const reconciledSave = ref(false)
  const savedStructureQuestionIds = ref<string[]>([])
  const mappingStatus = ref<ConfigMappingStatus | null>(null)
  const generationSummary = ref<ConfigGenerationSummary | null>(null)
  const pendingGenerationMode = ref<GenerationMode | null>(null)
  const pendingJobRequestToken = ref<string | null>(null)
  const pendingJobRequestKind = ref<'generate' | 'retry' | 'refine' | null>(null)
  const sourceLoading = ref(false)
  const sourceError = ref('')
  const sourceDuplicates = ref<ConfigSourceDuplicateItem[]>([])
  const duplicatesUnavailable = ref(false)
  let duplicatesRequest = 0
  let duplicatesIdentity: string | null = null
  let duplicatesFlight: { key: string; promise: Promise<void> } | null = null
  let sourceLoadGeneration = 0
  let hydrationRequest = 0
  let generationContext = 0
  let editorContextGeneration = 0
  let editorGenerationJobId: number | null = null
  let generationDraftApproval: ConfigEditorContextToken | undefined
  let requestedSourceId: string | null = null

  const hasDirtyEditor = computed(() => editorDirty.value)
  const hasPendingEditorSave = computed(() => saveOperation.value !== null || pendingEvidenceOperationId.value !== null)
  const autoSavingScores = computed(() => saveOperation.value?.scoresOnly === true && saveStatus.value === 'saving')
  const lastScoreRevision = ref('')
  const hasPendingSubmission = computed(() => pendingJobRequestToken.value !== null || hasPendingEditorSave.value)
  const editorDraftLocked = computed(() => hasPendingEditorSave.value
    && (saveStatus.value !== 'saving' || pendingEvidenceOperationId.value !== null))
  const effectiveEditorRows = computed(() => {
    if (!editorEdits.value.length) return editor.value?.rows ?? []
    const edits = new Map(editorEdits.value.map((edit) => [edit.row_id, edit]))
    return (editor.value?.rows ?? []).map((row) => {
      const edit = edits.get(row.row_id)
      return edit ? { ...row, ...Object.fromEntries(
        Object.entries(edit).filter(([key, value]) => key !== 'row_id'
          && (value !== null || key === 'answer_only_max_score')),
      ) } : row
    })
  })
  const effectiveQuestionScores = computed(() => {
    const questions = new Map<string, ConfigEditorRow[]>()
    for (const row of effectiveEditorRows.value) questions.set(row.question_id, [...(questions.get(row.question_id) ?? []), row])
    const scores = new Map<string, number | null>()
    for (const [questionId, rows] of questions) {
      const command = editorCommands.value.find(item => item.kind === 'replace_question_structure'
        && item.question_id === questionId)
      if (command?.kind === 'replace_question_structure') {
        scores.set(questionId, command.parts.reduce((total, part) => total
          + part.steps.reduce((subtotal, step) => subtotal + step.score, 0), 0))
      } else {
        scores.set(questionId, rows.some(row => row.score === null)
          ? rows[0]?.question_max_score ?? null : rows.reduce((sum, row) => sum + (row.score ?? 0), 0))
      }
    }
    return scores
  })
  const effectiveTotalScore = computed(() => {
    const maxima = [...effectiveQuestionScores.value.values()]
    return maxima.some(value => value === null) ? null : maxima.reduce<number>((sum, value) => sum + (value ?? 0), 0)
  })
  function canGenerateQuestions(targets?: readonly string[]): boolean {
    if (sessionId.value === null || source.value === null || sourceId.value === null
      || sourceRevision.value === null || source.value.questions.length === 0) return false
    const excluded = new Set(decisions.value.filter((item) => item.excluded)
      .map((item) => item.question_id))
    const resolvedCandidates = new Set(assetDecisions.value.map((item) => item.candidate_id))
    const selected = new Set((targets ?? source.value.questions.map(q => q.question_id)).filter(id => !excluded.has(id)))
    const uncertain = source.value.assets === undefined
      ? (source.value.ambiguous_assets ?? []).map(item => ({
        asset_id: item.candidate_id, candidate_question_ids: [item.previous_question_id, item.next_question_id],
      }))
      : source.value.assets.filter(item => item.assignment_state === 'uncertain')
    return selected.size > 0 && !uncertain.some(item => !resolvedCandidates.has(item.asset_id)
      && item.candidate_question_ids.some(id => selected.has(id)))
  }
  const canGenerate = computed(() => canGenerateQuestions())
  function derivePhase(): ConfigPhase {
    if (editor.value?.configured) return 'editor'
    if (jobId.value !== null) return 'generation'
    if (sourceId.value !== null) return 'source'
    return 'draft'
  }

  function safeSnapshot(): PersistedConfigWorkspace | null {
    if (sessionId.value === null) return null
    const snapshot: PersistedConfigWorkspace = {
      sessionId: sessionId.value,
      phase: derivePhase(),
      sourceId: sourceId.value,
      sourceRevision: sourceRevision.value,
      jobId: jobId.value,
      decisions: decisions.value.map(safePersistedDecision),
    }
    if (expectedQuestionCount.value !== undefined) snapshot.expectedQuestionCount = expectedQuestionCount.value
    if (assetDecisions.value.length > 0) {
      snapshot.assetDecisions = assetDecisions.value.map((item) => ({ ...item }))
    }
    if (generationSummary.value !== null) {
      snapshot.generationSummary = { ...generationSummary.value }
    }
    if (pendingGenerationMode.value !== null) {
      snapshot.pendingGenerationMode = pendingGenerationMode.value
    }
    if (pendingJobRequestToken.value !== null && pendingJobRequestKind.value !== null) {
      snapshot.pendingJobRequestToken = pendingJobRequestToken.value
      snapshot.pendingJobRequestKind = pendingJobRequestKind.value
    }
    if (pendingEvidenceOperationId.value !== null) snapshot.pendingEvidenceOperationId = pendingEvidenceOperationId.value
    return snapshot
  }

  function persistSafeIndex(): void {
    const snapshot = safeSnapshot()
    writeLocalPreference(CONFIG_WORKSPACE_STORAGE_KEY, snapshot === null ? null : JSON.stringify(snapshot))
  }

  function resetMemory(): void {
    generationContext += 1
    editorContextGeneration += 1
    generationDraftApproval = undefined
    source.value = null
    questionStates.value = []
    generationSummary.value = null
    editor.value = null
    editorGenerationJobId = null
    editorEdits.value = []
    editorCommands.value = []
    serverIssues.value = []
    resetSave()
    sourceLoading.value = false
    sourceError.value = ''
    sourceDuplicates.value = []
    duplicatesUnavailable.value = false
    duplicatesIdentity = null
    duplicatesFlight = null
    duplicatesRequest += 1
    requestedSourceId = null
    sourceLoadGeneration += 1
  }

  function forceClearWorkspace(): void {
    hydrationRequest += 1
    sessionId.value = null
    sourceId.value = null
    sourceRevision.value = null
    jobId.value = null
    pendingGenerationMode.value = null
    pendingJobRequestToken.value = null
    pendingJobRequestKind.value = null
    decisions.value = []
    assetDecisions.value = []
    phase.value = 'draft'
    resetMemory()
    writeLocalPreference(CONFIG_WORKSPACE_STORAGE_KEY, null)
  }

  function clearWorkspace(discardDirty = false): boolean {
    if (hasPendingSubmission.value) return false
    if (editorDirty.value && !discardDirty) return false
    forceClearWorkspace()
    editorDirty.value = false
    return true
  }

  function selectSession(id: number | null, discardDirty = false): boolean {
    if (id === null) return clearWorkspace(discardDirty)
    requireSessionId(id)
    if (sessionId.value === id) return true
    if (hasPendingSubmission.value) return false
    if (editorDirty.value && !discardDirty) return false
    hydrationRequest += 1
    sessionId.value = id
    sourceId.value = null
    sourceRevision.value = null
    jobId.value = null
    pendingGenerationMode.value = null
    pendingJobRequestToken.value = null
    pendingJobRequestKind.value = null
    decisions.value = []
    assetDecisions.value = []
    phase.value = 'draft'
    resetMemory()
    editorDirty.value = false
    persistSafeIndex()
    return true
  }

  function selectSource(id: string | null, discardDirty = false): boolean {
    if (id !== null && !validSourceId(id)) throw new Error('Invalid source id')
    if (hasPendingSubmission.value) return false
    if (editorDirty.value && !discardDirty) return false
    hydrationRequest += 1
    generationContext += 1
    generationDraftApproval = undefined
    sourceLoadGeneration += 1
    requestedSourceId = id
    sourceId.value = null
    sourceRevision.value = null
    source.value = null
    generationSummary.value = null
    jobId.value = null
    pendingGenerationMode.value = null
    pendingJobRequestToken.value = null
    pendingJobRequestKind.value = null
    decisions.value = []
    assetDecisions.value = []
    editor.value = null
    editorGenerationJobId = null
    editorEdits.value = []
    editorCommands.value = []
    serverIssues.value = []
    resetSave()
    editorDirty.value = false
    phase.value = 'draft'
    sourceDuplicates.value = []
    duplicatesUnavailable.value = false
    duplicatesIdentity = null
    duplicatesFlight = null
    duplicatesRequest += 1
    persistSafeIndex()
    return true
  }

  function discardEditorDraft(): void {
    if (hasPendingEditorSave.value) return
    editorContextGeneration += 1
    editorEdits.value = []
    editorCommands.value = []
    serverIssues.value = []
    editorDirty.value = false
    resetSave()
  }

  function resetSave(): void {
    saveOperation.value = null
    pendingEvidenceOperationId.value = null
    saveStatus.value = 'idle'
    saveFailureReason.value = ''
    bankSaved.value = false
    evidenceReceiptMissing.value = false
    reconciledSave.value = false
    savedStructureQuestionIds.value = []
    mappingStatus.value = null
  }

  function setSource(value: ConfigSource): void {
    if (sessionId.value !== value.session_id) throw new Error('Source session does not match')
    if (sourceId.value !== value.source_id || sourceRevision.value !== value.source_revision) {
      if (hasPendingEditorSave.value) return
      generationContext += 1
      editorContextGeneration += 1
      generationDraftApproval = undefined
      generationSummary.value = null
      duplicatesIdentity = null
      sourceDuplicates.value = []
    }
    requestedSourceId = null
    sourceId.value = value.source_id
    sourceRevision.value = value.source_revision
    source.value = value
    duplicatesUnavailable.value = false
    generationSummary.value = null
    phase.value = derivePhase()
    sourceError.value = ''
    persistSafeIndex()
    void loadSourceDuplicates()
  }

  function acceptUploadedSource(value: ConfigSource): void {
    if (sessionId.value !== value.session_id) throw new Error('Source session does not match')
    if (hasPendingEditorSave.value) return
    hydrationRequest += 1
    generationContext += 1
    editorContextGeneration += 1
    generationDraftApproval = undefined
    sourceLoadGeneration += 1
    requestedSourceId = null
    sourceId.value = value.source_id
    sourceRevision.value = value.source_revision
    source.value = value
    jobId.value = null
    pendingGenerationMode.value = null
    pendingJobRequestToken.value = null
    pendingJobRequestKind.value = null
    decisions.value = []
    assetDecisions.value = []
    editor.value = null
    editorGenerationJobId = null
    editorEdits.value = []
    editorCommands.value = []
    serverIssues.value = []
    resetSave()
    editorDirty.value = false
    sourceLoading.value = false
    sourceError.value = ''
    sourceDuplicates.value = []
    duplicatesUnavailable.value = false
    phase.value = 'source'
    persistSafeIndex()
    void loadSourceDuplicates()
  }

  function acceptScanRevision(value: ConfigSource, questionId: string): void {
    if (sessionId.value !== value.session_id || sourceId.value !== value.source_id || hasPendingEditorSave.value) return
    const count = expectedQuestionCount.value
    const decision = decisions.value.find(item => item.question_id === questionId)
    if (decision) {
      const { question_type, excluded } = decision
      decisions.value = decisions.value.filter(item => item.question_id !== questionId)
      if (question_type || excluded) {
        decisions.value.push({ question_id: questionId, excluded, question_type })
      }
    }
    setSource(value)
    if (count !== undefined) setExpectedQuestionCount(count)
  }

  // 查重只是提示信息：失败时记为暂不可用，不阻断页面任何操作。
  async function loadSourceDuplicates(
    loader: typeof fetchActiveSourceDuplicates = fetchActiveSourceDuplicates,
  ): Promise<void> {
    const expectedSessionId = sessionId.value
    const expectedSourceId = sourceId.value
    const expectedRevision = sourceRevision.value
    if (expectedSessionId === null || expectedSourceId === null
      || expectedRevision === null) return
    const key = `${expectedSessionId}:${expectedSourceId}:${expectedRevision}`
    if (duplicatesIdentity === key) return
    if (duplicatesFlight?.key === key) return duplicatesFlight.promise
    const request = ++duplicatesRequest
    const promise = (async () => {
      try {
        const result = await loader(expectedSessionId)
        if (request !== duplicatesRequest || sessionId.value !== expectedSessionId
          || sourceId.value !== expectedSourceId
          || sourceRevision.value !== expectedRevision) return
        if (result.source_id !== expectedSourceId
          || result.source_revision !== expectedRevision) return
        sourceDuplicates.value = result.items
        duplicatesIdentity = key
        duplicatesUnavailable.value = false
      } catch {
        if (request !== duplicatesRequest || sessionId.value !== expectedSessionId
          || sourceId.value !== expectedSourceId
          || sourceRevision.value !== expectedRevision) return
        sourceDuplicates.value = []
        duplicatesUnavailable.value = true
      } finally {
        if (duplicatesFlight?.key === key) duplicatesFlight = null
      }
    })()
    duplicatesFlight = { key, promise }
    return promise
  }

  function updateDecisions(value: QuestionDecision[]): void {
    if (source.value === null) return
    const knownIds = new Set(source.value.questions.map((question) => question.question_id))
    decisions.value = value.filter((decision) => knownIds.has(decision.question_id)
      && validDecision(decision)).map((decision) => ({ ...decision }))
    persistSafeIndex()
  }

  function updateAssetDecisions(value: ConfigAmbiguousAssetDecision[]): void {
    if (source.value === null) return
    const candidateIds = new Set([
      ...(source.value.assets ?? []).map((item) => item.asset_id),
      ...(source.value.ambiguous_assets ?? []).map((item) => item.candidate_id),
    ])
    const knownQuestionIds = new Set(source.value.questions.map((item) => item.question_id))
    const seen = new Set<string>()
    assetDecisions.value = value.filter((decision) => {
      if (!candidateIds.has(decision.candidate_id) || seen.has(decision.candidate_id)
        || !validAssetDecision(decision)) return false
      seen.add(decision.candidate_id)
      return decision.action === 'ignore'
        || knownQuestionIds.has(decision.question_id)
    }).map((item) => ({ ...item }))
    persistSafeIndex()
  }

  async function loadSource(
    expectedSessionId: number,
    expectedSourceId: string,
    loader: ConfigSourceLoader = fetchConfigSource,
  ): Promise<void> {
    const request = ++sourceLoadGeneration
    requestedSourceId = expectedSourceId
    sourceLoading.value = true
    sourceError.value = ''
    try {
      const loaded = await loader(expectedSessionId, expectedSourceId)
      if (request !== sourceLoadGeneration || sessionId.value !== expectedSessionId
        || requestedSourceId !== expectedSourceId) return
      if (loaded.session_id !== expectedSessionId || loaded.source_id !== expectedSourceId) {
        requestedSourceId = null
        persistSafeIndex()
        return
      }
      setSource(loaded)
    } catch (error) {
      if (request !== sourceLoadGeneration || sessionId.value !== expectedSessionId
        || requestedSourceId !== expectedSourceId) return
      if (isNotFound(error)) {
        requestedSourceId = null
        sourceId.value = null
        sourceRevision.value = null
        jobId.value = null
        persistSafeIndex()
      } else {
        sourceError.value = '试卷来源暂时无法读取，可以重新加载。'
      }
    } finally {
      if (request === sourceLoadGeneration) sourceLoading.value = false
    }
  }

  function setEditor(value: ConfigEditorResponse): void {
    if (hasPendingEditorSave.value) return
    if (sessionId.value !== null && value.session_id !== sessionId.value) return
    sessionId.value = value.session_id
    editor.value = value
    discardEditorDraft()
    phase.value = derivePhase()
    persistSafeIndex()
  }

  function captureGenerationContext(): number {
    return generationContext
  }

  function attachJob(
    id: number,
    context: number,
    retainedSummary?: ConfigGenerationSummary,
  ): boolean {
    if (!isPositiveInteger(id)) throw new Error('Invalid Job id')
    const attachesLegacyRefine = pendingJobRequestKind.value === 'refine'
    if (context !== generationContext || sessionId.value === null
      || (sourceId.value === null && !attachesLegacyRefine)) return false
    if (retainedSummary !== undefined && !validGenerationSummary(retainedSummary)) {
      throw new Error('Invalid generation summary')
    }
    jobId.value = id
    questionStates.value = []
    pendingGenerationMode.value = null
    pendingJobRequestToken.value = null
    pendingJobRequestKind.value = null
    generationSummary.value = retainedSummary === undefined ? null : { ...retainedSummary }
    phase.value = derivePhase()
    persistSafeIndex()
    return true
  }

  async function loadHydratedEditor(
    request: number,
    loader: (sessionId: number) => Promise<ConfigEditorResponse>,
  ): Promise<void> {
    const context = captureEditorContext()
    if (context.sessionId === null || request !== hydrationRequest || hasDirtyEditor.value) return
    // 先恢复发布任务，再读取配置；读取期间完成的新任务仍由页面另行刷新。
    const knownJob = jobId.value === null ? null : useJobStore().jobs[jobId.value] ?? null
    const knownPublication = publishedGenerationId(knownJob)
    try {
      const loaded = await loader(context.sessionId)
      if (request !== hydrationRequest || !isEditorContextCurrent(context)
        || loaded.session_id !== context.sessionId) return
      editor.value = loaded
      editorGenerationJobId = loaded.configured ? knownPublication : null
    } catch { /* Keep workspace recovery available when the editor cannot be read. */ }
  }

  function detachJob(id?: number): void {
    if (id !== undefined && jobId.value !== id) return
    jobId.value = null
    generationDraftApproval = undefined
    questionStates.value = []
    generationSummary.value = null
    phase.value = derivePhase()
    persistSafeIndex()
  }

  function setQuestionStates(value: ConfigQuestionGenerationState[]): void {
    questionStates.value = value.map((item) => ({ ...item }))
  }

  function markJobSubmissionPending(
    token: string,
    kind: 'generate' | 'retry',
    mode: GenerationMode | null = null,
    retainedSummary?: ConfigGenerationSummary,
    approvedDraft?: ConfigEditorContextToken,
  ): boolean {
    if (!/^[0-9a-f]{32}$/.test(token)) throw new Error('Invalid client request token')
    if (kind === 'generate' && mode === null) throw new Error('Generation mode is required')
    if (retainedSummary !== undefined && !validGenerationSummary(retainedSummary)) {
      throw new Error('Invalid generation summary')
    }
    if (hasPendingSubmission.value) return false
    pendingJobRequestToken.value = token
    pendingJobRequestKind.value = kind
    pendingGenerationMode.value = mode
    if (kind === 'generate') generationDraftApproval = approvedDraft
    if (retainedSummary !== undefined) generationSummary.value = { ...retainedSummary }
    persistSafeIndex()
    return true
  }

  function clearGenerationSubmissionPending(): void {
    if (pendingJobRequestKind.value === 'generate') generationDraftApproval = undefined
    pendingGenerationMode.value = null
    pendingJobRequestToken.value = null
    pendingJobRequestKind.value = null
    persistSafeIndex()
  }

  function sourceRequest(
    mode: GenerationMode,
    syncToQuestionBank = false,
    curriculumVolumeId?: string,
    targets?: readonly string[],
  ): ConfigGenerationRequest {
    if (!canGenerateQuestions(targets) || sourceId.value === null || sourceRevision.value === null) {
      throw new Error('Config source is not ready')
    }
    const request: ConfigGenerationRequest = {
      source_id: sourceId.value,
      source_revision: sourceRevision.value,
      generation_mode: mode,
      sync_to_question_bank: syncToQuestionBank,
      decisions: decisions.value.map((item) => ({ ...item })),
    }
    if (assetDecisions.value.length > 0) {
      request.asset_decisions = assetDecisions.value.map((item) => ({ ...item }))
    }
    if (syncToQuestionBank) {
      if (expectedQuestionCount.value !== undefined) request.expected_question_count = expectedQuestionCount.value
      const normalizedVolumeId = String(curriculumVolumeId ?? '').trim()
      if (!normalizedVolumeId) {
        throw new Error('Curriculum volume is required for question analysis')
      }
      request.curriculum_volume_id = normalizedVolumeId
    }
    return request
  }

  async function reloadEditorForGeneration(
    expectedJobId: number,
    loader: (sessionId: number) => Promise<ConfigEditorResponse> = fetchConfigEditor,
  ): Promise<boolean> {
    const expectedSessionId = sessionId.value
    const jobStore = useJobStore()
    if (expectedSessionId === null || hasPendingEditorSave.value || expectedJobId !== jobId.value) return false
    if (editorGenerationJobId === expectedJobId && editor.value?.configured) return true
    const context = captureEditorContext()
    const loaded = await loader(expectedSessionId)
    if (expectedJobId !== jobId.value || hasPendingEditorSave.value
      || editableGenerationId(jobStore.jobs[expectedJobId] ?? null) !== expectedJobId) return false
    if (loaded.session_id !== expectedSessionId || !loaded.configured) throw new Error('Configuration is unavailable')
    if (!isEditorContextCurrent(context)) {
      if (sessionId.value === context.sessionId && sourceRevision.value === context.sourceRevision
        && editor.value?.revision === context.editorRevision && hasDirtyEditor.value) markConflict()
      return false
    }
    if (editor.value?.revision !== loaded.revision) {
      const approval = generationDraftApproval
      if (hasDirtyEditor.value && (approval === undefined || !isEditorContextCurrent(approval))) {
        markConflict()
        return false
      }
      setEditor(loaded)
    }
    editorGenerationJobId = expectedJobId
    generationDraftApproval = undefined
    return true
  }

  async function loadSelectedSessionWorkspace(
    expectedSessionId: number,
    overrides: Partial<ConfigWorkspaceHydrationDependencies> = {},
  ): Promise<void> {
    if (!isPositiveInteger(expectedSessionId) || sessionId.value !== expectedSessionId || hasPendingEditorSave.value) return
    const request = ++hydrationRequest
    const context = captureEditorContext()
    const loadActiveSource = overrides.loadActiveSource ?? fetchActiveConfigSource
    const loadEditor = overrides.loadEditor ?? fetchConfigEditor
    const [sourceResult] = await Promise.allSettled([
      loadActiveSource(expectedSessionId),
    ])
    if (request !== hydrationRequest || !isEditorContextCurrent(context) || hasPendingEditorSave.value) return

    if (sourceResult.status === 'fulfilled'
      && sourceResult.value.session_id === expectedSessionId) {
      source.value = sourceResult.value
      sourceId.value = sourceResult.value.source_id
      sourceRevision.value = sourceResult.value.source_revision
    } else if (sourceResult.status === 'rejected' && isNotFound(sourceResult.reason)) {
      source.value = null
      sourceId.value = null
      sourceRevision.value = null
      sourceDuplicates.value = []
      duplicatesUnavailable.value = false
      duplicatesIdentity = null
      duplicatesFlight = null
      duplicatesRequest += 1
    }
    await restoreLatestGenerationJob(request, overrides)
    if (request !== hydrationRequest || sessionId.value !== expectedSessionId) return
    await loadHydratedEditor(request, loadEditor)
    if (request !== hydrationRequest || sessionId.value !== expectedSessionId) return
    phase.value = derivePhase()
    persistSafeIndex()
    if (phase.value !== 'editor') void loadSourceDuplicates()
  }

  async function restoreLatestGenerationJob(
    request: number,
    overrides: Partial<ConfigWorkspaceHydrationDependencies>,
  ): Promise<void> {
    const currentSource = source.value
    const currentJobId = jobId.value
    const currentJob = currentJobId === null ? null : useJobStore().jobs[currentJobId]
    if (currentSource === null || hasPendingSubmission.value
      || (currentJobId !== null && !['succeeded', 'failed', 'cancelled'].includes(currentJob?.status ?? ''))) return
    try {
      const latest = await (overrides.loadLatestJob ?? fetchLatestConfigGenerationJob)(
        currentSource.session_id,
        {
          source_id: currentSource.source_id,
          source_revision: currentSource.source_revision,
          generation_mode: 'batched',
          decisions: [],
          sync_to_question_bank: true,
        },
      )
      if (request !== hydrationRequest || source.value !== currentSource
        || sessionId.value !== currentSource.session_id || jobId.value !== currentJobId
        || hasPendingSubmission.value) return
      if (latest.job_type !== 'config_generation'
        || latest.payload.session_id !== currentSource.session_id
        || latest.payload.source_id !== currentSource.source_id
        || latest.payload.source_revision !== currentSource.source_revision
        || (currentJobId !== null && latest.id <= currentJobId)) return
      useJobStore().track(latest)
      jobId.value = latest.id
    } catch {
      // A source may have no generation yet; leave its current workspace intact.
    }
  }

  async function hydrateSafeIndex(
    activeSessionIds: readonly number[],
    selectedSessionId: number | null,
    overrides: Partial<ConfigWorkspaceHydrationDependencies> = {},
    loadWorkspace = true,
  ): Promise<void> {
    if (saveOperation.value !== null) return
    const raw = readLocalPreference(CONFIG_WORKSPACE_STORAGE_KEY)
    const candidate = parsePersisted(raw)
    if (candidate === null) {
      if (raw !== null) writeLocalPreference(CONFIG_WORKSPACE_STORAGE_KEY, null)
      if (selectedSessionId !== null && activeSessionIds.includes(selectedSessionId)) {
        if (selectSession(selectedSessionId)) {
          if (loadWorkspace) await loadSelectedSessionWorkspace(selectedSessionId, overrides)
        }
      }
      return
    }
    if (!activeSessionIds.includes(candidate.sessionId) || selectedSessionId !== candidate.sessionId) {
      forceClearWorkspace()
      return
    }

    const request = ++hydrationRequest
    sessionId.value = candidate.sessionId
    sourceId.value = null
    sourceRevision.value = null
    jobId.value = null
    decisions.value = []
    assetDecisions.value = []
    phase.value = 'draft'
    resetMemory()
    pendingGenerationMode.value = candidate.pendingGenerationMode ?? null
    pendingJobRequestToken.value = candidate.pendingJobRequestToken ?? null
    pendingJobRequestKind.value = candidate.pendingJobRequestKind ?? null
    pendingEvidenceOperationId.value = candidate.pendingEvidenceOperationId ?? null
    if (pendingEvidenceOperationId.value !== null) saveStatus.value = 'unknown'
    if (!loadWorkspace) {
      // Restore only safe metadata and submission guards outside exam setup.
      sourceId.value = candidate.sourceId
      sourceRevision.value = candidate.sourceRevision
      jobId.value = candidate.jobId
      decisions.value = candidate.decisions.map(item => ({ ...item }))
      assetDecisions.value = (candidate.assetDecisions ?? []).map(item => ({ ...item }))
      generationSummary.value = candidate.generationSummary ?? null
      phase.value = candidate.phase
      return
    }
    const dependencies: ConfigWorkspaceHydrationDependencies = {
      loadActiveSource: overrides.loadActiveSource ?? fetchActiveConfigSource,
      loadSource: overrides.loadSource ?? fetchConfigSource,
      loadJob: overrides.loadJob ?? jobApi.getJob,
      loadLatestJob: overrides.loadLatestJob ?? fetchLatestConfigGenerationJob,
      loadEditor: overrides.loadEditor ?? fetchConfigEditor,
    }
    // 未完成的提交、保存和旧版任务仍需逐项核对。普通重开一次取回三项，再沿用下方的决策校验。
    const id = candidate.sessionId
    let workspace: Awaited<ReturnType<typeof fetchConfigWorkspace>> | undefined
    if (!hasPendingSubmission.value && !Object.keys(overrides).length) {
      const initial = await fetchConfigWorkspace(id).catch(() => undefined)
      if (request !== hydrationRequest || sessionId.value !== id) return
      if (initial && (candidate.sourceId === null || (initial.source?.source_id === candidate.sourceId
        && initial.source.source_revision === candidate.sourceRevision))
        && (candidate.jobId === null || candidate.jobId === initial.job?.id)
        && (!initial.job || TERMINAL_JOB_STATUSES.has(initial.job.status))) {
        workspace = initial
      }
    }
    const [initialSourceResult, jobResult] = workspace ? [
      { status: 'fulfilled', value: workspace.source },
      { status: 'fulfilled', value: workspace.job },
    ] as const : await Promise.allSettled([
      candidate.sourceId === null
        ? dependencies.loadActiveSource(candidate.sessionId)
        : dependencies.loadSource(candidate.sessionId, candidate.sourceId),
      candidate.jobId === null
        ? Promise.resolve<JobResponse | null>(null)
        : dependencies.loadJob(candidate.jobId),
    ])
    if (request !== hydrationRequest || sessionId.value !== candidate.sessionId) return

    let sourceResult = initialSourceResult
    let sourceWasReplaced = false
    if (candidate.sourceId !== null && sourceResult.status === 'rejected'
      && (isSourceChanged(sourceResult.reason) || isNotFound(sourceResult.reason))) {
      sourceWasReplaced = true
      const [activeSourceResult] = await Promise.allSettled([
        dependencies.loadActiveSource(candidate.sessionId),
      ])
      sourceResult = activeSourceResult
      if (request !== hydrationRequest || sessionId.value !== candidate.sessionId) return
    }

    const sanitized: PersistedConfigWorkspace = {
      ...candidate,
      decisions: candidate.decisions.map((item) => ({ ...item })),
      assetDecisions: (candidate.assetDecisions ?? []).map((item) => ({ ...item })),
    }
    let candidateChanged = false
    teacherCount.value = candidate.sourceId && candidate.sourceRevision && candidate.expectedQuestionCount && !sourceWasReplaced
      ? { sourceId: candidate.sourceId, revision: candidate.sourceRevision, count: candidate.expectedQuestionCount } : null
    if (sourceWasReplaced) {
      sanitized.sourceId = null
      sanitized.sourceRevision = null
      delete sanitized.expectedQuestionCount
      sanitized.jobId = null
      sanitized.decisions = []
      sanitized.assetDecisions = []
      delete sanitized.generationSummary
      candidateChanged = true
    }
    if (sourceResult.status === 'fulfilled' && sourceResult.value !== null) {
      const loaded = sourceResult.value
      const matchesCandidate = sourceWasReplaced || candidate.sourceId === null
        || (loaded.source_id === candidate.sourceId
          && loaded.source_revision === candidate.sourceRevision)
      if (loaded.session_id === candidate.sessionId && matchesCandidate) {
        source.value = loaded
        sourceId.value = loaded.source_id
        sourceRevision.value = loaded.source_revision
        decisions.value = sourceWasReplaced || candidate.sourceId === null
          ? []
          : candidate.decisions.map((item) => ({ ...item }))
        const candidateAssetIds = new Set([
          ...(loaded.assets ?? []).map((item) => item.asset_id),
          ...(loaded.ambiguous_assets ?? []).map((item) => item.candidate_id),
        ])
        assetDecisions.value = sourceWasReplaced || candidate.sourceId === null
          ? []
          : (candidate.assetDecisions ?? [])
            .filter((item) => candidateAssetIds.has(item.candidate_id))
            .map((item) => ({ ...item }))
        if (candidate.sourceId === null || sourceWasReplaced) {
          sanitized.sourceId = loaded.source_id
          sanitized.sourceRevision = loaded.source_revision
          sanitized.decisions = []
          sanitized.assetDecisions = []
          candidateChanged = true
        }
      } else {
        sanitized.sourceId = null
        sanitized.sourceRevision = null
        sanitized.decisions = []
        candidateChanged = true
      }
    } else if (sourceResult.status === 'rejected' && isNotFound(sourceResult.reason)) {
      sanitized.sourceId = null
      sanitized.sourceRevision = null
      sanitized.decisions = []
      candidateChanged = true
    }

    if (sourceWasReplaced) {
      sanitized.jobId = null
      candidateChanged = true
    } else if (jobResult.status === 'fulfilled' && jobResult.value !== null) {
      if (jobBelongsTo(jobResult.value, candidate.sessionId, workspace ? sanitized : candidate)) {
        useJobStore().track(jobResult.value)
        jobId.value = jobResult.value.id
        generationSummary.value = candidate.generationSummary
          ? { ...candidate.generationSummary }
          : null
      } else {
        sanitized.jobId = null
        candidateChanged = true
      }
    } else if (jobResult.status === 'rejected' && isNotFound(jobResult.reason)) {
      sanitized.jobId = null
      candidateChanged = true
    }

    const recoveringSave = pendingEvidenceOperationId.value !== null
    if (!workspace && !recoveringSave) await restoreLatestGenerationJob(request, overrides)
    if (request !== hydrationRequest || sessionId.value !== candidate.sessionId) return
    if (workspace && !hasDirtyEditor.value && !hasPendingSubmission.value) {
      editor.value = workspace.editor
      editorGenerationJobId = workspace.editor.configured ? publishedGenerationId(workspace.job) : null
    } else {
      await loadHydratedEditor(request, dependencies.loadEditor)
    }
    if (pendingEvidenceOperationId.value !== null) await checkEditorSave(dependencies.loadEditor)
    if (request !== hydrationRequest || sessionId.value !== candidate.sessionId) return
    if (recoveringSave) await restoreLatestGenerationJob(request, overrides)
    if (request !== hydrationRequest || sessionId.value !== candidate.sessionId) return
    if (jobId.value !== null && jobId.value !== sanitized.jobId) {
      sanitized.jobId = jobId.value
      candidateChanged = true
    }
    phase.value = derivePhase()
    if (phase.value !== 'editor') void loadSourceDuplicates()
    if (candidateChanged) {
      sanitized.phase = phase.value
      if (sanitized.sourceId !== candidate.sourceId || sanitized.sourceRevision !== candidate.sourceRevision) {
        delete sanitized.expectedQuestionCount
        teacherCount.value = null
      }
      if (pendingEvidenceOperationId.value === null) delete sanitized.pendingEvidenceOperationId
      writeLocalPreference(CONFIG_WORKSPACE_STORAGE_KEY, JSON.stringify(sanitized))
    }
  }

  function updateEditor(edit: ConfigEditorEdit): void {
    if (editorDraftLocked.value) return
    const index = editorEdits.value.findIndex((item) => item.row_id === edit.row_id)
    const next = { ...editorEdits.value[index], ...edit }
    if ('score' in edit && !edit.suggested_score) delete next.suggested_score
    // 保存中的请求可能已写入新分值，此时改回旧值仍是一次需要保留的编辑。
    if (!hasPendingEditorSave.value && ('score' in edit || 'answer_only_max_score' in edit)) {
      const original = editor.value?.rows.find(row => row.row_id === edit.row_id)
      if (original) {
        if ('score' in edit && edit.score === original.score) delete next.score
        if ('answer_only_max_score' in edit && edit.answer_only_max_score === original.answer_only_max_score) {
          delete next.answer_only_max_score
        }
      }
    }
    if (next.score === undefined) delete next.suggested_score
    if (Object.keys(next).length === 1) {
      if (index >= 0) editorEdits.value.splice(index, 1)
    } else if (index < 0) editorEdits.value.push(next)
    else editorEdits.value[index] = next
    editorContextGeneration += 1
    // A score-only write owns its original snapshot. Later typing belongs to the next save.
    if (autoSavingScores.value && saveOperation.value) saveOperation.value.context = captureEditorContext()
    const changedFields = new Set(Object.keys(edit).filter((key) => key !== 'row_id'))
    serverIssues.value = serverIssues.value.filter((issue) => issue.row_id !== null
      && (issue.row_id !== edit.row_id || !changedFields.has(issue.field)))
    editorDraftChanged()
    editorDirty.value = editorEdits.value.length > 0 || editorCommands.value.length > 0
  }

  function addEditorCommand(command: ConfigEditorCommand): void {
    if (editorDraftLocked.value || autoSavingScores.value) return
    if (command.kind === 'replace_question_structure') {
      editorCommands.value = editorCommands.value.filter(item => item.kind !== command.kind
        || item.question_id !== command.question_id)
      // 结构命令已包含该题全部步骤的分值与目标；保留旧行编辑会让保存时
      // 命中已合并消失的行（unknown_row_id）或用旧值覆盖命令结果。
      const questionByRow = new Map((editor.value?.rows ?? [])
        .map((row) => [row.row_id, row.question_id]))
      editorEdits.value = editorEdits.value.filter((edit) =>
        questionByRow.get(edit.row_id) !== command.question_id)
    }
    editorCommands.value.push(command)
    editorContextGeneration += 1
    serverIssues.value = []
    editorDraftChanged()
    editorDirty.value = true
  }

  function removeStructureCommand(questionId: string): void {
    if (editorDraftLocked.value) return
    const remaining = editorCommands.value.filter(item => item.kind !== 'replace_question_structure'
      || item.question_id !== questionId)
    if (remaining.length === editorCommands.value.length) return
    editorCommands.value = remaining
    editorContextGeneration += 1
    serverIssues.value = []
    editorDraftChanged()
    editorDirty.value = editorEdits.value.length > 0 || editorCommands.value.length > 0
  }

  function captureEditorContext(): ConfigEditorContextToken {
    return {
      sessionId: sessionId.value,
      sourceRevision: sourceRevision.value,
      editorRevision: editor.value?.revision ?? null,
      generation: editorContextGeneration,
    }
  }

  function isEditorContextCurrent(token: ConfigEditorContextToken): boolean {
    return token.sessionId === sessionId.value
      && token.sourceRevision === sourceRevision.value
      && token.editorRevision === (editor.value?.revision ?? null)
      && token.generation === editorContextGeneration
  }

  function recordServerIssues(error: unknown): boolean {
    if (!(error instanceof ApiError) || error.status !== 422
      || error.code !== 'invalid_config_editor' || !Array.isArray(error.details.issues)
      || error.details.issues.length < 1 || error.details.issues.length > 1_000) {
      serverIssues.value = []
      return false
    }
    const safeIssues = error.details.issues.filter(safeServerIssue)
    if (safeIssues.length === 0) {
      serverIssues.value = []
      return false
    }
    const knownRowIds = new Set(effectiveEditorRows.value.map((row) => row.row_id))
    serverIssues.value = safeIssues.map((safeIssue) => {
      return {
        ...safeIssue,
        row_id: safeIssue.row_id !== null && knownRowIds.has(safeIssue.row_id)
          && editableIssueFields.has(safeIssue.field)
          ? safeIssue.row_id
          : null,
      }
    })
    return true
  }

  function finishPendingSave(): void {
    saveOperation.value = null
    if (pendingEvidenceOperationId.value === null) return
    pendingEvidenceOperationId.value = null
    persistSafeIndex()
  }

  function noteSaveFailed(reason = ''): void {
    finishPendingSave()
    saveFailureReason.value = reason
    saveStatus.value = 'failure'
  }

  function buildSaveRequest(): ConfigEditorSaveRequest {
    if (editor.value === null) throw new Error('Config editor is not loaded')
    // Retain a copy of the JSON request body for read-only checks and explicit continuation.
    return JSON.parse(JSON.stringify({
      revision: editor.value.revision,
      edits: editorEdits.value,
      commands: editorCommands.value,
    }))
  }

  function operationIsCurrent(operation: ConfigEditorSaveOperation): boolean {
    return saveOperation.value === operation && isEditorContextCurrent(operation.context)
  }

  function releaseStaleSave(operation: ConfigEditorSaveOperation): void {
    if (saveOperation.value !== operation || operationIsCurrent(operation)) return
    resetSave()
  }

  function editorDraftChanged(): void {
    if (saveStatus.value === 'failure' || saveStatus.value === 'unchanged') saveStatus.value = 'idle'
  }

  function markConflict(): void {
    finishPendingSave()
    saveStatus.value = 'conflict'
  }

  function settleEditorSave(
    operation: ConfigEditorSaveOperation,
    value: ConfigEditorResponse,
    saved: boolean,
    mapping: ConfigMappingStatus | null = null,
  ): void {
    const editorResponse = { ...value }
    delete editorResponse.evidence_save
    const pending = operation.scoresOnly ? editorEdits.value.map(edit => ({ ...edit })) : []
    if (operation.scoresOnly) lastScoreRevision.value = value.revision
    saveOperation.value = null
    pendingEvidenceOperationId.value = null
    setEditor(editorResponse)
    for (const edit of pending) {
      const row = editorResponse.rows.find(r => r.row_id === edit.row_id)
      if (row && row.score === edit.score) delete edit.score
      if (Object.keys(edit).length > 1) updateEditor(edit)
    }
    saveStatus.value = saved ? 'success' : 'unchanged'
    mappingStatus.value = saved ? mapping : null
    reconciledSave.value = saved && mapping === null
    if (saved && operation.request.revision.startsWith('scoring-draft:')) {
      void restoreLatestGenerationJob(hydrationRequest, {}).then(persistSafeIndex)
    }
    savedStructureQuestionIds.value = saved ? operation.request.commands
      .filter(command => command.kind === 'replace_question_structure').map(command => command.question_id) : []
  }

  function restoreEditorSave(response: ConfigEditorResponse, operationId: string): ConfigEditorSaveOperation | null {
    const { evidence_save: evidence, ...loadedEditor } = response
    const request = evidence?.request
    if (editor.value === null) {
      editor.value = loadedEditor
      phase.value = derivePhase()
    }
    if (request === undefined || evidenceOperationId(request) !== operationId) {
      evidenceReceiptMissing.value = request === undefined && !evidence?.bank_saved && !evidence?.config_saved
      persistSafeIndex()
      return null
    }
    editorEdits.value = request.edits
    editorCommands.value = request.commands
    editorDirty.value = true
    const restored = {
      context: captureEditorContext(), sessionId: response.session_id, request, evidenceOperationId: operationId,
    }
    saveOperation.value = restored
    persistSafeIndex()
    return restored
  }

  async function checkEditorSave(
    loader: typeof fetchConfigEditor = fetchConfigEditor,
  ): Promise<void> {
    let operation = saveOperation.value
    const expectedSessionId = sessionId.value
    const operationId = pendingEvidenceOperationId.value
    if (expectedSessionId === null || (operation === null && operationId === null)
      || !['unknown', 'newer_revision', 'same_revision', 'bank_saved'].includes(saveStatus.value)) return
    const context = operation?.context ?? captureEditorContext()
    if (!isEditorContextCurrent(context)) return
    saveStatus.value = 'checking'
    evidenceReceiptMissing.value = false
    try {
      const response = await (operationId === null ? loader(expectedSessionId) : loader(expectedSessionId, undefined, operationId))
      if (!isEditorContextCurrent(context) || saveOperation.value !== operation
        || pendingEvidenceOperationId.value !== operationId) return
      if (response.session_id !== expectedSessionId || (operationId !== null && response.evidence_save === undefined)) {
        saveStatus.value = 'unknown'
        return
      }
      const evidence = response.evidence_save
      bankSaved.value = evidence?.bank_saved ?? false
      if (operation === null && operationId !== null) operation = restoreEditorSave(response, operationId)
      if (operation === null) {
        saveStatus.value = 'unknown'
        return
      }
      if (evidence?.config_saved) {
        if (response.configured && response.revision !== operation.request.revision) {
          return settleEditorSave(operation, response, true)
        }
        saveStatus.value = 'unknown'
        return
      }
      if (operationId === null && editorReflectsRequest(response, operation.request, editor.value?.rows ?? [])) {
        return settleEditorSave(operation, response, true)
      }
      if (response.revision === operation.request.revision) {
        saveStatus.value = evidence?.bank_saved ? 'bank_saved' : 'same_revision'
      } else {
        saveStatus.value = 'newer_revision'
      }
    } catch {
      if (operation !== null ? operationIsCurrent(operation)
        : isEditorContextCurrent(context) && pendingEvidenceOperationId.value === operationId) saveStatus.value = 'unknown'
    } finally {
      if (operation !== null) releaseStaleSave(operation)
    }
  }

  async function saveEditorChanges(
    saver: (sessionId: number, request: ConfigEditorSaveRequest) => Promise<ConfigEditorSaveResponse>,
    loader: typeof fetchConfigEditor,
    scoresOnly = false,
  ): Promise<void> {
    let operation = saveOperation.value
    if (scoresOnly && (operation || editorCommands.value.length || editor.value?.revision.startsWith('scoring-draft:'))) return
    const continuing = operation !== null
    const continuingBankSave = saveStatus.value === 'bank_saved'
    if (operation !== null) {
      if (!['same_revision', 'bank_saved'].includes(saveStatus.value) || !operationIsCurrent(operation)) return
    } else {
      if (sessionId.value === null || editor.value === null || hasPendingSubmission.value) return
      if (!hasDirtyEditor.value && !editor.value.revision.startsWith('scoring-draft:')) return
      const request = buildSaveRequest()
      if (scoresOnly) {
        if (request.edits.some(edit => edit.suggested_score)) return
        request.edits = request.edits.flatMap(({ row_id, score }) => typeof score === 'number' ? [{ row_id, score }] : [])
        if (!request.edits.length) return
      }
      operation = {
        scoresOnly,
        context: captureEditorContext(),
        sessionId: sessionId.value,
        request,
        evidenceOperationId: evidenceOperationId(request),
      }
      saveOperation.value = operation
      if (operation.evidenceOperationId !== undefined) {
        pendingEvidenceOperationId.value = operation.evidenceOperationId
        persistSafeIndex()
      }
    }
    saveStatus.value = 'saving'
    saveFailureReason.value = ''
    reconciledSave.value = false
    mappingStatus.value = null
    serverIssues.value = []
    try {
      const response = await saver(operation.sessionId, operation.request)
      if (!operationIsCurrent(operation)) return
      if (response.session_id === operation.sessionId) {
        const { save_result, ...editorResponse } = response
        if (save_result.config_saved && (!response.configured || response.revision === operation.request.revision)) {
          saveStatus.value = 'unknown'
          return checkEditorSave(loader)
        }
        return settleEditorSave(operation, editorResponse, save_result.config_saved, save_result.mapping_status)
      }
    } catch (error) {
      if (!operationIsCurrent(operation)) return
      if (continuingBankSave && error instanceof ApiError && error.code === 'config_generation_in_progress') {
        saveStatus.value = 'bank_saved'
        saveFailureReason.value = '本场有任务正在运行。请等任务结束后继续保存。'
        return
      }
      if (error instanceof ApiError && error.code === 'config_revision_conflict') {
        if (continuing) {
          saveStatus.value = 'unknown'
          return checkEditorSave(loader)
        }
        markConflict()
        return
      }
      if (!isAmbiguousWriteError(error) && !(error instanceof ApiError
        && (error.kind === 'contract' || (error.status ?? 0) >= 500))) {
        recordServerIssues(error)
        noteSaveFailed(error instanceof ApiError && error.status === 422
          ? '请查看评分依据检查结果。' : '请检查连接后重试。')
        return
      }
    } finally {
      releaseStaleSave(operation)
    }
    saveStatus.value = 'unknown'
    return checkEditorSave(loader)
  }

  function acceptLatestEditor(value: ConfigEditorResponse): void {
    if (sessionId.value !== value.session_id) return
    if (hasPendingEditorSave.value) {
      if (saveStatus.value !== 'newer_revision') return
      saveOperation.value = null
      pendingEvidenceOperationId.value = null
    }
    setEditor(value)
  }

  function stopUnconfirmedEvidenceSave(): void {
    if (!evidenceReceiptMissing.value || saveStatus.value !== 'unknown'
      || saveOperation.value !== null || pendingEvidenceOperationId.value === null) return
    finishPendingSave()
    resetSave()
  }

  return {
    sessionId, phase, sourceId, sourceRevision, jobId, decisions, assetDecisions,
    source, expectedQuestionCount, setExpectedQuestionCount, questionStates, editor, editorEdits, editorCommands, serverIssues, generationSummary,
    pendingGenerationMode, pendingJobRequestToken, pendingJobRequestKind,
    sourceLoading, sourceError,
    sourceDuplicates, duplicatesUnavailable, loadSourceDuplicates,
    saveStatus, saveFailureReason, bankSaved, reconciledSave, mappingStatus, evidenceReceiptMissing, savedStructureQuestionIds,
    hasDirtyEditor, hasPendingSubmission, hasPendingEditorSave, autoSavingScores, lastScoreRevision,
    effectiveEditorRows, effectiveQuestionScores, effectiveTotalScore,
    canGenerate, canGenerateQuestions, hydrateSafeIndex, persistSafeIndex, clearWorkspace,
    selectSession, selectSource, discardEditorDraft, setSource, acceptUploadedSource, acceptScanRevision,
    updateDecisions, updateAssetDecisions, loadSource,
    setEditor, captureGenerationContext, attachJob, detachJob, sourceRequest,
    setQuestionStates,
    markJobSubmissionPending, clearGenerationSubmissionPending,
    reloadEditorForGeneration, loadSelectedSessionWorkspace,
    updateEditor, addEditorCommand, removeStructureCommand, captureEditorContext,
    isEditorContextCurrent, buildSaveRequest, saveEditorChanges, checkEditorSave, acceptLatestEditor,
    stopUnconfirmedEvidenceSave,
  }
})
