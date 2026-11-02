import { computed, onScopeDispose, ref, shallowRef } from 'vue'
import { defineStore } from 'pinia'

import {
  trainingApi,
  type TrainingReadDiagnosis,
  type TrainingDiagnosisRequest,
  type TrainingExamScopeRequest,
  type TrainingStudentScopeRequest,
} from '../api/training'
import { requestWithRefresh } from '../api/display-refresh'

export type TrainingRequestState =
  | 'idle'
  | 'loading'
  | 'ready'
  | 'empty'
  | 'error'

export interface TrainingStudentScopeInput {
  mode: TrainingStudentScopeRequest['mode']
  studentIds: string[]
  classId: string
  classIds: string[]
  scoreRateMin: number | null
  scoreRateMax: number | null
  includeStudentIds: string[]
  excludeStudentIds: string[]
  useHistoricalFallback: boolean
}

export type TrainingStudentScopeUpdate = Pick<
  TrainingStudentScopeInput,
  'mode' | 'studentIds' | 'classId'
> & Partial<Omit<TrainingStudentScopeInput, 'mode' | 'studentIds' | 'classId'>>

export interface TrainingExamScopeInput {
  mode: TrainingExamScopeRequest['mode']
  sessionIds: number[]
  curriculumVolumeId?: string
}

export interface TrainingWorkflowApi {
  diagnoseDisplay(
    body: TrainingDiagnosisRequest,
    signal?: AbortSignal,
    onRefreshing?: (refreshing: boolean) => void,
  ): Promise<TrainingReadDiagnosis>
}

function uniqueText(values: string[]): string[] {
  return [...new Set(values.map((value) => value.trim()).filter(Boolean))].sort()
}

function uniquePositiveIntegers(values: number[]): number[] {
  return [...new Set(values.filter(
    (value) => Number.isSafeInteger(value) && value > 0,
  ))].sort((left, right) => left - right)
}

export const useTrainingStore = defineStore('training', () => {
  const studentScope = ref<TrainingStudentScopeInput>({
    mode: 'all',
    studentIds: [],
    classId: '',
    classIds: [],
    scoreRateMin: null,
    scoreRateMax: null,
    includeStudentIds: [],
    excludeStudentIds: [],
    useHistoricalFallback: true,
  })
  const examScope = ref<TrainingExamScopeInput>({
    mode: 'current',
    sessionIds: [],
  })
  // Diagnosis is a read snapshot, replaced as a whole after each request.
  const diagnosis = shallowRef<TrainingReadDiagnosis | null>(null)
  const analysisState = ref<TrainingRequestState>('idle')
  const errorMessage = ref('')
  // 服务端后台重算期间先展示上次结果；60 次轮询后提示稍后再看。
  const refreshing = ref(false)
  const refreshMessage = ref('')

  let generation = 0
  let diagnosisController: AbortController | null = null
  const diagnosisScopeKey = ref('')
  const diagnosisResults = new Map<string, TrainingReadDiagnosis>()
  let analysisRequest: { key: string; generation: number; promise: Promise<TrainingReadDiagnosis | null> } | null = null
  function onDataWritten(event: Event) {
    const path = String((event as CustomEvent<string>).detail)
    if (/^\/api\/(question-bank|students|sessions|review|training\/(evidence|assessments|submissions))\b/.test(path)) {
      diagnosisResults.clear(); groupDiagnosisCache.clear(); invalidateScopeResults()
    }
  }
  window.addEventListener('api-data-written', onDataWritten)
  onScopeDispose(() => { window.removeEventListener('api-data-written', onDataWritten); stopReading() })
  // Browsing a chapter or returning from its editor reuses the last result.
  // Adoption still makes a fresh request; these previews never authorize a write.
  const groupDiagnosisCache = new Map<string, {
    basis: string; diagnosis: TrainingReadDiagnosis
  }>()
  // API diagnoses are read snapshots, replaced rather than edited.
  // The same snapshot is checked by the store and chapter component.
  const groupDiagnosisBases = new WeakMap<TrainingReadDiagnosis, string>()

  function groupDiagnosisBasis(value: TrainingReadDiagnosis): string {
    let basis = groupDiagnosisBases.get(value)
    if (basis === undefined) {
      basis = JSON.stringify([value.scope, value.exam_scope, value.students, value.knowledge_catalog])
      groupDiagnosisBases.set(value, basis)
    }
    return basis
  }

  function cachedGroupDiagnosis(key: string, basis: TrainingReadDiagnosis): TrainingReadDiagnosis | null {
    const entry = groupDiagnosisCache.get(key)
    if (!entry || entry.basis !== groupDiagnosisBasis(basis)) return null
    return entry.diagnosis
  }

  function rememberGroupDiagnosis(key: string, basis: TrainingReadDiagnosis, value: TrainingReadDiagnosis): void {
    groupDiagnosisCache.delete(key)
    groupDiagnosisCache.set(key, { basis: groupDiagnosisBasis(basis), diagnosis: value })
    while (groupDiagnosisCache.size > 8) groupDiagnosisCache.delete(groupDiagnosisCache.keys().next().value!)
  }

  const hasCurrentDiagnosis = computed(
    () => diagnosis.value !== null && diagnosisScopeKey.value === scopeKey(),
  )
  const knowledgePoints = computed(() => uniqueText(
    diagnosis.value?.students.flatMap(
      (student) => student.weak_points.map(({ knowledge_point }) => knowledge_point),
    ) ?? [],
  ))

  function normalizedStudentScope(): TrainingStudentScopeRequest {
    const studentIds = uniqueText(studentScope.value.studentIds)
    const result: TrainingStudentScopeRequest = {
      mode: studentScope.value.mode,
      student_ids: studentIds,
    }
    if (studentScope.value.scoreRateMin !== null) result.score_rate_min = studentScope.value.scoreRateMin
    if (studentScope.value.scoreRateMax !== null) result.score_rate_max = studentScope.value.scoreRateMax
    const included = uniqueText(studentScope.value.includeStudentIds)
    const excluded = uniqueText(studentScope.value.excludeStudentIds)
    if (included.length) result.include_student_ids = included
    if (excluded.length) result.exclude_student_ids = excluded
    if (!studentScope.value.useHistoricalFallback) result.use_historical_fallback = false
    const classId = studentScope.value.classId.trim()
    const classIds = uniqueText([
      ...studentScope.value.classIds,
      ...(classId ? [classId] : []),
    ])
    if (studentScope.value.mode === 'class' && classIds.length) {
      result.class_ids = classIds
      if (classIds.length === 1) result.class_id = classIds[0]
    }
    return result
  }

  function normalizedExamScope(): TrainingExamScopeRequest {
    return {
      mode: examScope.value.mode,
      session_ids: uniquePositiveIntegers(examScope.value.sessionIds),
      ...(examScope.value.mode === 'semester' ? { curriculum_volume_id: examScope.value.curriculumVolumeId ?? '' } : {}),
    }
  }

  function scopeKey(): string {
    return JSON.stringify({
      scope: normalizedStudentScope(),
      exam_scope: normalizedExamScope(),
    })
  }

  function requestBody(): TrainingDiagnosisRequest {
    const scope = normalizedStudentScope()
    const nextExamScope = normalizedExamScope()
    if ((scope.mode === 'student' || scope.mode === 'selected') && scope.student_ids.length === 0) {
      throw new Error('请至少选择一名学生')
    }
    if (nextExamScope.mode !== 'semester' && nextExamScope.session_ids.length === 0) throw new Error('请至少选择一场考试')
    return {
      scope,
      exam_scope: nextExamScope,
    }
  }

  function invalidateScopeResults(): void {
    generation += 1
    diagnosisController?.abort()
    diagnosisController = null
    diagnosisScopeKey.value = ''
    analysisState.value = 'idle'
    errorMessage.value = ''
    refreshing.value = false
    refreshMessage.value = ''
  }

  function stopReading(): void {
    if (diagnosisController === null) return
    generation += 1
    diagnosisController.abort()
    diagnosisController = null
    analysisRequest = null
    // Keep the displayed snapshot, but resume an interrupted refresh on re-entry.
    diagnosisScopeKey.value = ''
    analysisState.value = diagnosis.value
      ? diagnosis.value.students.some(student => student.weak_points.length > 0) ? 'ready' : 'empty'
      : 'idle'
    refreshing.value = false
    refreshMessage.value = ''
  }

  function setStudentScope(next: TrainingStudentScopeUpdate): void {
    const normalized: TrainingStudentScopeInput = {
      mode: next.mode,
      studentIds: uniqueText(next.studentIds),
      classId: next.classId.trim(),
      classIds: uniqueText(next.classIds ?? []),
      scoreRateMin: next.scoreRateMin ?? null,
      scoreRateMax: next.scoreRateMax ?? null,
      includeStudentIds: uniqueText(next.includeStudentIds ?? []),
      excludeStudentIds: uniqueText(next.excludeStudentIds ?? []),
      useHistoricalFallback: next.useHistoricalFallback !== false,
    }
    if (JSON.stringify(normalized) === JSON.stringify(studentScope.value)) return
    studentScope.value = normalized
    invalidateScopeResults()
  }

  function setExamScope(next: TrainingExamScopeInput): void {
    const normalized: TrainingExamScopeInput = {
      mode: next.mode,
      sessionIds: uniquePositiveIntegers(next.sessionIds),
      ...(next.mode === 'semester' ? { curriculumVolumeId: next.curriculumVolumeId ?? '' } : {}),
    }
    if (JSON.stringify(normalized) === JSON.stringify(examScope.value)) return
    if (normalized.mode === 'semester' && (examScope.value.mode !== 'semester'
      || normalized.curriculumVolumeId !== examScope.value.curriculumVolumeId)) diagnosis.value = null
    examScope.value = normalized
    invalidateScopeResults()
  }

  function analyze(
    api: TrainingWorkflowApi = trainingApi,
  ): Promise<TrainingReadDiagnosis | null> {
    const key = JSON.stringify(requestBody())
    if (analysisRequest?.key === key && analysisRequest.generation === generation && !diagnosisController?.signal.aborted) return analysisRequest.promise
    const cached = diagnosisResults.get(key)
    if (cached) {
      diagnosisController?.abort()
      diagnosis.value = cached; diagnosisScopeKey.value = scopeKey()
      analysisState.value = cached.students.some(student => student.weak_points.length > 0) ? 'ready' : 'empty'
      errorMessage.value = ''; refreshing.value = false; refreshMessage.value = ''
      return Promise.resolve(cached)
    }
    const promise = performAnalyze(api, key)
      .finally(() => { if (analysisRequest?.promise === promise) analysisRequest = null })
    analysisRequest = { key, generation, promise }
    return promise
  }

  async function performAnalyze(
    api: TrainingWorkflowApi = trainingApi,
    cacheKey = '',
  ): Promise<TrainingReadDiagnosis | null> {
    const body = requestBody()
    diagnosisController?.abort()
    const controller = new AbortController()
    diagnosisController = controller
    const requestGeneration = generation
    const requestScopeKey = scopeKey()
    diagnosisScopeKey.value = ''
    analysisState.value = 'loading'
    errorMessage.value = ''
    refreshing.value = false
    refreshMessage.value = ''
    const obsolete = () =>
      controller.signal.aborted
      || requestGeneration !== generation
      || requestScopeKey !== scopeKey()
    try {
      const next = await requestWithRefresh(
        onRefreshing => api.diagnoseDisplay(body, controller.signal, onRefreshing),
        {
          apply: value => {
            // 服务端回的上次结果仍属于当前范围，按就绪处理以展示与出卷依据。
            diagnosis.value = value
            diagnosisScopeKey.value = requestScopeKey
            analysisState.value = value.students.some(
              (student) => student.weak_points.length > 0,
            ) ? 'ready' : 'empty'
          },
          report: (value, exhausted) => {
            refreshing.value = value
            refreshMessage.value = exhausted ? '仍在后台计算，可稍后刷新页面' : ''
          },
          aborted: obsolete,
        },
      )
      if (obsolete()) return null
      diagnosis.value = next
      diagnosisScopeKey.value = requestScopeKey
      analysisState.value = next.students.some(
        (student) => student.weak_points.length > 0,
      ) ? 'ready' : 'empty'
      if (!refreshing.value) {
        diagnosisResults.delete(cacheKey); diagnosisResults.set(cacheKey, next)
        while (diagnosisResults.size > 8) diagnosisResults.delete(diagnosisResults.keys().next().value!)
      }
      return next
    } catch (error) {
      if (
        controller.signal.aborted
        || requestGeneration !== generation
        || requestScopeKey !== scopeKey()
      ) return null
      analysisState.value = 'error'
      errorMessage.value = '薄弱点诊断暂时无法完成，请保留当前范围后重试。'
      throw error
    } finally {
      if (diagnosisController === controller) {
        diagnosisController = null
        refreshing.value = false
      }
    }
  }

  function reset(): void {
    diagnosisResults.clear()
    invalidateScopeResults()
    studentScope.value = {
      mode: 'all',
      studentIds: [],
      classId: '',
      classIds: [],
      scoreRateMin: null,
      scoreRateMax: null,
      includeStudentIds: [],
      excludeStudentIds: [],
      useHistoricalFallback: true,
    }
    examScope.value = { mode: 'current', sessionIds: [] }
    diagnosis.value = null
    groupDiagnosisCache.clear()
  }

  return {
    studentScope,
    examScope,
    diagnosis,
    analysisState,
    errorMessage,
    refreshing,
    refreshMessage,
    hasCurrentDiagnosis,
    cachedGroupDiagnosis,
    groupDiagnosisBasis,
    rememberGroupDiagnosis,
    knowledgePoints,
    setStudentScope,
    setExamScope,
    analyze,
    stopReading,
    reset,
  }
})
