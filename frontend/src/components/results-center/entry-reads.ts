import { entryRead } from '../../api/entry-read'
import { classAnalysisApi } from '../../api/class-analysis'
import { causeApi, type Context } from '../../api/cause-analysis'
import { paperReviewApi } from '../../api/paper-review'
import { reviewLessonsApi } from '../../api/review-lessons'

export const overviewRead = entryRead((signal, id: number, cls: string) =>
  classAnalysisApi.getClassAnalysis(id, signal, cls, 'results_overview'))
export const diagnosisRead = entryRead((signal, id: number, cls: string) =>
  classAnalysisApi.getClassAnalysis(id, signal, cls, 'overview'))
export const questionRead = entryRead((signal, id: number, cls: string, question: string, steps: boolean) =>
  classAnalysisApi.getClassAnalysis(id, signal, cls, 'summary', question, steps))
export const causeRead = entryRead((signal, context: Context) => causeApi.overview(context, signal))
export const paperRead = entryRead((signal, id: number) => paperReviewApi.get(id, signal))
export const lessonRead = entryRead((signal, id: number, cls: string) => reviewLessonsApi.get(id, cls, signal))

export const rateCompare = (
  a: { class_rate: number; question_id: string },
  b: { class_rate: number; question_id: string },
) => a.class_rate - b.class_rate || a.question_id.localeCompare(b.question_id, 'zh-CN', { numeric: true })
