import { computed, reactive, ref, shallowRef, onScopeDispose } from 'vue'
import { defineStore } from 'pinia'
import {
  assemblyApi, fetchAssemblyCandidatePages, fetchAssemblyExams,
  type AssemblyExamBatch, type AssemblyExamItemRef, type AssemblyExamResult,
  type AssemblyAssistantRequest, type AssemblyAssistantResult, type AssemblyDraftMode,
  type AssemblyQuestion, type AssemblyQuestionList, type AssemblyScoreRange, type AssemblySelection,
} from '../api/assembly'
import { onRemoteApiDataWritten } from '../api/client'
import { ApiError } from '../api/errors'
import { subscribeTaskUpdates } from '../api/jobs'
import { examRead } from '../components/question-assembly/entry-reads'
import { useSemesterPublication } from '../features/evidence-scope/use-semester-publication'

const INITIAL_PAGE_SIZE = 4
const PAGE_SIZE = 12
type ExamState = 'idle' | 'loading' | 'ready' | 'error'

export const useAssemblyAssistantStore = defineStore('assembly-assistant', () => {
  const filters = reactive<AssemblyAssistantRequest>({
    class_id: '', class_ids: [],
    session_ids: [],
    curriculum_volume_id: '', chapter_id: '', teaching_progress_chapter_id: '', target_keys: null, source_exam_item: null,
    question_type: '', difficulty_min: 1, difficulty_max: 8,
    relative_difficulty: '', single_only: false, shenzhen_only: false, entrance_only: false,
    exclude_exam_originals: true, exclude_recent: true,
  })
  const result = shallowRef<AssemblyAssistantResult | null>(null)
  const classWeaknesses = shallowRef<AssemblyAssistantResult['weaknesses'] | null>(null)
  const roster = shallowRef<string[]>([])
  const examBatch = shallowRef<AssemblyExamBatch | null>(null)
  const batchState = ref<ExamState>('idle')
  const subset = shallowRef<AssemblyExamResult | null>(null)
  const subsetFailed = ref(false)
  const readingBatch = ref(false)
  const readingSubset = ref(false)
  const readingBasis = computed(() => readingBatch.value || readingSubset.value)
  const examPublicationPending = ref(false)
  const candidatePublicationPending = ref(false)
  const publicationPending = computed(() => examPublicationPending.value || candidatePublicationPending.value)
  let subsetController: AbortController | undefined
  const publication = computed(() => examBatch.value?.publication ?? null)
  const includedView = computed<AssemblyExamResult | null>(() => {
    const batch = examBatch.value
    const classes = filters.class_ids ?? []
    if (!batch || !classes.length) return null
    if (classes.length === roster.value.length) return batch
    const id = classes[0]!
    return classes.length === 1 && batch.class_views && Object.hasOwn(batch.class_views, id)
      ? batch.class_views[id]! : null
  })
  const examResult = computed(() => includedView.value ?? subset.value)
  const examState = computed<ExamState>(() => {
    if (batchState.value !== 'ready') return batchState.value
    if (subsetFailed.value) return 'error'
    if (examResult.value) return 'ready'
    return examPublicationPending.value && !readingSubset.value ? 'idle' : 'loading'
  })
  const examUsable = computed(() => examState.value === 'ready'
    && (!examPublicationPending.value || Boolean(examResult.value?.exams.length)))
  const scoreRange = ref<AssemblyScoreRange>([0, 70])
  const draftMode = ref<AssemblyDraftMode>('consolidate')
  const useGlobalLimit = ref(false)
  const sort = ref<'weak' | 'rate' | 'priority'>('priority')
  let examController: AbortController | null = null
  let examSerial = 0
  const questions = shallowRef<AssemblyQuestion[]>([])
  const state = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
  const message = ref('')
  const appliedKey = ref('')
  const visibleCount = ref(INITIAL_PAGE_SIZE)
  const loadingMore = ref(false)
  const waiting = ref(false)
  const previewCache = new Map<number, AssemblyQuestion>()
  const resultCache = new Map<string, AssemblyAssistantResult>()
  const cacheVersion = ref(0)
  let stopUpdates: (() => void) | undefined
  let scheduled: ReturnType<typeof setTimeout> | undefined
  let serial = 0
  let controller: AbortController | null = null
  const requestKey = computed(() => JSON.stringify(filters))
  const isStale = computed(() => Boolean(result.value) && appliedKey.value !== requestKey.value)
  const canSearch = computed(() => examUsable.value && state.value !== 'loading')
  const hasMore = computed(() => visibleCount.value < (result.value?.candidates.length ?? 0))
  const selectedKey = computed(() => filters.target_keys?.[0] ?? result.value?.selected_target_keys[0] ?? '')

  function invalidatePages() {
    cacheVersion.value++
    previewCache.clear()
    resultCache.clear()
  }

  function onWrite(path: string) {
    if (path.startsWith('/api/question-bank/') || path.startsWith('/api/training/')
      || path.startsWith('/api/sessions/') || path.startsWith('/api/students')) invalidatePages()
  }
  const onLocalWrite = (event: Event) => onWrite(String((event as CustomEvent).detail))
  if (typeof window !== 'undefined') {
    window.addEventListener('api-data-written', onLocalWrite)
    const unsubscribe = onRemoteApiDataWritten(onWrite)
    onScopeDispose(() => {
      window.removeEventListener('api-data-written', onLocalWrite)
      unsubscribe()
    })
  }

  function cancelCandidateRead(): void {
    clearTimeout(scheduled)
    waiting.value = false
    serial += 1
    controller?.abort()
    loadingMore.value = false
  }

  function cancelExamRead(): void {
    examSerial += 1
    examController?.abort()
    readingBatch.value = false
  }

  function stopReading(): void {
    stopUpdates?.()
    stopUpdates = undefined
    if (state.value !== 'ready' || waiting.value || publicationPending.value) appliedKey.value = ''
    if (readingBasis.value || examPublicationPending.value) batchState.value = 'idle'
    cancelCandidateRead()
    cancelExamRead()
    cancelSubset()
    examPublicationPending.value = false
    candidatePublicationPending.value = false
    state.value = result.value ? 'ready' : 'idle'
  }
  onScopeDispose(stopReading)

  function cancelSubset(clear = true): void {
    subsetController?.abort()
    subsetController = undefined
    readingSubset.value = false
    if (clear) subset.value = null
    subsetFailed.value = false
  }

  function clearCandidates(): void {
    cancelCandidateRead()
    candidatePublicationPending.value = false
    result.value = null
    classWeaknesses.value = null
    questions.value = []
    appliedKey.value = ''
    state.value = 'idle'
    message.value = ''
  }

  function resetBasis(): void {
    cancelExamRead()
    cancelSubset()
    examPublicationPending.value = false
    examBatch.value = null
    batchState.value = 'idle'
    invalidatePages()
    filters.target_keys = null
    filters.source_exam_item = null
    filters.relative_difficulty = ''
    clearCandidates()
  }

  function setRoster(classes: string[]): void {
    if (JSON.stringify(classes) !== JSON.stringify(roster.value)) {
      resetBasis()
      roster.value = [...classes]
    }
    selectClasses(classes)
  }

  function setVolume(volume: string): void {
    if (volume === filters.curriculum_volume_id) return
    filters.curriculum_volume_id = volume
    resetBasis()
  }

  function selectClasses(ids: string[]): void {
    const classes = roster.value.filter(id => ids.includes(id))
    if (JSON.stringify(classes) === JSON.stringify(filters.class_ids)) return
    cancelSubset()
    clearCandidates()
    filters.class_ids = classes
    filters.class_id = classes[0] ?? ''
    filters.target_keys = null
    filters.source_exam_item = null
    filters.relative_difficulty = ''
    if (examBatch.value && !includedView.value) void loadSubset()
  }

  function cacheSignature(body: AssemblyAssistantRequest): string {
    return JSON.stringify({
      class_id: body.class_id, class_ids: body.class_ids, session_ids: body.session_ids, curriculum_volume_id: body.curriculum_volume_id,
      publication: body.publication ?? publication.value,
      source_exam_item: body.source_exam_item ?? null,
      relative_difficulty: body.relative_difficulty, single_only: body.single_only,
      shenzhen_only: body.shenzhen_only, entrance_only: body.entrance_only,
      chapter_id: body.chapter_id, question_type: body.question_type,
      teaching_progress_chapter_id: body.teaching_progress_chapter_id,
      difficulty_min: body.difficulty_min, difficulty_max: body.difficulty_max,
      exclude_exam_originals: body.exclude_exam_originals, exclude_recent: body.exclude_recent,
      recent_activity_count: body.recent_activity_count, purpose: body.purpose,
    })
  }

  function requestSnapshot(targetKeys: AssemblyAssistantRequest['target_keys'] = filters.target_keys): AssemblyAssistantRequest {
    return {
      ...filters,
      class_ids: filters.class_ids ? [...filters.class_ids] : undefined,
      session_ids: [],
      publication: publication.value,
      target_keys: targetKeys ? [...targetKeys] : targetKeys,
    }
  }

  function rememberResult(body: AssemblyAssistantRequest, next: AssemblyAssistantResult): void {
    const key = `${cacheSignature(body)}|${next.selected_target_keys.join(',')}`
    resultCache.delete(key)
    resultCache.set(key, next)
    while (resultCache.size > 80) resultCache.delete(resultCache.keys().next().value!)
  }

  function rememberPreviews({ items, missing_question_ids }: AssemblyQuestionList) {
    for (const id of missing_question_ids) previewCache.delete(id)
    for (const item of items) {
      previewCache.delete(item.id)
      previewCache.set(item.id, item)
    }
    while (previewCache.size > 480) previewCache.delete(previewCache.keys().next().value!)
  }

  const prefetchScope = computed(() => cacheVersion.value + cacheSignature({ ...filters, source_exam_item: null }))

  async function prefetchPages(targets: AssemblySelection[], signal: AbortSignal): Promise<boolean> {
    const scope = prefetchScope.value
    const request = requestSnapshot()
    const selections: AssemblySelection[] = []
    for (const target of targets) {
      const key = `${cacheSignature({ ...request, ...target })}|${target.target_keys?.[0]}`
      if (resultCache.has(key)) continue
      selections.push(target)
      if (selections.length === 3) break
    }
    if (!selections.length) return false
    try {
      let pending = false
      const { pages, previews } = await fetchAssemblyCandidatePages(
        request, selections, INITIAL_PAGE_SIZE, signal, marked => { pending = marked },
      )
      if (signal.aborted || scope !== prefetchScope.value || publicationPending.value) return false
      if (pending) {
        candidatePublicationPending.value = true
        return false
      }
      rememberPreviews(previews)
      for (const [i, page] of pages.entries()) {
        const selection = selections[i]!
        if (page.selected_target_keys[0] !== selection.target_keys?.[0]) return false
        rememberResult({ ...request, ...selection }, page)
      }
      return selections.length === 3
    } catch (error) {
      // A speculative failure must not replace the active selection or its error.
      if (!signal.aborted && scope === prefetchScope.value && error instanceof ApiError
        && error.code === 'assembly_publication_changed') candidatePublicationPending.value = true
      return false
    }
  }

  async function selectSkill(key: string, source?: AssemblyExamItemRef): Promise<void> {
    const previous = filters.source_exam_item
    if (selectedKey.value === key && filters.target_keys?.length === 1
      && previous?.session_id === source?.session_id && previous?.question_id === source?.question_id
      && (state.value === 'loading' || (result.value && !isStale.value && state.value === 'ready'))) return
    filters.target_keys = [key]
    filters.source_exam_item = source ? { session_id: source.session_id, question_id: source.question_id } : null
    const cached = publicationPending.value ? undefined : resultCache.get(`${cacheSignature(filters)}|${key}`)
    await search(true, cached)
  }

  function scheduleSearch(delay = 250): void {
    if (!examUsable.value || (!result.value && state.value !== 'loading' && !waiting.value)) return
    cancelCandidateRead()
    state.value = result.value ? 'ready' : 'idle'
    waiting.value = true
    scheduled = setTimeout(() => void search(true), delay)
  }

  async function previewsFor(ids: number[], signal?: AbortSignal): Promise<AssemblyQuestion[]> {
    const missing = ids.filter(id => !previewCache.has(id))
    if (missing.length) {
      const version = cacheVersion.value
      const resolved = await assemblyApi.resolveQuestions(missing, signal)
      if (signal?.aborted || version !== cacheVersion.value) return []
      rememberPreviews(resolved)
    }
    return ids.flatMap(id => previewCache.get(id) ?? [])
  }

  function showPage(value: AssemblyAssistantResult, count: number, resolved: AssemblyQuestion[]): void {
    classWeaknesses.value = value.weaknesses
    if (JSON.stringify(filters.target_keys) !== JSON.stringify(value.selected_target_keys)) {
      filters.target_keys = [...value.selected_target_keys]
    }
    appliedKey.value = requestKey.value
    result.value = value
    questions.value = resolved
    visibleCount.value = count
    state.value = 'ready'
    message.value = resolved.length < Math.min(count, value.candidates.length)
      ? '部分候选题已不可用，可更新候选题重新筛选。' : ''
  }

  async function search(reusePreviews = false, cached?: AssemblyAssistantResult): Promise<void> {
    if (!examUsable.value) return
    cancelCandidateRead()
    const token = serial
    if (!reusePreviews) invalidatePages()
    const version = cacheVersion.value
    const key = requestKey.value
    const count = appliedKey.value === key ? visibleCount.value : INITIAL_PAGE_SIZE
    // Apply a complete page in the selection event. A loading tick would
    // unmount all four cards before Vue sees the replacement questions.
    if (cached) {
      const page = cached.candidates.slice(0, count)
      const resolved = page.flatMap(item => previewCache.get(item.question_id) ?? [])
      if (resolved.length === page.length) {
        showPage(cached, count, resolved)
        return
      }
    }
    controller = new AbortController()
    const signal = controller.signal
    const body = requestSnapshot()
    state.value = 'loading'
    message.value = ''
    const obsolete = () => signal.aborted || token !== serial || key !== requestKey.value
    try {
      let pending = false
      let value = cached
      if (!value) {
        const selection = { target_keys: body.target_keys, source_exam_item: body.source_exam_item }
        const response = await fetchAssemblyCandidatePages(
          body, [selection], INITIAL_PAGE_SIZE, signal, marked => { pending = marked },
        )
        if (obsolete()) return
        if (version !== cacheVersion.value) return search(true)
        value = response.pages[0]!
        rememberPreviews(response.previews)
      }
      const ids = value.candidates.slice(0, count).map(item => item.question_id)
      const resolved = cached || count > INITIAL_PAGE_SIZE ? await previewsFor(ids, signal)
        : ids.flatMap(id => previewCache.get(id) ?? [])
      if (obsolete()) return
      if (version !== cacheVersion.value) return search(true)
      candidatePublicationPending.value = pending
      if (pending) resultCache.clear()
      else rememberResult(body, value)
      showPage(value, count, resolved)
    } catch (error) {
      if (obsolete()) return
      if (error instanceof ApiError && error.code === 'assembly_publication_changed') {
        candidatePublicationPending.value = true
        state.value = result.value ? 'ready' : 'idle'
        return
      }
      state.value = 'error'
      message.value = error instanceof ApiError && error.code === 'assembly_assistant_scope_invalid'
        ? '请确认已学到的章节或专项范围，再重新查看班级学情。'
        : '暂时无法取得班级学情或候选题，当前选择已保留，请稍后重试。'
    }
  }

  async function loadMore(): Promise<void> {
    if (!hasMore.value || isStale.value || loadingMore.value || state.value !== 'ready') return
    const token = serial
    const key = requestKey.value
    if (!controller || controller.signal.aborted) controller = new AbortController()
    const signal = controller.signal
    const nextCount = visibleCount.value + PAGE_SIZE
    const current = result.value!
    const ids = current.candidates.slice(visibleCount.value, nextCount).map(item => item.question_id)
    loadingMore.value = true
    message.value = ''
    try {
      const next = await previewsFor(ids, signal)
      if (token !== serial || key !== requestKey.value || signal.aborted || result.value !== current) return
      questions.value = [...questions.value, ...next]
      visibleCount.value = nextCount
      if (next.length < ids.length) message.value = '部分候选题已不可用，可更新候选题重新筛选。'
    } catch { if (token === serial) message.value = '后续题目暂时无法读取，已显示的题目保留，可重试。' }
    finally { if (token === serial) loadingMore.value = false }
  }

  async function loadSubset(): Promise<void> {
    const batch = examBatch.value
    const classes = filters.class_ids ?? []
    if (!batch || includedView.value || !classes.length) return
    cancelSubset(false)
    const request = new AbortController()
    subsetController = request
    readingSubset.value = true
    try {
      let pending = false
      const next = await fetchAssemblyExams(classes, filters.curriculum_volume_id, request.signal, marked => { pending = marked },
        { roster_class_ids: roster.value, publication: batch.publication })
      if (request.signal.aborted) return
      if (pending) examPublicationPending.value = true
      if (!pending || next.exams.length || !subset.value) subset.value = next
    } catch (error) {
      if (request.signal.aborted) return
      if (error instanceof ApiError && error.code === 'assembly_publication_changed') examPublicationPending.value = true
      else subsetFailed.value = true
    } finally {
      if (subsetController === request) readingSubset.value = false
    }
  }

  async function loadExams(): Promise<void> {
    if (readingBatch.value) return
    cancelExamRead()
    const classIds = roster.value
    const volumeId = filters.curriculum_volume_id
    if (!classIds.length || !volumeId) { batchState.value = 'idle'; return }
    // A completely warmed list no longer relies on a foreground request
    // discovering a publication change via HTTP 409.
    stopUpdates ??= subscribeTaskUpdates(updates => {
      if (!updates) return
      if (updates.some(([kind]) => kind === 'question-bank')) invalidatePages()
      if (!publicationPending.value && updates.some(([kind, id]) =>
        kind === 'semester-mastery' && id === filters.curriculum_volume_id)) {
        invalidatePages()
        void loadExams()
      }
    })
    const token = examSerial
    examController = new AbortController()
    const signal = examController.signal
    const examAborted = () => signal.aborted || token !== examSerial
    readingBatch.value = true
    batchState.value = examBatch.value ? 'ready' : 'loading'
    try {
      const { value, pending } = examRead.take(classIds, volumeId) ?? await examRead.read(signal, classIds, volumeId)
      if (examAborted()) return
      examPublicationPending.value = pending
      if (pending && !value.exams.length && examBatch.value) return
      if ((examBatch.value && value.publication !== examBatch.value.publication)
        || (!pending && candidatePublicationPending.value)) {
        cancelCandidateRead()
        classWeaknesses.value = null
        candidatePublicationPending.value = false
        appliedKey.value = ''
        state.value = result.value ? 'ready' : 'idle'
        invalidatePages()
      }
      cancelSubset(false)
      examBatch.value = value
      batchState.value = 'ready'
      if (!includedView.value && (!pending || value.exams.length)) void loadSubset()
    } catch {
      if (examAborted()) return
      batchState.value = 'error'
    } finally {
      if (!examAborted()) readingBatch.value = false
    }
  }

  useSemesterPublication(
    () => publicationPending.value ? filters.curriculum_volume_id : null,
    () => readingBasis.value || state.value === 'loading',
    () => { void loadExams() },
  )

  return { filters, result, questions, state, message, isStale, canSearch, waiting, visibleCount, loadingMore, hasMore, selectedKey, setRoster, selectClasses, setVolume, selectSkill, scheduleSearch, search, loadMore, previewsFor,
    examResult, examState, publication, classWeaknesses, scoreRange, sort, draftMode, useGlobalLimit,
    loadExams, publicationPending, readingBasis, stopReading, prefetchScope, prefetchPages }
})
