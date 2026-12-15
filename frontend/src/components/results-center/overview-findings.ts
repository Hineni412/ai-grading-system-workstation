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
    const current = student?.items.find(q => q.question_id === item.question_id)
    if (!student || item.question_id !== rubric.question_id || item.score_awarded === null
      || !current || resolvedItemScore(current) !== item.score_awarded || current.max_score !== item.max_score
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
      || Math.abs(ordered.reduce((sum, s) => sum + s.score_awarded, 0) - item.score_awarded) > 1e-6) continue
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
