import type { ResultsCenterItem, ResultsCenterStudent } from '../../api/results-center'
import { groupScoreOf, resolvedItemScore, scoreBand } from './results-overview'

export function resolvedItemRate(item: ResultsCenterItem | null): number | null {
  const score = resolvedItemScore(item)
  return score !== null && item && item.max_score > 0 ? score / item.max_score : null
}

export function itemHeatStyle(item: ResultsCenterItem | null) {
  // 待复核的有效分数参与统计和排序，仍保留待复核提示色。
  return item?.score_status === 'ai_review' ? undefined : heatStyle(resolvedItemRate(item))
}

export function scoreHeatBackground(rate: number): string {
  const bounded = Math.max(0, Math.min(1, rate))
  const end = bounded < 0.5 ? 'var(--yz-score-zero)' : 'var(--yz-score-full)'
  return `color-mix(in srgb, ${end} ${Math.abs(2 * bounded - 1) * 100}%, var(--yz-score-partial))`
}

export function heatStyle(rate: number | null): Record<string, string> | undefined {
  if (rate === null) return undefined
  return {
    backgroundColor: scoreHeatBackground(rate),
    color: 'var(--color-text-primary)',
  }
}

export function shortQuestionId(id: string) {
  return id.replace(/\(P(\d+)\)/gi, '($1)')
}

export const scoreBands = [
  { key: 'full', label: '满分' },
  { key: 'partial', label: '部分得分' },
  { key: 'zero', label: '零分' },
] as const
export type ScoreBand = typeof scoreBands[number]['key']

export interface InspectionState {
  open: boolean
  question: string | null
  student: number | null
  band: ScoreBand | null
}

export function initialInspection(): InspectionState {
  return { open: false, question: null, student: null, band: null }
}

export function questionSummary(
  students: ResultsCenterStudent[],
  question: string,
  members: ReadonlySet<string> | undefined,
  itemFor: (student: ResultsCenterStudent, question: string) => ResultsCenterItem | null,
) {
  const entries = new Map<number, {
    band: ScoreBand; score: number; max: number; item: ResultsCenterItem; pending: boolean
  }>()
  const counts = { full: 0, partial: 0, zero: 0 }
  let total = 0
  let maximum = 0
  let pendingCount = 0
  for (const student of students) {
    const direct = itemFor(student, question)
    const parts = !direct && members ? student.items.filter(i => members.has(i.question_id)) : []
    const item = direct ?? parts[0]
    if (!item) continue
    // 与表头同口径：有组分用组分，否则汇总成员；缺失、失败、未评不当作零分。
    const value = members ? groupScoreOf(student, question, members)
      : { score: resolvedItemScore(item), max: item.max_score }
    if (value?.score == null || value.max <= 0) continue
    const pending = item.score_status === 'ai_review' || parts.some(p => p.score_status === 'ai_review')
    const band = scoreBand(value.score, value.max)
    counts[band]++
    total += value.score
    maximum += value.max
    if (pending) pendingCount++
    entries.set(student.student_id, { band, score: value.score, max: value.max, item, pending })
  }
  return {
    entries, counts, pendingCount,
    excluded: students.length - entries.size,
    mean: entries.size ? total / entries.size : null,
    rate: maximum ? Math.round(100 * total / maximum) : null,
  }
}
