import type { TrainingOverview, TrainingOverviewNode } from '../../api/training'
import { shortNodeName } from './model'

// Numeric display bands do not change the backend mastery tiers.
export const RATE_BANDS = [
  { key: 'low', label: '<40%', upper: .4 },
  { key: 'mid', label: '40%–<60%', upper: .6 },
  { key: 'good', label: '60%–<80%', upper: .8 },
  { key: 'high', label: '≥80%', upper: Number.POSITIVE_INFINITY },
] as const
export function rateBand(value: number | null | undefined): typeof RATE_BANDS[number]['key'] | 'none' {
  if (value == null) return 'none'
  return RATE_BANDS.find(band => value < band.upper)?.key ?? 'none'
}
export function nodeMastery(node: TrainingOverviewNode): number | null {
  return node.evidence_student_count > 0 ? node.group_mastery : null
}
export const isItem = (node: TrainingOverviewNode) => node.kind === 'topic' || node.kind === 'skill' || node.kind === 'type'
export const isTypeMode = (data: Pick<TrainingOverview, 'target_kind'>) => data.target_kind === 'type'
export const volumeItems = (nodes: TrainingOverviewNode[]) => nodes.filter(node => node.in_volume !== false && isItem(node))
export function chapterMetrics(nodes: TrainingOverviewNode[]) {
  return nodes.filter(node => node.kind === 'chapter' && node.in_volume !== false).map(chapter => {
    const items = volumeItems(nodes).filter(node => node.chapter_key === chapter.knowledge_key)
    return { chapter, items, evidence: items.filter(node => node.evidence_student_count > 0).length,
      weak: items.filter(node => node.distribution.weak > 0).length }
  })
}
export function nodeLocation(node: TrainingOverviewNode, nodes: TrainingOverviewNode[]): string {
  const names = [node.section_key, node.chapter_key].map(key => nodes.find(n => n.knowledge_key === key))
    .filter((n): n is TrainingOverviewNode => !!n).map(shortNodeName)
  if (names.length) return names.join(' · ')
  return node.display_name.split(/[|｜]/).slice(0, -1).reverse().join(' · ') || '未提供教材位置'
}
export function relatedNodes(data: TrainingOverview, key: string) {
  return (data.associations ?? []).filter(a => a.topic_key === key || a.skill_key === key)
    .map(association => ({ association, node: data.nodes.find(n => n.knowledge_key ===
      (association.topic_key === key ? association.skill_key : association.topic_key)) }))
    .filter((item): item is { association: NonNullable<TrainingOverview['associations']>[number]; node: TrainingOverviewNode } => !!item.node)
    .sort((a, b) => Number(b.association.basis === 'same_part') - Number(a.association.basis === 'same_part')
      || b.association.question_count - a.association.question_count || a.node.knowledge_key.localeCompare(b.node.knowledge_key))
}
