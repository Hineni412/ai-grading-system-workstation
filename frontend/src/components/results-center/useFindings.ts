import { computed, ref, shallowRef, watch } from 'vue'
import type { OverviewFindingsData } from '../../api/overview-findings'
import type { ResultsCenterResponse } from '../../api/results-center'
import { readFindings } from './class-analysis-cache'
import { currentFindings } from './finding-groups'
import type { FindingsQuestion } from './overview-findings'
import { questionRatesFor, scoreStructureFor } from './results-overview'

export function useFindings(session: () => number | null, scope: () => string | null,
  revision: () => number | undefined, enabled: () => boolean) {
  const response = shallowRef<OverviewFindingsData | null>(null)
  const failed = ref(false)
  const retry = ref(0)
  watch([session, scope, revision, enabled, retry], async ([id, selected, version, available], _, cleanup) => {
    response.value = null
    failed.value = false
    if (id === null || !available) return
    let active = true
    cleanup(() => { active = false })
    try {
      const result = await readFindings(id, selected, version ?? 0)
      if (active) response.value = result
    } catch {
      if (active) failed.value = true
    }
  }, { immediate: true })
  return { response, failed, retry }
}

export function useScoredFindings(results: () => ResultsCenterResponse | null, scope: () => string,
  findings: () => OverviewFindingsData | null) {
  const students = computed(() => (results()?.students ?? []).filter(s => !scope() || s.class_name === scope()))
  const questions = computed<FindingsQuestion[]>(() => {
    const items = results()?.questions ?? []
    const ids = items.map(q => q.question_id)
    const rates = questionRatesFor(students.value, ids)
    const structure = scoreStructureFor(students.value, ids)
    return items.map(q => ({
      questionId: q.question_id, combinedGroup: !!q.combined_group,
      primaryType: null, questionType: null, rate: rates.get(q.question_id) ?? null,
      structure: structure.get(q.question_id)!,
    }))
  })
  const data = computed(() => currentFindings(findings(), questions.value, students.value))
  return { data, questions, students }
}
