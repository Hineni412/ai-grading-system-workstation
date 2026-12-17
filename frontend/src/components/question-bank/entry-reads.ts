import { entryRead } from '../../api/entry-read'
import { questionBankApi, questionListPath, questionFacetPath, type QuestionBankFilters } from '../../api/question-bank'
import { classificationApi } from '../../api/question-bank-classification'
import { initialFilters } from './question-tag-filters'
import { repairStepOrder, todoManualKinds } from './repair-workflow'

export const tagQuestions = entryRead((signal, filters: QuestionBankFilters) =>
  questionBankApi.listQuestions(filters, signal), questionListPath)
export const tagFacets = entryRead((signal, filters: QuestionBankFilters) =>
  questionBankApi.listFacets(filters, signal), questionFacetPath)
export const catalogRead = entryRead(signal => questionBankApi.listPapers(signal, false, false))
export const classificationRead = entryRead((signal, offset: number) => classificationApi.overview(signal, offset))
export const summaryRead = entryRead(signal => questionBankApi.repairSummary(signal))
export const repairRead = entryRead((signal, lane: string, page: number, step?: string) =>
  questionBankApi.repairPage(lane, page, signal, step))

export function defaultTagQuery(volume: string): QuestionBankFilters {
  const defaults = initialFilters()
  return {
    curriculumVolumeIds: [volume], scopeMode: 'primary', includeSkills: true,
    difficultyMin: defaults.difficultyMin, difficultyMax: defaults.difficultyMax, essayMode: defaults.essayMode,
    collapseDuplicates: defaults.collapse, sort: defaults.questionSort, tagStatus: defaults.tagStatus,
  }
}

export async function prepareProcessing(signal: AbortSignal) {
  const summary = await summaryRead.prepare()
  if (signal.aborted) return
  if (todoManualKinds.some(kind => summary.todo_counts?.[kind])) return repairRead.prepare('manual', 1)
  const step = repairStepOrder.find(key => summary.repair_step_counts?.[key])
  if (step) return repairRead.prepare('ai', 1, step)
}
