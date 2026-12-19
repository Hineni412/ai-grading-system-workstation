import type {
  MasteryFocusPriority,
  MasteryResponseCounts,
  StandingTier,
  TrainingOverviewDistribution,
  TrainingOverviewNode,
  TrainingOverviewPriorityCounts,
  TrainingOverviewStudent,
  TrainingOverviewSummary,
} from '../../api/training'
import { formatPercent } from '../../lib/format'

export type MasteryTier = 'weak' | 'unsteady' | 'stable' | 'insufficient'

export type StandingTarget = {
  node: TrainingOverviewNode
  chapter: string
  tier: MasteryTier
  evidence: TrainingOverviewNode['students'][number]
}

export type StudentStandingTargets = {
  items: StandingTarget[]
  distribution: TrainingOverviewDistribution
}

export const TIER_LABELS: Record<MasteryTier, string> = {
  weak: '明显薄弱',
  unsteady: '还不稳',
  stable: '较稳定',
  insufficient: '证据不足',
}

export const FOCUS_LABELS: Record<MasteryFocusPriority, string> = {
  priority: '优先补弱',
  stretch: '进阶暂缓',
}

export function tierOf(tier: string | null | undefined): MasteryTier {
  return tier === 'stable' || tier === 'unsteady' || tier === 'weak' ? tier : 'insufficient'
}

export function tierClass(tier: string | null | undefined): string {
  return { stable: 'is-good', unsteady: 'is-mid', weak: 'is-low', insufficient: 'is-empty' }[tierOf(tier)]
}

export function responseSummary(counts: MasteryResponseCounts, trend?: string | null): string {
  const failed = counts.failed_exams + counts.failed_trainings
  const pattern = failed > 1 ? '跨场反复' : counts.lost_parts > 1 ? '同场多处' : '单场一次'
  return [
    `有效作答 ${counts.parts} 问`,
    counts.lost_parts ? `${pattern}，独立失分 ${counts.lost_parts} 问` : '无独立失分',
    counts.exams && `考过 ${counts.exams} 场，失分 ${counts.failed_exams} 场`,
    counts.trainings && `训练 ${counts.trainings} 次，失分 ${counts.failed_trainings} 次`,
    trend || (failed ? '尚无后续全对记录' : ''),
  ].filter(Boolean).join(' · ')
}

export function masteryDetail(item: {
  response_counts?: MasteryResponseCounts | null
  mastery?: number | null; value?: number | null; interval_low?: number | null; interval_high?: number | null
  observation_count?: number; full_correct_count?: number; recent_trend?: string | null; tier?: string
  reference_difficulty?: number | null; reason?: string | null
} | null | undefined): string {
  if (!item) return '证据不足'
  const range = item.interval_low != null && item.interval_high != null
    ? `（${formatPercent(item.interval_low)}–${formatPercent(item.interval_high)}）` : ''
  const counts = item.response_counts ? responseSummary(item.response_counts, item.recent_trend)
    : item.observation_count !== undefined ? `作答 ${item.observation_count} 处、全对 ${item.full_correct_count ?? 0} 处` : ''
  const reason = item.reason || (typeof item.reference_difficulty === 'number'
    ? `常考难度 ${item.reference_difficulty.toFixed(1)}` : '')
  return [`${TIER_LABELS[tierOf(item.tier)]} · 掌握度 ${formatPercent(item.mastery ?? item.value)}${range}`,
    counts, !item.response_counts && item.recent_trend, reason].filter(Boolean).join(' · ')
}

export function parentMasteryDetails(
  key: string,
  items: Array<{ knowledge_key: string; mastery?: number | null; tier?: string }>,
  catalog: Array<{ knowledge_key: string; knowledge_point: string; parent_knowledge_key?: string | null }>,
): string[] {
  const references: string[] = []
  const seen = new Set([key])
  let parent = catalog.find(item => item.knowledge_key === key)?.parent_knowledge_key
  while (parent && !seen.has(parent)) {
    seen.add(parent)
    const node = catalog.find(item => item.knowledge_key === parent)
    const value = items.find(item => item.knowledge_key === parent)
    if (node && value?.mastery != null) {
      const parts = node.knowledge_point.split(/[|｜]/)
      references.push(`${parts[parts.length - 1]?.trim()}：${masteryDetail(value)}`)
    }
    parent = node?.parent_knowledge_key
  }
  return references
}

function pathParts(value: string): string[] {
  return value.split(/[|｜]/).map(part => part.trim()).filter(Boolean)
}

// 目录标签是"册｜章｜小节｜细分点"全路径；章名取第二段，其余取末段，
// 技能/题型再剥掉"技能·/题型·"前缀（与知识结构页一致）。
export function shortNodeName(node: Pick<TrainingOverviewNode, 'display_name' | 'kind'>): string {
  const parts = pathParts(node.display_name)
  if (node.kind === 'chapter' && parts.length >= 2) return parts[1] ?? node.display_name
  const leaf = parts.length ? parts[parts.length - 1]! : node.display_name
  return node.kind === 'skill' ? leaf.replace(/^技能[·：:]/, '')
    : node.kind === 'type' ? leaf.replace(/^题型[·：:]/, '') : leaf
}

export { formatPercent }

export function nodeMastery(node: TrainingOverviewNode): number | null {
  if (node.students.length) return node.students.reduce((sum, entry) => sum + entry.mastery, 0) / node.students.length
  return node.evidence_student_count > 0 ? node.group_mastery : null
}

export function referenceDifficulty(node: TrainingOverviewNode): number {
  if (typeof node.reference_difficulty === 'number' && Number.isFinite(node.reference_difficulty)) {
    return node.reference_difficulty
  }
  return node.students.find(entry => typeof entry.reference_difficulty === 'number'
    && Number.isFinite(entry.reference_difficulty))?.reference_difficulty ?? 4.0
}

export function examSessionCount(node: TrainingOverviewNode): number {
  if (node.exam_session_count != null && Number.isInteger(node.exam_session_count) && node.exam_session_count >= 0) {
    return node.exam_session_count
  }
  const sessions = [node.typical_question?.session_id, ...(node.other_questions ?? []).map(ref => ref.session_id)]
  return new Set(sessions.filter(id => typeof id === 'number' && Number.isInteger(id) && id > 0)).size
}

export function examCoverageLabel(node: TrainingOverviewNode): string {
  return `常考难度 ${referenceDifficulty(node).toFixed(1)} · 考 ${examSessionCount(node)} 场`
}

type PriorityCountsByTarget = TrainingOverviewSummary['priority_counts_by_target']

export function priorityFocusCounts(
  node: TrainingOverviewNode, byTarget?: PriorityCountsByTarget,
): TrainingOverviewPriorityCounts | undefined {
  if (!node.students.length) return byTarget?.[node.knowledge_key]
  let hasFocus = false
  const counts = { weak: 0, unsteady: 0 }
  for (const entry of node.students) {
    if ((entry.tier !== 'weak' && entry.tier !== 'unsteady')
      || (entry.focus_priority !== 'priority' && entry.focus_priority !== 'stretch')) continue
    hasFocus = true
    if (entry.focus_priority === 'priority') counts[entry.tier] += 1
  }
  return hasFocus ? counts : byTarget?.[node.knowledge_key]
}

export function focusScore(node: TrainingOverviewNode, byTarget?: PriorityCountsByTarget): number {
  return discussionPriority(priorityFocusCounts(node, byTarget), node.evidence_student_count, referenceDifficulty(node),
    nodeMastery(node), examSessionCount(node))
}

export function discussionPriority(
  focus: TrainingOverviewPriorityCounts | undefined, evidence: number, difficulty: number, mastery: number | null, sessions: number,
): number {
  if (!evidence || !focus) return 0
  const weightedCount = focus.weak + .45 * focus.unsteady
  const expected = Math.min(.85, Math.max(.45, .85 - .12 * (difficulty - 3)))
  const underperformance = Math.max(0, expected - (mastery ?? expected))
  const frequency = .65 + .35 * Math.min(sessions, 4) / 2
  const difficultyWeight = Math.max(.35, 1 - .45 * Math.max(0, difficulty - 4.6))
  return weightedCount / evidence * (1 + 2 * underperformance) * frequency * difficultyWeight
}

export function compareFocusNodes(left: TrainingOverviewNode, right: TrainingOverviewNode, byTarget?: PriorityCountsByTarget): number {
  return focusScore(right, byTarget) - focusScore(left, byTarget)
    || right.evidence_student_count - left.evidence_student_count
    || left.knowledge_key.localeCompare(right.knowledge_key)
}

export function focusHeatSteps(nodes: TrainingOverviewNode[]): Map<string, number> {
  const scores = nodes.map(node => [node.knowledge_key, focusScore(node)] as const)
  const positive = [...new Set(scores.map(([, score]) => score).filter(score => score > 0))].sort((a, b) => a - b)
  const ranks = new Map(positive.map((score, index) => [score,
    positive.length === 1 ? 4 : 1 + Math.floor(index * 3 / (positive.length - 1))]))
  return new Map(scores.map(([key, score]) => [key, ranks.get(score) ?? 0]))
}

type StudentEvidence = TrainingOverviewNode['students'][number]
const CHIP_FOCUS_RANK = { priority: 0, stretch: 2 }

export function isFocusStudent(entry: StudentEvidence): boolean {
  return entry.tier === 'weak' || (entry.tier === 'unsteady' && entry.focus_priority === 'priority')
}

export function studentWeakShares(targets: TrainingOverviewNode[]): Map<string, number> {
  const counts = new Map<string, { weak: number; evidence: number }>()
  for (const node of targets) {
    for (const entry of node.students) {
      const count = counts.get(entry.student_id) ?? { weak: 0, evidence: 0 }
      count.weak += Number(entry.tier === 'weak')
      count.evidence += 1
      counts.set(entry.student_id, count)
    }
  }
  return new Map([...counts].map(([id, count]) => [id, count.weak / count.evidence]))
}

export function sortStudentChips(
  entries: StudentEvidence[], roster: ReadonlyMap<string, TrainingOverviewStudent>, weakShares: ReadonlyMap<string, number>,
): StudentEvidence[] {
  const focusRank = (entry: StudentEvidence) => entry.focus_priority ? CHIP_FOCUS_RANK[entry.focus_priority] : 1
  return entries.slice().sort((a, b) => {
    const left = roster.get(a.student_id)
    const right = roster.get(b.student_id)
    return focusRank(a) - focusRank(b)
      || (right?.standing?.semester?.percentile ?? -1) - (left?.standing?.semester?.percentile ?? -1)
      || (right?.score_rate ?? -1) - (left?.score_rate ?? -1)
      || (weakShares.get(a.student_id) ?? 0) - (weakShares.get(b.student_id) ?? 0)
      || (left?.student_code || a.student_id).localeCompare(right?.student_code || b.student_id, 'zh-CN', { numeric: true })
      || a.student_id.localeCompare(b.student_id)
  })
}

export const STANDING_TIER_META: Record<StandingTier, { label: string; color: string }> = {
  top: { label: '培优', color: 'var(--color-success)' },
  upper: { label: '中上', color: 'var(--color-info)' },
  lower: { label: '中下', color: 'var(--color-warning-mark)' },
  support: { label: '辅导', color: 'var(--color-danger)' },
}

export function studentChipTitle(entry: StudentEvidence, student: TrainingOverviewStudent | undefined): string {
  const tier = student?.standing?.semester?.tier
  const score = student?.score_rate == null ? '本学期无可用考试成绩' : `本学期考试得分率 ${formatPercent(student.score_rate)}`
  return [student?.student_name || entry.student_id, tier ? STANDING_TIER_META[tier].label : '场次不足', score,
    entry.focus_priority && FOCUS_LABELS[entry.focus_priority], masteryDetail(entry)].filter(Boolean).join(' · ')
}
