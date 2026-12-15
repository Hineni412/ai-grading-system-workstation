import type { AssemblyCandidate, AssemblyDraftMode, AssemblyQuickResult, AssemblyLossCounts } from '../../api/assembly'

export const draftModes = [
  ['consolidate', '全班巩固'],
  ['reduce_loss', '减少不必要失分'],
  ['stretch', '分层提升'],
] as const

export function draftLimit(mode: AssemblyDraftMode, global: number, useGlobal: boolean) {
  return mode === 'stretch' || useGlobal ? global : Math.min(5, global)
}

export function peerPriority(base: number, metrics: AssemblyLossCounts | undefined, students: number) {
  return base + (metrics && students > 0 ? .5 * metrics.avoidable_loss_count / students : 0)
}

export function targetCounts(metrics?: AssemblyLossCounts & { max_fit_count?: number }, pending = '—') {
  return [metrics?.attempted_loss_student_count, metrics?.avoidable_loss_count, metrics?.max_fit_count]
    .map(count => count ?? pending)
}

export function fitBreakdown(candidate: Pick<AssemblyCandidate, 'core_count' | 'buffer_count' | 'extended_count'>) {
  if (candidate.core_count == null || candidate.buffer_count == null) return ''
  const extra = candidate.extended_count ? ` · 分层放宽 ${candidate.extended_count} 人` : ''
  return `核心适合 ${candidate.core_count} 人 · 边界缓冲 ${candidate.buffer_count} 人${extra}`
}

export function draftSummary(result: AssemblyQuickResult, existing: number) {
  const coverage = result.coverage
  if (!coverage) return ''
  const gains = result.additions.flatMap((a, index) => a.marginal_count == null
    ? [] : [`第${existing + index + 1}题 +${a.marginal_count}人`])
  return `整卷去重覆盖 ${coverage.covered_count} 人（${fitBreakdown(coverage)}），其中可能会做却失分 ${coverage.avoidable_loss_count} 人，步骤直击 ${coverage.step_count} 人。`
    + (gains.length ? `新增覆盖按入篮顺序为 ${gains.join('、')}。` : '')
}
