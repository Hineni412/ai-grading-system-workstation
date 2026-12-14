import { apiClient } from './client'
import {
  hasExactKeys,
  isFiniteNumber,
  isNonnegativeInteger,
  isNullableString,
  isPositiveInteger,
  isRecord,
  isRevision,
  isStringArray,
  normalizedQuestionIds,
} from './validation'
import { decodeJobResponse, type JobResponse } from './jobs'

export const QUESTION_BANK_TAG_TYPES = [
  'ability',
  'canonical_knowledge_id',
  'curriculum_section',
  'error_type',
  'essay_subtype',
  'exam_scope',
  'knowledge_point',
  'measured_skill_name',
  'method',
  'model',
  'special_type',
  'prerequisite',
  'skill',
  'student_level',
  'sub_skill',
  'supporting_skill_name',
  'thought',
  'teaching_stage',
] as const

export type QuestionBankTagType = (typeof QUESTION_BANK_TAG_TYPES)[number]

export type QuestionRepairKind = 'skills' | 'analysis' | 'all'
export type QuestionBankSubmittedJobType = 'question_bank_repair' | 'question_type_pool' | 'classification_organize'
export type QuestionRepairPart = 'tags' | 'evidence' | 'criteria' | 'skills' | 'types' | 'knowledge_points' | 'attributes'
export type QuestionRepairBlock = '' | 'source' | 'review' | 'standard' | 'type_pending' | 'no_match' | 'type_pool'
export type QuestionRepairNoMatchPart = 'types' | 'knowledge_points' | 'skills' | 'attributes'
export interface QuestionCompletion {
  workflow?: 'complete' | 'awaiting_classification' | 'needs_attention'
  basic: 'complete' | 'incomplete' | 'source_review'
  training: 'ready' | 'blocked' | 'missing_target'
  diagnostics: 'linked' | 'not_required' | 'out_of_scope' | 'unmatched' | 'pending' | 'unavailable'
  classification: 'matched' | 'unmatched' | 'pending'
}
export interface QuestionCompletionSummary {
  question_count: number
  complete_count?: number
  awaiting_classification_count?: number
  needs_attention_count?: number
  basic_complete_count: number
  training_ready_count: number
  diagnostics_pending_count: number
  diagnostics_unmatched_count: number
  classification_matched_count: number
  classification_unmatched_count: number
  classification_pending_count: number
}
export interface ManualSkillGap {
  part_id: string
  point_id: string
  part_number: number
  point_number: number
}

export interface SkillCatalog {
  release_id: string
  options: { key: string; label: string }[]
}

export interface QuestionRepairPreview {
  skill_catalog?: SkillCatalog
  request_plan?: AnalysisRequestPlan
  kind: QuestionRepairKind
  fingerprint: string
  scanned_count: number
  question_count: number
  repairable_count: number
  model_calls: number
  key_step_volume_ids: string[]
  criteria_review: { id: number; question_number: string; paper_title: string }[]
  counts: Record<QuestionRepairPart, number>
  items: {
    id: number; question_number: string; paper_title: string; stem_preview?: string
    missing: QuestionRepairPart[]; blocked_reason: string; attention_reason?: string
    blocked_kind?: QuestionRepairBlock; type_pending_reason?: string
    no_match?: Partial<Record<QuestionRepairNoMatchPart, string>>; legacy_unclassified?: boolean
    type_scope?: 'volume' | 'junior'; curriculum_volume_id?: string | null
    revision: string; completion?: QuestionCompletion
    evidence_version_id?: string | null; manual_skill_gaps?: ManualSkillGap[]
  }[]
  completion_summary?: QuestionCompletionSummary
  model_name?: string | null
  junior_type_candidate_count?: number
  pool_review_job_id?: number | null
  classification_review_count?: number
  pool_fingerprint?: string
  todo_counts?: Record<'ai' | 'criteria' | 'source' | 'no_link' | 'pool', number>
  repair_step_counts?: Record<'analysis' | 'types' | 'types_junior' | 'knowledge_points' | 'skills' | 'attributes', number>
  page?: number
  page_size?: number
  page_total?: number
}

export interface AnalysisRequestPlan {
  analysis_questions: number
  link_questions: number
  analysis_requests: number
  repair_requests: number
  link_requests: number
  classification_requests?: number
  request_limit: number
}
export function analysisRequestPlan(analysisCount: number, linkCount: number, linkRequests = 2 * Math.ceil(linkCount / 8), classificationRequests = linkCount): AnalysisRequestPlan {
  return { analysis_questions: analysisCount, link_questions: linkCount, analysis_requests: analysisCount,
    repair_requests: analysisCount, link_requests: linkRequests, classification_requests: classificationRequests,
    request_limit: 2 * analysisCount + linkRequests + classificationRequests }
}
export function repairRequestPlan(items: QuestionRepairPreview['items']): AnalysisRequestPlan {
  const eligible = items.filter(item => !item.blocked_reason)
  const analysis = new Set(eligible.filter(item => item.missing.some(part => ['tags', 'evidence', 'criteria'].includes(part))).map(item => item.id))
  const links = new Set([...analysis, ...eligible.filter(item => (['skills', 'knowledge_points'] as const)
    .some(part => item.missing.includes(part) && !item.no_match?.[part])
    || item.missing.includes('types') && !item.no_match?.types || item.missing.includes('attributes')).map(item => item.id)])
  const linkGroups = new Map<string, number>()
  for (const item of eligible) {
    if (!links.has(item.id)) continue
    const key = item.curriculum_volume_id ?? ''
    linkGroups.set(key, (linkGroups.get(key) ?? 0) + 1)
  }
  const linkRequests = 2 * [...linkGroups.values()].reduce((sum, group) => sum + Math.ceil(group / 8), 0)
  return analysisRequestPlan(analysis.size, links.size, linkRequests)
}
export function analysisIntakeCostNote(plan: AnalysisRequestPlan): string {
  return `本次最多发送 ${plan.request_limit} 次请求：题目分析不超过 ${plan.analysis_requests} 次，定向修复不超过 ${plan.repair_requests} 次，补关联不超过 ${plan.link_requests} 次，六册缺项补打不超过 ${plan.classification_requests ?? 0} 次。六册仅补缺失字段，明确无匹配才进入分类储备。按服务商计费，结果未知时不会自动重发。`
}

function decodeRepairPreview(value: unknown): QuestionRepairPreview {
  if (!isRecord(value) || typeof value.fingerprint !== 'string' || !/^[0-9a-f]{64}$/.test(value.fingerprint)
      || !Array.isArray(value.items) || !isRecord(value.counts) || value.model_calls !== 0
      || !['skills', 'analysis', 'all'].includes(String(value.kind))
      || !isStringArray(value.key_step_volume_ids)
      || (value.skill_catalog !== undefined && (!isRecord(value.skill_catalog)
        || !isRevision(value.skill_catalog.release_id) || !Array.isArray(value.skill_catalog.options)
        || !value.skill_catalog.options.every(row => isRecord(row) && typeof row.key === 'string'
          && row.key.startsWith('sk_') && typeof row.label === 'string')))
      || !Array.isArray(value.criteria_review) || !value.criteria_review.every(row => isRecord(row)
        && Number.isSafeInteger(row.id) && typeof row.question_number === 'string' && typeof row.paper_title === 'string')
      || !['scanned_count', 'question_count', 'repairable_count'].every(key => Number.isSafeInteger(value[key]) && Number(value[key]) >= 0)
      || !['tags', 'evidence', 'criteria', 'skills', 'types', 'knowledge_points'].every(key => Number.isSafeInteger((value.counts as Record<string, unknown>)[key]))
      || !value.items.every(item => isRecord(item) && isPositiveInteger(item.id)
        && typeof item.question_number === 'string' && typeof item.paper_title === 'string' && typeof item.blocked_reason === 'string'
        && (item.manual_skill_gaps === undefined || (isRevision(item.evidence_version_id)
          && Array.isArray(item.manual_skill_gaps) && item.manual_skill_gaps.every(gap => isRecord(gap)
            && isRevision(gap.part_id) && isRevision(gap.point_id)
            && isPositiveInteger(gap.part_number) && isPositiveInteger(gap.point_number))))
        && (item.stem_preview === undefined || typeof item.stem_preview === 'string')
        && (item.type_pending_reason === undefined || typeof item.type_pending_reason === 'string')
        && (item.blocked_kind === undefined || ['', 'source', 'review', 'standard', 'type_pending', 'no_match', 'type_pool'].includes(String(item.blocked_kind)))
        && (item.type_scope === undefined || ['volume', 'junior'].includes(String(item.type_scope)))
        && (item.no_match === undefined || (isRecord(item.no_match)
          && Object.entries(item.no_match).every(([key, text]) => ['types', 'knowledge_points', 'skills', 'attributes'].includes(key) && typeof text === 'string')))
        && (item.legacy_unclassified === undefined || typeof item.legacy_unclassified === 'boolean')
        && Array.isArray(item.missing) && item.missing.every(part => ['tags', 'evidence', 'criteria', 'skills', 'types', 'knowledge_points', 'attributes'].includes(String(part))))
      || (value.model_name !== undefined && value.model_name !== null && typeof value.model_name !== 'string')
      || (value.pool_review_job_id !== undefined && value.pool_review_job_id !== null
        && !isPositiveInteger(value.pool_review_job_id))
      || (value.pool_fingerprint !== undefined && typeof value.pool_fingerprint !== 'string')) {
    throw new Error('Invalid repair preview')
  }
  return value as unknown as QuestionRepairPreview
}

export interface QuestionBankTag {
  tag_type: QuestionBankTagType
  tag_value: string
  confidence: number | null
}

// 知识点标签值是"册｜章｜小节｜细分点"全路径；界面显示去掉题型前缀的末端节点名，
// 完整路径保留在标签值本身（筛选、跨模块契约都依赖全名）。
export function knowledgeLeafLabel(value: string): string {
  const parts = value.split(/[|｜/]/).map((part) => part.trim()).filter(Boolean)
  return (parts[parts.length - 1] ?? value).replace(/^题型[·：:]\s*/, '')
}

export function skillLeafLabel(value: string): string {
  return knowledgeLeafLabel(value).replace(/^技能·/, '')
}

// 作答形式可附带解答子类，如「解答题 · 证明」。
export const ESSAY_SUBTYPE_TAGS = ['画图', '计算', '证明'] as const

export function questionTypeWithSubtype(
  questionType: string | null | undefined,
  tags: QuestionBankTag[],
): string {
  const base = (questionType ?? '').trim() || '未分类'
  const subtypes = tags.filter(tag => ESSAY_SUBTYPE_TAGS.some(value => value === tag.tag_value))
  const subtype = subtypes.find(tag => tag.tag_type === 'essay_subtype')
    ?? subtypes.find(tag => tag.tag_type === 'special_type')
  return subtype ? `${base} · ${subtype.tag_value}` : base
}

export interface EssayTask {
  kind: string
  tool: string
  object: string
  grid: boolean
  application: boolean
  purpose?: string
  basis: string
}
export interface EssayPart {
  part_id: string
  label: string
  tasks: EssayTask[]
  pending_reason: string
  source: string
}
export interface EssayCatalog { groups: Record<string, string[]>; tools: string[]; objects: string[] }

export interface QuestionTeachingProgress {
  effective_min_volume_id: string
  effective_min_volume_label: string
  effective_min_volume_order: number
  source: 'teacher' | 'ai' | 'local' | null
  evidence: string[]
  released: boolean
}

export const teachingProgressSourceLabels = {
  teacher: '教师设定',
  ai: 'AI 标注',
  local: '本地检测',
}

export type QuestionTeachingProgressChange =
  | { mode: 'set'; min_volume_id: string }
  | { mode: 'release' | 'auto' }

export interface QuestionBankListItem {
  essay_summary?: { title: string; matches: Record<string, string[]> }
  exam_reference?: ExamAssessment
  id: number
  duplicate_of_question_id?: number | null
  duplicate_labels_reused?: boolean
  evidence_point_count?: number
  duplicate_members?: { id: number; paper_id: number | null; question_number: string; paper_title: string | null }[]
  revision: string
  paper_id: number | null
  question_number: string
  question_type: string | null
  question_text: string
  answer_text: string | null
  difficulty: string | null
  typicality: string | null
  reason: string | null
  needs_review: boolean
  criteria_needs_review: boolean
  has_images: boolean
  needs_image_review: boolean
  created_at: string
  updated_at: string
  paper_title: string | null
  year: string | null
  province: string | null
  city: string | null
  district: string | null
  exam_type: string | null
  grade: string | null
  semester: string | null
  textbook_version: string | null
  tags: QuestionBankTag[]
  asset_urls: string[]
  /**
   * Older in-memory fixtures and cached caller objects may not include the
   * structured preview yet. Network responses remain strict at decode time.
   */
  rich_content?: QuestionBankRichContent
  labels?: { primary_type: { key: string; label: string } | null; secondary_types: { key: string; label: string }[]; knowledge_points: { key: string; label: string }[]; knowledge_coverage?: boolean }
  skills?: { stable_key: string; display_name: string }[]
  diagnostic_skills?: { stable_key: string; display_name: string }[]
  skill_hits?: { point_id: string; point_label: string }[]
  exam_frequency?: { midterm: number | null; final: number | null } | null
  teaching_progress?: QuestionTeachingProgress
}

export interface QuestionBankListResponse {
  items: QuestionBankListItem[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

export interface QuestionBankQuestionRef {
  id: number
  paper_id: number
  question_number: string
}

export interface QuestionBankQuestionRefListResponse {
  items: QuestionBankQuestionRef[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

export interface QuestionBankPaper {
  id: number
  analysis_loaded?: boolean
  is_exam_reference?: boolean
  can_be_exam_reference?: boolean
  is_entrance_exam?: boolean
  exam_year?: { year: number | null; status: string; reason: string } | null
  title: string | null
  year: string | null
  province: string | null
  city: string | null
  district: string | null
  exam_type: string | null
  grade: string | null
  semester: string | null
  folder_name: string | null
  textbook_version: string | null
  curriculum_volume_id: string | null
  import_status: string | null
  created_at: string
  updated_at: string
  question_count: number
  tagged_question_count: number
  tagged_any_question_count: number
  evidence_question_count: number
  criteria_question_count: number
  criteria_needs_review_count: number
  complete_analysis_count: number
  skill_unlinked_question_count?: number
  source_type: 'docx' | 'pdf' | 'other'
}

export interface QuestionBankPaperListResponse {
  items: QuestionBankPaper[]
  total: number
}

export interface QuestionBankPaperMetadataInput {
  title: string
  year: string | null
  province: string | null
  city: string | null
  district: string | null
  exam_type: string | null
  grade: string | null
  semester: string | null
  folder_name: string | null
  textbook_version: string | null
}

export interface QuestionBankPaperMetadataResult
  extends QuestionBankPaperMetadataInput {
  id: number
  updated_at: string
  display_only: boolean
}

export interface QuestionBankPaperPermanentDeleteSelection {
  id: number
  expected_updated_at: string
}

export interface QuestionBankPaperPermanentDeleteImpact {
  paper_count: number
  question_count: number
  retained_shared_question_count: number
  permanent_delete_phrase: string
}

export interface QuestionBankPaperPermanentDeleteResult {
  deleted_paper_ids: number[]
  deleted_question_count: number
  deleted_tag_count: number
  deleted_analysis_record_count: number
  removed_training_link_count: number
  removed_knowledge_graph_link_count: number
  deleted_file_count: number
  skipped_shared_file_count: number
  storage_cleanup_pending: boolean
  post_delete_updates_pending: boolean
}

export type CurriculumSectionKind =
  | 'activity'
  | 'activity_group'
  | 'exercise'
  | 'lesson'
  | 'optional_lesson'
  | 'reflection'
  | 'review'

export interface CurriculumSourceRef {
  node_id: string
  relative_url: string
}

export interface CurriculumKnowledgePoint {
  id: string
  order: number
  label: string
  display_name: string
  parent_knowledge_id: string
  source_ref: CurriculumSourceRef
}

export interface CurriculumSection {
  id: string
  knowledge_id: string
  order: number
  number: string | null
  title: string
  label: string
  kind: CurriculumSectionKind
  display_name: string
  source_ref: CurriculumSourceRef
  knowledge_points: CurriculumKnowledgePoint[]
}

export interface CurriculumChapter {
  id: string
  knowledge_id: string
  order: number
  number: string | null
  title: string
  label: string
  kind: 'chapter' | 'activity'
  display_name: string
  source_ref: CurriculumSourceRef
  exam_scope_values: string[]
  sections: CurriculumSection[]
}

export interface CurriculumVolumeStatistics {
  raw_nodes: number
  excluded_nodes: number
  retained_nodes: number
}

export interface CurriculumCatalogStatistics extends CurriculumVolumeStatistics {
  chapters: number
  sections: number
  knowledge_points: number
}

export interface CurriculumVolume {
  id: string
  order: number
  label: string
  grade: string
  semester: string
  textbook_version: string
  source: Record<string, unknown>
  statistics: CurriculumVolumeStatistics
  chapters: CurriculumChapter[]
}

export interface CurriculumCatalog {
  schema_version: 2
  catalog_id: string
  knowledge_standard_id: string
  publisher: string
  subject: string
  edition: string
  statistics: CurriculumCatalogStatistics
  volumes: CurriculumVolume[]
}

export interface QuestionBankWriteResult {
  question_id: number
  revision: string
  deleted: boolean
  tags: QuestionBankTag[]
}

export interface QuestionImportUpload {
  upload_id: string
  filename: string
  suffix: '.docx' | '.pdf'
  size: number
  sha256: string
}

export interface QuestionImportRequest {
  request_id: string
  upload_id: string
  filename: string
  size: number
  sha256: string
  status: 'pending'
}

export interface QuestionTaskContext {
  papers: Array<{ id: number; title: string | null }>
  source_filename: string | null
}

export interface QuestionBankAssetLink {
  index: number
  url: string
}

export interface QuestionBankRichInlineSegment {
  text: string
  superscript: boolean
  subscript: boolean
  underline: boolean
  line_break: boolean
}

export interface QuestionBankRichTableCell {
  segments: QuestionBankRichInlineSegment[]
}

export interface QuestionBankRichTableRow {
  cells: QuestionBankRichTableCell[]
}

export interface QuestionBankRichBlock {
  /**
   * Optional only for legacy caller-owned objects. API decoders still require
   * the complete structured shape before accepting a server response.
   */
  kind?: 'paragraph' | 'table'
  text: string
  segments?: QuestionBankRichInlineSegment[]
  /**
   * Controlled HTML projected from the frozen Word XML: text runs keep their
   * styling, images stay inline in document order, formulas are
   * KaTeX-hydratable `.qm[data-latex]` spans. Empty for blocks whose XML is
   * unavailable or drifted from the stored text — renderers must then fall
   * back to `segments`/`rows`.
   */
  html?: string
  rows?: QuestionBankRichTableRow[]
  asset_indexes: number[]
  asset_urls: string[]
}

export interface QuestionBankRichContent {
  available: boolean
  question_block_count: number
  answer_block_count: number
  question_blocks: QuestionBankRichBlock[]
  answer_blocks: QuestionBankRichBlock[]
}

export interface QuestionBankFacet {
  value: string
  count: number
  label?: string
}

export interface QuestionBankFacets {
  essay_terms?: QuestionBankFacet[]
  primary_sections: QuestionBankFacet[]
  task_types?: QuestionBankFacet[]
  exam_scopes: QuestionBankFacet[]
  curriculum_sections: QuestionBankFacet[]
  knowledge_points: QuestionBankFacet[]
  curriculum_chapters: QuestionBankFacet[]
  abilities: QuestionBankFacet[]
  methods: QuestionBankFacet[]
  thoughts: QuestionBankFacet[]
  models: QuestionBankFacet[]
  special_types: QuestionBankFacet[]
  error_types: QuestionBankFacet[]
  error_pattern_categories: QuestionBankFacet[]
  student_levels: QuestionBankFacet[]
  teaching_stages: QuestionBankFacet[]
  sub_skills: QuestionBankFacet[]
  question_types: QuestionBankFacet[]
  years: QuestionBankFacet[]
  exam_types: QuestionBankFacet[]
  grades: QuestionBankFacet[]
}

// 相似题推荐理由按维度分组：标签类维度的 values 是原始标签值
// （知识点/技能为全路径，展示时取叶子名），信号类维度的 values 是展示短语。
export type SimilarityReasonKind =
  | 'type'
  | 'knowledge_point'
  | 'skill'
  | 'method'
  | 'model'
  | 'difficulty'
  | 'wording'
  | 'question_type'
  | 'text_fragment'

export interface SimilarityReason {
  kind: SimilarityReasonKind
  values: string[]
}

export interface SimilarQuestionItem extends QuestionBankListItem {
  similarity_score: number
  similarity_reasons: SimilarityReason[]
}

export interface SimilarQuestionResponse {
  question_id: number
  items: SimilarQuestionItem[]
}

export interface QuestionBankPreview {
  preview_type: 'question' | 'answer'
  status: string
  page_number: number | null
  bbox: {
    x0: number | null
    y0: number | null
    x1: number | null
    y1: number | null
  } | null
  updated_at: string
  url: string | null
}

export interface QuestionJobFailure {
  question_id: number
  category: string
  message: string
}

export interface QuestionBankDetail extends QuestionBankListItem {
  essay_parts?: EssayPart[]
  page_range: string | null
  assets: QuestionBankAssetLink[]
  rich_content: QuestionBankRichContent
  previews: QuestionBankPreview[]
  error_patterns?: QuestionErrorPattern[]
  wrong_option_letters?: string[]
  selectable_skills?: QuestionBankSkillOption[]
}

export interface QuestionBankSkillOption {
  key: string
  label: string
}

export interface QuestionErrorPattern {
  id: number
  category: string | null
  pattern: string
  explanation: string
  trigger_kind: 'option' | 'wrong_answer' | 'step' | 'observation'
  trigger_value: string
  status: 'candidate' | 'confirmed'
  source: string
  has_evidence: boolean
  skill_key?: string | null
  skill_label?: string | null
  skill_keys?: string[]
  skill_labels?: string[]
  skill_source?: 'teacher' | 'criterion' | 'question' | null
}

export type CoreResolutionStatus = 'resolved' | 'ambiguous' | 'unmapped'
export type FineTermRole = 'direct' | 'supporting_prerequisite'

export interface SolutionEvidenceCoreResolution {
  status: CoreResolutionStatus
  stable_keys: string[]
  reason: string
}

export interface SolutionEvidenceFineTermLink {
  fine_term_id: string
  fine_term_name: string
  role: FineTermRole
  core_resolution: SolutionEvidenceCoreResolution
}

export interface SolutionEvidencePoint {
  evidence_point_id: string
  answer_kind?: 'fixed' | 'conditions'
  target: string
  observable_evidence: string
  fine_term_links: SolutionEvidenceFineTermLink[]
  equivalent_rules: string[]
  counterexamples: string[]
}

export interface SolutionEvidencePart {
  part_id: string
  label: string
  response_mode: 'exact_objective' | 'short_answer_points' | 'process_required' | 'visual_construction'
  canonical_answer: string
  accepted_forms: string[]
  full_answer: string
  proof_obligations: string[]
  visual_requirements: string[]
  deduction_policy: string[]
  allow_alternative_methods: boolean
  evidence_points: SolutionEvidencePoint[]
}

export interface WholeQuestionClassification {
  direct_fine_terms: Array<{ fine_term_id: string; fine_term_name: string }>
  supporting_prerequisite_fine_terms: Array<{ fine_term_id: string; fine_term_name: string }>
  direct_resolved_core_node_ids: string[]
  supporting_resolved_core_node_ids: string[]
  direct_ambiguous_core_node_ids: string[]
  supporting_ambiguous_core_node_ids: string[]
  direct_unmapped_fine_term_ids: string[]
  supporting_unmapped_fine_term_ids: string[]
  resolved_core_node_ids: string[]
  ambiguous_core_node_ids: string[]
  unmapped_fine_term_ids: string[]
}

export interface QuestionSolutionEvidence {
  schema_version: 'question-solution-evidence-v1' | 'question-solution-evidence-v2'
  question_id: number
  source_content_hash: string
  parts: SolutionEvidencePart[]
  auxiliary_rules: string[]
  rationale: string
  confidence: number
  content_hash: string
  version_id: string
  whole_question_classification: WholeQuestionClassification
}

export interface QuestionSolutionEvidenceResponse {
  question_id: number
  available: boolean
  evidence_version_id: string | null
  status: 'proposed' | 'approved' | 'rejected' | 'superseded' | 'stale' | null
  evidence: QuestionSolutionEvidence | null
  point_labels?: Record<string, { knowledge: string[]; skills: string[]; prerequisites: string[] }>
  part_assessments?: Array<{ part_id: string; difficulty: number | null; source: string; rationale: string; formula_version?: string; review_note?: string; corrections?: Array<{ field: string; returned: number | string; saved: number }> }>
  assessment_revision?: string | null
}

export type QuestionBankTagStatus = 'all' | 'tagged' | 'untagged'
export type QuestionBankAnalysisStatus = 'all' | 'complete' | 'incomplete'
export type QuestionBankSort =
  | 'newest'
  | 'paper_order'
  | 'difficulty_desc'
  | 'difficulty_asc'
  | 'frequency_desc'
  | 'frequency_asc'

export interface QuestionBankFilters {
  typeKeys?: string[]
  primaryTypeOnly?: boolean
  excludedQuestionIds?: number[]
  missingType?: boolean
  missingKnowledge?: boolean
  skillKeys?: string[]
  skillUnlinked?: boolean
  examSameType?: boolean
  includeSkills?: boolean
  page?: number
  pageSize?: number
  questionNumber?: string
  keyword?: string
  knowledgePoint?: string
  knowledgePoints?: string[]
  abilities?: string[]
  methods?: string[]
  thoughts?: string[]
  models?: string[]
  specialTypes?: string[]
  errorTypes?: string[]
  errorPatternCategories?: string[]
  studentLevels?: string[]
  teachingStages?: string[]
  subSkills?: string[]
  difficultyMin?: number
  difficultyMax?: number
  questionTypes?: string[]
  essayTerms?: string[]
  essayMode?: "any" | "all"
  questionIds?: number[]
  paperIds?: number[]
  years?: string[]
  examTypes?: string[]
  grades?: string[]
  curriculumVolumeIds?: string[]
  examScopes?: string[]
  curriculumSections?: string[]
  scopeMode?: 'any' | 'primary' | 'strict'
  tagStatus?: QuestionBankTagStatus
  analysisStatus?: QuestionBankAnalysisStatus
  sort?: QuestionBankSort
  criteriaNeedsReview?: boolean
  teachingProgressChapter?: string
  collapseDuplicates?: boolean
}

const QUESTION_LIST_KEYS = [
  'id',
  'revision',
  'paper_id',
  'question_number',
  'question_type',
  'question_text',
  'answer_text',
  'difficulty',
  'typicality',
  'reason',
  'needs_review',
  'criteria_needs_review',
  'has_images',
  'needs_image_review',
  'created_at',
  'updated_at',
  'paper_title',
  'year',
  'province',
  'city',
  'district',
  'exam_type',
  'grade',
  'semester',
  'textbook_version',
  'tags',
  'asset_urls',
  'rich_content',
] as const

function hasExactQuestionKeys(value: Record<string, unknown>, keys: readonly string[]): boolean {
  const summary = value.essay_summary
  if (summary !== undefined && (!isRecord(summary) || typeof summary.title !== 'string'
    || !isRecord(summary.matches) || !Object.values(summary.matches).every(isStringArray))) return false
  if (value.essay_parts !== undefined && (!Array.isArray(value.essay_parts) || !value.essay_parts.every(part =>
    isRecord(part) && ['part_id', 'label', 'pending_reason', 'source'].every(key => typeof part[key] === 'string') &&
    Array.isArray(part.tasks) && part.tasks.every(task => isRecord(task) &&
      ['kind', 'tool', 'object', 'basis'].every(key => typeof task[key] === 'string') && typeof task.grid === 'boolean' && typeof task.application === 'boolean')))) return false
  const base = Object.fromEntries(Object.entries(value).filter(([key]) =>
    !['essay_summary', 'essay_parts', 'duplicate_of_question_id', 'duplicate_labels_reused', 'labels', 'skills', 'diagnostic_skills', 'skill_hits', 'evidence_point_count', 'duplicate_members', 'exam_frequency', 'exam_reference', 'teaching_progress'].includes(key)))
  return hasExactKeys(base, keys)
}

function hasRequiredKeys(value: Record<string, unknown>, keys: readonly string[]): boolean {
  return keys.every((key) => Object.prototype.hasOwnProperty.call(value, key))
}

function isHex(value: unknown, length: number): value is string {
  return typeof value === 'string' && new RegExp(`^[0-9a-f]{${length}}$`).test(value)
}

function isNullableInteger(value: unknown): value is number | null {
  return value === null || isPositiveInteger(value)
}

function isQuestionBankTag(value: unknown): value is QuestionBankTag {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['tag_type', 'tag_value', 'confidence']) &&
    typeof value.tag_type === 'string' &&
    QUESTION_BANK_TAG_TYPES.some((item) => item === value.tag_type) &&
    typeof value.tag_value === 'string' &&
    value.tag_value.length > 0 &&
    (
      value.confidence === null ||
      (
        typeof value.confidence === 'number' &&
        Number.isFinite(value.confidence) &&
        value.confidence >= 0 &&
        value.confidence <= 1
      )
    )
  )
}

function isQuestionBankListItem(value: unknown): value is QuestionBankListItem {
  if (!isRecord(value) || !hasExactQuestionKeys(value, QUESTION_LIST_KEYS)) return false
  return hasQuestionBankListFields(value)
}

function isQuestionLabelSummary(value: unknown): boolean {
  const ref = (item: unknown) => isRecord(item) && hasExactKeys(item, ['key', 'label']) && typeof item.key === 'string' && typeof item.label === 'string'
  if (!isRecord(value)) return false
  const keys = ['primary_type', 'secondary_types', 'knowledge_points']
  if (value.knowledge_coverage !== undefined) keys.push('knowledge_coverage')
  return hasExactKeys(value, keys)
    && (value.knowledge_coverage === undefined || typeof value.knowledge_coverage === 'boolean')
    && (value.primary_type === null || ref(value.primary_type))
    && Array.isArray(value.secondary_types) && value.secondary_types.length <= 2 && value.secondary_types.every(ref)
    && Array.isArray(value.knowledge_points) && value.knowledge_points.every(ref)
}

function isTeachingProgress(value: unknown): value is QuestionTeachingProgress {
  return isRecord(value) && hasExactKeys(value, [
    'effective_min_volume_id', 'effective_min_volume_label', 'effective_min_volume_order',
    'source', 'evidence', 'released',
  ])
    && typeof value.effective_min_volume_id === 'string'
    && typeof value.effective_min_volume_label === 'string'
    && isPositiveInteger(value.effective_min_volume_order) && value.effective_min_volume_order <= 6
    && (value.source === null || value.source === 'teacher' || value.source === 'ai' || value.source === 'local')
    && isStringArray(value.evidence)
    && typeof value.released === 'boolean'
}

function hasQuestionBankListFields(value: Record<string, unknown>): boolean {
  return (
    (value.exam_reference === undefined || isExamAssessment(value.exam_reference)) &&
    (value.teaching_progress === undefined || isTeachingProgress(value.teaching_progress)) &&
    (value.labels === undefined || isQuestionLabelSummary(value.labels)) &&
    (value.evidence_point_count === undefined || isNonnegativeInteger(value.evidence_point_count)) &&
    (value.duplicate_members === undefined || (Array.isArray(value.duplicate_members) && value.duplicate_members.every(member => isRecord(member) && hasExactKeys(member, ['id', 'paper_id', 'question_number', 'paper_title']) && isPositiveInteger(member.id) && isNullableInteger(member.paper_id) && typeof member.question_number === 'string' && isNullableString(member.paper_title)))) &&
    (value.skills === undefined || (Array.isArray(value.skills) && value.skills.every((item) =>
      isRecord(item) && hasExactKeys(item, ['stable_key', 'display_name'])
      && typeof item.stable_key === 'string' && item.stable_key.startsWith('sk_') && typeof item.display_name === 'string'))) &&
    (value.diagnostic_skills === undefined || (Array.isArray(value.diagnostic_skills) && value.diagnostic_skills.every((item) =>
      isRecord(item) && hasExactKeys(item, ['stable_key', 'display_name'])
      && typeof item.stable_key === 'string' && item.stable_key.startsWith('sk_') && typeof item.display_name === 'string'))) &&
    (value.skill_hits === undefined || (Array.isArray(value.skill_hits) && value.skill_hits.every((item) =>
      isRecord(item) && hasExactKeys(item, ['point_id', 'point_label'])
      && typeof item.point_id === 'string' && typeof item.point_label === 'string'))) &&
    (value.exam_frequency === undefined || value.exam_frequency === null || (isRecord(value.exam_frequency)
      && hasExactKeys(value.exam_frequency, ['midterm', 'final'])
      && [value.exam_frequency.midterm, value.exam_frequency.final].every(
        (rate) => rate === null || (isFiniteNumber(rate) && rate >= 0 && rate <= 1)))) &&
    isPositiveInteger(value.id) &&
    (value.duplicate_of_question_id === undefined || value.duplicate_of_question_id === null || isPositiveInteger(value.duplicate_of_question_id)) &&
    (value.duplicate_labels_reused === undefined || typeof value.duplicate_labels_reused === 'boolean') &&
    isRevision(value.revision) &&
    isNullableInteger(value.paper_id) &&
    typeof value.question_number === 'string' &&
    isNullableString(value.question_type) &&
    typeof value.question_text === 'string' &&
    isNullableString(value.answer_text) &&
    isNullableString(value.difficulty) &&
    isNullableString(value.typicality) &&
    isNullableString(value.reason) &&
    typeof value.needs_review === 'boolean' &&
    typeof value.criteria_needs_review === 'boolean' &&
    typeof value.has_images === 'boolean' &&
    typeof value.needs_image_review === 'boolean' &&
    typeof value.created_at === 'string' &&
    typeof value.updated_at === 'string' &&
    isNullableString(value.paper_title) &&
    isNullableString(value.year) &&
    isNullableString(value.province) &&
    isNullableString(value.city) &&
    isNullableString(value.district) &&
    isNullableString(value.exam_type) &&
    isNullableString(value.grade) &&
    isNullableString(value.semester) &&
    isNullableString(value.textbook_version) &&
    Array.isArray(value.tags) &&
    value.tags.every(isQuestionBankTag) &&
    isStringArray(value.asset_urls) &&
    value.asset_urls.every((url) => url.startsWith('/api/question-bank/')) &&
    isQuestionBankRichContent(value.rich_content)
  )
}

function isControlledQuestionUrl(value: unknown): value is string {
  return typeof value === 'string' && value.startsWith('/api/question-bank/questions/')
}

function isNullableFiniteNumber(value: unknown): value is number | null {
  return value === null || (typeof value === 'number' && Number.isFinite(value))
}

function isAssetLink(value: unknown): value is QuestionBankAssetLink {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['index', 'url']) &&
    isNonnegativeInteger(value.index) &&
    isControlledQuestionUrl(value.url)
  )
}

function isRichInlineSegment(value: unknown): value is QuestionBankRichInlineSegment {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'text',
      'superscript',
      'subscript',
      'underline',
      'line_break',
    ]) &&
    typeof value.text === 'string' &&
    typeof value.superscript === 'boolean' &&
    typeof value.subscript === 'boolean' &&
    typeof value.underline === 'boolean' &&
    typeof value.line_break === 'boolean'
  )
}

function isRichTableCell(value: unknown): value is QuestionBankRichTableCell {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['segments']) &&
    Array.isArray(value.segments) &&
    value.segments.every(isRichInlineSegment)
  )
}

function isRichTableRow(value: unknown): value is QuestionBankRichTableRow {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['cells']) &&
    Array.isArray(value.cells) &&
    value.cells.every(isRichTableCell)
  )
}

function isRichBlock(value: unknown): value is QuestionBankRichBlock {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'kind',
      'text',
      'segments',
      'rows',
      'html',
      'asset_indexes',
      'asset_urls',
    ]) &&
    (value.kind === 'paragraph' || value.kind === 'table') &&
    typeof value.text === 'string' &&
    Array.isArray(value.segments) &&
    value.segments.every(isRichInlineSegment) &&
    Array.isArray(value.rows) &&
    value.rows.every(isRichTableRow) &&
    typeof value.html === 'string' &&
    Array.isArray(value.asset_indexes) &&
    value.asset_indexes.every(isNonnegativeInteger) &&
    Array.isArray(value.asset_urls) &&
    value.asset_urls.every(isControlledQuestionUrl)
  )
}

export function isQuestionBankRichContent(value: unknown): value is QuestionBankRichContent {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'available',
      'question_block_count',
      'answer_block_count',
      'question_blocks',
      'answer_blocks',
    ]) &&
    typeof value.available === 'boolean' &&
    isNonnegativeInteger(value.question_block_count) &&
    isNonnegativeInteger(value.answer_block_count) &&
    Array.isArray(value.question_blocks) &&
    value.question_blocks.every(isRichBlock) &&
    Array.isArray(value.answer_blocks) &&
    value.answer_blocks.every(isRichBlock) &&
    value.question_blocks.length === Number(value.question_block_count) &&
    value.answer_blocks.length === Number(value.answer_block_count)
  )
}

function isPreviewBox(value: unknown): boolean {
  return (
    value === null ||
    (
      isRecord(value) &&
      hasExactKeys(value, ['x0', 'y0', 'x1', 'y1']) &&
      isNullableFiniteNumber(value.x0) &&
      isNullableFiniteNumber(value.y0) &&
      isNullableFiniteNumber(value.x1) &&
      isNullableFiniteNumber(value.y1)
    )
  )
}

function isPreview(value: unknown): value is QuestionBankPreview {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'preview_type',
      'status',
      'page_number',
      'bbox',
      'updated_at',
      'url',
    ]) &&
    (value.preview_type === 'question' || value.preview_type === 'answer') &&
    typeof value.status === 'string' &&
    (value.page_number === null || isPositiveInteger(value.page_number)) &&
    isPreviewBox(value.bbox) &&
    typeof value.updated_at === 'string' &&
    (value.url === null || isControlledQuestionUrl(value.url))
  )
}

const QUESTION_REF_KEYS = ['id', 'paper_id', 'question_number'] as const

function isQuestionBankQuestionRef(value: unknown): value is QuestionBankQuestionRef {
  return isRecord(value)
    && hasExactKeys(value, QUESTION_REF_KEYS)
    && isPositiveInteger(value.id)
    && isPositiveInteger(value.paper_id)
    && typeof value.question_number === 'string'
}

export function decodeQuestionRefListResponse(
  value: unknown,
): QuestionBankQuestionRefListResponse {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['items', 'total', 'page', 'page_size', 'total_pages']) ||
    !Array.isArray(value.items) ||
    !value.items.every(isQuestionBankQuestionRef) ||
    !isNonnegativeInteger(value.total) ||
    !isPositiveInteger(value.page) ||
    !isPositiveInteger(value.page_size) ||
    !isNonnegativeInteger(value.total_pages) ||
    value.items.length > Number(value.page_size)
  ) {
    throw new Error('Invalid question ref list')
  }
  return value as unknown as QuestionBankQuestionRefListResponse
}

export function decodeQuestionListResponse(value: unknown): QuestionBankListResponse {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['items', 'total', 'page', 'page_size', 'total_pages']) ||
    !Array.isArray(value.items) ||
    !value.items.every(isQuestionBankListItem) ||
    !isNonnegativeInteger(value.total) ||
    !isPositiveInteger(value.page) ||
    !isPositiveInteger(value.page_size) ||
    !isNonnegativeInteger(value.total_pages) ||
    value.items.length > Number(value.page_size)
  ) {
    throw new Error('Invalid question bank list')
  }
  return value as unknown as QuestionBankListResponse
}

function isQuestionBankPaper(value: unknown): value is QuestionBankPaper {
  return (
    isRecord(value) &&
    hasExactKeys(Object.fromEntries(Object.entries(value).filter(([key]) => !['analysis_loaded', 'skill_unlinked_question_count', 'is_exam_reference', 'can_be_exam_reference', 'is_entrance_exam', 'exam_year'].includes(key))), [
      'id',
      'title',
      'year',
      'province',
      'city',
      'district',
      'exam_type',
      'grade',
      'semester',
      'folder_name',
      'textbook_version',
      'curriculum_volume_id',
      'import_status',
      'created_at',
      'updated_at',
      'question_count',
      'tagged_question_count',
      'tagged_any_question_count',
      'evidence_question_count',
      'criteria_question_count',
      'criteria_needs_review_count',
      'complete_analysis_count',
      'source_type',
    ]) &&
    isPositiveInteger(value.id) &&
    (value.analysis_loaded === undefined || typeof value.analysis_loaded === 'boolean') &&
    isNullableString(value.title) &&
    isNullableString(value.year) &&
    isNullableString(value.province) &&
    isNullableString(value.city) &&
    isNullableString(value.district) &&
    isNullableString(value.exam_type) &&
    isNullableString(value.grade) &&
    isNullableString(value.semester) &&
    isNullableString(value.folder_name) &&
    isNullableString(value.textbook_version) &&
    isNullableString(value.curriculum_volume_id) &&
    isNullableString(value.import_status) &&
    typeof value.created_at === 'string' &&
    typeof value.updated_at === 'string' &&
    isNonnegativeInteger(value.question_count) &&
    isNonnegativeInteger(value.tagged_question_count) &&
    Number(value.tagged_question_count) <= Number(value.question_count) &&
    isNonnegativeInteger(value.tagged_any_question_count) &&
    Number(value.tagged_any_question_count) <= Number(value.question_count) &&
    Number(value.tagged_question_count) <= Number(value.tagged_any_question_count) &&
    isNonnegativeInteger(value.evidence_question_count) &&
    Number(value.evidence_question_count) <= Number(value.question_count) &&
    isNonnegativeInteger(value.criteria_question_count) &&
    Number(value.criteria_question_count) <= Number(value.question_count) &&
    isNonnegativeInteger(value.criteria_needs_review_count) &&
    Number(value.criteria_needs_review_count) <= Number(value.question_count) &&
    isNonnegativeInteger(value.complete_analysis_count) &&
    (value.skill_unlinked_question_count === undefined || (isNonnegativeInteger(value.skill_unlinked_question_count)
      && value.skill_unlinked_question_count <= Number(value.question_count))) &&
    Number(value.complete_analysis_count) <= Number(value.question_count) &&
    (value.source_type === 'docx' || value.source_type === 'pdf' || value.source_type === 'other')
  )
}

function isQuestionBankPaperMetadataResult(
  value: unknown,
): value is QuestionBankPaperMetadataResult {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'id',
      'title',
      'year',
      'province',
      'city',
      'district',
      'exam_type',
      'grade',
      'semester',
      'folder_name',
      'textbook_version',
      'updated_at',
      'display_only',
    ]) &&
    isPositiveInteger(value.id) &&
    typeof value.title === 'string' &&
    value.title.trim().length > 0 &&
    isNullableString(value.year) &&
    isNullableString(value.province) &&
    isNullableString(value.city) &&
    isNullableString(value.district) &&
    isNullableString(value.exam_type) &&
    isNullableString(value.grade) &&
    isNullableString(value.semester) &&
    isNullableString(value.folder_name) &&
    isNullableString(value.textbook_version) &&
    typeof value.display_only === 'boolean' &&
    typeof value.updated_at === 'string' &&
    value.updated_at.trim().length > 0
  )
}

function normalizePaperMetadata(
  metadata: QuestionBankPaperMetadataInput,
): QuestionBankPaperMetadataInput {
  const title = String(metadata.title ?? '').trim()
  if (!title || title.length > 255) {
    throw new Error('Invalid paper metadata')
  }
  const optional = (value: string | null, maxLength: number): string | null => {
    const clean = String(value ?? '').trim()
    if (clean.length > maxLength) throw new Error('Invalid paper metadata')
    return clean || null
  }
  return {
    title,
    year: optional(metadata.year, 24),
    province: optional(metadata.province, 48),
    city: optional(metadata.city, 48),
    district: optional(metadata.district, 48),
    exam_type: optional(metadata.exam_type, 48),
    grade: optional(metadata.grade, 48),
    semester: optional(metadata.semester, 48),
    folder_name: optional(metadata.folder_name, 80),
    textbook_version: optional(metadata.textbook_version, 100),
  }
}

function isFacet(value: unknown): value is QuestionBankFacet {
  return (
    isRecord(value) &&
    hasExactKeys(value, value.label === undefined ? ['value', 'count'] : ['value', 'count', 'label']) &&
    (value.label === undefined || typeof value.label === 'string') &&
    typeof value.value === 'string' &&
    value.value.trim().length > 0 &&
    isNonnegativeInteger(value.count)
  )
}

function isPrimarySectionFacet(value: unknown): value is QuestionBankFacet {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['value', 'count']) &&
    typeof value.value === 'string' &&
    (value.value === '' || value.value.trim().length > 0) &&
    isNonnegativeInteger(value.count)
  )
}

const CURRICULUM_SECTION_KINDS = [
  'activity',
  'activity_group',
  'exercise',
  'lesson',
  'optional_lesson',
  'reflection',
  'review',
] as const satisfies readonly CurriculumSectionKind[]

function isCurriculumSourceRef(value: unknown): value is CurriculumSourceRef {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['node_id', 'relative_url']) &&
    typeof value.node_id === 'string' &&
    value.node_id.trim().length > 0 &&
    typeof value.relative_url === 'string' &&
    value.relative_url.trim().length > 0
  )
}

function isCurriculumKnowledgePoint(value: unknown): value is CurriculumKnowledgePoint {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'id',
      'order',
      'label',
      'display_name',
      'parent_knowledge_id',
      'source_ref',
    ]) &&
    typeof value.id === 'string' &&
    value.id.trim().length > 0 &&
    isPositiveInteger(value.order) &&
    typeof value.label === 'string' &&
    value.label.trim().length > 0 &&
    typeof value.display_name === 'string' &&
    value.display_name.trim().length > 0 &&
    typeof value.parent_knowledge_id === 'string' &&
    value.parent_knowledge_id.trim().length > 0 &&
    isCurriculumSourceRef(value.source_ref)
  )
}

function isCurriculumVolumeStatistics(
  value: unknown,
): value is CurriculumVolumeStatistics {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['raw_nodes', 'excluded_nodes', 'retained_nodes']) &&
    isNonnegativeInteger(value.raw_nodes) &&
    isNonnegativeInteger(value.excluded_nodes) &&
    isNonnegativeInteger(value.retained_nodes)
  )
}

function isCurriculumCatalogStatistics(
  value: unknown,
): value is CurriculumCatalogStatistics {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'raw_nodes',
      'excluded_nodes',
      'retained_nodes',
      'chapters',
      'sections',
      'knowledge_points',
    ]) &&
    isNonnegativeInteger(value.raw_nodes) &&
    isNonnegativeInteger(value.excluded_nodes) &&
    isNonnegativeInteger(value.retained_nodes) &&
    isNonnegativeInteger(value.chapters) &&
    isNonnegativeInteger(value.sections) &&
    isNonnegativeInteger(value.knowledge_points)
  )
}

function isCurriculumSection(value: unknown): value is CurriculumSection {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'id',
      'knowledge_id',
      'order',
      'number',
      'title',
      'label',
      'kind',
      'display_name',
      'source_ref',
      'knowledge_points',
    ]) &&
    typeof value.id === 'string' &&
    value.id.trim().length > 0 &&
    typeof value.knowledge_id === 'string' &&
    value.knowledge_id.trim().length > 0 &&
    isPositiveInteger(value.order) &&
    isNullableString(value.number) &&
    typeof value.title === 'string' &&
    value.title.trim().length > 0 &&
    typeof value.label === 'string' &&
    value.label.trim().length > 0 &&
    typeof value.kind === 'string' &&
    CURRICULUM_SECTION_KINDS.some((kind) => kind === value.kind) &&
    typeof value.display_name === 'string' &&
    value.display_name.trim().length > 0 &&
    isCurriculumSourceRef(value.source_ref) &&
    Array.isArray(value.knowledge_points) &&
    value.knowledge_points.every(isCurriculumKnowledgePoint)
  )
}

function isCurriculumChapter(value: unknown): value is CurriculumChapter {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'id',
      'knowledge_id',
      'order',
      'number',
      'title',
      'label',
      'kind',
      'display_name',
      'source_ref',
      'exam_scope_values',
      'sections',
    ]) &&
    typeof value.id === 'string' &&
    value.id.trim().length > 0 &&
    typeof value.knowledge_id === 'string' &&
    value.knowledge_id.trim().length > 0 &&
    isPositiveInteger(value.order) &&
    isNullableString(value.number) &&
    typeof value.title === 'string' &&
    value.title.trim().length > 0 &&
    typeof value.label === 'string' &&
    value.label.trim().length > 0 &&
    (value.kind === 'chapter' || value.kind === 'activity') &&
    typeof value.display_name === 'string' &&
    value.display_name.trim().length > 0 &&
    isCurriculumSourceRef(value.source_ref) &&
    isStringArray(value.exam_scope_values) &&
    value.exam_scope_values.length > 0 &&
    value.exam_scope_values.every((item) => item.trim().length > 0) &&
    Array.isArray(value.sections) &&
    value.sections.every(isCurriculumSection)
  )
}

function isCurriculumVolume(value: unknown): value is CurriculumVolume {
  return (
    isRecord(value) &&
    hasExactKeys(value, [
      'id',
      'order',
      'label',
      'grade',
      'semester',
      'textbook_version',
      'source',
      'statistics',
      'chapters',
    ]) &&
    typeof value.id === 'string' &&
    value.id.trim().length > 0 &&
    isPositiveInteger(value.order) &&
    typeof value.label === 'string' &&
    value.label.trim().length > 0 &&
    typeof value.grade === 'string' &&
    value.grade.trim().length > 0 &&
    typeof value.semester === 'string' &&
    value.semester.trim().length > 0 &&
    typeof value.textbook_version === 'string' &&
    value.textbook_version.trim().length > 0 &&
    isRecord(value.source) &&
    isCurriculumVolumeStatistics(value.statistics) &&
    Array.isArray(value.chapters) &&
    value.chapters.length > 0 &&
    value.chapters.every(isCurriculumChapter)
  )
}

export function decodeCurriculumCatalog(value: unknown): CurriculumCatalog {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'schema_version',
      'catalog_id',
      'knowledge_standard_id',
      'publisher',
      'subject',
      'edition',
      'statistics',
      'volumes',
    ]) ||
    value.schema_version !== 2 ||
    typeof value.catalog_id !== 'string' ||
    value.catalog_id.trim().length === 0 ||
    typeof value.knowledge_standard_id !== 'string' ||
    value.knowledge_standard_id.trim().length === 0 ||
    typeof value.publisher !== 'string' ||
    value.publisher.trim().length === 0 ||
    typeof value.subject !== 'string' ||
    value.subject.trim().length === 0 ||
    typeof value.edition !== 'string' ||
    value.edition.trim().length === 0 ||
    !isCurriculumCatalogStatistics(value.statistics) ||
    !Array.isArray(value.volumes) ||
    value.volumes.length === 0 ||
    !value.volumes.every(isCurriculumVolume)
  ) {
    throw new Error('Invalid curriculum catalog')
  }
  return value as unknown as CurriculumCatalog
}

export function decodeQuestionBankFacets(value: unknown): QuestionBankFacets {
  const keys = [
    'exam_scopes',
    'curriculum_sections',
    'knowledge_points',
    'curriculum_chapters',
    'abilities',
    'methods',
    'thoughts',
    'models',
    'special_types',
    'error_types',
    'error_pattern_categories',
    'student_levels',
    'teaching_stages',
    'sub_skills',
    'question_types',
    'years',
    'exam_types',
    'grades',
  ] as const
  if (!isRecord(value)) throw new Error('Invalid question bank facets')
  const expectedKeys: string[] = [...keys]
  if (value.essay_terms !== undefined) expectedKeys.push('essay_terms')
  if (value.task_types !== undefined) expectedKeys.push('task_types')
  if (value.primary_sections !== undefined) expectedKeys.push('primary_sections')
  if (
    !hasExactKeys(value, expectedKeys) ||
    (value.essay_terms !== undefined && (!Array.isArray(value.essay_terms) || !value.essay_terms.every(isFacet))) ||
    (value.task_types !== undefined && (!Array.isArray(value.task_types) || !value.task_types.every(isFacet))) ||
    (value.primary_sections !== undefined && (!Array.isArray(value.primary_sections) || !value.primary_sections.every(isPrimarySectionFacet))) ||
    !keys.every((key) => Array.isArray(value[key]) && value[key].every(isFacet))
  ) {
    throw new Error('Invalid question bank facets')
  }
  return { ...value, primary_sections: value.primary_sections ?? [] } as unknown as QuestionBankFacets
}

const SIMILARITY_REASON_KINDS: ReadonlySet<string> = new Set([
  'type',
  'knowledge_point',
  'skill',
  'method',
  'model',
  'difficulty',
  'wording',
  'question_type',
  'text_fragment',
])

function isSimilarityReason(value: unknown): value is SimilarityReason {
  return (
    isRecord(value) &&
    hasExactKeys(value, ['kind', 'values']) &&
    typeof value.kind === 'string' &&
    SIMILARITY_REASON_KINDS.has(value.kind) &&
    isStringArray(value.values)
  )
}

function isSimilarQuestion(value: unknown): value is SimilarQuestionItem {
  if (
    !isRecord(value) ||
    !hasExactQuestionKeys(value, [
      ...QUESTION_LIST_KEYS,
      'similarity_score',
      'similarity_reasons',
    ]) ||
    !hasQuestionBankListFields(value) ||
    typeof value.similarity_score !== 'number' ||
    !Number.isFinite(value.similarity_score) ||
    value.similarity_score < 0 ||
    value.similarity_score > 1 ||
    !Array.isArray(value.similarity_reasons) ||
    !value.similarity_reasons.every(isSimilarityReason)
  ) {
    return false
  }
  return true
}

export function decodeSimilarQuestionResponse(value: unknown): SimilarQuestionResponse {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['question_id', 'items']) ||
    !isPositiveInteger(value.question_id) ||
    !Array.isArray(value.items) ||
    !value.items.every(isSimilarQuestion)
  ) {
    throw new Error('Invalid similar question response')
  }
  return value as unknown as SimilarQuestionResponse
}

export function decodeQuestionPaperListResponse(
  value: unknown,
): QuestionBankPaperListResponse {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['items', 'total']) ||
    !Array.isArray(value.items) ||
    !value.items.every(isQuestionBankPaper) ||
    !isNonnegativeInteger(value.total) ||
    Number(value.total) !== value.items.length
  ) {
    throw new Error('Invalid question bank papers')
  }
  return value as unknown as QuestionBankPaperListResponse
}

export function decodeQuestionBankPaperMetadataResult(
  value: unknown,
): QuestionBankPaperMetadataResult {
  if (!isQuestionBankPaperMetadataResult(value)) {
    throw new Error('Invalid paper metadata result')
  }
  return value
}

export function decodeQuestionBankPaperPermanentDeleteImpact(
  value: unknown,
): QuestionBankPaperPermanentDeleteImpact {
  if (
    !isRecord(value)
    || !hasExactKeys(value, [
      'paper_count', 'question_count', 'retained_shared_question_count', 'permanent_delete_phrase',
    ])
    || !isPositiveInteger(value.paper_count)
    || !isNonnegativeInteger(value.question_count)
    || !isNonnegativeInteger(value.retained_shared_question_count)
    || typeof value.permanent_delete_phrase !== 'string'
    || !value.permanent_delete_phrase.trim()
  ) {
    throw new Error('Invalid paper permanent deletion impact')
  }
  return {
    paper_count: value.paper_count,
    question_count: value.question_count,
    retained_shared_question_count: value.retained_shared_question_count,
    permanent_delete_phrase: value.permanent_delete_phrase,
  }
}

export function decodeQuestionBankPaperPermanentDeleteResult(
  value: unknown,
): QuestionBankPaperPermanentDeleteResult {
  const countKeys = [
    'deleted_question_count', 'deleted_tag_count', 'deleted_analysis_record_count',
    'removed_training_link_count', 'removed_knowledge_graph_link_count',
    'deleted_file_count', 'skipped_shared_file_count',
  ]
  if (
    !isRecord(value)
    || !hasExactKeys(value, [
      'deleted_paper_ids', ...countKeys, 'storage_cleanup_pending', 'post_delete_updates_pending',
    ])
    || !Array.isArray(value.deleted_paper_ids)
    || !value.deleted_paper_ids.every(isPositiveInteger)
    || !countKeys.every((key) => isNonnegativeInteger(value[key]))
    || typeof value.storage_cleanup_pending !== 'boolean'
    || typeof value.post_delete_updates_pending !== 'boolean'
  ) {
    throw new Error('Invalid paper permanent deletion result')
  }
  return value as unknown as QuestionBankPaperPermanentDeleteResult
}

function isSolutionEvidenceCoreResolution(value: unknown): boolean {
  return isRecord(value)
    && hasExactKeys(value, ['status', 'stable_keys', 'reason'])
    && ['resolved', 'ambiguous', 'unmapped'].includes(String(value.status))
    && isStringArray(value.stable_keys)
    && typeof value.reason === 'string'
}

function isSolutionEvidenceFineTerm(value: unknown): boolean {
  return isRecord(value)
    && hasExactKeys(value, ['fine_term_id', 'fine_term_name', 'role', 'core_resolution'])
    && typeof value.fine_term_id === 'string' && value.fine_term_id.length > 0
    && typeof value.fine_term_name === 'string' && value.fine_term_name.length > 0
    && ['direct', 'supporting_prerequisite'].includes(String(value.role))
    && isSolutionEvidenceCoreResolution(value.core_resolution)
}

function isSolutionEvidencePoint(value: unknown): boolean {
  return isRecord(value)
    && hasRequiredKeys(value, [
      'evidence_point_id', 'target', 'observable_evidence', 'fine_term_links',
      'equivalent_rules', 'counterexamples',
    ])
    && typeof value.evidence_point_id === 'string' && value.evidence_point_id.length > 0
    && typeof value.target === 'string' && value.target.length > 0
    && typeof value.observable_evidence === 'string' && value.observable_evidence.length > 0
    && (value.answer_kind === undefined || value.answer_kind === 'fixed' || value.answer_kind === 'conditions')
    && Array.isArray(value.fine_term_links)
    && value.fine_term_links.every(isSolutionEvidenceFineTerm)
    && isStringArray(value.equivalent_rules) && isStringArray(value.counterexamples)
}

function isSolutionEvidencePart(value: unknown): boolean {
  return isRecord(value)
    && hasExactKeys(value, [
      'part_id', 'label', 'response_mode', 'canonical_answer', 'accepted_forms',
      'full_answer', 'proof_obligations', 'visual_requirements', 'deduction_policy',
      'allow_alternative_methods', 'evidence_points',
    ])
    && typeof value.part_id === 'string' && value.part_id.length > 0
    && typeof value.label === 'string'
    && ['exact_objective', 'short_answer_points', 'process_required', 'visual_construction']
      .includes(String(value.response_mode))
    && typeof value.canonical_answer === 'string'
    && typeof value.full_answer === 'string'
    && isStringArray(value.accepted_forms)
    && isStringArray(value.proof_obligations)
    && isStringArray(value.visual_requirements)
    && isStringArray(value.deduction_policy)
    && typeof value.allow_alternative_methods === 'boolean'
    && Array.isArray(value.evidence_points) && value.evidence_points.length > 0
    && value.evidence_points.every(isSolutionEvidencePoint)
}

const WHOLE_CLASSIFICATION_KEYS = [
  'direct_fine_terms', 'supporting_prerequisite_fine_terms',
  'direct_resolved_core_node_ids', 'supporting_resolved_core_node_ids',
  'direct_ambiguous_core_node_ids', 'supporting_ambiguous_core_node_ids',
  'direct_unmapped_fine_term_ids', 'supporting_unmapped_fine_term_ids',
  'resolved_core_node_ids', 'ambiguous_core_node_ids', 'unmapped_fine_term_ids',
] as const

function isSummaryFineTerm(value: unknown): boolean {
  return isRecord(value)
    && hasExactKeys(value, ['fine_term_id', 'fine_term_name'])
    && typeof value.fine_term_id === 'string'
    && typeof value.fine_term_name === 'string'
}

function isWholeQuestionClassification(value: unknown): boolean {
  if (!isRecord(value) || !hasExactKeys(value, WHOLE_CLASSIFICATION_KEYS)) return false
  return Array.isArray(value.direct_fine_terms)
    && value.direct_fine_terms.every(isSummaryFineTerm)
    && Array.isArray(value.supporting_prerequisite_fine_terms)
    && value.supporting_prerequisite_fine_terms.every(isSummaryFineTerm)
    && WHOLE_CLASSIFICATION_KEYS.slice(2).every((key) => isStringArray(value[key]))
}

function isQuestionSolutionEvidence(value: unknown): boolean {
  return isRecord(value)
    && hasExactKeys(value, [
      'schema_version', 'question_id', 'source_content_hash', 'parts',
      'auxiliary_rules', 'rationale', 'confidence', 'content_hash', 'version_id',
      'whole_question_classification',
    ])
    && ['question-solution-evidence-v1', 'question-solution-evidence-v2']
      .includes(String(value.schema_version))
    && isPositiveInteger(value.question_id)
    && isHex(value.source_content_hash, 64)
    && Array.isArray(value.parts) && value.parts.length > 0
    && value.parts.every(isSolutionEvidencePart)
    && isStringArray(value.auxiliary_rules)
    && typeof value.rationale === 'string'
    && isFiniteNumber(value.confidence) && value.confidence >= 0 && value.confidence <= 1
    && isHex(value.content_hash, 64) && isHex(value.version_id, 64)
    && isWholeQuestionClassification(value.whole_question_classification)
}

export function decodeQuestionSolutionEvidenceResponse(
  value: unknown,
): QuestionSolutionEvidenceResponse {
  if (
    !isRecord(value)
    || !hasExactKeys(value, [
      'question_id', 'available', 'evidence_version_id', 'status', 'evidence',
      ...('point_labels' in value ? ['point_labels'] : []),
      ...('part_assessments' in value ? ['part_assessments'] : []),
      ...('assessment_revision' in value ? ['assessment_revision'] : []),
    ])
    || !(value.point_labels === undefined || (isRecord(value.point_labels) && Object.values(value.point_labels)
      .every(group => isRecord(group) && isStringArray(group.knowledge) && isStringArray(group.skills) && isStringArray(group.prerequisites))))
    || !(value.assessment_revision === undefined || value.assessment_revision === null || typeof value.assessment_revision === 'string')
    || !(value.part_assessments === undefined || (Array.isArray(value.part_assessments)
      && value.part_assessments.every(part => isRecord(part)
        && typeof part.part_id === 'string' && typeof part.source === 'string'
        && typeof part.rationale === 'string'
        && (part.review_note === undefined || typeof part.review_note === 'string')
        && (part.corrections === undefined || (Array.isArray(part.corrections) && part.corrections.every(correction => isRecord(correction)
          && typeof correction.field === 'string' && (isFiniteNumber(correction.returned) || typeof correction.returned === 'string')
          && isFiniteNumber(correction.saved))))
        && (part.difficulty === null || (isFiniteNumber(part.difficulty) && part.difficulty >= 1 && part.difficulty <= 10)))))
    || !isPositiveInteger(value.question_id)
    || typeof value.available !== 'boolean'
    || !(value.evidence_version_id === null || isHex(value.evidence_version_id, 64))
    || !(value.status === null || ['proposed', 'approved', 'rejected', 'superseded', 'stale']
      .includes(String(value.status)))
    || !(value.evidence === null || isQuestionSolutionEvidence(value.evidence))
    || value.available !== (value.evidence !== null)
  ) {
    throw new Error('Invalid question solution evidence')
  }
  return value as unknown as QuestionSolutionEvidenceResponse
}

export function decodeQuestionDetailResponse(value: unknown): QuestionBankDetail {
  const detailKeys = [
    ...QUESTION_LIST_KEYS,
    'page_range',
    'assets',
    'previews',
  ]
  if (
    !isRecord(value) ||
    !(hasExactQuestionKeys(value, detailKeys)
      || hasExactQuestionKeys(value, [...detailKeys, 'error_patterns', 'wrong_option_letters', 'selectable_skills'])) ||
    !hasQuestionBankListFields(value) ||
    !isNullableString(value.page_range) ||
    !Array.isArray(value.assets) ||
    !value.assets.every(isAssetLink) ||
    !isQuestionBankRichContent(value.rich_content) ||
    !Array.isArray(value.previews) ||
    !value.previews.every(isPreview) ||
    (value.error_patterns !== undefined && (
      !Array.isArray(value.error_patterns) ||
      !value.error_patterns.every((item) => (
        isRecord(item) &&
        hasExactKeys(item, [
          'id', 'category', 'pattern', 'explanation', 'trigger_kind',
          'trigger_value', 'status', 'source', 'has_evidence',
          'skill_key', 'skill_label', 'skill_keys', 'skill_labels', 'skill_source',
        ]) &&
        isPositiveInteger(item.id) &&
        isNullableString(item.category) &&
        typeof item.pattern === 'string' &&
        typeof item.explanation === 'string' &&
        ['option', 'wrong_answer', 'step', 'observation'].includes(String(item.trigger_kind)) &&
        typeof item.trigger_value === 'string' &&
        (item.status === 'candidate' || item.status === 'confirmed') &&
        typeof item.source === 'string' &&
        typeof item.has_evidence === 'boolean' &&
        isNullableString(item.skill_key) &&
        isNullableString(item.skill_label) &&
        (item.skill_keys === undefined || isStringArray(item.skill_keys)) &&
        (item.skill_labels === undefined || isStringArray(item.skill_labels)) &&
        (item.skill_source === null || ['teacher', 'criterion', 'question'].includes(String(item.skill_source)))
      ))
    )) ||
    (value.wrong_option_letters !== undefined && (
      !Array.isArray(value.wrong_option_letters) ||
      !value.wrong_option_letters.every((letter) => typeof letter === 'string' && /^[A-F]$/.test(letter))
    )) ||
    (value.selectable_skills !== undefined && (
      !Array.isArray(value.selectable_skills) ||
      !value.selectable_skills.every((item) => (
        isRecord(item) &&
        hasExactKeys(item, ['key', 'label']) &&
        typeof item.key === 'string' &&
        typeof item.label === 'string'
      ))
    ))
  ) {
    throw new Error('Invalid question bank detail')
  }
  return value as unknown as QuestionBankDetail
}

export function decodeQuestionWriteResult(value: unknown): QuestionBankWriteResult {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['question_id', 'revision', 'deleted', 'tags']) ||
    !isPositiveInteger(value.question_id) ||
    !isRevision(value.revision) ||
    typeof value.deleted !== 'boolean' ||
    !Array.isArray(value.tags) ||
    !value.tags.every(isQuestionBankTag)
  ) {
    throw new Error('Invalid question bank write result')
  }
  return value as unknown as QuestionBankWriteResult
}

export function decodeQuestionImportUpload(value: unknown): QuestionImportUpload {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, ['upload_id', 'filename', 'suffix', 'size', 'sha256']) ||
    !isHex(value.upload_id, 32) ||
    typeof value.filename !== 'string' ||
    !value.filename ||
    (value.suffix !== '.docx' && value.suffix !== '.pdf') ||
    !isPositiveInteger(value.size) ||
    !isHex(value.sha256, 64)
  ) {
    throw new Error('Invalid question import upload')
  }
  return value as unknown as QuestionImportUpload
}

export function decodeQuestionImportRequest(value: unknown): QuestionImportRequest {
  if (
    !isRecord(value) ||
    !hasExactKeys(value, [
      'request_id',
      'upload_id',
      'filename',
      'size',
      'sha256',
      'status',
    ]) ||
    !isHex(value.request_id, 32) ||
    !isHex(value.upload_id, 32) ||
    typeof value.filename !== 'string' ||
    !value.filename ||
    !isPositiveInteger(value.size) ||
    !isHex(value.sha256, 64) ||
    value.status !== 'pending'
  ) {
    throw new Error('Invalid question import request')
  }
  return value as unknown as QuestionImportRequest
}

function appendTexts(
  parameters: URLSearchParams,
  key: string,
  values: readonly string[] | undefined,
): void {
  const seen = new Set<string>()
  for (const raw of values ?? []) {
    const value = raw.trim()
    if (value && !seen.has(value)) {
      seen.add(value)
      parameters.append(key, value)
    }
  }
}

function appendIds(
  parameters: URLSearchParams,
  key: string,
  values: readonly number[] | undefined,
): void {
  const seen = new Set<number>()
  for (const value of values ?? []) {
    if (isPositiveInteger(value) && !seen.has(value)) {
      seen.add(value)
      parameters.append(key, String(value))
    }
  }
}

function questionListPath(filters: QuestionBankFilters): string {
  const page = filters.page ?? 1
  const pageSize = filters.pageSize ?? 20
  if (!isPositiveInteger(page) || !isPositiveInteger(pageSize) || pageSize > 100) {
    throw new Error('Invalid question filters')
  }
  const parameters = new URLSearchParams({
    page: String(page),
    page_size: String(pageSize),
    compact: 'true',
  })
  const textFilters: Array<[string, string | undefined]> = [
    ['question_number', filters.questionNumber],
    ['keyword', filters.keyword],
    ['knowledge_point', filters.knowledgePoint],
  ]
  for (const [key, raw] of textFilters) {
    const value = raw?.trim()
    if (value) parameters.set(key, value)
  }
  const hasDifficulty = filters.difficultyMin !== undefined || filters.difficultyMax !== undefined
  if (hasDifficulty) {
    if (
      !isFiniteNumber(filters.difficultyMin) ||
      !isFiniteNumber(filters.difficultyMax) ||
      Number(filters.difficultyMin) < 1 ||
      Number(filters.difficultyMin) > Number(filters.difficultyMax) ||
      Number(filters.difficultyMax) > 10
    ) {
      throw new Error('Invalid question filters')
    }
    parameters.set('difficulty_min', String(filters.difficultyMin))
    parameters.set('difficulty_max', String(filters.difficultyMax))
  }
  appendTexts(parameters, 'question_types', filters.questionTypes)
  appendTexts(parameters, 'essay_terms', filters.essayTerms)
  if (filters.essayMode) parameters.set('essay_mode', filters.essayMode)
  appendIds(parameters, 'question_ids', filters.questionIds)
  appendIds(parameters, 'paper_ids', filters.paperIds)
  appendTexts(parameters, 'years', filters.years)
  appendTexts(parameters, 'exam_types', filters.examTypes)
  appendTexts(parameters, 'grades', filters.grades)
  appendTexts(parameters, 'curriculum_volume_ids', filters.curriculumVolumeIds)
  appendTexts(parameters, 'exam_scopes', filters.examScopes)
  appendTexts(parameters, 'curriculum_sections', filters.curriculumSections)
  if (filters.scopeMode) parameters.set('scope_mode', filters.scopeMode)
  appendTexts(parameters, 'knowledge_points', filters.knowledgePoints)
  appendTexts(parameters, 'type_keys', filters.typeKeys)
  if (filters.primaryTypeOnly) parameters.set('primary_type_only', 'true')
  appendIds(parameters, 'excluded_question_ids', filters.excludedQuestionIds)
  if (filters.missingType) parameters.set('missing_type', 'true')
  if (filters.missingKnowledge) parameters.set('missing_knowledge', 'true')
  appendTexts(parameters, 'skill_keys', filters.skillKeys)
  if (filters.skillUnlinked) parameters.set('skill_unlinked', 'true')
  if (filters.examSameType) parameters.set('exam_same_type', 'true')
  if (filters.includeSkills) parameters.set('include_skills', 'true')
  appendTexts(parameters, 'abilities', filters.abilities)
  appendTexts(parameters, 'methods', filters.methods)
  appendTexts(parameters, 'thoughts', filters.thoughts)
  appendTexts(parameters, 'models', filters.models)
  appendTexts(parameters, 'special_types', filters.specialTypes)
  appendTexts(parameters, 'error_types', filters.errorTypes)
  appendTexts(parameters, 'error_pattern_categories', filters.errorPatternCategories)
  appendTexts(parameters, 'student_levels', filters.studentLevels)
  appendTexts(parameters, 'teaching_stages', filters.teachingStages)
  appendTexts(parameters, 'sub_skills', filters.subSkills)
  parameters.set('tag_status', filters.tagStatus ?? 'all')
  parameters.set('analysis_status', filters.analysisStatus ?? 'all')
  parameters.set('sort', filters.sort ?? 'newest')
  if (filters.criteriaNeedsReview === true) {
    parameters.set('criteria_needs_review', 'true')
  }
  if (filters.collapseDuplicates === true) {
    parameters.set('collapse_duplicates', 'true')
  }
  const teachingProgressChapter = filters.teachingProgressChapter?.trim()
  if (teachingProgressChapter) {
    parameters.set('teaching_progress_chapter', teachingProgressChapter)
  }
  return `/api/question-bank/questions?${parameters.toString()}`
}

function questionFacetPath(filters: QuestionBankFilters): string {
  const query = questionListPath({ ...filters, page: 1, pageSize: 20 }).split('?')[1] ?? ''
  const parameters = new URLSearchParams(query)
  parameters.delete('page')
  parameters.delete('page_size')
  parameters.delete('sort')
  parameters.delete('compact')
  parameters.delete('include_skills')
  return `/api/question-bank/facets?${parameters.toString()}`
}

export function questionJobFailures(result: Record<string, unknown>): QuestionJobFailure[] {
  if (!Array.isArray(result.failures)) return []
  const failures: QuestionJobFailure[] = []
  for (const item of result.failures) {
    if (
      !isRecord(item)
      || !isPositiveInteger(item.question_id)
      || typeof item.category !== 'string'
      || !item.category.trim()
      || typeof item.message !== 'string'
    ) continue
    failures.push({
      question_id: item.question_id,
      category: item.category,
      message: item.message,
    })
  }
  return failures
}

function spreadsheetSafe(value: string): string {
  return /^[=+\-@]/.test(value) ? `\t${value}` : value
}

function csvCell(value: string | number): string {
  const text = spreadsheetSafe(String(value)).replace(/"/g, '""')
  return /[",\r\n\t]/.test(text) ? `"${text}"` : text
}

export function questionJobFailuresCsv(result: Record<string, unknown>): string {
  const rows = questionJobFailures(result).map((failure) => [
    failure.question_id,
    failure.category,
    failure.message,
  ])
  return [
    ['题目ID', '失败分类', '说明'],
    ...rows,
  ].map((row) => row.map(csvCell).join(',')).join('\r\n')
}

function safeQuestionIds(value: unknown): number[] {
  if (!Array.isArray(value)) return []
  const result: number[] = []
  const seen = new Set<number>()
  for (const item of value) {
    if (isPositiveInteger(item) && !seen.has(item)) {
      seen.add(item)
      result.push(item)
    }
  }
  return result.slice(0, 500)
}

export function questionJobRetryIds(job: JobResponse): number[] {
  const explicit = safeQuestionIds(job.result.failed_question_ids)
  if (explicit.length > 0) return explicit
  const failures = questionJobFailures(job.result).map(({ question_id }) => question_id)
  if (failures.length > 0) return [...new Set(failures)]
  if (job.status === 'failed' || job.status === 'cancelled') {
    return safeQuestionIds(job.payload.question_ids)
  }
  return []
}

export interface StandardReleaseVersion {
  release_id: string
  label: string
  taxonomy_revision: number
  status: string
  activated_at: string | null
  reason: string
}

export interface QuestionStandardSummary {
  curriculum_volume_id: string
  graph_release_id: string | null
  active_release: {
    release_id: string
    label: string
    taxonomy_revision: number
    activated_at: string | null
    reason: string
  } | null
  versions: StandardReleaseVersion[]
  skill_count: number
  question_count: number
  unlinked_question_count: number
  no_usable_evidence_count: number
  gap_point_count: number
  unlocated_gap_point_count: number
  model_calls: number
}

export interface QuestionSkillEntry {
  stable_key: string
  display_name: string
  full_name: string
  question_count: number
  type_counts: Record<string, number>
  difficulty: { min: number; median: number; max: number } | null
  criteria_needs_review_count: number
  cross_section: boolean
  definition: { observable_evidence: string; include_scope: string; exclude_scope: string }
}

export interface QuestionTopicEntry extends Pick<QuestionSkillEntry, 'display_name' | 'question_count' | 'type_counts' | 'difficulty' | 'criteria_needs_review_count'> {
  stable_key: string
  filter_value: string
}

export interface QuestionSkillIndex {
  coverage?: { types: number; knowledge_points: number }
  gaps?: { types: number; knowledge_points: number }
  types?: { value: string; label: string; section_id?: string; count: number; definition: string; common_knowledge_points: { key: string; label: string; question_count: number }[] }[]
  graph_release_id: string | null
  curriculum_volume_id: string
  model_calls: number
  question_count: number
  unlinked: { no_usable_evidence: number; no_skill_link: number }
  chapters: {
    id: string; label: string; question_count: number; cross_section_skills: QuestionSkillEntry[]
    sections: { id: string; label: string; question_count: number; skills: QuestionSkillEntry[]; topics: QuestionTopicEntry[] }[]
  }[]
}

export function decodeQuestionSkillIndex(value: unknown): QuestionSkillIndex {
  function stats(row: unknown): row is Record<string, unknown> {
    return isRecord(row) && typeof row.display_name === 'string' && isNonnegativeInteger(row.question_count)
      && isNonnegativeInteger(row.criteria_needs_review_count) && isRecord(row.type_counts)
      && ['选择题', '多选题', '填空题', '解答题'].every((key) => isNonnegativeInteger(row.type_counts && (row.type_counts as Record<string, unknown>)[key]))
      && (row.difficulty === null || (isRecord(row.difficulty)
        && ['min', 'median', 'max'].every((key) => isFiniteNumber((row.difficulty as Record<string, unknown>)[key]))))
  }
  function skill(row: unknown): boolean {
    return stats(row) && typeof row.stable_key === 'string' && row.stable_key.startsWith('sk_')
      && typeof row.full_name === 'string' && typeof row.cross_section === 'boolean' && isRecord(row.definition)
      && ['observable_evidence', 'include_scope', 'exclude_scope'].every((key) => typeof (row.definition as Record<string, unknown>)[key] === 'string')
  }
  if (!isRecord(value) || !isNullableString(value.graph_release_id) || typeof value.curriculum_volume_id !== 'string'
    || (value.coverage !== undefined && (!isRecord(value.coverage) || !['types', 'knowledge_points'].every(key => isNonnegativeInteger(value.coverage && (value.coverage as Record<string, unknown>)[key]) && Number((value.coverage as Record<string, unknown>)[key]) <= Number(value.question_count))))
    || (value.gaps !== undefined && (!isRecord(value.gaps) || !['types', 'knowledge_points'].every(key => isNonnegativeInteger(value.gaps && (value.gaps as Record<string, unknown>)[key]) && Number((value.gaps as Record<string, unknown>)[key]) <= Number(value.question_count))))
    || (value.types !== undefined && (!Array.isArray(value.types) || !value.types.every(row => isRecord(row)
      && typeof row.value === 'string' && /_t\d{2}$/.test(row.value) && typeof row.label === 'string'
      && (row.section_id === undefined || typeof row.section_id === 'string')
      && isNonnegativeInteger(row.count) && typeof row.definition === 'string'
      && Array.isArray(row.common_knowledge_points) && row.common_knowledge_points.every(point => isRecord(point)
        && typeof point.key === 'string' && typeof point.label === 'string' && isNonnegativeInteger(point.question_count) && Number(point.question_count) <= Number(row.count)))))
    || value.model_calls !== 0 || !isNonnegativeInteger(value.question_count) || !isRecord(value.unlinked)
    || !isNonnegativeInteger(value.unlinked.no_usable_evidence) || !isNonnegativeInteger(value.unlinked.no_skill_link)
    || !Array.isArray(value.chapters) || !value.chapters.every((chapter) => isRecord(chapter)
      && typeof chapter.id === 'string' && typeof chapter.label === 'string' && isNonnegativeInteger(chapter.question_count)
      && Array.isArray(chapter.cross_section_skills) && chapter.cross_section_skills.every(skill)
      && Array.isArray(chapter.sections) && chapter.sections.every((section) => isRecord(section)
        && typeof section.id === 'string' && typeof section.label === 'string' && isNonnegativeInteger(section.question_count)
        && Array.isArray(section.skills) && section.skills.every(skill) && Array.isArray(section.topics)
        && section.topics.every((topic) => stats(topic) && typeof topic.stable_key === 'string' && topic.stable_key.startsWith('kp_') && typeof topic.filter_value === 'string')))) {
    throw new Error('关键步骤索引格式不正确')
  }
  return value as unknown as QuestionSkillIndex
}

export type ChapterExamStage = 'midterm' | 'final'
export type ChapterExamCellColumn = 'basic' | 'mid' | 'hard'

export interface ChapterExamStageStats {
  stage: ChapterExamStage
  label: string
  paper_count: number
  group_count: number
  unit: '组' | '份'
}

export interface ChapterExamStageCells {
  basic: number[]
  mid: number[]
  hard: number[]
}

export interface ChapterExamTypicalPick {
  tier: 'basic' | 'mid' | 'hard'
  question_id: number
  same_tier_count: number
  group_count: number
  role?: string
  reason?: string
}

export interface ChapterExamSkillRow {
  stage_groups?: Record<ChapterExamStage, number>
  stage_question_ids?: Record<ChapterExamStage, number[]>
  chapter_group_count?: number
  target_kind?: 'type' | 'skill'
  key: string | null
  name: string
  unlinked: boolean
  home_section_label: string
  definition: string
  total: number
  group_count: number
  cells: Record<ChapterExamStage, ChapterExamStageCells>
  positions: Record<ChapterExamStage, Record<string, number[]>>
  typical: ChapterExamTypicalPick[]
}

export interface ChapterExamSection {
  id: string
  label: string
  synthesis: boolean
  main_count: number
  coverage: Record<ChapterExamStage, { groups: number; of: number; percent: number | null; questions: number }>
  overview: Record<ChapterExamStage, ChapterExamStageCells>
  skills: ChapterExamSkillRow[]
}

export interface ChapterExamChapter {
  stage_groups?: Record<ChapterExamStage, number>
  id: string
  label: string
  totals: Record<ChapterExamStage, { main: number; cross: number }>
  difficulty: Record<ChapterExamStage, {
    total: number; basic: number; mid: number; hard: number
    choice: number; fill: number; written: number
  }>
  cross_question_ids: Record<ChapterExamStage, number[]>
  sections: ChapterExamSection[]
}

export interface ChapterExamProfile {
  curriculum_volume_id: string
  graph_release_id: string | null
  model_calls: number
  counted_question_count: number
  stages: ChapterExamStageStats[]
  merged_groups: { stage: ChapterExamStage; papers: { id: number; title: string }[] }[]
  chapters: ChapterExamChapter[]
}

const CHAPTER_EXAM_STAGES: ChapterExamStage[] = ['midterm', 'final']
const CHAPTER_EXAM_COLS: ChapterExamCellColumn[] = ['basic', 'mid', 'hard']

export function decodeChapterExamProfile(value: unknown): ChapterExamProfile {
  function idList(row: unknown): boolean {
    return Array.isArray(row) && row.every(isPositiveInteger)
  }
  function stageCells(row: unknown): boolean {
    return isRecord(row) && CHAPTER_EXAM_COLS.every((col) => idList(row[col]))
  }
  function stageMap(row: unknown, check: (cell: unknown) => boolean): boolean {
    return isRecord(row) && CHAPTER_EXAM_STAGES.every((stage) => check(row[stage]))
  }
  function skill(row: unknown): boolean {
    return isRecord(row) && (row.key === null || typeof row.key === 'string')
      && (row.stage_groups === undefined || stageMap(row.stage_groups, isNonnegativeInteger))
      && (row.stage_question_ids === undefined || stageMap(row.stage_question_ids, idList))
      && (row.chapter_group_count === undefined || isNonnegativeInteger(row.chapter_group_count))
      && typeof row.name === 'string' && typeof row.unlinked === 'boolean'
      && typeof row.home_section_label === 'string' && typeof row.definition === 'string'
      && isNonnegativeInteger(row.total) && isNonnegativeInteger(row.group_count)
      && stageMap(row.cells, stageCells)
      && stageMap(row.positions, (buckets) => isRecord(buckets) && Object.values(buckets).every(idList))
      && Array.isArray(row.typical) && row.typical.every((pick) => isRecord(pick)
        && (pick.tier === 'basic' || pick.tier === 'mid' || pick.tier === 'hard')
        && isPositiveInteger(pick.question_id)
        && isNonnegativeInteger(pick.same_tier_count) && isNonnegativeInteger(pick.group_count))
  }
  function section(row: unknown): boolean {
    return isRecord(row) && typeof row.id === 'string' && typeof row.label === 'string'
      && typeof row.synthesis === 'boolean' && isNonnegativeInteger(row.main_count)
      && stageMap(row.coverage, (cell) => isRecord(cell)
        && isNonnegativeInteger(cell.groups) && isNonnegativeInteger(cell.of)
        && (cell.percent === null || isNonnegativeInteger(cell.percent))
        && isNonnegativeInteger(cell.questions))
      && stageMap(row.overview, stageCells)
      && Array.isArray(row.skills) && row.skills.every(skill)
  }
  function chapter(row: unknown): boolean {
    return isRecord(row) && typeof row.id === 'string' && typeof row.label === 'string'
      && (row.stage_groups === undefined || stageMap(row.stage_groups, isNonnegativeInteger))
      && stageMap(row.totals, (cell) => isRecord(cell) && isNonnegativeInteger(cell.main) && isNonnegativeInteger(cell.cross))
      && stageMap(row.difficulty, (cell) => isRecord(cell)
        && ['total', 'basic', 'mid', 'hard', 'choice', 'fill', 'written']
          .every((key) => isNonnegativeInteger(cell[key])))
      && stageMap(row.cross_question_ids, idList)
      && Array.isArray(row.sections) && row.sections.every(section)
  }
  if (!isRecord(value) || typeof value.curriculum_volume_id !== 'string'
    || !isNullableString(value.graph_release_id) || value.model_calls !== 0
    || !isNonnegativeInteger(value.counted_question_count)
    || !Array.isArray(value.stages)
    || !value.stages.every((row) => isRecord(row)
      && (row.stage === 'midterm' || row.stage === 'final') && typeof row.label === 'string'
      && isNonnegativeInteger(row.paper_count) && isNonnegativeInteger(row.group_count)
      && (row.unit === '组' || row.unit === '份'))
    || !Array.isArray(value.merged_groups)
    || !value.merged_groups.every((row) => isRecord(row)
      && (row.stage === 'midterm' || row.stage === 'final')
      && Array.isArray(row.papers) && row.papers.every((paper) => isRecord(paper)
        && isPositiveInteger(paper.id) && typeof paper.title === 'string'))
    || !Array.isArray(value.chapters) || !value.chapters.every(chapter)) {
    throw new Error('章节考情数据格式不正确')
  }
  return value as unknown as ChapterExamProfile
}

function isActiveRelease(value: unknown): boolean {
  return isRecord(value) && typeof value.release_id === 'string' && typeof value.label === 'string'
    && Number.isInteger(value.taxonomy_revision)
    && isNullableString(value.activated_at) && typeof value.reason === 'string'
}

function isReleaseVersion(value: unknown): boolean {
  return isActiveRelease(value) && typeof (value as Record<string, unknown>).status === 'string'
}

function decodeQuestionStandardSummary(value: unknown): QuestionStandardSummary {
  if (!isRecord(value) || typeof value.curriculum_volume_id !== 'string'
    || !isNullableString(value.graph_release_id)
    || !(value.active_release === null || isActiveRelease(value.active_release))
    || !Array.isArray(value.versions) || !value.versions.every(isReleaseVersion)
    || !['skill_count', 'question_count', 'unlinked_question_count', 'no_usable_evidence_count',
      'gap_point_count', 'unlocated_gap_point_count', 'model_calls']
      .every((key) => typeof value[key] === 'number' && Number.isInteger(value[key]) && value[key] >= 0)) {
    throw new Error('标准版本信息格式不正确')
  }
  return value as unknown as QuestionStandardSummary
}

export interface SkillGapCounts {
  total: number
  ready: number
  pending_review: number
  approved_new: number
  dismissed: number
  unlocated: number
}

export type SkillCandidateDecision = 'link_existing' | 'new_skill' | 'keep_section'
export type SkillCandidateEditKind = 'link_existing' | 'new_skill' | 'merge_into_approved' | 'keep_section'

export interface SkillGapPreview {
  curriculum_volume_id: string
  graph_release_id: string | null
  fingerprint: string
  counts: SkillGapCounts
  max_per_run: number
  planned_requests: number
  batches: { chapter_key: string; chapter_label: string; gap_count: number }[]
  items: {
    gap_key: string
    question_id: number
    question_number: string
    paper_title: string
    chapter_key: string
    section_key: string
    target: string
  }[]
  model_calls: number
}

export interface SkillCandidateRunInfo {
  run_id: string
  curriculum_volume_id: string
  graph_release_id: string | null
  status: string
  stale: boolean
  retryable: boolean
  batches: {
    batch_id: string
    chapter_key: string
    gap_keys: string[]
    status: string
    attempts: number
    error: { category: string; message: string } | null
    uncovered_count: number
  }[]
  progress: {
    total: number
    processed: number
    completed: number
    failed: number
    pending: number
    cancelled: number
  }
  created_at?: string
  updated_at?: string
  active_job?: JobResponse
}

export interface SkillCandidateSummary {
  curriculum_volume_id: string
  graph_release_id: string | null
  counts: SkillGapCounts
  gap_question_count: number
  pending_suggestion_count: number
  approved_unpublished_skill_count: number
  active_run: { run_id: string; status: string } | null
  revision: number
  model_calls: number
}

export interface SkillCandidateGapRef {
  gap_key: string
  question_id: number
  evidence_version_id: string
  point_id: string
  part_id: string
  target: string
  section_key: string
  question_number?: string
  paper_title?: string
  paper_id?: number
}

export interface SkillCandidateNewSkill {
  section_key: string
  name: string
  include: string
  exclude: string
  examples: string[]
}

export interface SkillCandidateSuggestion {
  suggestion_id: string
  run_id: string
  curriculum_volume_id: string
  graph_release_id: string | null
  chapter_key: string
  decision: SkillCandidateDecision
  skill_key: string
  new_skill: SkillCandidateNewSkill
  reason: string
  gap_refs: SkillCandidateGapRef[]
  status: 'pending' | 'accepted' | 'rejected'
  stale: boolean
  created_at: string
  reviewed_at: string | null
  result: Record<string, unknown> | null
}

export interface SkillCandidateApprovedSkill {
  skill_id: string
  section_key: string
  chapter_key: string
  name: string
  include: string
  exclude: string
  examples: string[]
  gap_refs: SkillCandidateGapRef[]
  approved_at: string
  source_suggestion_ids: string[]
  published: boolean
}

export interface SkillCandidateList {
  revision: number
  graph_release_id: string | null
  summary: SkillCandidateSummary
  suggestions: SkillCandidateSuggestion[]
  approved_skills: SkillCandidateApprovedSkill[]
  active_run: { run_id: string; status: string } | null
}

export interface SkillCandidateRunStart {
  job: JobResponse
  run: SkillCandidateRunInfo
}

export interface SkillCandidateReviewEdits {
  kind: SkillCandidateEditKind
  skill_key?: string
  approved_skill_id?: string
  section_key?: string
  name?: string
  include?: string
  exclude?: string
  examples?: string[]
}

export interface SkillCandidateReviewResult {
  suggestion: SkillCandidateSuggestion
  result: Record<string, unknown>
}

function isGapCounts(value: unknown): value is SkillGapCounts {
  return isRecord(value) && ['total', 'ready', 'pending_review', 'approved_new', 'dismissed', 'unlocated']
    .every((key) => isNonnegativeInteger((value as Record<string, unknown>)[key]))
}

function isGapRef(value: unknown): value is SkillCandidateGapRef {
  return isRecord(value) && typeof value.gap_key === 'string' && isPositiveInteger(value.question_id)
    && typeof value.evidence_version_id === 'string' && typeof value.point_id === 'string'
    && typeof value.part_id === 'string' && typeof value.target === 'string' && typeof value.section_key === 'string'
}

function isNewSkillShape(value: unknown): value is SkillCandidateNewSkill {
  return isRecord(value) && ['section_key', 'name', 'include', 'exclude'].every((key) => typeof (value as Record<string, unknown>)[key] === 'string')
    && isStringArray(value.examples)
}

function decodeSkillGapPreview(value: unknown): SkillGapPreview {
  if (!isRecord(value) || typeof value.curriculum_volume_id !== 'string'
    || !isNullableString(value.graph_release_id) || typeof value.fingerprint !== 'string'
    || !isGapCounts(value.counts) || !isPositiveInteger(value.max_per_run)
    || !isNonnegativeInteger(value.planned_requests) || value.model_calls !== 0
    || !Array.isArray(value.batches) || !value.batches.every((batch) => isRecord(batch)
      && typeof batch.chapter_key === 'string' && typeof batch.chapter_label === 'string'
      && isNonnegativeInteger(batch.gap_count))
    || !Array.isArray(value.items) || !value.items.every((item) => isRecord(item)
      && typeof item.gap_key === 'string' && isPositiveInteger(item.question_id)
      && typeof item.question_number === 'string' && typeof item.paper_title === 'string'
      && typeof item.chapter_key === 'string' && typeof item.section_key === 'string'
      && typeof item.target === 'string')) {
    throw new Error('关键步骤缺口统计格式不正确')
  }
  return value as unknown as SkillGapPreview
}

function decodeSkillCandidateRun(value: unknown): SkillCandidateRunInfo {
  if (!isRecord(value) || !isHex(value.run_id, 32)
    || typeof value.curriculum_volume_id !== 'string' || !isNullableString(value.graph_release_id)
    || typeof value.status !== 'string'
    || !Array.isArray(value.batches) || !value.batches.every((batch) => isRecord(batch)
      && typeof batch.batch_id === 'string' && typeof batch.chapter_key === 'string'
      && Array.isArray(batch.gap_keys) && typeof batch.status === 'string'
      && (batch.error === null || isRecord(batch.error)))
    || !isRecord(value.progress)
    || !['total', 'processed', 'completed', 'failed', 'pending', 'cancelled']
      .every((key) => isNonnegativeInteger((value.progress as Record<string, unknown>)[key]))) {
    throw new Error('关键步骤候选任务格式不正确')
  }
  if (value.active_job !== undefined) decodeJobResponse(value.active_job)
  return value as unknown as SkillCandidateRunInfo
}

function decodeSkillCandidateSummary(value: unknown): SkillCandidateSummary {
  if (!isRecord(value) || typeof value.curriculum_volume_id !== 'string'
    || !isNullableString(value.graph_release_id) || !isGapCounts(value.counts)
    || !isNonnegativeInteger(value.gap_question_count)
    || !isNonnegativeInteger(value.pending_suggestion_count)
    || !isNonnegativeInteger(value.approved_unpublished_skill_count)
    || !isNonnegativeInteger(value.revision) || value.model_calls !== 0
    || !(value.active_run === null || (isRecord(value.active_run)
      && typeof value.active_run.run_id === 'string' && typeof value.active_run.status === 'string'))) {
    throw new Error('关键步骤候选统计格式不正确')
  }
  return value as unknown as SkillCandidateSummary
}

function isSuggestion(value: unknown): value is SkillCandidateSuggestion {
  return isRecord(value) && typeof value.suggestion_id === 'string'
    && typeof value.run_id === 'string' && typeof value.chapter_key === 'string'
    && ['link_existing', 'new_skill', 'keep_section'].includes(String(value.decision))
    && typeof value.skill_key === 'string' && typeof value.reason === 'string'
    && isNewSkillShape(value.new_skill)
    && Array.isArray(value.gap_refs) && value.gap_refs.every(isGapRef)
    && ['pending', 'accepted', 'rejected'].includes(String(value.status))
}

function isApprovedSkill(value: unknown): value is SkillCandidateApprovedSkill {
  return isRecord(value) && typeof value.skill_id === 'string' && value.skill_id.startsWith('sk_')
    && typeof value.section_key === 'string' && typeof value.name === 'string'
    && typeof value.include === 'string' && typeof value.exclude === 'string'
    && isStringArray(value.examples)
    && Array.isArray(value.gap_refs) && value.gap_refs.every(isGapRef)
    && typeof value.published === 'boolean'
}

function decodeSkillCandidateList(value: unknown): SkillCandidateList {
  if (!isRecord(value) || !isNonnegativeInteger(value.revision)
    || !isNullableString(value.graph_release_id)
    || !Array.isArray(value.suggestions) || !value.suggestions.every(isSuggestion)
    || !Array.isArray(value.approved_skills) || !value.approved_skills.every(isApprovedSkill)
    || !isRecord(value.summary)) {
    throw new Error('关键步骤候选清单格式不正确')
  }
  return {
    ...(value as unknown as SkillCandidateList),
    summary: decodeSkillCandidateSummary(value.summary),
  }
}

function decodeSkillCandidateRunStart(value: unknown): SkillCandidateRunStart {
  if (!isRecord(value) || !isRecord(value.job)) throw new Error('关键步骤候选任务格式不正确')
  return { job: decodeJobResponse(value.job), run: decodeSkillCandidateRun(value.run) }
}

function decodeSkillCandidateReview(value: unknown): SkillCandidateReviewResult {
  if (!isRecord(value) || !isSuggestion(value.suggestion) || !isRecord(value.result)) {
    throw new Error('关键步骤候选审核结果格式不正确')
  }
  return value as unknown as SkillCandidateReviewResult
}

export interface ChapterTypePlan {
  base_release_id: string
  input_fingerprint: string
  volume_id: string
  chapters: { chapter_id: string; label: string; question_count: number; paper_count: number; unclassified_count: number; planned_requests: number }[]
  planned_requests: number
  model_calls: 0
  pending_question_ids?: number[]
  link_plan?: Omit<KnowledgeLinkAuthorization, 'confirmed'>
}
export type KnowledgeLinkAuthorization = { retry_timeouts_twice?: true; retry_uncertain_once?: true; include_pending_links?: true; uncertain_question_ids?: number[]; question_count: number; request_limit: number; completion_version?: 1; classification_request_limit?: number; confirmed: true }
export type ChapterTypeAuthorization = ChapterTypePlan & { confirmed: true; request_limit: number }
export function decodeChapterTypePlan(value: unknown): ChapterTypePlan {
  if (!isRecord(value) || typeof value.base_release_id !== 'string' || typeof value.input_fingerprint !== 'string'
    || typeof value.volume_id !== 'string' || value.model_calls !== 0 || !isNonnegativeInteger(value.planned_requests)
    || (value.pending_question_ids !== undefined && (!Array.isArray(value.pending_question_ids) || value.pending_question_ids.length > 10_000 || !value.pending_question_ids.every(isPositiveInteger)))
    || !Array.isArray(value.chapters) || !value.chapters.every(chapter => isRecord(chapter)
      && typeof chapter.chapter_id === 'string' && typeof chapter.label === 'string'
      && ['question_count', 'paper_count', 'unclassified_count', 'planned_requests'].every(key => isNonnegativeInteger(chapter[key])))) {
    throw new Error('题型整理预估格式不正确')
  }
  return value as unknown as ChapterTypePlan
}
export function chapterTypeCostNote(plan: ChapterTypePlan): string {
  return plan.planned_requests ? `本次分析后将整理${plan.chapters.filter(chapter => chapter.planned_requests).map(chapter => chapter.label).join('、')}的题型，预计增加 ${plan.planned_requests} 次模型请求。` : ''
}

export interface ExamReferenceSource {
  paper_id: number; year: number | null; question_id: number; question_number: string; part_id?: string
}
export interface ExamSameTypeMatch {
  paper_id: number; paper_title: string; year: number | null; question_id: number
  question_number: string; position?: string
  reference_difficulty: number | null; difficulty_gap: number | null
  relation: '相当' | '偏难' | '偏易' | '待核对'
}
export interface ExamSameType {
  type_key: string; type_name: string
  paper_count: number; reference_count: number
  matches: ExamSameTypeMatch[]
}
export interface ExamAssessment {
  status: 'ordinary' | 'matched' | 'reference' | 'unmatched' | 'pending' | 'unconfigured'
  reason: string; reference_count: number; matched_paper_count: number; recent_weight: number
  matches: (ExamReferenceSource & { paper_title: string; reason: string; weight: number | null; tier?: 'A' | 'B' | 'C' | null; position?: string })[]
  same_type?: ExamSameType | null
}
export interface ExamReferenceRow {
  key?: string; name: string; type_name?: string; paper_count: number; recent_weight: number; sources: ExamReferenceSource[]
}
export interface ExamReferenceProfile {
  active: boolean; paper_count: number; pending_year_count: number; rule_version: string; year_decay: number
  papers: { id: number; title: string; paper_ids: number[]; year: number | null; year_status: string; year_reason: string; weight: number | null }[]
  curriculum_volume_id?: string; topics?: ExamReferenceRow[]; types?: ExamReferenceRow[]; tasks?: ExamReferenceRow[]
  pending_question_count?: number; total_reference_questions?: number
}
export function isExamAssessment(value: unknown): value is ExamAssessment {
  return isRecord(value) && ['ordinary', 'matched', 'reference', 'unmatched', 'pending', 'unconfigured'].includes(String(value.status))
    && typeof value.reason === 'string' && isNonnegativeInteger(value.reference_count) && isNonnegativeInteger(value.matched_paper_count)
    && typeof value.recent_weight === 'number' && Array.isArray(value.matches) && value.matches.every(m =>
      isRecord(m) && isPositiveInteger(m.paper_id) && isPositiveInteger(m.question_id) && typeof m.question_number === 'string'
      && typeof m.paper_title === 'string' && typeof m.reason === 'string' && (m.year === null || isPositiveInteger(m.year)))
    && (value.same_type == null || (isRecord(value.same_type)
      && typeof value.same_type.type_key === 'string' && typeof value.same_type.type_name === 'string'
      && isNonnegativeInteger(value.same_type.paper_count) && isNonnegativeInteger(value.same_type.reference_count)
      && Array.isArray(value.same_type.matches) && value.same_type.matches.every(m =>
        isRecord(m) && isPositiveInteger(m.paper_id) && isPositiveInteger(m.question_id)
        && typeof m.paper_title === 'string' && typeof m.question_number === 'string'
        && (m.year === null || isPositiveInteger(m.year))
        && (m.reference_difficulty === null || typeof m.reference_difficulty === 'number')
        && (m.difficulty_gap === null || typeof m.difficulty_gap === 'number')
        && ['相当', '偏难', '偏易', '待核对'].includes(String(m.relation)))))
}
export function isEntranceQuestion(assessment?: ExamAssessment | null): boolean {
  return assessment != null && assessment.status !== 'ordinary'
}
function decodeExamReference(value: unknown): ExamReferenceProfile {
  if (!isRecord(value) || typeof value.active !== 'boolean' || !isNonnegativeInteger(value.paper_count)
    || !isNonnegativeInteger(value.pending_year_count) || typeof value.rule_version !== 'string' || typeof value.year_decay !== 'number'
    || !Array.isArray(value.papers) || !value.papers.every(p => isRecord(p) && isPositiveInteger(p.id) && typeof p.title === 'string'
      && Array.isArray(p.paper_ids) && p.paper_ids.every(isPositiveInteger) && (p.year === null || isPositiveInteger(p.year))
      && typeof p.year_status === 'string' && typeof p.year_reason === 'string' && (p.weight === null || typeof p.weight === 'number'))
    || !['topics', 'types', 'tasks'].every(k => value[k] === undefined || (Array.isArray(value[k]) && value[k].every(r =>
      isRecord(r) && typeof r.name === 'string' && isNonnegativeInteger(r.paper_count) && typeof r.recent_weight === 'number'
      && Array.isArray(r.sources) && r.sources.every(s => isRecord(s) && isPositiveInteger(s.paper_id)
        && isPositiveInteger(s.question_id) && typeof s.question_number === 'string' && (s.year === null || isPositiveInteger(s.year))))))) {
    throw new Error('中考参照数据格式不正确')
  }
  return value as unknown as ExamReferenceProfile
}

export type EntranceLearnedState = 'learned' | 'partial' | 'unlearned' | 'unknown'

export interface EntranceCell {
  question_id: number
  number: string
  position: string
  points: number | null
  difficulty: number | null
  primary_type: { key: string; name: string } | null
  type_key: string | null
  type_row_key?: string
  sections: { key: string; name: string; volume_id: string }[]
  learned: EntranceLearnedState
}

export interface EntranceTypeOccurrence {
  paper_id: number
  year: number | null
  question_id: number
  position: string
  position_key: string
  points: number | null
  difficulty: number | null
  learned: EntranceLearnedState
}

export type EntranceTypeTag = 'all_years' | 'fixed_position' | 'high_points' | 'new_in_newest' | 'absent_in_newest' | 'difficulty_up'

export interface EntranceTypeRow {
  key: string
  name: string
  kind: 'type' | 'knowledge'
  type_pending: boolean
  home_volume_id: string
  years: number[]
  paper_count: number
  positions: string[]
  points_by_year: Record<string, number>
  total_points: number
  difficulty_min: number | null
  difficulty_max: number | null
  learned: EntranceLearnedState
  occurrences: EntranceTypeOccurrence[]
  tags: EntranceTypeTag[]
  same_type_counts: { ordinary: number; entrance: number } | null
}

export interface EntranceSameTypeItem {
  question_id: number
  kind: 'ordinary' | 'entrance'
  paper_title: string
  question_number: string
  year: number | string | null
  difficulty: number | null
  difficulty_gap: number | null
  relation: '相当' | '偏难' | '偏易' | '待核对'
}

export interface EntranceProfileReport {
  curriculum_volume_id: string
  rule_version: string
  reference: {
    used: { id: number; title: string; year: number | null; year_status: string; is_recall: boolean; question_count: number; total_points: number }[]
    unused: { id: number; title: string; year: number | null; year_status: string; reason: string }[]
    pending_year_count: number
  }
  scope: { id: string; label: string; order: number; learned: boolean }[]
  structure: Record<string, Record<string, { count: number; points: number }>>
  positions: { key: string; form: string; ordinal: number; label: string; cells: Record<string, EntranceCell> }[]
  types: EntranceTypeRow[]
  volume_points_by_year: Record<string, Record<string, number>>
  gaps: { missing_type: number; missing_knowledge: number; missing_difficulty: number; missing_points: number; pending_years: number }
  used_years: number[]
}

export interface EntranceCorrespondenceItem {
  question_id: number
  tier: string
  reason: string
  paper_title: string
  year: number | string | null
  region: string
  question_number: string
}

function entranceDifficulty(value: unknown): number | null {
  if (typeof value !== 'number' && typeof value !== 'string') return null
  const number = Number(value)
  return Number.isFinite(number) && number >= 1 && number <= 10 ? number : null
}

export const questionBankApi = {
  entranceProfile(volumeId: string, signal?: AbortSignal): Promise<EntranceProfileReport> {
    return apiClient.request(`/api/question-bank/entrance-profile?${new URLSearchParams({ curriculum_volume_id: volumeId })}`, {
      decode: value => {
        if (!isRecord(value) || !isRecord(value.reference) || !Array.isArray(value.positions) || !Array.isArray(value.scope) || !Array.isArray(value.types)) throw new Error('中考考情数据格式不正确')
        const report = value as unknown as EntranceProfileReport
        return {
          ...report,
          positions: report.positions.map(row => ({ ...row, cells: Object.fromEntries(
            Object.entries(row.cells).map(([id, cell]) => [id, { ...cell, difficulty: entranceDifficulty(cell.difficulty) }]),
          ) })),
          types: report.types.map(row => ({
            ...row,
            difficulty_min: entranceDifficulty(row.difficulty_min),
            difficulty_max: entranceDifficulty(row.difficulty_max),
            occurrences: row.occurrences.map(occ => ({ ...occ, difficulty: entranceDifficulty(occ.difficulty) })),
          })),
        }
      }, signal, timeoutMs: 120_000 })
  },
  entranceCorrespondence(questionId: number, tier: 'A' | 'B' | 'C', signal?: AbortSignal): Promise<{ items: EntranceCorrespondenceItem[] }> {
    return apiClient.request(`/api/question-bank/entrance-profile/correspondence?${new URLSearchParams({ question_id: String(questionId), tier })}`, {
      decode: value => {
        if (!isRecord(value) || !Array.isArray(value.items)) throw new Error('外地同类题数据格式不正确')
        return value as unknown as { items: EntranceCorrespondenceItem[] }
      }, signal, timeoutMs: 60_000 })
  },
  entranceSameType(questionId: number, signal?: AbortSignal): Promise<{ items: EntranceSameTypeItem[] }> {
    return apiClient.request(`/api/question-bank/entrance-profile/same-type?${new URLSearchParams({ question_id: String(questionId) })}`, {
      decode: value => {
        if (!isRecord(value) || !Array.isArray(value.items)) throw new Error('深圳同型题数据格式不正确')
        return value as unknown as { items: EntranceSameTypeItem[] }
      }, signal, timeoutMs: 60_000 })
  },
  examReference(volumeId?: string, signal?: AbortSignal): Promise<ExamReferenceProfile> {
    const query = volumeId ? `?${new URLSearchParams({ curriculum_volume_id: volumeId })}` : ''
    return apiClient.request(`/api/question-bank/exam-reference${query}`, { decode: decodeExamReference, signal, timeoutMs: 60_000 })
  },
  setExamReference(paper: QuestionBankPaper, starred: boolean): Promise<unknown> {
    return apiClient.request(`/api/question-bank/papers/${paper.id}/exam-reference`, {
      method: 'PATCH', body: { expected_updated_at: paper.updated_at, starred }, decode: value => {
        if (!isRecord(value) || value.id !== paper.id || typeof value.is_exam_reference !== 'boolean' || typeof value.updated_at !== 'string') throw new Error('试卷星标保存结果不正确')
        return value
      },
    })
  },
  previewTagging(questionIds: readonly number[], curriculumVolumeId: string, signal?: AbortSignal, scopeQuestionIds?: readonly number[]): Promise<ChapterTypePlan> {
    const ids = normalizedQuestionIds(questionIds)
    const scopeIds = scopeQuestionIds === undefined ? undefined : [...new Set(scopeQuestionIds)]
    if (scopeIds && (!scopeIds.length || scopeIds.length > 10_000 || !scopeIds.every(isPositiveInteger) || !ids.every(id => scopeIds.includes(id)))) throw new Error('Invalid chapter type question scope')
    return apiClient.request('/api/question-bank/tagging-jobs/preview', { method: 'POST', readOnly: true,
      body: { question_ids: ids, curriculum_volume_id: curriculumVolumeId, ...(scopeIds ? { chapter_type_scope_question_ids: scopeIds } : {}) },
      decode: decodeChapterTypePlan, signal })
  },
  essayCatalog() {
    return apiClient.request('/api/question-bank/essay-task-catalog', { decode: value => {
      if (!isRecord(value) || !isRecord(value.groups) || !Object.values(value.groups).every(isStringArray)
        || !isStringArray(value.tools) || !isStringArray(value.objects)) throw new Error('解答任务分类无法读取')
      return value as unknown as EssayCatalog
    } })
  },
  repairPreview(kind: QuestionRepairKind, signal?: AbortSignal): Promise<QuestionRepairPreview> {
    return apiClient.request(`/api/question-bank/repair-preview?kind=${kind}`,
      { decode: decodeRepairPreview, signal, timeoutMs: 60_000 })
  },
  repairSummary(signal?: AbortSignal): Promise<QuestionRepairPreview> {
    return apiClient.request('/api/question-bank/repair-preview?kind=all&response_mode=summary',
      { decode: decodeRepairPreview, signal })
  },
  repairPage(lane: string, page: number, signal?: AbortSignal, step?: string): Promise<QuestionRepairPreview> {
    const query = new URLSearchParams({ kind: 'all', response_mode: 'page', lane, page: String(page), page_size: '20' })
    if (step) query.set('step', step)
    return apiClient.request(`/api/question-bank/repair-preview?${query}`,
      { decode: decodeRepairPreview, signal })
  },
  findSubmittedJob(jobType: QuestionBankSubmittedJobType, token: string, signal?: AbortSignal): Promise<JobResponse> {
    const query = new URLSearchParams({ job_type: jobType, client_request_token: token })
    return apiClient.request(`/api/question-bank/submitted-job?${query}`, { decode: decodeJobResponse, signal })
  },
  submitRepair(preview: QuestionRepairPreview, ids: number[], token: string, requestPlan: AnalysisRequestPlan): Promise<JobResponse> {
    const questionIds = normalizedQuestionIds(ids)
    const revisions = Object.fromEntries(preview.items
      .filter(item => questionIds.includes(item.id)).map(item => [String(item.id), item.revision]))
    return apiClient.request('/api/question-bank/repair-jobs', { method: 'POST', decode: decodeJobResponse,
      body: { kind: preview.kind, question_ids: questionIds, revisions, client_request_token: token,
        request_plan: requestPlan } })
  },
  submitPoolType(ids: number[], fingerprint: string, token: string): Promise<JobResponse> {
    return apiClient.request('/api/question-bank/pool-type-jobs', { method: 'POST', decode: decodeJobResponse,
      body: { question_ids: normalizedQuestionIds(ids), input_fingerprint: fingerprint, client_request_token: token } })
  },
  publishPoolType(jobId: number, typeIds: string[]): Promise<JobResponse> {
    return apiClient.request(`/api/question-bank/pool-type-jobs/${jobId}/publish`, { method: 'POST',
      decode: decodeJobResponse, body: { type_ids: typeIds } })
  },
  dismissPoolType(jobId: number): Promise<JobResponse> {
    return apiClient.request(`/api/question-bank/pool-type-jobs/${jobId}/dismiss`, { method: 'POST',
      decode: decodeJobResponse })
  },
  skillIndex(curriculumVolumeId: string, signal?: AbortSignal): Promise<QuestionSkillIndex> {
    const parameters = new URLSearchParams({ curriculum_volume_id: curriculumVolumeId })
    return apiClient.request(`/api/question-bank/skill-index?${parameters}`, { decode: decodeQuestionSkillIndex, signal, timeoutMs: 60_000 })
  },
  chapterExamProfile(curriculumVolumeId: string, signal?: AbortSignal): Promise<ChapterExamProfile> {
    const parameters = new URLSearchParams({ curriculum_volume_id: curriculumVolumeId })
    return apiClient.request(`/api/question-bank/chapter-exam-profile?${parameters}`, { decode: decodeChapterExamProfile, signal, timeoutMs: 60_000 })
  },
  standardSummary(curriculumVolumeId: string, signal?: AbortSignal): Promise<QuestionStandardSummary> {
    const parameters = new URLSearchParams({ curriculum_volume_id: curriculumVolumeId })
    return apiClient.request(`/api/question-bank/standard-summary?${parameters}`, { decode: decodeQuestionStandardSummary, signal })
  },
  skillGapPreview(curriculumVolumeId: string, signal?: AbortSignal): Promise<SkillGapPreview> {
    const parameters = new URLSearchParams({ curriculum_volume_id: curriculumVolumeId })
    return apiClient.request(`/api/question-bank/skill-gaps?${parameters}`, { decode: decodeSkillGapPreview, signal, timeoutMs: 60_000 })
  },
  skillCandidateSummary(curriculumVolumeId: string, signal?: AbortSignal): Promise<SkillCandidateSummary> {
    const parameters = new URLSearchParams({ curriculum_volume_id: curriculumVolumeId })
    return apiClient.request(`/api/question-bank/skill-candidates/summary?${parameters}`, { decode: decodeSkillCandidateSummary, signal })
  },
  skillCandidates(curriculumVolumeId: string, signal?: AbortSignal): Promise<SkillCandidateList> {
    const parameters = new URLSearchParams({ curriculum_volume_id: curriculumVolumeId })
    return apiClient.request(`/api/question-bank/skill-candidates?${parameters}`, { decode: decodeSkillCandidateList, signal })
  },
  startSkillCandidateRun(curriculumVolumeId: string, fingerprint: string, token: string): Promise<SkillCandidateRunStart> {
    return apiClient.request('/api/question-bank/skill-candidate-runs', { method: 'POST', decode: decodeSkillCandidateRunStart,
      body: { curriculum_volume_id: curriculumVolumeId, fingerprint, client_request_token: token } })
  },
  skillCandidateRun(runId: string, signal?: AbortSignal): Promise<SkillCandidateRunInfo> {
    return apiClient.request(`/api/question-bank/skill-candidate-runs/${encodeURIComponent(runId)}`, { decode: decodeSkillCandidateRun, signal })
  },
  retrySkillCandidateRun(runId: string, token: string): Promise<SkillCandidateRunStart> {
    return apiClient.request(`/api/question-bank/skill-candidate-runs/${encodeURIComponent(runId)}/retry`, { method: 'POST', decode: decodeSkillCandidateRunStart,
      body: { client_request_token: token } })
  },
  cancelSkillCandidateRun(runId: string): Promise<SkillCandidateRunInfo> {
    return apiClient.request(`/api/question-bank/skill-candidate-runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST', decode: decodeSkillCandidateRun })
  },
  reviewSkillCandidate(suggestionId: string, body: {
    decision: 'accept' | 'reject' | 'reopen'
    expected_revision: number
    edits?: SkillCandidateReviewEdits
    gap_keys?: string[]
  }): Promise<SkillCandidateReviewResult> {
    return apiClient.request(`/api/question-bank/skill-candidates/${encodeURIComponent(suggestionId)}/review`, { method: 'POST', decode: decodeSkillCandidateReview, body })
  },
  updateApprovedSkill(skillId: string, body: {
    name?: string
    include?: string
    exclude?: string
    examples?: string[]
    expected_revision: number
  }): Promise<Record<string, unknown>> {
    return apiClient.request(`/api/question-bank/skill-candidates/approved/${encodeURIComponent(skillId)}`, { method: 'PATCH',
      decode: (value) => (isRecord(value) ? value : (() => { throw new Error('关键步骤候选更新结果格式不正确') })()), body })
  },
  getCurriculum(
    signal?: AbortSignal,
    includeKnowledgePoints = true,
  ): Promise<CurriculumCatalog> {
    const query = includeKnowledgePoints ? '' : '?include_knowledge_points=false'
    return apiClient.request(`/api/question-bank/curriculum${query}`, {
      decode: decodeCurriculumCatalog,
      signal,
    })
  },

  listPapers(signal?: AbortSignal, deleted = false, includeAnalysis = true, paperIds?: number[]): Promise<QuestionBankPaperListResponse> {
    const params = new URLSearchParams()
    if (deleted) params.set('deleted', 'true')
    if (!includeAnalysis) params.set('include_analysis', 'false')
    if (paperIds) params.set('paper_ids', paperIds.join(','))
    return apiClient.request(`/api/question-bank/papers${params.size ? `?${params}` : ''}`, {
      decode: decodeQuestionPaperListResponse,
      signal,
    })
  },

  taskContext(jobId: number, signal?: AbortSignal): Promise<QuestionTaskContext> {
    if (!isPositiveInteger(jobId)) throw new Error('任务编号无效')
    return apiClient.request(`/api/question-bank/task-context/${jobId}`, {
      signal,
      decode(value: unknown) {
        if (!isRecord(value) || !hasExactKeys(value, ['papers', 'source_filename'])
          || !isNullableString(value.source_filename) || !Array.isArray(value.papers)
          || !value.papers.every(paper => isRecord(paper) && hasExactKeys(paper, ['id', 'title'])
            && isPositiveInteger(paper.id) && isNullableString(paper.title))) {
          throw new Error('所属试卷响应格式不正确')
        }
        return value as unknown as QuestionTaskContext
      },
    })
  },

  changePaperState(paper: QuestionBankPaper, deleted: boolean): Promise<{ id: number; deleted: boolean; import_status: string; updated_at: string; affected_question_count: number }> {
    return apiClient.request(`/api/question-bank/papers/${paper.id}/${deleted ? 'trash' : 'restore'}`, {
      method: 'POST', body: { expected_updated_at: paper.updated_at },
      decode(value: unknown) {
        if (!isRecord(value) || !hasExactKeys(value, ['id', 'deleted', 'import_status', 'updated_at', 'affected_question_count'])
          || !isPositiveInteger(value.id) || typeof value.deleted !== 'boolean' || typeof value.import_status !== 'string'
          || typeof value.updated_at !== 'string' || !isNonnegativeInteger(value.affected_question_count)) throw new Error('试卷状态响应格式不正确')
        return value as { id: number; deleted: boolean; import_status: string; updated_at: string; affected_question_count: number }
      },
    })
  },

  updatePaperMetadata(
    paperId: number,
    expectedUpdatedAt: string,
    metadata: QuestionBankPaperMetadataInput,
    signal?: AbortSignal,
  ): Promise<QuestionBankPaperMetadataResult> {
    const expected = String(expectedUpdatedAt ?? '').trim()
    if (!isPositiveInteger(paperId) || !expected) {
      throw new Error('Invalid paper metadata write')
    }
    return apiClient.request(`/api/question-bank/papers/${paperId}`, {
      method: 'PATCH',
      body: {
        expected_updated_at: expected,
        metadata: normalizePaperMetadata(metadata),
      },
      decode: decodeQuestionBankPaperMetadataResult,
      signal,
    })
  },

  previewPaperPermanentDelete(
    selections: QuestionBankPaperPermanentDeleteSelection[],
    signal?: AbortSignal,
  ): Promise<QuestionBankPaperPermanentDeleteImpact> {
    return apiClient.request(
      '/api/question-bank/papers/permanent-deletion-impact',
      {
        method: 'POST', readOnly: true,
        body: { selections },
        decode: decodeQuestionBankPaperPermanentDeleteImpact,
        signal,
      },
    )
  },

  permanentlyDeletePapers(
    selections: QuestionBankPaperPermanentDeleteSelection[],
    confirmationPhrase: string,
    signal?: AbortSignal,
  ): Promise<QuestionBankPaperPermanentDeleteResult> {
    return apiClient.request('/api/question-bank/papers/permanent-delete', {
      method: 'POST',
      timeoutMs: 120_000,
      body: {
        selections,
        confirmation_phrase: confirmationPhrase,
      },
      decode: decodeQuestionBankPaperPermanentDeleteResult,
      signal,
    })
  },

  listQuestions(
    filters: QuestionBankFilters = {},
    signal?: AbortSignal,
    timeoutMs?: number,
  ): Promise<QuestionBankListResponse> {
    return apiClient.request(questionListPath(filters), {
      decode: decodeQuestionListResponse,
      signal,
      timeoutMs,
    })
  },

  listQuestionRefs(
    filters: Pick<QuestionBankFilters, 'paperIds' | 'analysisStatus'> & {
      page?: number
      pageSize?: number
    } = {},
    signal?: AbortSignal,
  ): Promise<QuestionBankQuestionRefListResponse> {
    const page = filters.page ?? 1
    const pageSize = filters.pageSize ?? 500
    if (!isPositiveInteger(page) || !isPositiveInteger(pageSize) || pageSize > 500) {
      throw new Error('Invalid question ref filters')
    }
    const parameters = new URLSearchParams({
      page: String(page),
      page_size: String(pageSize),
      analysis_status: filters.analysisStatus ?? 'all',
    })
    appendIds(parameters, 'paper_ids', filters.paperIds)
    return apiClient.request(
      `/api/question-bank/question-refs?${parameters.toString()}`,
      { decode: decodeQuestionRefListResponse, signal },
    )
  },

  listFacets(
    filters: QuestionBankFilters = {},
    signal?: AbortSignal,
  ): Promise<QuestionBankFacets> {
    return apiClient.request(questionFacetPath(filters), {
      decode: decodeQuestionBankFacets,
      signal,
    })
  },

  getQuestion(
    questionId: number,
    signal?: AbortSignal,
  ): Promise<QuestionBankDetail> {
    if (!isPositiveInteger(questionId)) throw new Error('Invalid question id')
    return apiClient.request(`/api/question-bank/questions/${questionId}`, {
      decode: decodeQuestionDetailResponse,
      signal,
    })
  },

  setTeachingProgress(
    questionId: number,
    expectedRevision: string,
    change: QuestionTeachingProgressChange,
  ): Promise<QuestionBankDetail> {
    if (!isPositiveInteger(questionId)) throw new Error('Invalid question id')
    return apiClient.request(`/api/question-bank/questions/${questionId}/teaching-progress`, {
      method: 'PUT',
      body: { expected_revision: expectedRevision, ...change },
      decode: decodeQuestionDetailResponse,
    })
  },

  editErrorPattern(
    questionId: number,
    pattern: QuestionErrorPattern,
    change:
      | { action: 'edit'; pattern: string; category: string; skill_key?: string | null }
      | { action: 'reject' },
  ): Promise<QuestionBankDetail> {
    if (!isPositiveInteger(questionId) || !isPositiveInteger(pattern.id)) {
      throw new Error('Invalid typical error target')
    }
    return apiClient.request(
      `/api/question-bank/questions/${questionId}/error-patterns/${pattern.id}`,
      {
        method: 'PATCH',
        body: { expected_pattern: pattern.pattern, ...change },
        decode: decodeQuestionDetailResponse,
      },
    )
  },

  async getAnswerPreview(id: number, signal: AbortSignal, detail?: QuestionBankDetail) {
    const question = detail ?? await questionBankApi.getQuestion(id, signal)
    if (question.answer_text?.trim() || question.rich_content.answer_blocks.length) return { question }
    return { question, evidence: await questionBankApi.getSolutionEvidence(id, signal) }
  },

  fillSkillLink(questionId: number, revision: string, version: string, release: string,
    gap: ManualSkillGap, skillKey: string): Promise<QuestionBankWriteResult> {
    return apiClient.request(`/api/question-bank/questions/${questionId}/skill-link`, {
      method: 'PUT',
      body: { expected_revision: revision, evidence_version_id: version, graph_release_id: release,
        part_id: gap.part_id, point_id: gap.point_id, skill_key: skillKey },
      decode: decodeQuestionWriteResult,
    })
  },

  getSolutionEvidence(
    questionId: number,
    signal?: AbortSignal,
  ): Promise<QuestionSolutionEvidenceResponse> {
    if (!isPositiveInteger(questionId)) throw new Error('Invalid question id')
    return apiClient.request(
      `/api/question-bank/questions/${questionId}/solution-evidence`,
      {
        decode: decodeQuestionSolutionEvidenceResponse,
        signal,
      },
    )
  },

  listSimilar(
    questionId: number,
    limit = 6,
    signal?: AbortSignal,
  ): Promise<SimilarQuestionResponse> {
    if (
      !isPositiveInteger(questionId) ||
      !isPositiveInteger(limit) ||
      limit > 20
    ) {
      throw new Error('Invalid similar question request')
    }
    return apiClient.request(
      `/api/question-bank/questions/${questionId}/similar?limit=${limit}`,
      {
        decode: decodeSimilarQuestionResponse,
        signal,
      },
    )
  },

  softDelete(
    questionId: number,
    expectedRevision: string,
    signal?: AbortSignal,
  ): Promise<QuestionBankWriteResult> {
    if (!isPositiveInteger(questionId) || !isRevision(expectedRevision)) {
      throw new Error('Invalid question state write')
    }
    return apiClient.request(`/api/question-bank/questions/${questionId}`, {
      method: 'DELETE',
      body: { expected_revision: expectedRevision },
      decode: decodeQuestionWriteResult,
      signal,
    })
  },

  restore(
    questionId: number,
    expectedRevision: string,
    signal?: AbortSignal,
  ): Promise<QuestionBankWriteResult> {
    if (!isPositiveInteger(questionId) || !isRevision(expectedRevision)) {
      throw new Error('Invalid question state write')
    }
    return apiClient.request(`/api/question-bank/questions/${questionId}/restore`, {
      method: 'POST',
      body: { expected_revision: expectedRevision },
      decode: decodeQuestionWriteResult,
      signal,
    })
  },

  stageImport(
    file: File,
    signal?: AbortSignal,
  ): Promise<QuestionImportUpload> {
    const suffix = file.name.slice(file.name.lastIndexOf('.')).toLowerCase()
    if (
      !file.name.trim() ||
      !['.docx', '.pdf'].includes(suffix) ||
      file.size <= 0 ||
      file.size > 200 * 1024 * 1024
    ) {
      throw new Error('Invalid question import file')
    }
    const parameters = new URLSearchParams({ filename: file.name })
    return apiClient.request(
      `/api/question-bank/import-uploads?${parameters.toString()}`,
      {
        method: 'POST',
        rawBody: file,
        headers: file.type ? { 'content-type': file.type } : undefined,
        decode: decodeQuestionImportUpload,
        signal,
        timeoutMs: 120_000,
      },
    )
  },

  createImportRequest(
    uploadId: string,
    signal?: AbortSignal,
  ): Promise<QuestionImportRequest> {
    if (!isHex(uploadId, 32)) throw new Error('Invalid question import upload id')
    return apiClient.request('/api/question-bank/import-requests', {
      method: 'POST',
      body: { upload_id: uploadId },
      decode: decodeQuestionImportRequest,
      signal,
    })
  },

  submitImportJob(
    requestId: string,
    curriculumVolumeId?: string,
    signal?: AbortSignal,
  ): Promise<JobResponse> {
    if (!isHex(requestId, 32)) throw new Error('Invalid question import request id')
    const volumeId = curriculumVolumeId?.trim()
    return apiClient.request(
      `/api/question-bank/import-requests/${requestId}/jobs`,
      {
        method: 'POST',
        body: volumeId ? { curriculum_volume_id: volumeId } : {},
        decode: decodeJobResponse,
        signal,
      },
    )
  },

  retryImport(
    jobId: number,
    signal?: AbortSignal,
  ): Promise<JobResponse> {
    if (!isPositiveInteger(jobId)) throw new Error('Invalid import job id')
    return apiClient.request(
      `/api/question-bank/question-import-jobs/${jobId}/retry`,
      {
        method: 'POST',
        decode: decodeJobResponse,
        signal,
      },
    )
  },

  submitTagging(
    questionIds: readonly number[],
    curriculumVolumeId: string,
    sourceJobId?: number,
    signal?: AbortSignal,
    forceRetag = false,
    clientRequestToken?: string,
    chapterTypeAuthorization?: ChapterTypeAuthorization,
    linkAuthorization?: KnowledgeLinkAuthorization,
  ): Promise<JobResponse> {
    const body: {
      question_ids: number[]
      curriculum_volume_id: string
      source_job_id?: number
      force_retag?: boolean
      client_request_token?: string
      chapter_type_authorization?: ChapterTypeAuthorization
      link_authorization?: KnowledgeLinkAuthorization
    } = {
      question_ids: normalizedQuestionIds(questionIds),
      curriculum_volume_id: String(curriculumVolumeId ?? '').trim(),
    }
    if (!body.curriculum_volume_id) throw new Error('Invalid curriculum volume')
    if (sourceJobId !== undefined) {
      if (!isPositiveInteger(sourceJobId)) throw new Error('Invalid source job id')
      body.source_job_id = sourceJobId
    }
    if (chapterTypeAuthorization) {
      body.chapter_type_authorization = { ...chapterTypeAuthorization }
      delete body.chapter_type_authorization.link_plan
    }
    if (linkAuthorization) body.link_authorization = linkAuthorization
    if (forceRetag) body.force_retag = true
    if (clientRequestToken !== undefined) {
      if (!/^[0-9a-f]{32}$/.test(clientRequestToken)) {
        throw new Error('Invalid tagging request token')
      }
      body.client_request_token = clientRequestToken
    }
    return apiClient.request('/api/question-bank/tagging-jobs', {
      method: 'POST',
      body,
      decode: decodeJobResponse,
      signal,
    })
  },

  retryTagging(
    jobId: number,
    questionIds?: readonly number[],
    signal?: AbortSignal,
    linkAuthorization?: KnowledgeLinkAuthorization,
  ): Promise<JobResponse> {
    if (!isPositiveInteger(jobId)) throw new Error('Invalid tagging job id')
    return apiClient.request(
      `/api/question-bank/tagging-jobs/${jobId}/retry`,
      {
        method: 'POST',
        body: { ...(questionIds === undefined ? {} : { question_ids: normalizedQuestionIds(questionIds) }),
          ...(linkAuthorization ? { link_authorization: linkAuthorization } : {}) },
        decode: decodeJobResponse,
        signal,
      },
    )
  },

  recoverTagging(jobId: number, questionIds?: readonly number[]): Promise<JobResponse> {
    if (!isPositiveInteger(jobId)) throw new Error('Invalid tagging job id')
    return apiClient.request(`/api/question-bank/tagging-jobs/${jobId}/recover`, {
      method: 'POST',
      body: questionIds === undefined ? {} : { question_ids: normalizedQuestionIds(questionIds) },
      decode: decodeJobResponse,
    })
  },

  submitAnswerDraft(
    questionIds: readonly number[],
    signal?: AbortSignal,
  ): Promise<JobResponse> {
    return apiClient.request('/api/question-bank/answer-draft-jobs', {
      method: 'POST',
      body: { question_ids: normalizedQuestionIds(questionIds) },
      decode: decodeJobResponse,
      signal,
    })
  },

  retryAnswerDraftJob(
    jobId: number,
    questionIds?: readonly number[],
    signal?: AbortSignal,
  ): Promise<JobResponse> {
    if (!isPositiveInteger(jobId)) throw new Error('Invalid answer draft job id')
    return apiClient.request(
      `/api/question-bank/answer-draft-jobs/${jobId}/retry`,
      {
        method: 'POST',
        body: questionIds === undefined
          ? {}
          : { question_ids: normalizedQuestionIds(questionIds) },
        decode: decodeJobResponse,
        signal,
      },
    )
  },
}
