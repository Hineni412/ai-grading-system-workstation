import { apiClient } from './client'
import { hasExactKeys, isNonnegativeInteger, isNullableString, isPositiveInteger, isRecord, isStringArray } from './validation'
import type {
  CurriculumSectionKind, CurriculumSourceRef, CurriculumKnowledgePoint, CurriculumVolumeStatistics, CurriculumCatalogStatistics,
  CurriculumSection, CurriculumChapter, CurriculumVolume, CurriculumCatalog,
} from './question-bank'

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

export function getCurriculum(
  signal?: AbortSignal,
  includeKnowledgePoints = true,
): Promise<CurriculumCatalog> {
  const query = includeKnowledgePoints ? '' : '?include_knowledge_points=false'
  return apiClient.request(`/api/question-bank/curriculum${query}`, {
    decode: decodeCurriculumCatalog,
    signal,
  })
}
