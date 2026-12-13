import type { QuestionBankListItem } from '../../api/question-bank'

// 旧题可能只有独立配图。结构化题干中已展示的同一张图无需再附一次。
export function extraStemImages(question: QuestionBankListItem) {
  const shown = new Set(question.rich_content?.question_blocks.flatMap(block => block.asset_urls))
  return question.asset_urls.filter(url => !shown.has(url))
}
