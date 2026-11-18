import { computed, reactive, ref, shallowRef, onScopeDispose } from 'vue'
import { defineStore } from 'pinia'
import { assemblyApi, fetchAssemblyCandidates, fetchAssemblyExams, type AssemblyExamResult, type AssemblyAssistantRequest, type AssemblyAssistantResult, type AssemblyQuestion } from '../api/assembly'
import { ApiError } from '../api/errors'
import { displayRefreshDelay, requestWithRefresh } from '../api/display-refresh'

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
  const examRefresh = reactive({ active: false, exhausted: false })
  const candidateRefresh = reactive({ active: false, exhausted: false })
  const refreshing = computed(() => examRefresh.active || candidateRefresh.active)
  const refreshMessage = computed(() => examRefresh.exhausted || candidateRefresh.exhausted
    ? '仍在后台计算，可稍后刷新页面' : '')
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
  const canSearch = computed(() => examState.value === 'ready' && state.value !== 'loading')
  const hasMore = computed(() => visibleCount.value < (result.value?.candidates.length ?? 0))
  const selectedKey = computed(() => filters.target_keys?.[0] ?? result.value?.selected_target_keys[0] ?? '')

  function cancelCandidateRead(): void {
    clearTimeout(scheduled)
    waiting.value = false
    serial += 1
    controller?.abort()
    loadingMore.value = false
    Object.assign(candidateRefresh, { active: false, exhausted: false })
  }

  function cancelExamRead(): void {
    examSerial += 1
    examController?.abort()
    Object.assign(examRefresh, { active: false, exhausted: false })
  }

  function stopReading(): void {
    if (state.value !== 'ready' || waiting.value || refreshing.value || refreshMessage.value) appliedKey.value = ''
    if (examState.value === 'loading' || examRefresh.active || examRefresh.exhausted) examState.value = 'idle'
    cancelCandidateRead()
    cancelExamRead()
    state.value = result.value ? 'ready' : 'idle'
  }
  onScopeDispose(stopReading)

  function changeScope(patch: Partial<Pick<AssemblyAssistantRequest, 'class_id' | 'class_ids' | 'curriculum_volume_id' | 'chapter_id' | 'teaching_progress_chapter_id'>>): void {
    if (Object.entries(patch).every(([key, value]) => JSON.stringify(filters[key as keyof AssemblyAssistantRequest]) === JSON.stringify(value))) return
    if (patch.class_ids !== undefined || patch.class_id !== undefined || patch.curriculum_volume_id !== undefined) {
      cancelExamRead()
      examResult.value = null
      examState.value = 'idle'
    }
    cancelCandidateRead()
    Object.assign(filters, patch, { target_keys: null })
    if (patch.class_ids) filters.class_id = patch.class_ids[0] ?? ''
    else if (patch.class_id !== undefined) filters.class_ids = patch.class_id ? [patch.class_id] : []
    result.value = null
    questions.value = []
    previewCache.clear()
    resultCache.clear()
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

  async function selectSkill(key: string): Promise<void> {
    if (selectedKey.value === key && filters.target_keys?.length === 1
      && (state.value === 'loading' || (result.value && !isStale.value && state.value === 'ready'))) return
    filters.target_keys = [key]
    const cached = refreshing.value || refreshMessage.value ? undefined : resultCache.get(`${cacheSignature(filters)}|${key}`)
    await search(true, cached)
  }

  function scheduleSearch(delay = 250): void {
    if (examState.value !== 'ready' || (!result.value && state.value !== 'loading' && !waiting.value)) return
    cancelCandidateRead()
    state.value = result.value ? 'ready' : 'idle'
    waiting.value = true
    scheduled = setTimeout(() => void search(true), delay)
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

  async function search(reusePreviews = false, cached?: AssemblyAssistantResult): Promise<void> {
    if (examState.value !== 'ready') return
    cancelCandidateRead()
    const token = serial
    controller = new AbortController()
    const signal = controller.signal
    if (!reusePreviews) {
      previewCache.clear()
      resultCache.clear()
    }
    const body = requestSnapshot()
    let key = requestKey.value
    state.value = 'loading'
    message.value = ''
    const refreshAborted = () => signal.aborted || token !== serial || key !== requestKey.value
    let appliedWhileRefreshing = false
    const apply = async (value: AssemblyAssistantResult, marked: boolean) => {
      if (marked) {
        candidateRefresh.active = true
        resultCache.clear()
        if (appliedWhileRefreshing) return
        appliedWhileRefreshing = true
      }
      const count = appliedKey.value === key ? visibleCount.value : INITIAL_PAGE_SIZE
      const ids = value.candidates.slice(0, count).map(item => item.question_id)
      const resolved = await previewsFor(ids, signal)
      if (refreshAborted()) return
      if (!marked) rememberResult(body, value)
      body.target_keys = filters.target_keys = [...value.selected_target_keys]
      key = appliedKey.value = requestKey.value
      result.value = value
      questions.value = resolved
      visibleCount.value = count
      state.value = 'ready'
      message.value = resolved.length < ids.length ? '部分候选题已不可用，可更新候选题重新筛选。' : ''
    }
    try {
      if (cached) await apply(cached, false)
      else await requestWithRefresh(
        onRefreshing => fetchAssemblyCandidates(body, signal, onRefreshing),
        {
          apply,
          report: (value, exhausted) => {
            candidateRefresh.active = value && !exhausted
            candidateRefresh.exhausted = exhausted
          },
          aborted: refreshAborted,
        },
      )
      if (refreshAborted()) return
      try { localStorage.setItem(STORAGE_KEY, JSON.stringify({ version: 3, class_ids: filters.class_ids })) } catch { /* In-memory results remain usable. */ }
    } catch (error) {
      if (refreshAborted()) return
      candidateRefresh.active = false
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

  async function loadExams(): Promise<void> {
    cancelExamRead()
    const classIds = [...(filters.class_ids ?? [])]
    const volumeId = filters.curriculum_volume_id
    if (!classIds.length || !volumeId) { examState.value = 'idle'; return }
    const token = examSerial
    examController = new AbortController()
    const signal = examController.signal
    const examAborted = () => signal.aborted || token !== examSerial
    examRefresh.active = Boolean(examResult.value)
    examState.value = examResult.value ? 'ready' : 'loading'
    resultCache.clear()
    let appliedWhileRefreshing = false
    try {
      await requestWithRefresh(
        onRefreshing => fetchAssemblyExams(classIds, volumeId, signal, onRefreshing),
        {
          apply: (value, marked) => {
            if (marked) {
              examRefresh.active = true
              if (!value.exams.length || appliedWhileRefreshing) return
              appliedWhileRefreshing = true
            }
            examResult.value = value
            examState.value = 'ready'
          },
          report: (value, exhausted) => {
            examRefresh.active = value && !exhausted
            examRefresh.exhausted = exhausted
            if (exhausted && !examResult.value) examState.value = 'error'
          },
          aborted: examAborted,
        },
        delay => displayRefreshDelay(examResult.value ? Math.max(delay, 750) : delay),
      )
    } catch {
      if (examAborted()) return
      examState.value = 'error'
      examRefresh.active = false
    }
  }

  return { filters, result, questions, state, message, isStale, canSearch, waiting, visibleCount, loadingMore, hasMore, selectedKey, changeScope, selectSkill, scheduleSearch, search, loadMore, previewsFor,
    examResult, examState, threshold, sort, loadExams, refreshing, refreshMessage, stopReading }
})
