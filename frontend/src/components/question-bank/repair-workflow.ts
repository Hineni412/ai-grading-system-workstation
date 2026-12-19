import type { ManualSkillGap, QuestionRepairPart, QuestionRepairPreview, SkillCatalog } from '../../api/question-bank'

export type RepairItem = QuestionRepairPreview['items'][number]
export type TodoManualKind = 'criteria' | 'source'
// Existing annotation actions can still open a previously saved link review.
export type TodoKind = TodoManualKind | 'no_link' | 'pool'
export const todoKindLabels: Record<TodoManualKind, string> = {
  criteria: '判定点已退回',
  source: '资料待核对',
}
export const todoManualKinds: TodoManualKind[] = ['criteria', 'source']

export function todoLane(item: RepairItem, inCriteria: boolean): 'ai' | TodoManualKind | null {
  if (inCriteria) return 'criteria'
  if (item.blocked_kind === 'source' || item.blocked_kind === 'review') return 'source'
  if (!itemRepairSteps(item).length) return null
  return item.blocked_reason ? 'source' : 'ai'
}

export interface ManualSkillReview {
  version: string
  gaps: ManualSkillGap[]
  catalog: SkillCatalog
}
export interface TodoRow {
  id: number; kind: TodoManualKind; question_number: string; paper_title: string; problem: string
}

export function groupTodoItems(preview: QuestionRepairPreview | null) {
  const ai: RepairItem[] = []
  const rows: TodoRow[] = []
  const counts: Record<TodoManualKind, number> = { criteria: 0, source: 0 }
  const criteriaIds = new Set((preview?.criteria_review ?? []).map(question => question.id))
  const seen = new Set<number>()
  for (const item of preview?.items ?? []) {
    if (seen.has(item.id)) continue
    const kind = todoLane(item, criteriaIds.has(item.id))
    if (!kind) continue
    seen.add(item.id)
    if (kind === 'ai') { ai.push(item); continue }
    counts[kind] += 1
    const problem = kind === 'criteria' ? '判定点已退回，待确认'
      : item.attention_reason || item.blocked_reason
    rows.push({ id: item.id, kind, question_number: item.question_number, paper_title: item.paper_title, problem })
  }
  for (const question of preview?.criteria_review ?? []) {
    if (seen.has(question.id)) continue
    seen.add(question.id)
    counts.criteria += 1
    rows.push({ ...question, kind: 'criteria', problem: '判定点已退回，待确认' })
  }
  return { ai, rows, counts, criteriaIds }
}

export function processingCounts(preview: QuestionRepairPreview | null) {
  const summary = preview?.completion_summary
  if (summary?.complete_count !== undefined && summary.awaiting_classification_count !== undefined
    && summary.needs_attention_count !== undefined) {
    return { complete: summary.complete_count + summary.awaiting_classification_count, awaiting: 0,
      attention: summary.needs_attention_count }
  }
  const groups = groupTodoItems(preview)
  const attention = groups.ai.length + todoManualKinds.reduce((count, kind) => count + groups.counts[kind], 0)
  return { complete: Math.max(0, (summary?.question_count ?? preview?.scanned_count ?? 0) - attention),
    awaiting: 0, attention }
}

/* ===== AI 补齐步骤：按题缺失部分推导，no_match 的部分不再提交 ===== */
export type RepairStepKey = 'analysis'
export const repairStepOrder: RepairStepKey[] = ['analysis']
export const repairStepMeta: Record<RepairStepKey, { title: string; do: string; keep: string; miss: string }> = {
  analysis: { title: '补基础分析', do: '补齐缺失的判定点或解题证据', keep: '已有合格内容保留', miss: '留在清单并写明原因' },
}
export const repairStepParts: Record<RepairStepKey, QuestionRepairPart[]> = {
  analysis: ['evidence', 'criteria'],
}

export function itemRepairSteps(item: RepairItem): RepairStepKey[] {
  return item.missing.some(part => part === 'criteria' || part === 'evidence') ? ['analysis'] : []
}

export function repairStepsForKind(kind: string): RepairStepKey[] {
  return kind === 'skills' ? [] : repairStepOrder
}

export function repairReason(item: RepairItem): string {
  return item.attention_reason || item.blocked_reason || '请补齐解题证据和判定点'
}
