import { apiClient, refreshHeaderHandler } from './client'
import {
  normalizeGraphQuery,
  type GraphCoverage,
  type GraphExamScope,
  type GraphQueryInput,
  type GraphScope,
} from './graph-query'
import {
  hasExactKeys,
  isFiniteNumber,
  isInteger,
  isRecord,
  isRevision,
  isStringArray,
} from './validation'

export {
  graphQueryForClass,
  normalizeGraphQuery,
} from './graph-query'
export type {
  GraphCoverage,
  GraphExamScope,
  GraphExamScopeInput,
  GraphQueryInput,
  GraphScope,
  GraphStudentScopeInput,
} from './graph-query'

export type GraphRelationType = 'parent' | 'prerequisite' | 'related'
export type GraphMasteryStatus = 'available' | 'missing' | 'unavailable'
export type GraphRelationBasis =
  | 'mathematical_logic'
  | 'curriculum_structure'
  | 'multi_textbook_sequence'
  | 'teacher_judgment'
  | 'empirical_evidence'
export type GraphRelationStrength = 'required' | 'recommended' | 'contextual'

export interface GraphMastery {
  interval_low?: number | null
  interval_high?: number | null
  tier?: 'stable' | 'unsteady' | 'weak' | 'insufficient'
  observation_count?: number
  full_correct_count?: number
  recent_trend?: string | null
  tier_counts?: Partial<Record<'stable' | 'unsteady' | 'weak' | 'insufficient', number>>

  status: GraphMasteryStatus
  value: number | null
  evidence_count: number
  parameter_version: string | null
  reason: string | null
  contributing_student_count?: number
  effective_weight?: number
  exam_evidence_count?: number
  training_evidence_count?: number
}

export interface GraphEvidenceSummary {
  student_count: number
  item_count: number
  deduction_count: number
  tag_context: Record<string, string[]>
  error_counts: Record<string, Record<string, number>>
}

export interface GraphNode {
  stable_key: string
  display_name: string
  definition: string
  include_scope: string
  exclude_scope: string
  curriculum_anchors: string[]
  observable_evidence: string
  rationale: string
  evidence_source_ids: string[]
  mastery: GraphMastery
  evidence: GraphEvidenceSummary
  missing_reasons: string[]
}

export interface GraphEdge {
  relation_key: string
  source_key: string
  target_key: string
  relation_type: GraphRelationType
  rationale: string
  basis_kind: GraphRelationBasis
  strength: GraphRelationStrength
  evidence_source_ids: string[]
  source_locator: string
}

export interface CurrentGraphStandard {
  release_id: string
  content_hash: string
  taxonomy_revision: number
}

export interface GraphResponse {
  response_schema_version: 'knowledge-graph-current'
  response_version: string
  scope: GraphScope
  exam_scope: GraphExamScope
  coverage: GraphCoverage
  current_standard: CurrentGraphStandard
  nodes: GraphNode[]
  edges: GraphEdge[]
  missing: Array<Record<string, unknown>>
  warnings: string[]
  counts: Record<string, number>
}

export interface GraphEvidenceItem {
  assessment?: { granularity?: string; part_difficulty?: number | null; difficulty_source?: string; reason?: string }
  student_id: number
  student_code: string
  student_name: string
  class_id: string
  knowledge_key: string
  stable_key: string
  knowledge_label: string
  session_id: number
  session_name: string
  question_id: string
  bank_question_id: number
  score_awarded: number
  full_score: number
  score_rate: number | null
  source_kind?: 'current_exam' | 'historical_exam'
  detail_id?: number | null
  deduction_reason?: string
  evidence_url?: string | null
  exam_score?: number | null
  exam_full_score?: number | null
  recorded_answer?: string
  loss_points?: Array<{ goal: string; reason: string; carried: boolean }>
  tag_context: Record<string, string[]>
  actionable_reasons: string[]
  error_counts: Record<string, Record<string, number>>
}

export interface GraphEvidenceResponse {
  response_schema_version: 'knowledge-graph-evidence-current'
  response_version: string
  scope: GraphScope
  exam_scope: GraphExamScope
  coverage: GraphCoverage
  current_standard: CurrentGraphStandard
  stable_key: string
  display_name: string
  items: GraphEvidenceItem[]
  total: number
  page: number
  page_size: number
  total_pages: number
}

function isRate(value: unknown): value is number {
  return isFiniteNumber(value) && value >= 0 && value <= 1
}

function isStringMap(value: unknown): value is Record<string, string> {
  return isRecord(value) && Object.values(value).every((item) => typeof item === 'string')
}

function isStringArrayMap(value: unknown): value is Record<string, string[]> {
  return isRecord(value) && Object.values(value).every(isStringArray)
}

function isCountMap(value: unknown): value is Record<string, Record<string, number>> {
  return isRecord(value) && Object.values(value).every(
    (group) => isRecord(group) && Object.values(group).every((count) => isInteger(count)),
  )
}

function isStableKey(value: unknown): value is string {
  return typeof value === 'string' && /^(?:kp_[a-z0-9_]+|sk_[a-z0-9_]+|ki_[0-9a-f]{32})$/.test(value)
}

function isSha256(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{64}$/.test(value)
}

function isScope(value: unknown): value is GraphScope {
  return isRecord(value)
    && ['all', 'student', 'selected', 'class'].includes(String(value.mode))
    && isStringArray(value.student_ids)
    && (value.class_id === null || typeof value.class_id === 'string')
    && (value.class_ids === undefined || isStringArray(value.class_ids))
    && (value.score_rate_min === undefined || value.score_rate_min === null || isRate(value.score_rate_min))
    && (value.score_rate_max === undefined || value.score_rate_max === null || isRate(value.score_rate_max))
    && (value.include_student_ids === undefined || isStringArray(value.include_student_ids))
    && (value.exclude_student_ids === undefined || isStringArray(value.exclude_student_ids))
    && (value.use_historical_fallback === undefined || typeof value.use_historical_fallback === 'boolean')
    && (value.matched_student_count === undefined || isInteger(value.matched_student_count))
    && (value.scope_revision === undefined || typeof value.scope_revision === 'string')
    && (value.student_score_profiles === undefined || isRecord(value.student_score_profiles))
}

function isExamScope(value: unknown): value is GraphExamScope {
  return isRecord(value)
    && hasExactKeys(value, ['mode', 'session_ids', 'sessions', ...('curriculum_volume_id' in value ? ['curriculum_volume_id'] : [])])
    && (value.mode === 'current' || value.mode === 'manual' || value.mode === 'cross_exam' || value.mode === 'semester')
    && (value.mode !== 'semester' || typeof value.curriculum_volume_id === 'string')
    && Array.isArray(value.session_ids)
    && value.session_ids.every((id) => isInteger(id, 1))
    && Array.isArray(value.sessions)
    && value.sessions.every((session) => isRecord(session)
      && hasExactKeys(session, ['session_id', 'session_name'])
      && isInteger(session.session_id, 1)
      && typeof session.session_name === 'string')
}

function hasAlignedExamScope(scope: GraphExamScope): boolean {
  return scope.sessions.length === scope.session_ids.length
    && scope.sessions.every((session, index) => session.session_id === scope.session_ids[index])
}

function isCoverage(value: unknown): value is GraphCoverage {
  return isRecord(value)
    && hasExactKeys(value, ['covered_items', 'total_items', 'missing_items'])
    && isInteger(value.covered_items)
    && isInteger(value.total_items)
    && value.covered_items <= value.total_items
    && isStringMap(value.missing_items)
}

function isMastery(value: unknown): value is GraphMastery {
  if (!isRecord(value)
    || !['status', 'value', 'evidence_count', 'parameter_version', 'reason'].every(
      (key) => Object.prototype.hasOwnProperty.call(value, key),
    )
    || !['available', 'missing', 'unavailable'].includes(String(value.status))
    || !isInteger(value.evidence_count)
    || (value.contributing_student_count !== undefined && !isInteger(value.contributing_student_count))
    || (value.effective_weight !== undefined && (!isFiniteNumber(value.effective_weight) || value.effective_weight < 0))
    || (value.exam_evidence_count !== undefined && !isInteger(value.exam_evidence_count))
    || (value.training_evidence_count !== undefined && !isInteger(value.training_evidence_count))
    || (value.parameter_version !== null && !isRevision(value.parameter_version))
    || (value.reason !== null && typeof value.reason !== 'string')) return false
  if (value.status === 'available') {
    return isRate(value.value) && value.evidence_count > 0 && isRevision(value.parameter_version)
  }
  return value.value === null
}

function isEvidenceSummary(value: unknown): value is GraphEvidenceSummary {
  return isRecord(value)
    && hasExactKeys(value, ['student_count', 'item_count', 'deduction_count', 'tag_context', 'error_counts'])
    && isInteger(value.student_count)
    && isInteger(value.item_count)
    && isInteger(value.deduction_count)
    && isStringArrayMap(value.tag_context)
    && isCountMap(value.error_counts)
}

function isNode(value: unknown): value is GraphNode {
  return isRecord(value)
    && hasExactKeys(value, [
      'stable_key', 'display_name', 'definition', 'include_scope', 'exclude_scope',
      'curriculum_anchors', 'observable_evidence', 'rationale', 'evidence_source_ids',
      'mastery', 'evidence', 'missing_reasons',
    ])
    && isStableKey(value.stable_key)
    && typeof value.display_name === 'string' && value.display_name.trim().length > 0
    && typeof value.definition === 'string'
    && typeof value.include_scope === 'string'
    && typeof value.exclude_scope === 'string'
    && isStringArray(value.curriculum_anchors)
    && typeof value.observable_evidence === 'string'
    && typeof value.rationale === 'string'
    && isStringArray(value.evidence_source_ids)
    && isMastery(value.mastery)
    && isEvidenceSummary(value.evidence)
    && isStringArray(value.missing_reasons)
}

function isRelationType(value: unknown): value is GraphRelationType {
  return value === 'parent' || value === 'prerequisite' || value === 'related'
}

function isEdge(value: unknown): value is GraphEdge {
  return isRecord(value)
    && hasExactKeys(value, [
      'relation_key', 'source_key', 'target_key', 'relation_type', 'rationale',
      'basis_kind', 'strength', 'evidence_source_ids', 'source_locator',
    ])
    && isSha256(value.relation_key)
    && isStableKey(value.source_key)
    && isStableKey(value.target_key)
    && value.source_key !== value.target_key
    && isRelationType(value.relation_type)
    && typeof value.rationale === 'string'
    && ['mathematical_logic', 'curriculum_structure', 'multi_textbook_sequence', 'teacher_judgment', 'empirical_evidence'].includes(String(value.basis_kind))
    && ['required', 'recommended', 'contextual'].includes(String(value.strength))
    && isStringArray(value.evidence_source_ids)
    && typeof value.source_locator === 'string'
}

function isCurrentStandard(value: unknown): value is CurrentGraphStandard {
  return isRecord(value)
    && hasExactKeys(value, ['release_id', 'content_hash', 'taxonomy_revision'])
    && typeof value.release_id === 'string' && value.release_id.trim().length > 0
    && isSha256(value.content_hash)
    && isInteger(value.taxonomy_revision, 1)
}

function isCounts(value: unknown): value is Record<string, number> {
  return isRecord(value) && Object.values(value).every((count) => isInteger(count))
}

function isOrderedSubset<T>(actual: T[], requested: T[]): boolean {
  let position = 0
  for (const value of actual) {
    position = requested.indexOf(value, position)
    if (position < 0) return false
    position += 1
  }
  return true
}

function matchesQuery(scope: GraphScope, examScope: GraphExamScope, query: GraphQueryInput): boolean {
  if (scope.mode !== query.scope.mode || examScope.mode !== query.exam_scope.mode) return false
  if (query.scope.mode === 'class') {
    const expectedClasses = [...new Set([
      ...(query.scope.class_ids ?? []),
      ...(query.scope.class_id ? [query.scope.class_id] : []),
    ])].sort()
    const actualClasses = [...(scope.class_ids ?? (scope.class_id ? [scope.class_id] : []))].sort()
    if (JSON.stringify(actualClasses) !== JSON.stringify(expectedClasses)) return false
  } else if (
    (query.scope.mode === 'student' || query.scope.mode === 'selected')
    && !isOrderedSubset(
      scope.student_ids,
      [...(query.scope.student_ids ?? []), ...(query.scope.include_student_ids ?? [])],
    )
  ) return false
  if (query.exam_scope.mode === 'semester') return examScope.curriculum_volume_id === query.exam_scope.curriculum_volume_id
  return query.exam_scope.mode === 'cross_exam'
    || isOrderedSubset(examScope.session_ids, query.exam_scope.session_ids)
}

export function decodeGraphResponse(value: unknown, expected?: GraphQueryInput): GraphResponse {
  if (!isRecord(value)
    || !hasExactKeys(value, [
      'response_schema_version', 'response_version', 'scope', 'exam_scope', 'coverage',
      'current_standard', 'nodes', 'edges', 'missing', 'warnings', 'counts',
    ])
    || value.response_schema_version !== 'knowledge-graph-current'
    || !isRevision(value.response_version)
    || !isScope(value.scope)
    || !isExamScope(value.exam_scope)
    || !isCoverage(value.coverage)
    || !isCurrentStandard(value.current_standard)
    || !Array.isArray(value.nodes) || !value.nodes.every(isNode)
    || !Array.isArray(value.edges) || !value.edges.every(isEdge)
    || !Array.isArray(value.missing) || !value.missing.every(isRecord)
    || !isStringArray(value.warnings)
    || !isCounts(value.counts)) throw new Error('Invalid knowledge graph response')
  const response = value as unknown as GraphResponse
  const nodeKeys = new Set(response.nodes.map((node) => node.stable_key))
  if (nodeKeys.size !== response.nodes.length
    || !hasAlignedExamScope(response.exam_scope)
    || response.edges.some((edge) => !nodeKeys.has(edge.source_key) || !nodeKeys.has(edge.target_key))
    || response.counts.node_count !== response.nodes.length
    || response.counts.edge_count !== response.edges.length
    || (expected && !matchesQuery(response.scope, response.exam_scope, expected))) {
    throw new Error('Invalid knowledge graph response')
  }
  return response
}

function isEvidenceItem(value: unknown): value is GraphEvidenceItem {
  return isRecord(value)
    && isInteger(value.student_id, 1)
    && typeof value.student_code === 'string'
    && typeof value.student_name === 'string'
    && typeof value.class_id === 'string'
    && isStableKey(value.stable_key)
    && typeof value.knowledge_key === 'string'
    && typeof value.knowledge_label === 'string'
    && isInteger(value.session_id, 1)
    && typeof value.session_name === 'string'
    && typeof value.question_id === 'string'
    && isInteger(value.bank_question_id, 1)
    && isFiniteNumber(value.score_awarded)
    && isFiniteNumber(value.full_score)
    && (value.score_rate === null || isRate(value.score_rate))
    && (value.source_kind === undefined
      || value.source_kind === 'current_exam'
      || value.source_kind === 'historical_exam')
    && (value.detail_id === undefined || value.detail_id === null || isInteger(value.detail_id, 1))
    && (value.deduction_reason === undefined || typeof value.deduction_reason === 'string')
    && (value.exam_score == null || isFiniteNumber(value.exam_score))
    && (value.exam_full_score == null || isFiniteNumber(value.exam_full_score))
    && (value.recorded_answer === undefined || typeof value.recorded_answer === 'string')
    && (value.loss_points === undefined || (Array.isArray(value.loss_points) && value.loss_points.every(
      point => isRecord(point) && typeof point.goal === 'string' && typeof point.reason === 'string' && typeof point.carried === 'boolean')))
    && (value.evidence_url === undefined || value.evidence_url === null
      || (typeof value.evidence_url === 'string' && value.evidence_url.startsWith('/api/')))
    && isStringArrayMap(value.tag_context)
    && isStringArray(value.actionable_reasons)
    && isCountMap(value.error_counts)
}

export function decodeGraphEvidenceResponse(
  value: unknown,
  expected: { query: GraphQueryInput; stableKey: string; page: number },
): GraphEvidenceResponse {
  if (!isRecord(value)
    || !hasExactKeys(value, [
      'response_schema_version', 'response_version', 'scope', 'exam_scope', 'coverage',
      'current_standard', 'stable_key', 'display_name', 'items', 'total', 'page',
      'page_size', 'total_pages',
    ])
    || value.response_schema_version !== 'knowledge-graph-evidence-current'
    || !isRevision(value.response_version)
    || !isScope(value.scope)
    || !isExamScope(value.exam_scope)
    || !isCoverage(value.coverage)
    || !isCurrentStandard(value.current_standard)
    || !isStableKey(value.stable_key)
    || typeof value.display_name !== 'string'
    || !Array.isArray(value.items) || !value.items.every(isEvidenceItem)
    || !isInteger(value.total)
    || !isInteger(value.page, 1)
    || !isInteger(value.page_size, 1)
    || !isInteger(value.total_pages, 1)) throw new Error('Invalid knowledge graph evidence')
  const response = value as unknown as GraphEvidenceResponse
  if (response.stable_key !== expected.stableKey
    || response.page !== expected.page
    || response.page > response.total_pages
    || !hasAlignedExamScope(response.exam_scope)
    || response.total_pages !== Math.max(1, Math.ceil(response.total / response.page_size))
    || response.items.some((item) => item.stable_key !== response.stable_key)
    || !matchesQuery(response.scope, response.exam_scope, expected.query)) {
    throw new Error('Invalid knowledge graph evidence')
  }
  return response
}

function normalizeStableKeys(values: string[]): string[] {
  const result: string[] = []
  for (const raw of values) {
    const value = raw.trim().toLocaleLowerCase('en-US')
    if (!isStableKey(value)) throw new Error('Invalid stable key')
    if (!result.includes(value)) result.push(value)
  }
  return result
}

export function fetchGraph(
  query: GraphQueryInput,
  signal?: AbortSignal,
  knowledgeKeys: string[] = [],
  prerequisiteDepth = 1,
): Promise<GraphResponse> {
  const normalized = normalizeGraphQuery(query)
  const keys = normalizeStableKeys(knowledgeKeys)
  if (!Number.isSafeInteger(prerequisiteDepth) || prerequisiteDepth < 0 || prerequisiteDepth > 5) {
    throw new Error('Invalid prerequisite depth')
  }
  return apiClient.request('/api/graph/query', {
    method: 'POST', readOnly: true,
    body: { ...normalized, knowledge_keys: keys, prerequisite_depth: prerequisiteDepth },
    decode: (value) => decodeGraphResponse(value, normalized),
    signal,
  })
}

export function fetchGraphEvidence(
  query: GraphQueryInput,
  stableKey: string,
  signal?: AbortSignal,
  page = 1,
  onRefreshing?: (refreshing: boolean) => void,
  examRecord?: { session_id: number; question_id: string },
): Promise<GraphEvidenceResponse> {
  const normalized = normalizeGraphQuery(query)
  const [key] = normalizeStableKeys([stableKey])
  const normalizedPage = Number.isSafeInteger(page) && page > 0 ? page : 1
  return apiClient.request('/api/graph/evidence', {
    method: 'POST', readOnly: true,
    body: { ...normalized, stable_key: key, page: normalizedPage, page_size: 20, exam_record: examRecord },
    decode: (value) => decodeGraphEvidenceResponse(value, {
      query: normalized,
      stableKey: key!,
      page: normalizedPage,
    }),
    signal,
    onResponseHeaders: refreshHeaderHandler(onRefreshing),
  })
}
