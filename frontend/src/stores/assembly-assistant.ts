import { computed, reactive, ref, shallowRef, onScopeDispose } from 'vue'
import { defineStore } from 'pinia'
import { assemblyApi, fetchAssemblyCandidates, fetchAssemblyExams, type AssemblyExamResult, type AssemblyAssistantRequest, type AssemblyAssistantResult, type AssemblyQuestion } from '../api/assembly'
import { ApiError } from '../api/errors'
import { requestWithRefresh } from '../api/display-refresh'

const STORAGE_KEY = 'ai-grading:assembly-assistant-filters:v1'
const INITIAL_PAGE_SIZE = 4
const PAGE_SIZE = 12

export const useAssemblyAssistantStore = defineStore('assembly-assistant', () => {
  let previous: Partial<AssemblyAssistantRequest> = {}
  try { previous = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '{}') ?? {} } catch { /* Empty preferences. */ }
  const filters = reactive<AssemblyAssistantRequest>({
    class_id: typeof previous.class_id === 'string' ? previous.class_id : '',
    class_ids: Array.isArray(previous.class_ids) ? previous.class_ids : previous.class_id ? [previous.class_id] : [],
    session_ids: [],
    curriculum_volume_id: '', chapter_id: '', teaching_progress_chapter_id: '', target_keys: null,
    question_type: '', difficulty_min: 1, difficulty_max: 8,
    exclude_exam_originals: true, exclude_recent: true,
  })
  const result = shallowRef<AssemblyAssistantResult | null>(null)
  const examResult = shallowRef<AssemblyExamResult | null>(null)
  const examState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
  // 服务端按上次结果先返回并在后台重算；重算期间加入、换一题、排序、移出
  // 保持可用（保存时服务端复查组卷规则），只有快速起草等重算完成。
  const refreshing = ref(false)
  const refreshMessage = ref('')
  const threshold = ref(70)
  const sort = ref<'weak' | 'rate'>('weak')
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
  let scheduled: ReturnType<typeof setTimeout> | undefined
  let serial = 0
  let controller: AbortController | null = null
  const requestKey = computed(() => JSON.stringify(filters))
  const isStale = computed(() => Boolean(result.value) && appliedKey.value !== requestKey.value)
  const canSearch = computed(() => Boolean((filters.class_ids?.length || filters.class_id) && filters.curriculum_volume_id) && state.value !== 'loading')
  const hasMore = computed(() => visibleCount.value < (result.value?.candidates.length ?? 0))
  const selectedKey = computed(() => filters.target_keys?.[0] ?? result.value?.selected_target_keys[0] ?? '')

  function cancelScheduled(): void { clearTimeout(scheduled); waiting.value = false }
  function stopReading(): void {
    if (state.value === 'loading' || waiting.value || refreshing.value) appliedKey.value = ''
    cancelScheduled()
    serial += 1
    examSerial += 1
    controller?.abort()
    examController?.abort()
    if (examState.value === 'loading') examState.value = 'idle'
    state.value = result.value ? 'ready' : 'idle'
    loadingMore.value = false
    refreshing.value = false
    refreshMessage.value = ''
  }
  onScopeDispose(stopReading)

  function changeScope(patch: Partial<Pick<AssemblyAssistantRequest, 'class_id' | 'class_ids' | 'curriculum_volume_id' | 'chapter_id' | 'teaching_progress_chapter_id'>>): void {
    if (Object.entries(patch).every(([key, value]) => JSON.stringify(filters[key as keyof AssemblyAssistantRequest]) === JSON.stringify(value))) return
    if (patch.class_ids !== undefined || patch.class_id !== undefined || patch.curriculum_volume_id !== undefined) {
      examSerial += 1
      examController?.abort()
      examResult.value = null
      examState.value = 'idle'
    }
    controller?.abort()
    cancelScheduled()
    serial += 1
    refreshing.value = false
    refreshMessage.value = ''
    Object.assign(filters, patch, { target_keys: null })
    if (patch.class_ids) filters.class_id = patch.class_ids[0] ?? ''
    else if (patch.class_id !== undefined) filters.class_ids = patch.class_id ? [patch.class_id] : []
    result.value = null
    questions.value = []
    previewCache.clear()
    resultCache.clear()
    loadingMore.value = false
    state.value = 'idle'
    message.value = ''
  }

  function cacheSignature(body: AssemblyAssistantRequest): string {
    return JSON.stringify({
      class_id: body.class_id, class_ids: body.class_ids, session_ids: body.session_ids, curriculum_volume_id: body.curriculum_volume_id,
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
      target_keys: targetKeys ? [...targetKeys] : targetKeys,
    }
  }

  function rememberResult(body: AssemblyAssistantRequest, next: AssemblyAssistantResult): void {
    resultCache.set(`${cacheSignature(body)}|${next.selected_target_keys.join(',')}`, next)
    while (resultCache.size > 80) resultCache.delete(resultCache.keys().next().value!)
  }

  async function applyCached(next: AssemblyAssistantResult): Promise<void> {
    cancelScheduled()
    controller?.abort()
    refreshing.value = false
    refreshMessage.value = ''
    const token = ++serial
    controller = new AbortController()
    const ids = next.candidates.slice(0, INITIAL_PAGE_SIZE).map(item => item.question_id)
    const resolved = await resolvePreviews(ids, controller.signal)
    if (token !== serial) return
    result.value = next
    questions.value = resolved
    visibleCount.value = INITIAL_PAGE_SIZE
    appliedKey.value = requestKey.value
    state.value = 'ready'
    loadingMore.value = false
    message.value = resolved.length < ids.length ? '部分候选题已不可用，可更新候选题重新筛选。' : ''
  }

  async function selectSkill(key: string): Promise<void> {
    if (selectedKey.value === key && (filters.target_keys ?? result.value?.selected_target_keys ?? []).length === 1) return
    filters.target_keys = [key]
    const cached = resultCache.get(`${cacheSignature(filters)}|${key}`)
    if (cached) await applyCached(cached)
    else await search(true)
  }

  function scheduleSearch(delay = 250): void {
    if (!result.value) return
    cancelScheduled()
    controller?.abort()
    serial += 1
    state.value = 'ready'
    loadingMore.value = false
    waiting.value = true
    refreshing.value = false
    refreshMessage.value = ''
    scheduled = setTimeout(() => void search(true), delay)
  }

  async function resolvePreviews(ids: number[], signal: AbortSignal): Promise<AssemblyQuestion[]> {
    const missing = ids.filter(id => !previewCache.has(id))
    if (missing.length) {
      const resolved = await assemblyApi.resolveQuestions(missing, signal)
      if (signal.aborted) return []
      resolved.items.forEach(item => previewCache.set(item.id, item))
      // Bound in-memory rich content while navigating a large candidate pool.
      while (previewCache.size > 480) previewCache.delete(previewCache.keys().next().value!)
    }
    return ids.flatMap(id => previewCache.get(id) ?? [])
  }

  async function previewsFor(ids: number[], signal?: AbortSignal): Promise<AssemblyQuestion[]> {
    const missing = ids.filter(id => !previewCache.has(id))
    if (missing.length) {
      const resolved = await assemblyApi.resolveQuestions(missing, signal)
      if (signal?.aborted) return []
      resolved.items.forEach(item => previewCache.set(item.id, item))
      while (previewCache.size > 480) previewCache.delete(previewCache.keys().next().value!)
    }
    return ids.flatMap(id => previewCache.get(id) ?? [])
  }

  async function search(reusePreviews = false): Promise<void> {
    if (!(filters.class_ids?.length || filters.class_id) || !filters.curriculum_volume_id) return
    cancelScheduled()
    const token = ++serial
    controller?.abort()
    controller = new AbortController()
    const signal = controller.signal
    if (!reusePreviews) {
      previewCache.clear()
      resultCache.clear()
    }
    loadingMore.value = false
    const body = requestSnapshot()
    const key = JSON.stringify(body)
    state.value = 'loading'
    message.value = ''
    refreshing.value = false
    refreshMessage.value = ''
    const refreshAborted = () => signal.aborted || token !== serial
    let resolved: AssemblyQuestion[] = []
    try {
      const next = await requestWithRefresh(
        onRefreshing => fetchAssemblyCandidates(body, signal, onRefreshing),
        {
          apply: async value => {
            if (refreshAborted()) return
            rememberResult(body, value)
            result.value = value
            visibleCount.value = INITIAL_PAGE_SIZE
            state.value = 'ready'
            resolved = await resolvePreviews(
              value.candidates.slice(0, INITIAL_PAGE_SIZE).map(item => item.question_id), signal)
            if (!refreshAborted()) questions.value = resolved
          },
          report: (value, exhausted) => {
            if (token !== serial) return
            refreshing.value = value
            refreshMessage.value = exhausted ? '仍在后台计算，可稍后刷新页面' : ''
          },
          aborted: refreshAborted,
        },
      )
      if (signal.aborted) return
      rememberResult(body, next)
      if (token !== serial) return
      const ids = next.candidates.slice(0, INITIAL_PAGE_SIZE).map(item => item.question_id)
      if (token !== serial || key !== requestKey.value) {
        if (token === serial) state.value = result.value ? 'ready' : 'idle'
        return
      }
      result.value = next
      questions.value = resolved
      visibleCount.value = INITIAL_PAGE_SIZE
      filters.target_keys = [...next.selected_target_keys]
      appliedKey.value = requestKey.value
      state.value = 'ready'
      if (resolved.length < ids.length) message.value = '部分候选题已不可用，可更新候选题重新筛选。'
      try { localStorage.setItem(STORAGE_KEY, JSON.stringify({ version: 3, class_ids: filters.class_ids })) } catch { /* In-memory results remain usable. */ }
    } catch (error) {
      if (token !== serial) return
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
    const ids = result.value!.candidates.slice(visibleCount.value, nextCount).map(item => item.question_id)
    loadingMore.value = true
    message.value = ''
    try {
      const next = await resolvePreviews(ids, signal)
      if (token !== serial || key !== requestKey.value || signal.aborted) return
      questions.value = [...questions.value, ...next]
      visibleCount.value = nextCount
      if (next.length < ids.length) message.value = '部分候选题已不可用，可更新候选题重新筛选。'
    } catch { if (token === serial) message.value = '后续题目暂时无法读取，已显示的题目保留，可重试。' }
    finally { if (token === serial) loadingMore.value = false }
  }

  async function loadExams(): Promise<void> {
    const token = ++examSerial
    examController?.abort()
    controller?.abort()
    examController = new AbortController()
    const signal = examController.signal
    const classIds = [...(filters.class_ids ?? [])]
    const volumeId = filters.curriculum_volume_id
    examResult.value = null
    if (!filters.class_ids?.length || !filters.curriculum_volume_id) { examState.value = 'idle'; return }
    examState.value = 'loading'
    refreshing.value = false
    refreshMessage.value = ''
    try {
      const examAborted = () => signal.aborted || token !== examSerial
      const next = await requestWithRefresh(
        onRefreshing => fetchAssemblyExams(classIds, volumeId, signal, onRefreshing),
        {
          // 只先放数据；examState 仍在末尾置 ready，保持 changeScope 先于
          // 面板“依据就绪即取候选”的联动顺序。
          apply: value => { if (!examAborted()) examResult.value = value },
          report: (value, exhausted) => {
            if (token !== examSerial) return
            refreshing.value = value
            refreshMessage.value = exhausted ? '仍在后台计算，可稍后刷新页面' : ''
          },
          aborted: examAborted,
        },
      )
      if (token !== examSerial) return
      examResult.value = next
      examState.value = 'ready'
    } catch { if (token === examSerial) { examState.value = 'error'; message.value = '考试依据暂时无法读取，请重试。' } }
  }

  return { filters, result, questions, state, message, isStale, canSearch, waiting, visibleCount, loadingMore, hasMore, selectedKey, changeScope, selectSkill, scheduleSearch, search, loadMore, previewsFor,
    examResult, examState, threshold, sort, loadExams, refreshing, refreshMessage, stopReading }
})
