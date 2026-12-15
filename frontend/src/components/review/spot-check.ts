import type { ResultsCenterItem, ResultsCenterStudent } from '../../api/results-center'
import type { ReviewQuestionSummary } from '../../api/review'

export type SpotCheckScope = 'score-bands' | `ai-score-${number}`
const scorePrefix = 'ai-score-'
const bandLabels = ['零分', '部分分', '满分'] as const
type Band = typeof bandLabels[number]

export function isSpotCheckScope(value: unknown): value is SpotCheckScope {
  if (value === 'score-bands') return true
  if (typeof value !== 'string' || !value.startsWith(scorePrefix)) return false
  const suffix = value.slice(scorePrefix.length)
  const score = Number(suffix)
  return Number.isFinite(score) && score >= 0 && String(score) === suffix
}

export function spotCheckLabel(scope: SpotCheckScope): string {
  return scope === 'score-bands' ? '按分档抽看' : `抽查 · AI ${scope.slice(scorePrefix.length)} 分`
}

type ScoreItem = Pick<ResultsCenterItem, 'question_id' | 'score_awarded' | 'score_source' | 'score_status' | 'max_score'>
  & { ai_score_awarded?: number; metadata?: Record<string, unknown> }

function unconfirmedAiScore(item: ScoreItem): number | null {
  const score = item.score_awarded
  if (item.score_source !== 'ai' || (item.score_status !== 'ai_ready' && item.score_status !== 'ai_review')
    || score === null || item.max_score <= 0 || score < 0 || score > item.max_score) return null
  const original = item.ai_score_awarded ?? item.metadata?.ai_score_awarded ?? score
  return original === score ? score : null
}

function scoreBand(score: number, maximum: number): Band {
  if (score === 0) return '零分'
  return score === maximum ? '满分' : '部分分'
}

export function filterSpotCheck<T extends ScoreItem>(items: T[], questionId: string | null, scope: SpotCheckScope): T[] {
  const wantedScore = scope === 'score-bands' ? null : Number(scope.slice(scorePrefix.length))
  const seen = new Set<Band>()
  return items.filter(item => {
    if (item.question_id !== questionId) return false
    const score = unconfirmedAiScore(item)
    if (score === null) return false
    if (wantedScore !== null) return score === wantedScore
    const band = scoreBand(score, item.max_score)
    if (seen.has(band)) return false
    seen.add(band)
    return true
  })
}

interface Adjustment { from: number; to: number; count: number }
export interface SpotCheck {
  questionId: string
  scope: SpotCheckScope
  reason: string
  sampleCount: number
  change?: Adjustment
}

export function reviewSpotChecks(questions: ReviewQuestionSummary[], students: ResultsCenterStudent[]): SpotCheck[] {
  const byQuestion = new Map(questions.map(question => [question.question_id, {
    available: new Map<number, number>(), bands: new Set<Band>(), changes: new Map<string, Adjustment>(),
  }]))
  for (const student of students) {
    for (const item of student.items) {
      const group = byQuestion.get(item.question_id)
      if (!group || item.combined_group) continue
      const score = unconfirmedAiScore(item)
      if (score !== null) {
        group.available.set(score, (group.available.get(score) ?? 0) + 1)
        group.bands.add(scoreBand(score, item.max_score))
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

  const repeated: (SpotCheck & { change: Adjustment })[] = []
  let fallback: SpotCheck | null = null
  let bestBandCount = 0
  for (const [questionId, { available, bands, changes }] of byQuestion) {
    if (bands.size > bestBandCount) {
      bestBandCount = bands.size
      const labels = bandLabels.filter(band => bands.has(band)).join('、')
      fallback = {
        questionId, scope: 'score-bands', sampleCount: bands.size,
        reason: `按分档抽看 · ${labels}${bands.size > 1 ? '各' : ''} 1 份`,
      }
    }
    const change = [...changes.values()]
      .filter(entry => entry.count >= 2 && available.has(entry.from))
      .sort((a, b) => b.count - a.count || a.from - b.from || a.to - b.to)[0]
    if (change) {
      const sampleCount = available.get(change.from)!
      repeated.push({
        questionId, scope: `ai-score-${change.from}`, change, sampleCount,
        reason: `${change.count} 份从 ${change.from} 分改为 ${change.to} 分，另有 ${sampleCount} 份 AI 给 ${change.from} 分，教师尚未确认。`,
      })
    }
  }
  if (repeated.length) return repeated.sort((a, b) => b.change.count - a.change.count).slice(0, 3)
  return fallback ? [fallback] : []
}
