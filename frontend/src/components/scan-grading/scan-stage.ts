import type { ReviewQuestionSummary } from '../../api/review'
import type { GradingRunSummary } from '../../api/scan-grading'

export type ScanStageId = 'prepare' | 'grade' | 'review'
export const SCAN_STAGE_ORDER: ScanStageId[] = ['prepare', 'grade', 'review']

export function gradingRunState(state: string) {
  const finished = ['completed', 'failed', 'cancelled', 'finished', 'partial', 'review_required'].includes(state)
  const active = ['running', 'starting', 'pause_requested', 'cancel_requested'].includes(state)
  const label = ({
    starting: '正在启动批改', running: '正在批改', pause_requested: '正在安全暂停',
    paused: '已安全暂停', interrupted: '上次批改已中断',
    cancel_requested: '正在安全取消', cancelled: '已取消',
    completed: '本次批改已结束', failed: '批改未完成', finished: '批改处理已结束',
    partial: '部分完成', review_required: '等待教师核对',
  })[state] ?? '待发起'
  return { label, finished, active }
}

export function gradingOutcome(state: string, summary: {
  failed: number; incomplete: number; conflicts: number; pending?: number; needsReview?: boolean
}) {
  if (state === 'paused') return {
    label: gradingRunState(state).label, tone: 'warning' as const,
    note: summary.pending ? `还有 ${summary.pending} 份答卷待继续批改。` : '可以回到批改页查看已保存的结果。',
  }
  if (state === 'partial' || summary.failed || summary.incomplete) return {
    label: gradingRunState('partial').label, tone: 'warning' as const, note: '仍有评分未完成，请回到批改页处理。',
  }
  if (state === 'review_required' || summary.conflicts || summary.needsReview) return {
    label: gradingRunState('review_required').label, tone: 'warning' as const, note: '请回到批改页核对答卷或评分。',
  }
  if (state !== 'completed') return {
    label: gradingRunState(state).label, tone: 'neutral' as const, note: '请回到批改页查看结果。',
  }
  return { label: '全部完成', tone: 'success' as const, note: '' }
}

export function processedGradingPapers(run: GradingRunSummary): number {
  return run.counts.graded + run.counts.skipped + run.counts.failed + run.counts.conflict
}

export type InterventionState = 'idle' | 'loading' | 'ready' | 'error'
export type OverviewFilter = 'all' | 'pending' | 'spot'

export interface ReviewOverviewPosition {
  scrollTop: number
  questionId: string | null
  spotCheck: boolean
  filter: OverviewFilter
  comparing: boolean
}

export interface InterventionSummary {
  total: number
  ungraded: number
  failed: number
  review: number
  aiReady: number
  teacher: number
}

export function summarizeIntervention(questions: ReviewQuestionSummary[]): InterventionSummary {
  return questions.reduce(
    (summary, question) => ({
      total: summary.total + question.total_count,
      ungraded: summary.ungraded + (question.ungraded_count ?? 0),
      failed: summary.failed + (question.failed_count ?? 0),
      review: summary.review + question.needs_review_count,
      aiReady: summary.aiReady + (question.ai_ready_count ?? 0),
      teacher: summary.teacher + (question.teacher_confirmed_count ?? 0),
    }),
    { total: 0, ungraded: 0, failed: 0, review: 0, aiReady: 0, teacher: 0 },
  )
}
