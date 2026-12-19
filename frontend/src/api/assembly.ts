import { apiClient, refreshHeaderHandler } from './client'
import { CAUSE_RESULT_STATES, type CauseResultState, type ClassCauseKind } from './class-analysis'
import { validPaperQuestionCount } from './paper-rules'
import {
  isQuestionBankRichContent,
  type QuestionBankRichContent,
  type QuestionBankTag,
  type ExamAssessment,
  isExamAssessment,
} from './question-bank'
import {
  hasExactKeys,
  isNonnegativeInteger,
  isPositiveInteger,
  isRecord,
  isRevision,
  isStringArray,
  normalizedQuestionIds,
} from './validation'

export type AssemblyLayoutMode = 'sequential' | 'grouped_by_type' | 'sections'
export type AssemblyPreviewMode = 'student' | 'teacher'
export type AssemblyExportFormat = 'docx' | 'markdown' | 'pdf'

export interface AssemblySection {
  id: string
  title: string
  question_ids: number[]
}

export interface QuestionPrintSettings {
  score: number | null
  lines: number | null
  position: 'auto' | 'beside' | 'left' | 'center' | 'right'
  scale: number
  option_scale: number
  option_columns: 0 | 1 | 2 | 4
  checked_revision: string
}

export interface PaperPrintLayout {
  answer_sheet: boolean
  paper: 'A4' | 'A4x2' | 'A3' | 'B4' | 'B4x2' | '8K' | '16K' | 'B5'
  seal: boolean
  duration: number | null
  fields: string
  notes: string
  knowledge: boolean
  base: number
  fonts: number[]
  items: Record<number, QuestionPrintSettings>
}

export interface AssemblyDraft {
  print_layout?: PaperPrintLayout
  practice_rules?: boolean | PaperRules | null
  assembly_context?: AssemblyContext | null
  rule_violations?: Array<{ question_id: number; code: string; message: string }>
  basket_ids: number[]
  order_ids: number[]
  sections: AssemblySection[]
  title: string
  header_text: string
  include_answer: boolean
  layout_mode: AssemblyLayoutMode
  preview_mode: AssemblyPreviewMode
  revision: string
}

export interface PaperRules {
  purpose: 'training' | 'handout'; question_count: number; difficulty_max: number
  max_questions_per_skill: number; max_written_questions: number; recent_activity_count: number
}
export interface AssemblyContext {
  class_ids: string[]; session_ids: number[]; curriculum_volume_id: string; title_generated?: boolean
  target_kind?: 'skill' | 'type' | 'knowledge' | 'mixed'
  sources: Record<string, { key: string; label: string; skill_keys: string[]; original?: boolean }>
}
export const defaultPaperRules = (purpose: PaperRules['purpose'] = 'handout'): PaperRules => ({
  purpose, question_count: purpose === 'handout' ? 20 : 10, difficulty_max: 8,
  max_questions_per_skill: 1, max_written_questions: 2, recent_activity_count: 3,
})
export function createTrainingFromAssembly(body: { class_ids: string[]; draft_revision: string; rules: PaperRules }): Promise<{ draft_id: string }> {
  return apiClient.request('/api/training/personalized-drafts/from-assembly', { method: 'POST', body, timeoutMs: 120_000,
    decode: value => { if (!isRecord(value) || !isRevision(value.draft_id)) throw new Error('Invalid training draft'); return { draft_id: value.draft_id } },
  })
}
export function paperRulesSummary(rules: PaperRules, targetKind: 'skill' | 'type' | 'knowledge' | 'mixed' = 'skill'): string { return `同${targetKind === 'type' ? '题型' : targetKind === 'knowledge' ? '知识点' : targetKind === 'mixed' ? '训练目标' : '关键步骤'}最多 ${rules.max_questions_per_skill} 道 · 解答题最多 ${rules.max_written_questions} 道 · 难度 ≤ ${rules.difficulty_max} · 排除最近 ${rules.recent_activity_count} 次原题` }

export interface AssemblyQuestion {
  id: number
  exam_reference?: ExamAssessment | null
  skill_keys?: string[]
  revision: string
  question_number: string
  question_type: string | null
  question_text: string
  answer_text: string | null
  difficulty: string | null
  paper_title: string | null
  tags: QuestionBankTag[]
  asset_urls: string[]
  /**
   * Optional for legacy caller-owned drafts. The response decoder below still
   * rejects server payloads that omit the structured preview.
   */
  rich_content?: QuestionBankRichContent
  score_value: number | null
}

export interface AssemblyQuestionList {
  items: AssemblyQuestion[]
  missing_question_ids: number[]
}

export interface AssemblyRecord {
  id: string
  title: string
  question_ids: number[]
  order_ids: number[]
  sections: AssemblySection[]
  export_format: AssemblyExportFormat
  filename: string
  include_answer: boolean
  created_at: string
  question_count: number
  question_type_summary: Record<string, number>
  download_url: string
  source: 'ai' | null
}

export interface AssemblyRecordList {
  items: AssemblyRecord[]
  total: number
}

export interface AssemblyRecordDelete {
  record_id: string
  deleted: boolean
}

export interface AssemblyAssistantRequest {
  class_id: string
  class_ids?: string[]
  session_ids?: number[]
  curriculum_volume_id: string
  publication?: string | null
  chapter_id: string
  teaching_progress_chapter_id?: string
  target_keys: string[] | null
  source_exam_item?: AssemblyExamItemRef | null
  relative_difficulty?: '' | 'easier' | 'similar' | 'harder'
  single_only?: boolean
  shenzhen_only?: boolean
  entrance_only?: boolean
  question_type: '' | '选择题' | '多选题' | '填空题' | '解答题'
  difficulty_min: number
  difficulty_max: number
  exclude_exam_originals: boolean
  exclude_recent: boolean
  recent_activity_count?: number
  purpose?: 'training' | 'handout'
}


export type AssemblyCauseReason = Extract<ClassCauseKind, 'review' | 'carry_forward'> | 'positive_only' | 'missing' | 'stale'

export interface AssemblyExamQuestion {
  key: string; session_id: number; question_id: string; question_type: string; full_score: number
  class_rate: number | null; student_count: number; bank_question_id: number | null; difficulty: number | null
  attempted_loss_student_count?: number
  avoidable_loss_count?: number
  low_confidence_count?: number
  class_rates: Array<{ class_id: string; student_count: number; class_rate: number | null }>
  cause_category_counts: Array<{ category: string; count: number }> | null
  cause_unclassified_count: number
  cause_availability?: {
    status: CauseResultState
    unclassified_by_reason: Array<{ reason: AssemblyCauseReason; count: number }>
  }
  skill_keys: string[]; skills: Array<{ key: string; label: string; in_volume: boolean }>; question_text: string
}
export type AssemblyExamItemRef = Pick<AssemblyExamQuestion, 'session_id' | 'question_id'>
export type AssemblyScoreRange = [minimum: number, maximum: number]
export interface AssemblyExam {
  session_id: number; title: string; date: string; class_ids: string[]; student_count: number
  average_score: number; questions: AssemblyExamQuestion[]
}
export interface AssemblyExamResult {
  student_count: number
  exams: AssemblyExam[]
  target_kind?: 'skill' | 'type' | 'knowledge' | 'mixed'
  weaknesses?: AssemblyWeakness[]
  default_loss_counts?: Record<string, AssemblyLossCounts>
  default_target_metrics?: Record<string, AssemblyTargetMetrics>
}
export interface AssemblyExamBatch extends AssemblyExamResult {
  publication?: string | null
  class_views?: Record<string, AssemblyExamResult>
}
const isCount = isNonnegativeInteger
const isStrings = isStringArray
const isRate = (v: unknown) => v === null || (typeof v === 'number' && v >= 0 && v <= 1)
function isCauseReason(value: unknown): value is AssemblyCauseReason {
  return value === 'review' || value === 'carry_forward' || value === 'positive_only' || value === 'missing' || value === 'stale'
}
function isCauseAvailability(value: unknown, unclassifiedCount: number): value is NonNullable<AssemblyExamQuestion['cause_availability']> {
  if (!isRecord(value) || !CAUSE_RESULT_STATES.some(state => state === value.status) || !Array.isArray(value.unclassified_by_reason)) return false
  const reasons = new Set<AssemblyCauseReason>()
  let total = 0
  for (const entry of value.unclassified_by_reason) {
    if (!isRecord(entry) || !isCauseReason(entry.reason) || !isCount(entry.count) || reasons.has(entry.reason)) return false
    reasons.add(entry.reason)
    total += entry.count
    if (total > unclassifiedCount) return false
  }
  return total === unclassifiedCount
}
function isExamQuestion(v: unknown): v is AssemblyExamQuestion {
  return isRecord(v) && typeof v.key === 'string' && isPositiveInteger(v.session_id) && typeof v.question_id === 'string'
    && typeof v.question_type === 'string' && typeof v.question_text === 'string' && typeof v.full_score === 'number' && v.full_score > 0
    && isRate(v.class_rate) && isCount(v.student_count) && (v.bank_question_id === null || isPositiveInteger(v.bank_question_id))
    && (v.attempted_loss_student_count === undefined || (isCount(v.attempted_loss_student_count) && v.attempted_loss_student_count <= v.student_count))
    && (v.avoidable_loss_count === undefined || (isCount(v.avoidable_loss_count) && v.avoidable_loss_count <= v.student_count))
    && (v.low_confidence_count === undefined || (isCount(v.low_confidence_count) && v.low_confidence_count <= v.student_count))
    && (v.difficulty === null || (typeof v.difficulty === 'number' && v.difficulty >= 1 && v.difficulty <= 10))
    && isStrings(v.skill_keys) && Array.isArray(v.skills) && v.skills.every(s => isRecord(s) && typeof s.key === 'string' && typeof s.label === 'string' && typeof s.in_volume === 'boolean')
    && Array.isArray(v.class_rates) && v.class_rates.every(c => isRecord(c) && typeof c.class_id === 'string' && isCount(c.student_count) && isRate(c.class_rate))
    && (v.cause_category_counts === null || (Array.isArray(v.cause_category_counts) && v.cause_category_counts.every(c => isRecord(c) && typeof c.category === 'string' && isCount(c.count))))
    && isCount(v.cause_unclassified_count)
    && (v.cause_availability === undefined || isCauseAvailability(v.cause_availability, v.cause_unclassified_count))
}
function isAssemblyExamResult(value: unknown): value is AssemblyExamResult {
  return isRecord(value) && isCount(value.student_count) && Array.isArray(value.exams)
    && (value.weaknesses === undefined || isWeaknessList(value.weaknesses))
    && (value.default_loss_counts === undefined || (isRecord(value.default_loss_counts)
      && Object.values(value.default_loss_counts).every(isLossCounts)))
    && (value.default_target_metrics === undefined || isTargetMetrics(value.default_target_metrics))
    && (value.target_kind === undefined || ['skill', 'type', 'knowledge', 'mixed'].includes(String(value.target_kind)))
    && value.exams.every(e => isRecord(e) && isPositiveInteger(e.session_id) && typeof e.title === 'string' && typeof e.date === 'string'
      && isStrings(e.class_ids) && isCount(e.student_count) && typeof e.average_score === 'number' && Number.isFinite(e.average_score)
      && Array.isArray(e.questions) && e.questions.every(isExamQuestion))
}

export function fetchAssemblyExams(class_ids: string[], curriculum_volume_id: string, signal?: AbortSignal,
  onRefreshing?: (refreshing: boolean) => void,
  basis?: { roster_class_ids: string[]; publication?: string | null },
): Promise<AssemblyExamBatch> {
  return apiClient.request('/api/question-assembly/assistant/exam-questions', {
    method: 'POST', readOnly: true, body: { class_ids, curriculum_volume_id, ...basis }, signal, timeoutMs: 120_000,
    onResponseHeaders: refreshHeaderHandler(onRefreshing),
    decode: value => {
      if (!isRecord(value)
        || (value.publication != null && typeof value.publication !== 'string')
        || (value.class_views !== undefined
          && (!isRecord(value.class_views) || !Object.values(value.class_views).every(isAssemblyExamResult)))
        || !isAssemblyExamResult(value)) throw new Error('Invalid exam evidence')
      return value
    },
  })
}

export interface AssemblyWeakness {
  knowledge_key: string
  knowledge_point: string
  mastery: number | null
  weak_student_count: number
  weak_tier_student_count?: number
  priority_weak?: number | null
  priority_unsteady?: number | null
  reference_difficulty?: number | null
  exam_session_count?: number | null
  mean_mastery?: number | null
  tier?: 'stable' | 'unsteady' | 'weak' | 'insufficient'
  evidence_student_count: number
  exam_score_rate: number | null
  evidence_count: number
  candidate_count: number | null
  target_difficulty?: number | null
}

export interface AssemblyCandidate {
  question_id: number
  target_keys: string[]
  practice_kind?: 'focus' | 'foundation'
  selection_kind?: 'direct' | 'task_matched' | 'supplement' | null
  match_level?: number | null
  match_label?: string
  difficulty?: number | null
  difficulty_band?: 'suitable' | 'lower' | 'higher' | 'unknown'
  similar_question_ids?: number[]
  direct_target_keys?: string[]
  suitable_student_count?: number
  core_count?: number
  buffer_count?: number
  extended_count?: number
  remediation_student_count?: number
  consolidation_student_count?: number
  new_practice_student_count?: number
  uncertain_student_count?: number
  difficulty_basis?: string
  task_labels?: string[]
  match_tier?: 1 | 2 | 3 | null
  match_reason?: string
  recent_student_count?: number
  coverage_by_tier?: Record<string, number>
  differentiated?: boolean
  shenzhen?: boolean
  entrance?: boolean
  teacher_checked?: boolean
  exam_frequency?: number | null
}

export interface AssemblyAssistantResult {
  selection_summary?: {
    scope_candidate_count: number; reference_reserved_count: number; student_fit_count: number
    form_and_level_count: number; similar_folded_count: number; preferred_count: number
    gap_breakdown?: Record<string, number>
  }
  student_count: number
  evidence_student_count: number
  exam_student_count: number
  exam_score_rate: number | null
  exam_count: number
  weaknesses: AssemblyWeakness[]
  selected_target_keys: string[]
  candidate_total: number
  source_match?: (AssemblyExamItemRef & { difficulty: number | null } & (
    | { kind: 'question'; fallback_reason?: null }
    | { kind: 'target_reference'; fallback_reason?: 'no_matching_candidate' | null }
  )) | null
  candidates: AssemblyCandidate[]
  variants?: AssemblyCandidate[]
  target_kind?: 'skill' | 'type' | 'knowledge' | 'mixed'
}

function isWeaknessList(value: unknown): value is AssemblyWeakness[] {
  return Array.isArray(value) && value.every(item => isRecord(item)
    && typeof item.knowledge_key === 'string' && typeof item.knowledge_point === 'string'
    && isRate(item.mastery) && isRate(item.exam_score_rate)
    && isCount(item.weak_student_count) && isCount(item.evidence_student_count) && isCount(item.evidence_count)
    && (item.candidate_count === null || isCount(item.candidate_count)))
}

export function decodeAssemblyAssistant(value: unknown): AssemblyAssistantResult {
  const count = (v: unknown) => Number.isSafeInteger(v) && Number(v) >= 0
  const rate = (v: unknown) => v === null || (typeof v === 'number' && v >= 0 && v <= 1)
  const strings = (v: unknown) => Array.isArray(v) && v.every(item => typeof item === 'string')
  const summary = isRecord(value) ? value.selection_summary : undefined
  const source = isRecord(value) ? value.source_match : undefined
  if (!isRecord(value) || !count(value.student_count) || !count(value.evidence_student_count) || !count(value.exam_student_count)
    || !rate(value.exam_score_rate) || !count(value.exam_count) || !count(value.candidate_total)
    || !strings(value.selected_target_keys) || !isWeaknessList(value.weaknesses)
    || !Array.isArray(value.candidates)
    || (value.variants !== undefined && !Array.isArray(value.variants))
    || ![...value.candidates, ...(value.variants ?? [])].every(item =>
      isRecord(item) && isPositiveInteger(item.question_id) && strings(item.target_keys)
      && (item.match_tier == null || item.match_tier === 1 || item.match_tier === 2 || item.match_tier === 3)
      && (item.match_reason === undefined || typeof item.match_reason === 'string')
      && (item.exam_frequency === undefined || rate(item.exam_frequency))
      && ['differentiated', 'shenzhen', 'entrance', 'teacher_checked'].every(k => item[k] === undefined || typeof item[k] === 'boolean')
      && (item.recent_student_count === undefined || count(item.recent_student_count))
      && ['core_count', 'buffer_count', 'extended_count'].every(k => item[k] === undefined || count(item[k]))
      && (item.coverage_by_tier === undefined || (isRecord(item.coverage_by_tier) && Object.values(item.coverage_by_tier).every(count)))
      && (item.practice_kind === undefined || item.practice_kind === 'focus' || item.practice_kind === 'foundation')
      && (item.difficulty_band === undefined || item.difficulty_band === 'suitable'
        || item.difficulty_band === 'lower' || item.difficulty_band === 'higher' || item.difficulty_band === 'unknown')
      && (item.task_labels === undefined || strings(item.task_labels))
      && (item.similar_question_ids === undefined
        || (Array.isArray(item.similar_question_ids) && item.similar_question_ids.every(isPositiveInteger))))
    || (value.target_kind !== undefined && !['skill', 'type', 'knowledge', 'mixed'].includes(String(value.target_kind)))
    || (source != null && (!isRecord(source) || !isPositiveInteger(source.session_id) || typeof source.question_id !== 'string'
      || (source.kind !== 'question' && source.kind !== 'target_reference')
      || (source.fallback_reason != null && !(source.kind === 'target_reference' && source.fallback_reason === 'no_matching_candidate'))
      || (source.difficulty !== null && !(typeof source.difficulty === 'number' && source.difficulty >= 1 && source.difficulty <= 10))))
    || (summary !== undefined && (!isRecord(summary)
      || (summary.gap_breakdown !== undefined && (!isRecord(summary.gap_breakdown) || !Object.values(summary.gap_breakdown).every(count)))
      || ['scope_candidate_count', 'reference_reserved_count',
      'student_fit_count', 'form_and_level_count', 'similar_folded_count', 'preferred_count'].some(key => !count(summary[key]))))) {
    throw new Error('Invalid class assembly candidates')
  }
  return value as unknown as AssemblyAssistantResult
}

const SECTION_ID = /^[A-Za-z0-9_.:-]{1,64}$/

function isQuestionIdList(value: unknown): value is number[] {
  return Array.isArray(value) && value.length <= 500 && value.every(isPositiveInteger)
}

function isSection(value: unknown): value is AssemblySection {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['id', 'title', 'question_ids']) &&
    typeof value.id === 'string' &&
    SECTION_ID.test(value.id) &&
    typeof value.title === 'string' &&
    value.title.length > 0 &&
    value.title.length <= 80 &&
    isQuestionIdList(value.question_ids)
  )
}

function isLayoutMode(value: unknown): value is AssemblyLayoutMode {
  return value === 'sequential' || value === 'grouped_by_type' || value === 'sections'
}

function isPreviewMode(value: unknown): value is AssemblyPreviewMode {
  return value === 'student' || value === 'teacher'
}

function isExportFormat(value: unknown): value is AssemblyExportFormat {
  return value === 'docx' || value === 'markdown' || value === 'pdf'
}

function isPaperRules(v: unknown): v is PaperRules {
  if (!isRecord(v) || (v.purpose !== 'handout' && v.purpose !== 'training')) return false
  const count = v.question_count
  return isPositiveInteger(count) && validPaperQuestionCount(v.purpose, count)
    && isPositiveInteger(v.difficulty_max) && Number(v.difficulty_max) <= 10
    && isPositiveInteger(v.max_questions_per_skill) && Number(v.max_questions_per_skill) <= count
    && isCount(v.max_written_questions) && Number(v.max_written_questions) <= count && isCount(v.recent_activity_count)
}
function isAssemblyContext(v: unknown): v is AssemblyContext {
  return isRecord(v) && isStrings(v.class_ids) && Array.isArray(v.session_ids) && v.session_ids.every(isPositiveInteger)
    && typeof v.curriculum_volume_id === 'string' && (v.title_generated === undefined || typeof v.title_generated === 'boolean')
    && (v.target_kind === undefined || ['skill', 'type', 'knowledge', 'mixed'].includes(String(v.target_kind)))
    && isRecord(v.sources) && Object.values(v.sources).every(s => isRecord(s) && typeof s.key === 'string' && typeof s.label === 'string'
      && isStrings(s.skill_keys) && (s.original === undefined || typeof s.original === 'boolean'))
}

export function decodeAssemblyDraft(value: unknown): AssemblyDraft {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'basket_ids',
      'order_ids',
      'sections',
      'title',
      'header_text',
      'include_answer',
      'layout_mode',
      'preview_mode',
      'revision',
      ...(value.practice_rules === undefined ? [] : ['practice_rules']),
      ...(value.assembly_context === undefined ? [] : ['assembly_context']),
      ...(value.print_layout === undefined ? [] : ['print_layout']),
      ...(value.rule_violations === undefined ? [] : ['rule_violations']),
    ]) ||
    !isQuestionIdList(value.basket_ids) ||
    !isQuestionIdList(value.order_ids) ||
    !Array.isArray(value.sections) ||
    !value.sections.every(isSection) ||
    typeof value.title !== 'string' ||
    value.title.length > 120 ||
    typeof value.header_text !== 'string' ||
    value.header_text.length > 200 ||
    typeof value.include_answer !== 'boolean' ||
    !isLayoutMode(value.layout_mode) ||
    !isPreviewMode(value.preview_mode) ||
    (value.practice_rules !== undefined && value.practice_rules !== null && typeof value.practice_rules !== 'boolean' && !isPaperRules(value.practice_rules)) ||
    (value.assembly_context !== undefined && value.assembly_context !== null && !isAssemblyContext(value.assembly_context)) ||
    (value.print_layout !== undefined && (!isRecord(value.print_layout) || !isRecord(value.print_layout.items) ||
      !Array.isArray(value.print_layout.fonts) || value.print_layout.fonts.length !== 6)) ||
    (value.rule_violations !== undefined && (!Array.isArray(value.rule_violations) || !value.rule_violations.every(v => isRecord(v) && isPositiveInteger(v.question_id) && typeof v.code === 'string' && typeof v.message === 'string'))) ||
    !isRevision(value.revision)
  ) {
    throw new Error('Invalid assembly draft')
  }
  const draft = value as unknown as AssemblyDraft
  // 旧版布尔开关对应当时的 10 题讲义，和服务端 legacy_rules 保持一致。
  return draft.practice_rules === true
    ? { ...draft, practice_rules: { ...defaultPaperRules(), question_count: 10 } }
    : draft
}

function isAssemblyQuestion(value: unknown): value is AssemblyQuestion {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'id',
      'revision',
      'question_number',
      'question_type',
      'question_text',
      'answer_text',
      'difficulty',
      'paper_title',
      'tags',
      'asset_urls',
      'rich_content',
      'score_value',
      ...(value.skill_keys === undefined ? [] : ['skill_keys']),
      ...(value.exam_reference === undefined ? [] : ['exam_reference']),
    ]) &&
    (value.exam_reference == null || isExamAssessment(value.exam_reference)) &&
    isPositiveInteger(value.id) &&
    (value.skill_keys === undefined || isStrings(value.skill_keys)) &&
    isRevision(value.revision) &&
    typeof value.question_number === 'string' &&
    (value.question_type === null || typeof value.question_type === 'string') &&
    typeof value.question_text === 'string' &&
    (value.answer_text === null || typeof value.answer_text === 'string') &&
    (value.difficulty === null || typeof value.difficulty === 'string') &&
    (value.paper_title === null || typeof value.paper_title === 'string') &&
    Array.isArray(value.tags) &&
    Array.isArray(value.asset_urls) &&
    value.asset_urls.every((url) => typeof url === 'string' && url.startsWith('/api/question-bank/')) &&
    isQuestionBankRichContent(value.rich_content) &&
    (
      value.score_value === null ||
      (typeof value.score_value === 'number' && value.score_value >= 0 && value.score_value <= 100)
    )
  )
}

export function decodeAssemblyQuestionList(value: unknown): AssemblyQuestionList {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['items', 'missing_question_ids']) ||
    !Array.isArray(value.items) ||
    !value.items.every(isAssemblyQuestion) ||
    !isQuestionIdList(value.missing_question_ids)
  ) {
    throw new Error('Invalid assembly questions')
  }
  return value as unknown as AssemblyQuestionList
}

function isRecordItem(value: unknown): value is AssemblyRecord {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'id',
      'title',
      'question_ids',
      'order_ids',
      'sections',
      'export_format',
      'filename',
      'include_answer',
      'created_at',
      'question_count',
      'question_type_summary',
      'download_url',
      'source',
    ]) &&
    typeof value.id === 'string' &&
    typeof value.title === 'string' &&
    isQuestionIdList(value.question_ids) &&
    isQuestionIdList(value.order_ids) &&
    Array.isArray(value.sections) &&
    value.sections.every(isSection) &&
    isExportFormat(value.export_format) &&
    typeof value.filename === 'string' &&
    !/[\\/]/.test(value.filename) &&
    typeof value.include_answer === 'boolean' &&
    typeof value.created_at === 'string' &&
    Number.isSafeInteger(value.question_count) &&
    Number(value.question_count) >= 0 &&
    isRecord(value.question_type_summary) &&
    typeof value.download_url === 'string' &&
    value.download_url.startsWith('/api/question-assembly/records/') &&
    (value.source === null || value.source === 'ai')
  )
}

export function decodeAssemblyRecordList(value: unknown): AssemblyRecordList {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['items', 'total']) ||
    !Array.isArray(value.items) ||
    !value.items.every(isRecordItem) ||
    !Number.isSafeInteger(value.total) ||
    Number(value.total) < 0
  ) {
    throw new Error('Invalid assembly records')
  }
  return value as unknown as AssemblyRecordList
}

export function decodeAssemblyRecordDelete(value: unknown): AssemblyRecordDelete {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['record_id', 'deleted']) ||
    typeof value.record_id !== 'string' ||
    typeof value.deleted !== 'boolean'
  ) {
    throw new Error('Invalid assembly record delete')
  }
  return value as unknown as AssemblyRecordDelete
}

export interface AssemblyAddabilityVerdict {
  question_id: number
  code: string | null
  message: string | null
  replace_question_id: number | null
}

export interface AssemblyAddabilityRequest {
  order_ids: number[]
  candidate_ids: number[]
  rules: PaperRules
  class_ids: string[]
  session_ids: number[]
  curriculum_volume_id: string
}

export function decodeAssemblyAddability(value: unknown): { items: AssemblyAddabilityVerdict[] } {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['items']) ||
    !Array.isArray(value.items) ||
    !value.items.every(item =>
      isRecord(item) &&
      hasExactKeys(item, ['question_id', 'code', 'message', 'replace_question_id']) &&
      isPositiveInteger(item.question_id) &&
      (item.code === null || typeof item.code === 'string') &&
      (item.message === null || typeof item.message === 'string') &&
      (item.replace_question_id === null || isPositiveInteger(item.replace_question_id))
    )
  ) {
    throw new Error('Invalid assembly addability')
  }
  return value as unknown as { items: AssemblyAddabilityVerdict[] }
}

export function fetchAssemblyAddability(
  body: AssemblyAddabilityRequest,
  signal?: AbortSignal,
): Promise<{ items: AssemblyAddabilityVerdict[] }> {
  return apiClient.request('/api/question-assembly/assistant/addability', {
    method: 'POST', readOnly: true,
    body,
    signal,
    timeoutMs: 30_000,
    decode: decodeAssemblyAddability,
  })
}

function publicDraftPayload(draft: AssemblyDraft) {
  const payload = { ...draft }
  delete (payload as Partial<AssemblyDraft>).revision
  delete payload.rule_violations
  return payload
}

export type AssemblyDraftMode = 'consolidate' | 'reduce_loss' | 'stretch'
export interface AssemblyLossCounts {
  attempted_loss_student_count: number
  avoidable_loss_count: number
}
export interface AssemblyTargetMetrics extends AssemblyLossCounts {
  max_fit_count: number
}
function isLossCounts(value: unknown): value is AssemblyLossCounts {
  return isRecord(value) && isCount(value.attempted_loss_student_count) && isCount(value.avoidable_loss_count)
}
function isTargetMetrics(value: unknown): value is Record<string, AssemblyTargetMetrics> {
  return isRecord(value) && Object.values(value).every(m => isRecord(m)
    && isLossCounts(m) && isCount(m.max_fit_count))
}
export interface AssemblyDraftCoverage {
  covered_count: number
  avoidable_loss_count: number
  step_count: number
  core_count: number
  buffer_count: number
}
export interface AssemblyQuickResult {
  question_ids: number[]
  additions: Array<{ question_id: number; source: AssemblyExamQuestion; marginal_count?: number }>
  skipped: Record<string, number>
  target_metrics?: Record<string, AssemblyTargetMetrics>
  draft_limit?: number
  coverage?: AssemblyDraftCoverage
  basket_coverage?: { current: number; after: Record<number, number> }
}
export function fetchAssemblyQuickDraft(body: AssemblyAssistantRequest & {
  question_ids: number[]; rules: PaperRules; score_rate_range: AssemblyScoreRange
  roster_class_ids?: string[]
  sort: 'attempted_loss' | 'weak' | 'rate' | 'priority'; ordered_target_keys?: string[]
  mode?: AssemblyDraftMode; use_global_limit?: boolean; coverage_only?: boolean
  preview_changes?: Record<number, number | null>
}, signal?: AbortSignal): Promise<AssemblyQuickResult> {
  return apiClient.request('/api/question-assembly/assistant/quick-draft', { method: 'POST', readOnly: true, body, signal, timeoutMs: 120_000,
    decode: value => {
      if (!isRecord(value) || !Array.isArray(value.additions)
        || !value.additions.every(a => isRecord(a) && isPositiveInteger(a.question_id) && isExamQuestion(a.source)
          && (a.marginal_count === undefined || isCount(a.marginal_count)))
        || !isQuestionIdList(value.question_ids) || !isRecord(value.skipped) || !Object.values(value.skipped).every(isCount)
        || (value.target_metrics !== undefined && !isTargetMetrics(value.target_metrics))
        || (value.basket_coverage !== undefined && (!isRecord(value.basket_coverage)
          || !isCount(value.basket_coverage.current) || !isRecord(value.basket_coverage.after)
          || !Object.values(value.basket_coverage.after).every(isCount)))
        || (value.coverage !== undefined && (!isRecord(value.coverage)
          || !isCount(value.coverage.covered_count) || !isCount(value.coverage.avoidable_loss_count)
          || !isCount(value.coverage.step_count) || !isCount(value.coverage.core_count) || !isCount(value.coverage.buffer_count)))) {
        throw new Error('Invalid quick draft')
      }
      return value as unknown as AssemblyQuickResult
    },
  })
}

export type AssemblySelection = Pick<AssemblyAssistantRequest, 'target_keys' | 'source_exam_item'>

export function fetchAssemblyCandidatePages(
  request: AssemblyAssistantRequest, selections: AssemblySelection[], previewCount: number,
  signal: AbortSignal, onRefreshing: (refreshing: boolean) => void,
): Promise<{ pages: AssemblyAssistantResult[]; previews: AssemblyQuestionList }> {
  return apiClient.request('/api/question-assembly/assistant/candidate-pages', {
    method: 'POST', readOnly: true, signal, timeoutMs: 120_000,
    body: { ...request, target_keys: undefined, source_exam_item: undefined, selections, preview_count: previewCount },
    onResponseHeaders: refreshHeaderHandler(onRefreshing),
    decode: value => {
      if (!isRecord(value) || !Array.isArray(value.pages) || value.pages.length !== selections.length) {
        throw new Error('Invalid candidate pages')
      }
      const pages = value.pages.map((raw, i) => {
        const page = decodeAssemblyAssistant(raw)
        const selection = selections[i]!
        const source = selection.source_exam_item
        if (page.source_match?.session_id !== source?.session_id || page.source_match?.question_id !== source?.question_id
          || page.selected_target_keys.some(key => selection.target_keys && !selection.target_keys.includes(key))) {
          throw new Error('Candidate page does not match selection')
        }
        return page
      })
      const previews = decodeAssemblyQuestionList(value.previews)
      return { pages, previews }
    },
  })
}

export const assemblyApi = {
  getDraft(signal?: AbortSignal): Promise<AssemblyDraft> {
    return apiClient.request('/api/question-assembly/draft', {
      decode: decodeAssemblyDraft,
      signal,
    })
  },

  saveDraft(
    expectedRevision: string,
    draft: AssemblyDraft,
    signal?: AbortSignal,
    checkClassRules = false,
  ): Promise<AssemblyDraft> {
    if (!isRevision(expectedRevision)) throw new Error('Invalid assembly revision')
    return apiClient.request('/api/question-assembly/draft', {
      method: 'PUT',
      body: {
        expected_revision: expectedRevision,
        draft: publicDraftPayload(draft),
        ...(checkClassRules ? { check_class_rules: true } : {}),
      },
      decode: decodeAssemblyDraft,
      signal,
    })
  },

  resolveQuestions(ids: readonly number[], signal?: AbortSignal): Promise<AssemblyQuestionList> {
    const params = new URLSearchParams()
    for (const id of normalizedQuestionIds(ids)) params.append('question_ids', String(id))
    return apiClient.request(`/api/question-assembly/questions?${params.toString()}`, {
      decode: decodeAssemblyQuestionList,
      signal,
    })
  },

  listRecords(limit = 100, signal?: AbortSignal): Promise<AssemblyRecordList> {
    return apiClient.request(`/api/question-assembly/records?limit=${Math.max(1, Math.min(100, Math.floor(limit)))}`, {
      decode: decodeAssemblyRecordList,
      signal,
    })
  },

  deleteRecord(recordId: string, signal?: AbortSignal): Promise<AssemblyRecordDelete> {
    if (!recordId.trim()) throw new Error('Invalid assembly record id')
    return apiClient.request(`/api/question-assembly/records/${encodeURIComponent(recordId)}`, {
      method: 'DELETE',
      decode: decodeAssemblyRecordDelete,
      signal,
    })
  },

  restoreRecord(
    recordId: string,
    expectedRevision: string,
    signal?: AbortSignal,
  ): Promise<AssemblyDraft> {
    if (!recordId.trim() || !isRevision(expectedRevision)) {
      throw new Error('Invalid assembly record restore')
    }
    return apiClient.request(
      `/api/question-assembly/records/${encodeURIComponent(recordId)}/restore`,
      {
        method: 'POST',
        body: { expected_revision: expectedRevision },
        decode: decodeAssemblyDraft,
        signal,
      },
    )
  },
}
