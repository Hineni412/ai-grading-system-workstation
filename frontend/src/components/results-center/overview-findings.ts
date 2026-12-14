import type { CauseOverview, CauseTheme, CauseThemeStudent } from '../../api/cause-overview'
import type { ClassAnalysisQuestion } from '../../api/class-analysis'
import type { ResultsCenterItem, ResultsCenterStudent } from '../../api/results-center'
import { resolveReviewItem, type ReviewItemLike, type ReviewRubricSection } from '../../api/review'
import { isRecord } from '../../api/validation'
import { classRanksOf, isCompleteStudent, resolvedItemScore, type ScoreStructure } from './results-overview'

export interface FindingsQuestion {
  questionId: string
  combinedGroup: boolean
  primaryType: string | null
  questionType: string | null
  wrongChoiceOptions?: ClassAnalysisQuestion['wrong_choice_options']
  rate: number | null
  structure: ScoreStructure
}

export interface AnswerSample {
  student: ResultsCenterStudent
  item: ResultsCenterItem
}

export function firstLossSteps(rubric: ReviewRubricSection, items: ReviewItemLike[], students: ResultsCenterStudent[]) {
  const points = rubric.points
  const steps = points.map(point => ({ point, members: [] as ResultsCenterStudent[] }))
  const byId = new Map(students.map(student => [student.student_id, student]))
  for (const raw of items) {
    const item = resolveReviewItem(raw)
    const student = byId.get(item.student_id)
    if (!student || item.question_id !== rubric.question_id || item.score_awarded === null
      || item.score_awarded <= 0 || item.score_awarded >= item.max_score
      || item.score_status === 'ungraded' || item.score_status === 'failed') continue
    const saved = item.metadata.teacher_review
    const teacher = item.teacher_locked && isRecord(saved) && saved.revision === item.revision
      && Array.isArray(saved.steps) && saved.steps.length > 0
    if (!teacher && (item.metadata.answer_is_blank_or_no_valid_work
      || item.metadata.step_assessments_error || item.metadata.score_contract_error
      || (item.teacher_locked && item.metadata.ai_score_awarded !== item.score_awarded))) continue
    const records = teacher ? saved.steps : item.metadata.step_assessments
    if (!Array.isArray(records) || records.length !== points.length) continue
    const ordered = points.map(p => {
      const matches = records.filter(s => isRecord(s) && s.step_id === p.step_id && (!s.part_id || s.part_id === p.part_id))
      return matches.length === 1 ? matches[0] : undefined
    })
    if (ordered.some((s, i) => !s || typeof s.score_awarded !== 'number'
      || s.score_awarded < 0 || s.score_awarded > points[i]!.score)
      || ordered.reduce((sum, s) => sum + s.score_awarded, 0) !== item.score_awarded) continue
    for (const [index, s] of ordered.entries()) {
      if (!teacher && !['full', 'equivalent', 'partial', 'none'].includes(s.achievement)) break
      if (s.score_awarded < points[index]!.score) {
        if (!s.carried_error_from) steps[index]!.members.push(student)
        break
      }
    }
  }
  return steps
}

function studentsWithQuestionLoss(qid: string, students: ResultsCenterStudent[]) {
  const scored = new Map<number, ResultsCenterStudent>()
  for (const student of students) {
    const item = student.items.find(entry => entry.question_id === qid)
    const score = resolvedItemScore(item)
    if (item && score !== null && score < item.max_score) scored.set(student.student_id, student)
  }
  return scored
}

export function wrongChoiceRosters(row: FindingsQuestion, students: ResultsCenterStudent[]) {
  if (!row.wrongChoiceOptions?.length) return []
  const scored = studentsWithQuestionLoss(row.questionId, students)
  const entries = row.wrongChoiceOptions.map(({ option, student_ids }) => ({
    key: option,
    reason: `错选 ${option}`,
    members: student_ids.flatMap(id => scored.get(id) ?? []),
  }))
  return entries.some(entry => entry.members.length) ? entries : []
}

export function questionCauses(themes: CauseTheme[], qid: string, students: ResultsCenterStudent[]) {
  const scored = studentsWithQuestionLoss(qid, students)
  return themes.flatMap(theme => theme.manifestations.flatMap(m => {
    const q = m.questions.find(entry => entry.question_id === qid)
    if (!q) return []
    // 兼容旧服务：同主题在本题只有这一种表现时，主题成员即为表现成员。
    const ids = q.student_ids ?? (theme.questions.find(t => t.question_id === qid)?.count === q.count
      ? theme.students.filter(s => s.question_ids.includes(qid)).map(s => s.student_id) : [])
    const members = [...new Set(ids)].flatMap(id => {
      const student = scored.get(id)
      return student ? [student] : []
    })
    if (!members.length) return []
    // 固定机制下的 reason 是题号和评分步骤，同一步骤可以发生不同的失误。
    const reason = m.source === 'fixed' ? `${theme.theme} · ${m.reason}` : m.reason
    return [{ key: `${theme.key}:${m.reason}`, reason, members }]
  })).sort((a, b) => b.members.length - a.members.length).slice(0, 3)
}

export function repeatedThemes(overview: CauseOverview | null, ids: Set<number>) {
  const themes = overview?.categories.flatMap(category => category.themes) ?? []
  function group(key: 'within' | 'earlier', label: string, matches: (s: CauseThemeStudent) => boolean) {
    const ranked = themes.map(theme => ({
      theme, members: theme.students.filter(s => ids.has(s.student_id) && matches(s)),
    })).filter(entry => entry.members.length)
      .sort((a, b) => b.members.length - a.members.length)
    const entries = ranked.slice(0, 3).map(({ theme, members }) => {
      const questionCounts = new Map<string, number>()
      for (const student of members) {
        for (const qid of new Set(student.question_ids)) questionCounts.set(qid, (questionCounts.get(qid) ?? 0) + 1)
      }
      const questions = [...questionCounts].sort((a, b) => b[1] - a[1]).map(([qid]) => qid)
      const examples = questions.slice(0, 2).join('、')
      const questionLabel = questions.length > 2 ? `${examples} 等 ${questions.length} 项` : examples
      const sessions = new Map(members.flatMap(s => s.earlier.map(exam => [exam.session_id, exam.session_name] as const)))
      const history = sessions.size === 1 ? [...sessions.values()][0] : `${sessions.size} 场以往考试`
      return { theme, members, questionLabel, history: key === 'earlier' ? history : '' }
    })
    return { key, label, entries, total: ranked.length }
  }
  return [group('within', '本场跨题反复', s => s.question_ids.length >= 2),
    group('earlier', '跨场反复', s => s.earlier.length > 0)].filter(g => g.total)
}

export function standoutAnswers(students: ResultsCenterStudent[], questions: FindingsQuestion[], frequent: FindingsQuestion[]) {
  const classes = new Map<string, ResultsCenterStudent[]>()
  const allowed = new Set(questions.map(q => q.questionId))
  const priority = new Set(frequent.map(q => q.questionId))
  for (const s of students.filter(isCompleteStudent)) {
    const key = s.class_name ?? ''
    if (!classes.has(key)) classes.set(key, [])
    classes.get(key)!.push(s)
  }
  const byQuestion = new Map<string, AnswerSample & { reason: string; priority: number }>()
  for (const peers of classes.values()) {
    const ranks = classRanksOf(peers)
    const stats = new Map<string, { full: number; scored: number }>()
    for (const s of peers) for (const item of s.items) {
      const score = resolvedItemScore(item)
      if (score === null || item.max_score <= 0 || !allowed.has(item.question_id)) continue
      const counts = stats.get(item.question_id) ?? { full: 0, scored: 0 }
      counts.scored++
      if (score >= item.max_score) counts.full++
      stats.set(item.question_id, counts)
    }
    for (const student of peers) for (const item of student.items) {
      const score = resolvedItemScore(item)
      const counts = stats.get(item.question_id)
      if (score === null || !counts || item.max_score <= 0) continue
      const alternative = item.alternative_solution_detected && score >= item.max_score / 2
      const rank = ranks.get(student.student_id)
      const rare = score >= item.max_score && rank && rank.rank > rank.size / 2 && counts.full / counts.scored <= .3
      if (!alternative && !rare) continue
      const weight = Number(priority.has(item.question_id)) * 2 + Number(Boolean(alternative))
      const previous = byQuestion.get(item.question_id)
      if (previous && previous.priority >= weight) continue
      byQuestion.set(item.question_id, { student, item, priority: weight, reason: alternative
        ? '批改标记了参考答案以外的解法'
        : `本次总分在班内后半区，同班 ${counts.scored} 名已出完整成绩的学生中仅 ${counts.full} 人本题满分` })
    }
  }
  return [...byQuestion.values()].sort((a, b) => b.priority - a.priority).slice(0, 3)
}
