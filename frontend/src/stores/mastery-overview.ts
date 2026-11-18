import { defineStore } from 'pinia'
import { computed, onScopeDispose, ref, shallowRef } from 'vue'
import { fetchStudents, type StudentSummary } from '../api/students'
import { ApiError } from '../api/errors'
import { trainingApi, type TrainingKeyStepTypeStatsResponse, type TrainingOverview, type TrainingOverviewNode, type TrainingOverviewExamQuestion } from '../api/training'
import { loadEvidenceScope, saveEvidenceScope, semesterEvidenceQuery } from '../features/evidence-scope/session'
import { useSemesterPublication } from '../features/evidence-scope/use-semester-publication'

export const useMasteryOverviewStore = defineStore('mastery-overview', () => {
  const overview = shallowRef<TrainingOverview | null>(null)
  const loadState = ref<'idle' | 'loading' | 'ready' | 'error' | 'stale-error'>('idle')
  const errorMessage = ref('')
  const pendingOverviewVolume = ref<string | null>(null)
  const publicationPending = computed(() => pendingOverviewVolume.value !== null)
  const scopeSelection = ref('all')
  const students = shallowRef<StudentSummary[]>([])
  const studentsError = ref(false)
  let rosterRequest: Promise<void> | null = null
  let controller: AbortController | null = null
  let resultKey = ''
  let requestKey = ''
  let request: Promise<void> | null = null
  let pendingView: 'full' | 'summary' = 'full'
  let pendingPersistScope = true
  const results = new Map<string, TrainingOverview>()
  function invalidate(event: Event) {
    const path = (event as CustomEvent<string>).detail
    if (/^\/api\/(question-bank|students|sessions|review|training\/(evidence|assessments|submissions))\b/.test(path)) {
      stopReading()
      results.clear(); resultKey = ''; keyStepKey = ''
      loadState.value = overview.value ? 'stale-error' : 'error'
      errorMessage.value = '数据已更新，请重新读取学情。'
    }
  }
  window.addEventListener('api-data-written', invalidate)
  onScopeDispose(() => { stopReading(); window.removeEventListener('api-data-written', invalidate) })

  async function load(
    volumeId: string | null, force = false, persistScope = true, view: 'full' | 'summary' = 'full',
  ): Promise<void> {
    if (!volumeId) {
      stopReading()
      overview.value = null; loadState.value = 'idle'; resultKey = ''
      return
    }
    const scopeKey = JSON.stringify([volumeId, scopeSelection.value])
    const key = view === 'full' ? scopeKey : `${scopeKey}:summary`
    const scope = scopeSelection.value === 'all' ? { mode: 'all' as const }
      : { mode: 'class' as const, class_id: scopeSelection.value, class_ids: [scopeSelection.value] }
    const query = semesterEvidenceQuery(scope, volumeId)
    if (persistScope) saveEvidenceScope(query)
    if (!force && key === resultKey && loadState.value === 'ready' && results.get(key) === overview.value) return
    if (key === requestKey && request && !controller?.signal.aborted) return request
    controller?.abort()
    const cached = results.get(scopeKey) ?? results.get(key)
    if (!force && cached) {
      overview.value = cached; resultKey = key; loadState.value = 'ready'
      pendingOverviewVolume.value = null; errorMessage.value = ''
      return
    }
    const current = new AbortController()
    controller = current
    requestKey = key
    if (resultKey !== key) {
      overview.value = null
      pendingOverviewVolume.value = null
    }
    loadState.value = 'loading'
    errorMessage.value = ''
    request = (async () => {
      try {
        let pending = false
        const value = await trainingApi.overview(
          { scope: { student_ids: [], ...query.scope },
            exam_scope: { session_ids: [], ...query.exam_scope },
            ...(view === 'summary' ? { include_student_detail: false } : {}) },
          current.signal, marked => { pending = marked },
        )
        if (current.signal.aborted) return
        overview.value = value
        resultKey = key
        pendingView = view
        pendingPersistScope = persistScope
        pendingOverviewVolume.value = pending ? volumeId : null
        loadState.value = 'ready'
        if (pending) {
          results.delete(scopeKey)
          results.delete(`${scopeKey}:summary`)
        } else {
          results.delete(key); results.set(key, value)
          while (results.size > 16) results.delete(results.keys().next().value!)
        }
      } catch {
        if (current.signal.aborted) return
        loadState.value = overview.value ? 'stale-error' : 'error'
        errorMessage.value = '学情总览暂时无法读取，请稍后重试。'
      } finally {
        if (controller === current) {
          controller = null; request = null; requestKey = ''
        }
      }
    })()
    return request
  }
  async function loadStudents() {
    if (rosterRequest) return rosterRequest
    if (students.value.length && !studentsError.value) return
    rosterRequest = (async () => {
      try { students.value = await fetchStudents(); studentsError.value = false }
      catch { studentsError.value = true }
      finally { rosterRequest = null }
    })()
    return rosterRequest
  }
  function restoreScope() {
    const saved = loadEvidenceScope()?.scope
    const classes = saved?.class_ids?.length ? saved.class_ids : saved?.class_id ? [saved.class_id] : []
    scopeSelection.value = saved?.mode === 'class' && classes.length === 1 ? classes[0]! : 'all'
  }
  function peek(volumeId: string | null, includeKeySteps = false, view: 'full' | 'summary' = 'full') {
    restoreScope()
    if (includeKeySteps) ensureKeySteps(volumeId, keyStepPublicationPending.value)
    return load(volumeId, false, false, view)
  }
  function activate(volumeId: string | null) {
    restoreScope()
    void loadStudents()
    void load(volumeId)
  }
  function selectScope(selection: string, volumeId: string | null) {
    scopeSelection.value = selection
    if (keyStepKey) ensureKeySteps(volumeId)
    void load(volumeId)
  }

  function refresh(volumeId: string | null) {
    if (keyStepKey) ensureKeySteps(volumeId, true)
    return load(volumeId, true)
  }

  // ---- 题卡考情（只读派生数据） ----

  const typeNodeByKey = computed(() => {
    const map = new Map<string, TrainingOverviewNode>()
    for (const node of overview.value?.nodes ?? []) {
      if (node.kind === 'type') map.set(node.knowledge_key, node)
    }
    return map
  })

  const examUsesByQuestion = computed(() => {
    const map = new Map<number, { session: string; label: string; rate: number | null }[]>()
    const seen = new Map<number, Set<string>>()
    const add = (item: TrainingOverviewExamQuestion | null | undefined) => {
      if (!item) return
      const id = item.bank_question_id ?? 0
      if (id <= 0) return
      const session = item.session_name.replace(/学情反馈$/, '') || item.session_name
      const key = String(item.session_id)
      let keys = seen.get(id)
      if (!keys) { keys = new Set(); seen.set(id, keys) }
      if (keys.has(key)) return
      keys.add(key)
      const rows = map.get(id) ?? []
      rows.push({ session, label: item.question_label, rate: item.class_rate })
      map.set(id, rows)
    }
    for (const node of overview.value?.nodes ?? []) {
      if (node.kind !== 'type') continue
      add(node.typical_question)
      for (const item of node.other_questions ?? []) add(item)
    }
    return map
  })

  const keyStepStats = shallowRef<TrainingKeyStepTypeStatsResponse | null>(null)
  const keyStepState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const pendingKeyStepVolume = ref<string | null>(null)
  const keyStepPublicationPending = computed(() => pendingKeyStepVolume.value !== null)
  let keyStepController: AbortController | null = null
  let keyStepKey = ''

  function ensureKeySteps(volumeId: string | null, force = false) {
    if (!volumeId) {
      keyStepController?.abort()
      keyStepStats.value = null
      keyStepState.value = 'idle'
      pendingKeyStepVolume.value = null
      keyStepKey = ''
      return
    }
    const key = JSON.stringify([volumeId, scopeSelection.value])
    if (key === keyStepKey && (keyStepState.value === 'loading' || (!force && keyStepState.value === 'ready'))) return
    keyStepController?.abort()
    const current = new AbortController()
    keyStepController = current
    if (key !== keyStepKey) {
      keyStepStats.value = null
      pendingKeyStepVolume.value = null
    }
    keyStepKey = key
    const scope = scopeSelection.value === 'all' ? { mode: 'all' as const }
      : { mode: 'class' as const, class_id: scopeSelection.value, class_ids: [scopeSelection.value] }
    const query = semesterEvidenceQuery(scope, volumeId)
    keyStepState.value = 'loading'
    let pending = false
    trainingApi.keyStepTypeStats(
      { scope: { student_ids: [], ...query.scope },
        exam_scope: { session_ids: [], ...query.exam_scope } },
      current.signal, marked => { pending = marked },
    ).then(value => {
      if (current.signal.aborted) return
      keyStepStats.value = value
      pendingKeyStepVolume.value = pending ? volumeId : null
      keyStepState.value = 'ready'
    }).catch(error => {
      if (current.signal.aborted) return
      if (error instanceof ApiError && error.code === 'training_mastery_pending') {
        pendingKeyStepVolume.value = volumeId
        keyStepState.value = 'ready'
      } else {
        keyStepState.value = 'error'
      }
    })
  }

  function stopReading(): void {
    controller?.abort()
    controller = null; request = null; requestKey = ''
    if (loadState.value === 'loading') loadState.value = overview.value ? 'ready' : 'idle'
    pendingOverviewVolume.value = null
    keyStepController?.abort()
    keyStepController = null
    if (keyStepState.value === 'loading' || pendingKeyStepVolume.value) {
      keyStepKey = ''
      keyStepState.value = 'idle'
    }
    pendingKeyStepVolume.value = null
  }

  useSemesterPublication(
    () => pendingOverviewVolume.value,
    () => loadState.value === 'loading',
    () => { void load(pendingOverviewVolume.value, true, pendingPersistScope, pendingView) },
  )
  useSemesterPublication(
    () => pendingKeyStepVolume.value,
    () => keyStepState.value === 'loading',
    () => ensureKeySteps(pendingKeyStepVolume.value, true),
  )

  return { overview, loadState, errorMessage, publicationPending, scopeSelection, students, studentsError,
    typeNodeByKey, examUsesByQuestion, keyStepStats, keyStepState, keyStepPublicationPending,
    load, loadStudents, peek, activate, selectScope, ensureKeySteps, refresh, stopReading }
})
