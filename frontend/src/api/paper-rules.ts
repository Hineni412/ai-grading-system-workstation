// 组卷草稿、试卷篮与个性化出卷使用同一题量范围。讲义仅要求正整数。
export const TRAINING_QUESTION_COUNT_MIN = 4
export const TRAINING_QUESTION_COUNT_MAX = 12

export function validPaperQuestionCount(purpose: string, count: number): boolean {
  return Number.isSafeInteger(count) && (purpose === 'training'
    ? count >= TRAINING_QUESTION_COUNT_MIN && count <= TRAINING_QUESTION_COUNT_MAX
    : count >= 1)
}
