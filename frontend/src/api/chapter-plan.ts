import type { ChapterTypePlan } from './question-bank'
import { isNonnegativeInteger, isPositiveInteger, isRecord } from './validation'

export function decodeChapterTypePlan(value: unknown): ChapterTypePlan {
  if (!isRecord(value) || typeof value.base_release_id !== 'string' || typeof value.input_fingerprint !== 'string'
    || typeof value.volume_id !== 'string' || value.model_calls !== 0 || !isNonnegativeInteger(value.planned_requests)
    || (value.pending_question_ids !== undefined && (!Array.isArray(value.pending_question_ids) || value.pending_question_ids.length > 10_000 || !value.pending_question_ids.every(isPositiveInteger)))
    || !Array.isArray(value.chapters) || !value.chapters.every(chapter => isRecord(chapter)
      && typeof chapter.chapter_id === 'string' && typeof chapter.label === 'string'
      && ['question_count', 'paper_count', 'unclassified_count', 'planned_requests'].every(key => isNonnegativeInteger(chapter[key])))) {
    throw new Error('题型整理预估格式不正确')
  }
  return value as unknown as ChapterTypePlan
}
export function chapterTypeCostNote(plan: ChapterTypePlan): string {
  return plan.planned_requests ? `本次分析后将整理${plan.chapters.filter(chapter => chapter.planned_requests).map(chapter => chapter.label).join('、')}的题型，预计增加 ${plan.planned_requests} 次模型请求。` : ''
}
