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

export interface MechanismCross {
  axis: 'step' | 'type' | 'point' | 'knowledge'
  label: string
  mechanism: string
  student_count: number
  questions: CauseThemeManifestation['questions']
}

export interface CauseOverview {
  session: { id: number; name: string }
  class_name: string | null
  class_names: string[]
  earlier_sessions: { id: number; name: string }[]
  themes_state: { unmapped_patterns: number; total_patterns: number }
  crosses?: MechanismCross[]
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

function decodeCross(v: unknown): v is MechanismCross {
  return isRecord(v) && isString(v.axis) && ['type', 'step', 'point', 'knowledge'].includes(v.axis)
    && isString(v.label) && isString(v.mechanism) && isNonnegInt(v.student_count)
    && Array.isArray(v.questions) && v.questions.every(q => isRecord(q) && isString(q.question_id)
      && isNonnegInt(q.count) && Array.isArray(q.student_ids) && q.student_ids.every(isNonnegInt)
      && Array.isArray(q.examples) && q.examples.every(e => isRecord(e)
        && isString(e.description) && Array.isArray(e.student_ids) && e.student_ids.every(isNonnegInt)))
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
  if (v.crosses !== undefined && !(Array.isArray(v.crosses) && v.crosses.every(decodeCross))) {
    throw new Error('无法读取失误机制和题目对应关系')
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

export interface PortraitDimension {
  comparison?: {
    count: number; exams: number; own: number | null; expected: number | null; gap: number | null
    status: 'strong' | 'weak' | 'mixed' | 'limited'
  }
  dimension: string
  mechanisms: string[]
  score: number | null
  class_score: number | null
  delta: number | null
  sufficient: boolean
  class_sufficient: boolean
  opportunity_count: number
  error_count: number
  error_share: number
}

interface PortraitSession { session_id: number; session_name: string }
export interface PracticeEvent extends PortraitSession {
  question_id: string
  lost: boolean
  causes: string[]
}
export interface PortraitPractice {
  key: string
  name: string
  status: 'priority' | 'retest' | 'improved'
  losses: number
  exam_count: number
  cause: string
  cause_count: number
  events: PracticeEvent[]
}
function isPractice(v: unknown): v is PortraitPractice {
  return isRecord(v) && isString(v.key) && isString(v.name)
    && (v.status === 'priority' || v.status === 'retest' || v.status === 'improved')
    && isNonnegInt(v.losses) && isNonnegInt(v.exam_count) && isString(v.cause) && isNonnegInt(v.cause_count)
    && Array.isArray(v.events) && v.events.some(e => e?.lost) && v.events.every(e => isRecord(e)
      && isNonnegInt(e.session_id) && isString(e.session_name) && isString(e.question_id)
      && typeof e.lost === 'boolean' && Array.isArray(e.causes) && e.causes.every(isString))
}
function isComparison(v: unknown) {
  return isRecord(v) && isNonnegInt(v.count) && isNonnegInt(v.exams)
    && (v.own === null || percent(v.own)) && (v.expected === null || percent(v.expected))
    && (v.gap === null || (typeof v.gap === 'number' && Math.abs(v.gap) <= 100))
    && (v.status === 'strong' || v.status === 'weak' || v.status === 'limited' || v.status === 'mixed')
}
function isPortraitSession(v: unknown): v is PortraitSession {
  return isRecord(v) && isNonnegInt(v.session_id) && isString(v.session_name)
}
function percent(v: unknown): v is number {
  return typeof v === 'number' && v >= 0 && v <= 100
}
function isDimension(d: unknown): d is PortraitDimension {
  return isRecord(d) && isString(d.dimension) && Array.isArray(d.mechanisms) && d.mechanisms.every(isString)
    && (d.comparison === undefined || isComparison(d.comparison))
    && isNonnegInt(d.opportunity_count) && isNonnegInt(d.error_count)
    && (d.delta === null || (typeof d.delta === 'number' && Math.abs(d.delta) <= 100))
    && percent(d.error_share) && d.sufficient === (d.opportunity_count >= 3)
    && (percent(d.score) || (!d.sufficient && d.score === null))
    && typeof d.class_sufficient === 'boolean'
    && (percent(d.class_score) || (!d.class_sufficient && d.class_score === null))
}

export interface RelatedLoss extends PortraitSession {
  question_id: string
  kind: 'objective' | 'blank'
  score: number
  max_score: number
  dimensions: string[]
}

export interface PortraitView {
  practice?: PortraitPractice[]
  session_count: number
  summary: string
  scale_start: 0 | 20 | 50
  focus_index: number
  related_losses: RelatedLoss[]
  dimensions: PortraitDimension[]
  honest_states: { blank_count: number; unknown_count: number; unlabeled_sessions: PortraitSession[] }
  objective_summary?: { score_rate: number; class_score_rate: number }
}

export interface MechanismProfile extends PortraitView {
  student_id: number
  sessions: PortraitSession[]
  session_views: Record<string, PortraitView>
  spectrum: { dimension: string; count: number; percent: number }[]
  timelines: { mechanism: string; events: {
    session_id: number; session_name: string; question_id: string; class_count: number; previous: boolean
    details: { step_id: string | null; text: string }[]
  }[] }[]
}

function isPortraitView(v: unknown): v is PortraitView {
  if (!isRecord(v) || !isString(v.summary) || !isNonnegInt(v.session_count)
    || (v.practice !== undefined && (!Array.isArray(v.practice) || !v.practice.every(isPractice)))
    || !isNonnegInt(v.focus_index) || v.focus_index >= 6
    || (v.scale_start !== 0 && v.scale_start !== 20 && v.scale_start !== 50)
    || !Array.isArray(v.dimensions) || v.dimensions.length !== 6 || !v.dimensions.every(isDimension)
    || !isRecord(v.honest_states) || !isNonnegInt(v.honest_states.blank_count)
    || !isNonnegInt(v.honest_states.unknown_count) || !Array.isArray(v.honest_states.unlabeled_sessions)
    || !v.honest_states.unlabeled_sessions.every(isPortraitSession)
    || (v.objective_summary !== undefined && (!isRecord(v.objective_summary)
      || !percent(v.objective_summary.score_rate) || !percent(v.objective_summary.class_score_rate)))) return false
  return Array.isArray(v.related_losses) && v.related_losses.every(r => isRecord(r)
    && isNonnegInt(r.session_id) && isString(r.session_name) && isString(r.question_id)
    && (r.kind === 'blank' || r.kind === 'objective') && typeof r.score === 'number'
    && typeof r.max_score === 'number' && Array.isArray(r.dimensions) && r.dimensions.every(isString))
}

export function getMechanismProfile(studentId: number, ids: number[], signal: AbortSignal, inspector = false): Promise<MechanismProfile> {
  const params = new URLSearchParams()
  if (inspector) params.set('inspector', 'true')
  for (const id of ids) params.append('session_ids', String(id))
  return apiClient.request('/api/students/' + studentId + '/mechanisms?' + params, {
    signal,
    decode(v) {
      if (!isRecord(v) || v.student_id !== studentId || !Array.isArray(v.spectrum)
        || !isPortraitView(v) || !isRecord(v.session_views) || !Object.values(v.session_views).every(isPortraitView)
        || !Array.isArray(v.sessions) || !v.sessions.every(isPortraitSession)
        || !v.spectrum.every(d => isRecord(d) && isString(d.dimension) && isNonnegInt(d.count)
          && typeof d.percent === 'number' && d.percent >= 0 && d.percent <= 100)
        || !Array.isArray(v.timelines) || !v.timelines.every(t => isRecord(t) && isString(t.mechanism)
          && Array.isArray(t.events) && t.events.every(e => isRecord(e) && isNonnegInt(e.session_id)
            && isString(e.session_name) && isString(e.question_id) && isNonnegInt(e.class_count)
            && typeof e.previous === 'boolean' && Array.isArray(e.details)
            && e.details.every(r => isRecord(r) && isString(r.text) && (r.step_id === null || isString(r.step_id)))))) {
        throw new Error('无法读取数学学习肖像')
      }
      return v as unknown as MechanismProfile
    },
  })
}
