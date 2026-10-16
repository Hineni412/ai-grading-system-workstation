import type { QuestionRepairPart, QuestionRepairPreview } from '../../api/question-bank'

export type RepairItem = QuestionRepairPreview['items'][number]
export type RepairStage = 'analysis' | 'matching' | 'organize' | 'review'
export const analysisParts: QuestionRepairPart[] = ['tags', 'evidence', 'criteria']
export const repairPartLabels: Record<QuestionRepairPart, string> = {
  tags: '基础标签与难度', evidence: '解题证据', criteria: '判定点',
  skills: '关键步骤关联', types: '题型', knowledge_points: '知识点关联',
}

// 共用清单展示口径；是否允许发起请求仍以后台 blocked_reason 为准。
export function repairStage(item: RepairItem): RepairStage {
  if (item.blocked_reason) {
    if (item.blocked_kind === 'standard' || item.blocked_kind === 'type_pending' || item.blocked_kind === 'no_match') return 'organize'
    // 兼容旧服务／缓存：只有阻断原因就是待归类原因时才归入整理。
    if (!item.blocked_kind && (item.blocked_reason === '当前知识标准不可用'
      || (!!item.type_pending_reason && item.blocked_reason === item.type_pending_reason))) return 'organize'
    return 'review'
  }
  return item.missing.some(part => analysisParts.includes(part)) ? 'analysis' : 'matching'
}

export function noMatchReason(item: RepairItem, part: QuestionRepairPart): string {
  const saved = part === 'types' || part === 'knowledge_points' || part === 'skills' ? item.no_match?.[part] : undefined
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

export function repairReason(item: RepairItem): string {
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
      if (item.missing.includes('knowledge_points')) steps.push('先保留，或在知识标准修订中补词条')
      if (item.missing.includes('skills')) steps.push('整理成关键步骤候选并审核')
      return steps.join('；') || item.blocked_reason
    }
    case 'review': return item.blocked_kind === 'source' ? '先核对原题内容与图片' : '先核对题面、判定点或教师确认的关联'
  }
}
