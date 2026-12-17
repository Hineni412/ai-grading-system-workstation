import type { ClassAnalysisQuestion, ClassAnalysisRecord, ClassAnswerDistributionGroup, ClassCause } from '../../api/class-analysis'
import { isAnswerState } from './mechanisms'

export function causeKey(cause: ClassCause): string {
  return JSON.stringify([cause.kind ?? 'legacy', cause.reason, cause.step_id ?? null, cause.step_ids ?? []])
}

export function studentsForCause(question: ClassAnalysisQuestion, cause: ClassCause) {
  const remaining = new Set(cause.evidence?.flatMap(evidence => evidence.student_ids))
  return question.records.filter((record): record is ClassAnalysisRecord & { student_id: number } => (
    record.student_id !== undefined && remaining.delete(record.student_id)
  ))
}

export function causeSnippet(cause: ClassCause) {
  return cause.evidence?.find(item => item.student_answer?.trim())?.student_answer?.trim()
}

function recognizedAnswer(answer: string) {
  return answer && answer !== '未能识别'
}

export function answerCause(group: ClassAnswerDistributionGroup): ClassCause {
  // 同组可含多种写法，不能把代表写法当成每名学生的原文。
  return {
    reason: (group.matches_answer ? '失分作答 · ' : '错答 · ') + group.answer,
    count: group.student_ids.length,
    evidence: [{ text: '', student_ids: group.student_ids }],
  }
}

export function leadingIssue(question: ClassAnalysisQuestion): ClassCause | undefined {
  const group = question.answer_distribution?.groups.find(item => !item.blank && !item.matches_answer && recognizedAnswer(item.answer))
  if (group) return answerCause(group)
  const summary = question.answer_overview
  if (summary?.count && recognizedAnswer(summary.answer)) {
    return { reason: '错答 · ' + summary.answer, count: summary.count }
  }
  return question.causes?.filter(cause => cause.kind !== 'review' && cause.kind !== 'response_state'
    && !isAnswerState(cause.reason) && cause.evidence?.some(row => row.student_ids.length))
    .sort((a, b) => b.count - a.count)[0]
}
