import type { ManualSkillGap, QuestionRepairPart, QuestionRepairPreview, SkillCatalog } from '../../api/question-bank'

export type RepairItem = QuestionRepairPreview['items'][number]
export type RepairStage = 'analysis' | 'matching' | 'organize' | 'review'
export const analysisParts: QuestionRepairPart[] = ['tags', 'evidence', 'criteria']
export const repairPartLabels: Record<QuestionRepairPart, string> = {
  tags: '基础标签与难度', evidence: '解题证据', criteria: '判定点',
  skills: '关键步骤关联', types: '题型', knowledge_points: '知识点关联',
  attributes: '五维分类缺项',
}

// 共用清单展示口径；是否允许发起请求仍以后台 blocked_reason 为准。
export function repairStage(item: RepairItem): RepairStage {
  if (item.blocked_reason) {
    if (item.blocked_kind === 'standard' || item.blocked_kind === 'type_pending' || item.blocked_kind === 'type_pool' || item.blocked_kind === 'no_match') return 'organize'
    // 兼容旧服务／缓存：只有阻断原因就是待归类原因时才归入整理。
    if (!item.blocked_kind && (item.blocked_reason === '当前知识标准不可用'
      || (!!item.type_pending_reason && item.blocked_reason === item.type_pending_reason))) return 'organize'
    return 'review'
  }
  return item.missing.some(part => analysisParts.includes(part)) ? 'analysis' : 'matching'
}

export function noMatchReason(item: RepairItem, part: QuestionRepairPart): string {
  const saved = part === 'types' || part === 'knowledge_points' || part === 'skills' || part === 'attributes' ? item.no_match?.[part] : undefined
  return saved ?? (part === 'types' ? item.type_pending_reason ?? '' : '')
}

export type RepairPartState = 'done' | 'ai' | 'no_match' | 'review'
export const repairPartStateLabels: Record<RepairPartState, string> = {
  done: '已完成', ai: '待 AI 补', no_match: '无合适项', review: '待核对',
}

export function partState(item: RepairItem, part: QuestionRepairPart): RepairPartState {
  if (!item.missing.includes(part)) return 'done'
  if (noMatchReason(item, part)) return 'no_match'
  if (repairStage(item) === 'review') return 'review'
  return 'ai'
}

/* ===== 待处理页与补齐对话共用的一道题归位规则 =====
   判定点已退回 > 资料待核对 > 分类储备 > AI 找不到合适关联 > 可交给 AI。 */
export type TodoManualKind = 'criteria' | 'source' | 'no_link'
export type TodoKind = TodoManualKind | 'pool'
export const todoKindLabels: Record<TodoKind, string> = {
  criteria: '判定点已退回',
  source: '资料待核对',
  no_link: 'AI 找不到合适关联',
  pool: '分类储备',
}
export const todoManualKinds: TodoManualKind[] = ['criteria', 'source', 'no_link']

export function todoLane(item: RepairItem, inCriteria: boolean): 'ai' | TodoKind {
  if (inCriteria) return 'criteria'
  if (repairStage(item) === 'review') return 'source'
  if (item.completion?.workflow === 'awaiting_classification') return 'pool'
  if (item.blocked_reason) {
    if (['type_pending', 'type_pool', 'no_match'].includes(item.blocked_kind ?? '')) return 'pool'
    return 'source'
  }
  return 'ai'
}

export interface ManualSkillReview {
  version: string
  gaps: ManualSkillGap[]
  catalog: SkillCatalog
}
export interface TodoRow {
  id: number; kind: TodoKind; question_number: string; paper_title: string; problem: string
  skillReview?: ManualSkillReview
}

// 页签提示与待处理清单共用归位结果；分类储备另计。
export function groupTodoItems(preview: QuestionRepairPreview | null) {
  const ai: RepairItem[] = []
  const rows: TodoRow[] = []
  const counts: Record<TodoKind, number> = { criteria: 0, source: 0, no_link: 0, pool: 0 }
  const criteriaIds = new Set((preview?.criteria_review ?? []).map(question => question.id))
  const seen = new Set<number>()
  const standardNotices = [...new Set((preview?.items ?? []).filter(item => item.blocked_kind === 'standard').map(item => item.blocked_reason))]
  for (const item of preview?.items ?? []) {
    if (seen.has(item.id)) continue
    seen.add(item.id)
    const kind = todoLane(item, criteriaIds.has(item.id))
    if (kind === 'ai') { ai.push(item); continue }
    counts[kind] += 1
    const problem = kind === 'criteria' ? '判定点已退回，待确认'
      : kind === 'pool' ? item.blocked_reason || item.no_match?.types || item.type_pending_reason || ''
      : kind === 'no_link' ? item.missing.map(part => noMatchReason(item, part)).filter(Boolean).join('；') || item.blocked_reason
      : item.attention_reason || item.blocked_reason
    const skillReview = kind === 'source' && item.manual_skill_gaps?.length && item.evidence_version_id && preview?.skill_catalog
      ? { version: item.evidence_version_id, gaps: item.manual_skill_gaps, catalog: preview.skill_catalog }
      : undefined
    rows.push({ id: item.id, kind, question_number: item.question_number, paper_title: item.paper_title, problem, skillReview })
  }
  for (const question of preview?.criteria_review ?? []) {
    if (seen.has(question.id)) continue
    seen.add(question.id)
    counts.criteria += 1
    rows.push({ ...question, kind: 'criteria', problem: '判定点已退回，待确认' })
  }
  return { ai, rows, counts, criteriaIds, standardNotices }
}

export function processingCounts(preview: QuestionRepairPreview | null) {
  const summary = preview?.completion_summary
  if (summary?.complete_count !== undefined && summary.awaiting_classification_count !== undefined
    && summary.needs_attention_count !== undefined) {
    return { complete: summary.complete_count, awaiting: summary.awaiting_classification_count,
      attention: summary.needs_attention_count }
  }
  const groups = groupTodoItems(preview)
  const attention = groups.ai.length + todoManualKinds.reduce((count, kind) => count + groups.counts[kind], 0)
  return { complete: Math.max(0, (summary?.question_count ?? preview?.scanned_count ?? 0) - attention - groups.counts.pool),
    awaiting: groups.counts.pool, attention }
}

/* ===== AI 补齐步骤：按题缺失部分推导，no_match 的部分不再提交 ===== */
export type RepairStepKey = 'analysis' | 'types' | 'types_junior' | 'knowledge_points' | 'skills' | 'attributes'
export const repairStepOrder: RepairStepKey[] = ['analysis', 'types', 'types_junior', 'knowledge_points', 'skills', 'attributes']
export const repairStepMeta: Record<RepairStepKey, { title: string; do: string; keep: string; miss: string }> = {
  analysis: { title: '补基础分析', do: '补齐缺失的判定点、解题证据或基础标签与难度', keep: '已有合格内容保留', miss: '留在清单并写明原因' },
  types: { title: '补题型缺项', do: '只在七上至九下六册已发布候选中补主题型', keep: '不改判定点与知识点', miss: '六册明确无匹配才进入分类储备' },
  types_junior: { title: '到全初中题型里找', do: '本册及以前册没有合适题型，从七上到九下已有题型中再选一次；选中后挂别册题型', keep: '不改判定点与知识点', miss: '转入「分类储备」' },
  knowledge_points: { title: '补知识点关联', do: '只补缺失的细项知识点；首轮无匹配后自动检查六册', keep: '不改判定点正文', miss: '六册明确无匹配才进入分类储备；漏回或无效返回需核对' },
  skills: { title: '补关键步骤关联', do: '核对要求写过程、说明理由或作图的判定点', keep: '已有本册与前置关联保留', miss: '六册均无匹配时进入分类储备。只填结果的小问可留空' },
  attributes: { title: '补五维分类缺项', do: '为首轮明确无匹配的字段检查完整已发布词表', keep: '保留已有标签和允许为空的字段', miss: '完整词表明确无匹配才进入分类储备' },
}
export const repairStepParts: Record<RepairStepKey, QuestionRepairPart[]> = {
  analysis: analysisParts,
  types: ['types'],
  types_junior: ['types'],
  knowledge_points: ['knowledge_points'],
  skills: ['skills'],
  attributes: ['attributes'],
}

export function itemRepairSteps(item: RepairItem): RepairStepKey[] {
  const steps: RepairStepKey[] = []
  if (item.missing.some(part => analysisParts.includes(part))) steps.push('analysis')
  if (item.missing.includes('types') && !noMatchReason(item, 'types')) steps.push(item.type_scope === 'junior' ? 'types_junior' : 'types')
  if (item.missing.includes('knowledge_points') && !noMatchReason(item, 'knowledge_points')) steps.push('knowledge_points')
  if (item.missing.includes('skills') && !noMatchReason(item, 'skills')) steps.push('skills')
  if (item.missing.includes('attributes') && !noMatchReason(item, 'attributes')) steps.push('attributes')
  return steps
}

export function repairStepsForKind(kind: string): RepairStepKey[] {
  if (kind === 'analysis') return ['analysis']
  if (kind === 'skills') return ['skills']
  return repairStepOrder
}

export function repairReason(item: RepairItem): string {
  if (item.attention_reason) return item.attention_reason
  const stage = repairStage(item)
  if (stage === 'review') return item.blocked_reason
  if (stage === 'organize') {
    return item.missing.map(part => noMatchReason(item, part)).filter(Boolean).join('；') || item.blocked_reason
  }
  if (stage === 'analysis') return '基础分析尚未完整，先补齐缺少的分析资料，再匹配题型与知识点。'
  if (item.legacy_unclassified) return '此前的题型标注把本题标为“未归类”，但没有记下理由，系统无法确认 AI 已核对过当前题型。'
  const reasons = item.missing.map(part => noMatchReason(item, part)).filter(Boolean)
  if (reasons.length) return `可补其他缺失；${reasons.join('；')}。`
  if (item.missing.length === 1 && item.missing[0] === 'types') {
    return '基础分析已完成，还没有题型。常见原因是本章题型表在首次分析之后才建立，或首次分析没有给出题型。'
  }
  return '基础分析已完成，仍缺少题型或知识点关联。缺少关联本身不代表标准里没有对应条目。'
}

export function repairNext(item: RepairItem): string {
  switch (repairStage(item)) {
    case 'analysis': return '交给 AI 补基础分析，再匹配题型与知识点'
    case 'matching': return item.legacy_unclassified ? '交给 AI 确认一次题型' : '交给 AI 补缺失的匹配，保留已有分析'
    case 'organize': {
      const steps: string[] = []
      if (item.blocked_kind === 'standard') steps.push('先恢复当前知识标准')
      if (item.missing.includes('types')) steps.push('选已有题型，或保留未归类')
      if (item.missing.includes('knowledge_points')) steps.push('进入分类储备，批量归并后确认')
      if (item.missing.includes('skills')) steps.push('进入分类储备，批量归并后确认')
      return steps.join('；') || item.blocked_reason
    }
    case 'review': return item.blocked_kind === 'source' ? '先核对原题内容与图片' : '先核对题面、判定点或教师确认的关联'
  }
}
