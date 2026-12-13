import { apiClient } from './client'

/** 错因分析页数据（GET /sessions/{id}/class-analysis/cause-overview）的严格解码。 */

export interface CauseThemeQuestionCount {
  question_id: string
  count: number
}

export interface CauseThemeManifestation {
  reason: string
  original_reasons?: string[]
  student_count: number
  questions: (CauseThemeQuestionCount & {
    student_ids?: number[]
    examples?: { description: string; student_ids: number[] }[]
  })[]
  /** ai=模型归类 teacher=教师调整 fallback=跳过兜底 unmapped=未归类按原名。 */
  source: string
}

export interface CauseThemeStudent {
  student_id: number
  student_name: string
  class_name: string
  question_ids: string[]
  earlier: { session_id: number; session_name: string; question_ids: string[] }[]
}

export interface CauseTheme {
  key: string
  theme: string
  category: string
  student_count: number
  /** 反复人数＝本场 ≥2 题 ∪ 以前考试也错过。 */
  repeat_count: number
  within_count: number
  earlier_count: number
  earlier_only_count: number
  questions: CauseThemeQuestionCount[]
  manifestations: CauseThemeManifestation[]
  students: CauseThemeStudent[]
}

export interface CauseOverviewCategory {
  category: string
  student_count: number
  themes: CauseTheme[]
}

interface QualityCounts {
  groups: number
  generic_groups: number
  weak_detail_groups: number
  flagged_groups: number
}

interface CauseQuality extends QualityCounts {
  graded_summaries: number
  generic_summaries: number
  standard_groups: number
  reserve_groups: number
  previous: (QualityCounts & { session_id: number }) | null
  questions: {
    question_id: string
    generic_groups: number
    weak_detail_groups: number
    possible_reserve_groups: number
  }[]
}

export interface CauseOverview {
  session: { id: number; name: string }
  class_name: string | null
  class_names: string[]
  earlier_sessions: { id: number; name: string }[]
  themes_state: { unmapped_patterns: number; total_patterns: number }
  quality?: CauseQuality
  students_with_errors: number
  categories: CauseOverviewCategory[]
  highlights: { most_common: string | null; most_repeated: string | null; cross_exam: string | null }
  repeat_students: {
    student_id: number
    student_name: string
    class_name: string
    within_count: number
    cross_count: number
    themes: {
      key: string
      theme: string
      category: string
      question_ids: string[]
      earlier: { session_id: number; session_name: string; question_ids: string[] }[]
    }[]
  }[]
}

type UnknownRecord = Record<string, unknown>

const isRecord = (v: unknown): v is UnknownRecord => typeof v === 'object' && v !== null
const isString = (v: unknown): v is string => typeof v === 'string'
const isNonnegInt = (v: unknown): v is number =>
  typeof v === 'number' && Number.isInteger(v) && v >= 0

function decodeQidCount(v: unknown): v is CauseThemeQuestionCount {
  return isRecord(v) && isString(v.question_id) && isNonnegInt(v.count)
}

function decodeEarlier(v: unknown): v is CauseThemeStudent['earlier'][number] {
  return isRecord(v) && isNonnegInt(v.session_id) && isString(v.session_name)
    && Array.isArray(v.question_ids) && v.question_ids.every(isString)
}

function decodeStudent(v: unknown): v is CauseThemeStudent {
  return isRecord(v) && isNonnegInt(v.student_id) && isString(v.student_name)
    && isString(v.class_name)
    && Array.isArray(v.question_ids) && v.question_ids.every(isString)
    && Array.isArray(v.earlier) && v.earlier.every(decodeEarlier)
}

function decodeTheme(v: unknown): v is CauseTheme {
  return isRecord(v) && isString(v.key) && isString(v.theme) && isString(v.category)
    && isNonnegInt(v.student_count) && isNonnegInt(v.repeat_count)
    && isNonnegInt(v.within_count) && isNonnegInt(v.earlier_count)
    && isNonnegInt(v.earlier_only_count)
    && Array.isArray(v.questions) && v.questions.every(decodeQidCount)
    && Array.isArray(v.manifestations) && v.manifestations.every((m) => (
      isRecord(m) && isString(m.reason) && isNonnegInt(m.student_count)
      && (m.original_reasons === undefined || (Array.isArray(m.original_reasons) && m.original_reasons.every(isString)))
      && Array.isArray(m.questions) && m.questions.every(q => decodeQidCount(q)
        && (!('examples' in q) || (Array.isArray(q.examples) && q.examples.every(e =>
          isRecord(e) && isString(e.description) && Array.isArray(e.student_ids) && e.student_ids.every(isNonnegInt))))
        && (!('student_ids' in q) || (Array.isArray(q.student_ids) && q.student_ids.every(isNonnegInt))))
      && isString(m.source)
    ))
    && Array.isArray(v.students) && v.students.every(decodeStudent)
}

function decodeQualityCounts(v: unknown): boolean {
  return isRecord(v) && isNonnegInt(v.groups) && isNonnegInt(v.flagged_groups)
    && isNonnegInt(v.generic_groups) && isNonnegInt(v.weak_detail_groups)
    && v.flagged_groups <= v.groups && v.generic_groups <= v.flagged_groups
    && v.weak_detail_groups <= v.flagged_groups
}

function decodeQuality(v: unknown): boolean {
  return isRecord(v) && decodeQualityCounts(v)
    && isNonnegInt(v.graded_summaries) && isNonnegInt(v.generic_summaries)
    && v.generic_summaries <= v.graded_summaries
    && isNonnegInt(v.standard_groups) && isNonnegInt(v.reserve_groups)
    && (v.previous === null || (isRecord(v.previous) && isNonnegInt(v.previous.session_id)
      && decodeQualityCounts(v.previous)))
    && Array.isArray(v.questions) && v.questions.every((q) => (
      isRecord(q) && isString(q.question_id) && isNonnegInt(q.generic_groups)
      && isNonnegInt(q.weak_detail_groups) && isNonnegInt(q.possible_reserve_groups)))
}

function decodeOverview(v: unknown): CauseOverview {
  if (!isRecord(v)
    || !isRecord(v.session) || !isNonnegInt(v.session.id) || !isString(v.session.name)
    || !(v.class_name === null || isString(v.class_name))
    || !Array.isArray(v.class_names) || !v.class_names.every(isString)
    || !Array.isArray(v.earlier_sessions) || !v.earlier_sessions.every((e) => (
      isRecord(e) && isNonnegInt(e.id) && isString(e.name)))
    || !isRecord(v.themes_state)
    || !isNonnegInt(v.themes_state.unmapped_patterns)
    || !isNonnegInt(v.themes_state.total_patterns)
    || !isNonnegInt(v.students_with_errors)
    || !Array.isArray(v.categories) || !v.categories.every((c) => (
      isRecord(c) && isString(c.category) && isNonnegInt(c.student_count)
      && Array.isArray(c.themes) && c.themes.every(decodeTheme)))
    || !isRecord(v.highlights)
    || !Array.isArray(v.repeat_students) || !v.repeat_students.every((s) => (
      isRecord(s) && isNonnegInt(s.student_id) && isString(s.student_name)
      && isString(s.class_name) && isNonnegInt(s.within_count)
      && isNonnegInt(s.cross_count)
      && Array.isArray(s.themes) && s.themes.every((t) => (
        isRecord(t) && isString(t.key) && isString(t.theme) && isString(t.category)
        && Array.isArray(t.question_ids) && t.question_ids.every(isString)
        && Array.isArray(t.earlier) && t.earlier.every(decodeEarlier)))))) {
    throw new Error('Invalid cause overview response')
  }
  // 质量提示独立校验，旧场次缺少统计或统计异常时仍可查看原有错因。
  if ('quality' in v && !decodeQuality(v.quality)) {
    const original = { ...v }
    delete original.quality
    return original as unknown as CauseOverview
  }
  return v as unknown as CauseOverview
}

export function getCauseOverview(
  sessionId: number, className: string | null, signal?: AbortSignal,
): Promise<CauseOverview> {
  const params = new URLSearchParams()
  if (className) params.set('class_name', className)
  const suffix = params.toString() ? `?${params}` : ''
  return apiClient.request(
    `/api/sessions/${sessionId}/class-analysis/cause-overview${suffix}`,
    { decode: decodeOverview, signal })
}

export function setCauseTheme(
  sessionId: number, reason: string, theme: string,
): Promise<{ ok: boolean }> {
  return apiClient.request(`/api/sessions/${sessionId}/class-analysis/themes`, {
    method: 'PUT',
    body: { reason, theme },
    decode: (payload) => {
      if (!isRecord(payload) || payload.ok !== true) throw new Error('Invalid cause theme response')
      return { ok: true }
    },
  })
}
