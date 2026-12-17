import type { ResultsCenterItem, ResultsCenterStudent } from '../../api/results-center'
import type { ReviewQuestionSummary } from '../../api/review'

export type SpotCheckScope = `ai-score-${number}`
const scorePrefix = 'ai-score-'

export function isSpotCheckScope(value: unknown): value is SpotCheckScope {
  if (typeof value !== 'string' || !value.startsWith(scorePrefix)) return false
  const suffix = value.slice(scorePrefix.length)
  const score = Number(suffix)
  return Number.isFinite(score) && score >= 0 && String(score) === suffix
}

export function spotCheckLabel(scope: SpotCheckScope): string {
  return `抽查 · AI ${scope.slice(scorePrefix.length)} 分`
}

type ScoreItem = Pick<ResultsCenterItem,
  'question_id' | 'score_awarded' | 'score_source' | 'score_status' | 'max_score' | 'ai_score_awarded' | 'combined_group'>
  & { metadata?: Record<string, unknown> }

function eligibleAiScore(item: ScoreItem): number | null {
  const score = item.score_awarded
  if (item.score_source !== 'ai' || item.score_status !== 'ai_ready' || item.combined_group || item.metadata?.combined_group_id
    || score === null || item.max_score <= 0 || score < 0 || score > item.max_score) return null
  const original = item.ai_score_awarded ?? item.metadata?.ai_score_awarded ?? score
  return original === score ? score : null
}

export function filterSpotCheck<T extends ScoreItem>(items: T[], questionId: string | null, scope: SpotCheckScope): T[] {
  const wantedScore = Number(scope.slice(scorePrefix.length))
  return items.filter(item => item.question_id === questionId && eligibleAiScore(item) === wantedScore)
}

interface Adjustment { from: number; to: number; count: number }
export interface SpotCheck {
  questionId: string
  scope: SpotCheckScope
  reason: string
  sampleCount: number
  change: Adjustment
}

export function reviewSpotChecks(questions: ReviewQuestionSummary[], students: ResultsCenterStudent[]): SpotCheck[] {
  const byQuestion = new Map(questions.map(question => [question.question_id, {
    available: new Map<number, number>(), changes: new Map<string, Adjustment>(),
  }]))
  for (const student of students) {
    for (const item of student.items) {
      const group = byQuestion.get(item.question_id)
      if (!group || item.combined_group) continue
      const score = eligibleAiScore(item)
      if (score !== null) {
        group.available.set(score, (group.available.get(score) ?? 0) + 1)
        continue
      }
      const from = item.ai_score_awarded
      const to = item.score_awarded
      if (item.score_status !== 'teacher_final' || item.score_source !== 'teacher' || from == null || to == null
        || from === to || from > item.max_score || to > item.max_score) continue
      const key = `${from}:${to}`
      const change = group.changes.get(key)
      if (change) change.count++
      else group.changes.set(key, { from, to, count: 1 })
    }
  }

  const repeated: SpotCheck[] = []
  for (const [questionId, { available, changes }] of byQuestion) {
    const change = [...changes.values()]
      .filter(entry => entry.count >= 2 && available.has(entry.from))
      .sort((a, b) => b.count - a.count || a.from - b.from || a.to - b.to)[0]
    if (change) {
      const sampleCount = available.get(change.from)!
      repeated.push({
        questionId, scope: `ai-score-${change.from}`, change, sampleCount,
        reason: `教师已将 ${change.count} 份答卷从 AI 评的 ${change.from} 分改为 ${change.to} 分。另有 ${sampleCount} 份 AI 评为 ${change.from} 分，教师尚未确认。`,
      })
    }
  }
  return repeated.sort((a, b) => b.change.count - a.change.count).slice(0, 3)
}
