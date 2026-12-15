const REASON_LABELS: Record<string, string> = {
  teacher_score_locked: '教师已确认，当前分数为教师最终分',
  manual_review_confirmed: '教师已完成人工复核',
  objective_api_disabled: '客观题识别未启用，已转教师复核',
  objective_api_not_configured: '客观题识别模型配置不完整，已转教师复核',
  objective_paper_model_failed: '客观题识别请求失败，已转教师复核',
  objective_paper_region_failed: '无法读取选填题作答区域',
  objective_region_not_found: '未找到此题的有效作答区域',
  missing_question_result: 'AI 未返回此题的识别结果',
  duplicate_question_result: 'AI 返回了重复的识别结果',
  paper_key_mismatch: '识别结果与当前答卷不一致',
  low_confidence: '作答辨识度较低，需要教师复核',
  needs_review: 'AI 建议教师复核',
  objective_needs_review: '客观题识别结果需要教师复核',
  objective_score_uncertain: '答案识别存在不确定性',
  prompt_injection_or_score_bait: '作答区出现与答题无关的批改指令',
  discarded_answer_only: '只识别到已经涂抹或作废的答案',
  assignment_changed: '批改期间答卷匹配发生变化',
  missing_detail_question_ids: 'AI 未完整返回所有小问的评分结果',
  duplicate_detail_question_id: 'AI 重复返回了同一小问',
  unexpected_detail_question_id: 'AI 返回了不属于本题的小问',
  no_numeric_value: '未能可靠识别填写的数值，需要教师确认',
  'multiple options selected': '识别到选择了多个选项',
}

const OBJECTIVE_ANSWER_PREFIX = 'objective_answer='

// 与后端 error_causes._PLACEHOLDER_REASONS 一致：教师确认写入的占位词
// 不是错因类别，展示/聚合时视为空。
const REVIEW_CONFIRMED_PLACEHOLDERS = new Set([
  '人工复核已确认', '人工复核', '教师已确认', '教师已确认最终分', '已复核',
])

export function displayStepEvidence(value: unknown): string {
  const text = typeof value === 'string' ? value.trim() : ''
  // 旧批改把判定点原文抄进扣分原因，实际判定点由评分表展示。
  return /^卷面依据未达到本步要求\s*(?:[：:]|[。.]?$)/u.test(text) ? '' : text
}

export function stepExplanation(...values: unknown[]): string {
  return values.map(displayStepEvidence).find(text => text
    && !/^(?:(?:本步|该步|本步骤|步骤|答案|结果|目标|要求|评分点|判定点)?未(?:达成|达到要求|完成)|(?:结果|答案)?(?:错误|有误|不正确)|失分|待核对?|按.{0,8}(?:有效)?步骤给分)[。.!！]?$/u.test(text)) ?? ''
}

export function isRubricOnlyDeduction(value: string | null | undefined): boolean {
  return value?.trimStart().startsWith('未达成的判定点为') ?? false
}

export function displayErrorCategory(value: string | null | undefined): string {
  const text = value?.trim() ?? ''
  return REVIEW_CONFIRMED_PLACEHOLDERS.has(text) ? '' : text
}

export function translateGradingReason(
  value: string | null | undefined,
  fallback = '自动处理未完成，请教师复核',
): string {
  const text = value?.trim() ?? ''
  if (!text) return fallback
  if (text.toLocaleLowerCase().startsWith(OBJECTIVE_ANSWER_PREFIX)) {
    const answer = text.slice(OBJECTIVE_ANSWER_PREFIX.length).trim()
    return answer ? `作答识别为「${answer}」，与参考答案不符` : fallback
  }
  const direct = REASON_LABELS[text.toLocaleLowerCase()]
  if (direct) return direct
  const embeddedCode = Object.entries(REASON_LABELS).find(([code]) => (
    text.toLocaleLowerCase().includes(code)
  ))
  if (embeddedCode) return embeddedCode[1]
  if (/[\u3400-\u9fff]/u.test(text)) return text
  return fallback
}
