import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import {
  reviewLessonsApi as api, extractPlan,
  type LessonDeck, type LessonDraft, type LessonErrorCard, type LessonItem,
  type LessonRefresh, type LessonState, type LessonCardContent,
} from '../../api/review-lessons'
import { ApiError } from '../../api/errors'
import { useJobStore } from '../../stores/jobs'

export interface ReviewLessonProps { sessionId: number; className: string; focusQuestion?: string | null; classNames?: string[] }
const TIERS = ['精讲', '略讲', '不讲'] as const
const copy = <T>(value: T): T => JSON.parse(JSON.stringify(value))
function message(error: unknown) { return error instanceof ApiError || error instanceof Error ? error.message : '操作未完成，请保留当前编辑并重试。' }
export function itemErrorCards(item: LessonItem): LessonErrorCard[] {
  return [...item.parts.flatMap(p => p.steps.flatMap(s => s.errors)), ...item.errors_unplaced]
}

export function useReviewLesson(props: ReviewLessonProps) {
  const draft = ref<LessonDraft | null>(null), deck = ref<LessonDeck | null>(null)
  const loading = ref(false), creating = ref(false), error = ref(''), saving = ref(false), saveError = ref('')
  const sourceChanged = ref(false), legacyDraft = ref(false), restoreAvailable = ref(false)
  const refresh = ref<LessonRefresh | null>(null), refreshing = ref(false)
  const pendingExport = ref(false), exportJob = ref<number | null>(null), notice = ref('')
  const structureVersion = ref(0), editText = ref(false), previewOpen = ref(false)
  const selected = ref<{ type: 'block' | 'card'; id: string } | null>(null)
  const sid = ref(props.sessionId), cls = ref(props.className), jobs = useJobStore()
  const contentCache = reactive<Record<string, LessonCardContent>>({})
  const deckAssets: Record<string, string> = {}
  const savedSignature = ref('')
  let savePromise: Promise<boolean> | null = null, saveTimer: ReturnType<typeof setTimeout> | null = null
  let loadController: AbortController | null = null, scopeGeneration = 0

  const dirty = computed(() => !!deck.value && JSON.stringify(extractPlan(deck.value)) !== savedSignature.value)
  const entries = computed(() => deck.value?.views[deck.value.view] ?? [])
  const cardCount = computed(() => Object.keys(deck.value?.cards ?? {}).length)
  const arrangedCount = computed(() => Object.values(deck.value?.cards ?? {}).filter(c => c.arranged).length)
  const classOptions = computed(() => [{ value: '', label: '全部班级' }, ...(draft.value?.class_names ?? props.classNames ?? []).map(c => ({ value: c, label: c }))])
  const saveStatus = computed(() => saveError.value ? '保存失败，当前编辑已保留' : saving.value ? '保存中…' : dirty.value ? '有修改待保存' : draft.value ? '已保存' : '')
  const exportState = computed(() => exportJob.value ? jobs.jobs[exportJob.value] : null)
  const tierCounts = computed(() => {
    const out: Record<string, [number, number]> = { 精讲: [0, 0], 略讲: [0, 0], 不讲: [0, 0] }
    for (const c of Object.values(deck.value?.cards ?? {})) { out[c.tier]![1] += 1; if (c.arranged) out[c.tier]![0] += 1 }
    return out
  })

  function card(id: string) { return deck.value?.cards[id] ?? null }
  function touch() { structureVersion.value += 1 }
  function accept(state: LessonState) {
    if (state.draft && (state.draft.session_id !== sid.value || state.draft.class_name !== cls.value)) return
    draft.value = state.draft; sourceChanged.value = state.source_changed
    restoreAvailable.value = state.can_restore_refresh
    legacyDraft.value = state.legacy_draft
    if (state.deck) {
      for (const [cid, c] of Object.entries(state.deck.cards)) {
        const cached = contentCache[cid]
        if (cached) {
          c.figures_q = cached.figures_q; c.figures_a = cached.figures_a
          if (cached.assets) { c.assets = { ...cached.assets }; Object.assign(deckAssets, cached.assets) }
        }
      }
      deck.value = state.deck
      deck.value.assets = { ...deckAssets, ...(deck.value.assets ?? {}) }
      savedSignature.value = JSON.stringify(extractPlan(state.deck)); saveError.value = ''
      touch()
    }
  }
  async function flush(): Promise<boolean> {
    if (saveTimer) { clearTimeout(saveTimer); saveTimer = null }
    if (savePromise) return savePromise
    if (!draft.value || !deck.value || !dirty.value) return !saveError.value
    const currentSid = sid.value, currentClass = cls.value
    savePromise = (async () => {
      saving.value = true; saveError.value = ''
      try {
        while (draft.value && deck.value && JSON.stringify(extractPlan(deck.value)) !== savedSignature.value) {
          const plan = extractPlan(deck.value), signature = JSON.stringify(plan)
          const state = await api.save(currentSid, currentClass, draft.value.revision, plan)
          if (!state.draft) throw new Error('讲评保存没有返回成功结果。')
          draft.value = state.draft; sourceChanged.value = state.source_changed; savedSignature.value = signature
        }
        return true
      } catch (failure) { saveError.value = message(failure); return false }
      finally { saving.value = false; savePromise = null }
    })()
    return savePromise
  }
  watch(deck, () => {
    if (saveTimer) clearTimeout(saveTimer)
    if (dirty.value) saveTimer = setTimeout(() => { void flush() }, 650)
  }, { deep: true })

  async function load(nextSid = props.sessionId, nextClass = props.className) {
    if (!await flush()) return
    loadController?.abort()
    const controller = new AbortController(), generation = ++scopeGeneration
    loadController = controller; sid.value = nextSid; cls.value = nextClass; loading.value = true; error.value = ''
    draft.value = null; deck.value = null; refresh.value = null; notice.value = ''
    exportJob.value = null; pendingExport.value = false; refreshing.value = false
    selected.value = null; previewOpen.value = false
    for (const k of Object.keys(deckAssets)) delete deckAssets[k]
    for (const k of Object.keys(contentCache)) delete contentCache[k]
    try {
      const state = await api.get(nextSid, nextClass, controller.signal)
      if (generation !== scopeGeneration || controller.signal.aborted) return
      accept(state); chooseInitial()
    } catch (failure) { if (!controller.signal.aborted) error.value = message(failure) }
    finally { if (generation === scopeGeneration) loading.value = false }
  }
  function chooseInitial() {
    if (!deck.value) return
    const focus = props.focusQuestion
    if (focus) {
      const hit = Object.values(deck.value.cards).find(c => c.items.some(i => i.id === focus))
      if (hit) { selected.value = { type: 'card', id: hit.id }; return }
    }
    const first = entries.value[0]
    if (first) selected.value = { type: 'block', id: first.id }
  }
  async function create() {
    creating.value = true; error.value = ''
    const generation = scopeGeneration
    try { const state = await api.create(sid.value, cls.value); if (generation === scopeGeneration) { accept(state); chooseInitial() } }
    catch (failure) { if (generation === scopeGeneration) error.value = message(failure) }
    finally { creating.value = false }
  }

  /* ---------- plan mutations (mirror prototype rules) ---------- */

  function cycleTier(cardId: string) {
    const c = card(cardId); if (!c) return
    const prev = c.tier
    c.tier = TIERS[(TIERS.indexOf(c.tier) + 1) % TIERS.length]!
    if (c.tier === '不讲') c.arranged = false
    else if (prev === '不讲') c.arranged = true
    touch()
  }
  function setArranged(cardId: string, value: boolean) {
    const c = card(cardId); if (!c) return
    if (value && c.tier === '不讲') c.tier = '略讲'
    c.arranged = value; touch()
  }
  function batchTier(tier: '精讲' | '略讲') {
    const targets = Object.values(deck.value?.cards ?? {}).filter(c => c.tier === tier)
    if (!targets.length) return
    const value = !targets.every(c => c.arranged)
    targets.forEach(c => { c.arranged = value }); touch()
  }
  function moveCard(view: 'chapter' | 'paper', blockId: string, cardId: string, anchorId: string | null, before: boolean) {
    const block = deck.value?.views[view].find(b => String(b.id) === blockId)
    if (!block) return
    const from = block.cards.indexOf(cardId)
    if (from < 0) return
    let to: number
    if (anchorId === null) to = block.cards.length
    else {
      const at = block.cards.indexOf(anchorId)
      if (at < 0) return
      to = at + (before ? 0 : 1)
    }
    block.cards.splice(from, 1)
    if (to > from) to -= 1
    block.cards.splice(to, 0, cardId)
    touch()
  }
  function findItem(itemId: string) {
    for (const c of Object.values(deck.value?.cards ?? {})) {
      const it = c.items.find(i => i.id === itemId)
      if (it) return { card: c, item: it }
    }
    return null
  }
  function setPartIncluded(itemId: string, partKey: string, value: boolean) {
    const hit = findItem(itemId); if (!hit) return
    const part = hit.item.parts.find(p => p.key === partKey); if (!part) return
    part.included = value; touch()
  }
  function setErrorIncluded(itemId: string, errorId: string, value: boolean) {
    const hit = findItem(itemId); if (!hit) return
    const ec = itemErrorCards(hit.item).find(e => e.id === errorId); if (!ec) return
    ec.included = value; touch()
  }
  function setDefaultSample(itemId: string, errorId: string, key: string) {
    const hit = findItem(itemId); if (!hit) return
    const ec = itemErrorCards(hit.item).find(e => e.id === errorId); if (!ec) return
    const at = ec.samples.findIndex(s => s.key === key)
    if (at > 0) { ec.samples.unshift(ec.samples.splice(at, 1)[0]!); touch() }
  }
  function setFocus(itemId: string, errorId: string, rect: number[] | null) {
    const hit = findItem(itemId); if (!hit) return
    const ec = itemErrorCards(hit.item).find(e => e.id === errorId); if (!ec) return
    ec.focus = rect ? [...rect] : null
    touch()
  }
  function addPoolCard(itemId: string, stepId: string, key: string) {
    const hit = findItem(itemId); if (!hit) return
    const item = hit.item
    const sample = item.crop_pool.find(x => x.key === key); if (!sample) return
    const step = item.parts.flatMap(p => p.steps).find(s => s.id === stepId); if (!step) return
    const id = `${itemId}::${stepId}::pool::${key}`
    if (step.errors.some(e => e.id === id)) return
    step.errors.push({
      id, source: '原卷（原因待确认）', predicted: false,
      title: '原卷（原因待确认）', category: '', count: null, denominator: item.lost,
      details: [], transcript_html: '', fix_html: '', samples: [copy(sample)],
      included: true, focus: null, added: true, step: stepId,
    })
    touch()
  }
  function removeAdded(itemId: string, errorId: string) {
    const hit = findItem(itemId); if (!hit) return
    for (const p of hit.item.parts) for (const s of p.steps) {
      const at = s.errors.findIndex(e => e.id === errorId && e.added)
      if (at >= 0) { s.errors.splice(at, 1); touch(); return }
    }
  }
  async function loadContent(cardId: string) {
    const c = card(cardId); if (!c || contentCache[cardId]) return
    const value = await api.cardContent(sid.value, cls.value, cardId)
    if (!deck.value?.cards[cardId]) return
    contentCache[cardId] = value
    deck.value.cards[cardId].figures_q = value.figures_q
    deck.value.cards[cardId].figures_a = value.figures_a
    if (value.assets) {
      deck.value.cards[cardId].assets = { ...value.assets }
      Object.assign(deckAssets, value.assets)
    }
    touch()
  }
  async function ensureContents(ids?: string[]) {
    const wanted = ids ?? Object.values(deck.value?.cards ?? {}).filter(c => c.arranged).map(c => c.id)
    await Promise.all(wanted.map(id => loadContent(id)))
  }
  watch(() => selected.value?.id, id => { if (id && selected.value?.type === 'card') void loadContent(id) })

  async function previewRefresh() {
    if (!draft.value || !await flush()) return
    const generation = scopeGeneration
    refreshing.value = true; error.value = ''
    try { const result = await api.refreshPreview(sid.value, cls.value, draft.value.revision); if (generation === scopeGeneration) refresh.value = result }
    catch (failure) { if (generation === scopeGeneration) error.value = message(failure) }
    finally { if (generation === scopeGeneration) refreshing.value = false }
  }
  async function applyRefresh() {
    if (!draft.value || !refresh.value || !await flush()) return
    const generation = scopeGeneration
    refreshing.value = true
    try {
      const state = await api.refreshApply(sid.value, cls.value, draft.value.revision, refresh.value.source_id)
      if (generation !== scopeGeneration) return
      accept(state); refresh.value = null; chooseInitial()
    } catch (failure) { if (generation === scopeGeneration) error.value = message(failure) }
    finally { if (generation === scopeGeneration) refreshing.value = false }
  }
  async function restoreBeforeRefresh() {
    if (!draft.value || !await flush()) return
    const generation = scopeGeneration
    refreshing.value = true
    try {
      const state = await api.restore(sid.value, cls.value, draft.value.revision)
      if (generation !== scopeGeneration) return
      accept(state); chooseInitial(); notice.value = '已恢复来源更新前的稿件。恢复前的稿件另行保留。'
    } catch (failure) { if (generation === scopeGeneration) error.value = message(failure) }
    finally { if (generation === scopeGeneration) refreshing.value = false }
  }
  async function exportLesson() {
    if (!draft.value || !await flush()) return
    const generation = scopeGeneration
    pendingExport.value = true; error.value = ''; notice.value = ''
    try {
      const job = await api.export(sid.value, cls.value, draft.value.revision)
      jobs.track(job)
      if (generation !== scopeGeneration) return
      exportJob.value = job.id
      notice.value = 'HTML 课件已加入任务中心。完成后可以下载，不调用 AI。'
    } catch (failure) { if (generation === scopeGeneration) error.value = message(failure) }
    finally { if (generation === scopeGeneration) pendingExport.value = false }
  }
  async function cancelExport() { if (exportJob.value) await jobs.cancel(exportJob.value) }
  function unload(event: BeforeUnloadEvent) { if (dirty.value || saving.value) { event.preventDefault(); event.returnValue = '' } }
  window.addEventListener('beforeunload', unload)
  onBeforeRouteLeave(() => flush())
  onBeforeRouteUpdate(async (to, from) => {
    if (to.query.session !== from.query.session || to.query.class !== from.query.class || to.query.lesson !== from.query.lesson || to.query.tab !== from.query.tab) return flush()
    return true
  })
  watch(() => [props.sessionId, props.className] as const, ([n, c]) => { void load(n, c) }, { immediate: true })
  onBeforeUnmount(() => { loadController?.abort(); if (saveTimer) clearTimeout(saveTimer); window.removeEventListener('beforeunload', unload) })
  return reactive({ draft, deck, loading, creating, error, saving, saveError, dirty, sourceChanged, legacyDraft,
    entries, cardCount, arrangedCount, classOptions, saveStatus, tierCounts, selected, structureVersion, editText,
    refresh, refreshing, restoreAvailable, pendingExport, exportJob, exportState, notice, previewOpen, sid, cls,
    card, itemErrorCards, cycleTier, setArranged, batchTier, moveCard, setPartIncluded, setErrorIncluded,
    setDefaultSample, setFocus, addPoolCard, removeAdded, loadContent, ensureContents,
    flush, load, create, previewRefresh, applyRefresh, restoreBeforeRefresh, exportLesson, cancelExport, accept,
    htmlUrl: (jobId: number) => api.htmlUrl(sid.value, cls.value, jobId),
    assetUrl: (name: string) => api.assetUrl(sid.value, name),
    terminal: (status: string) => ['succeeded', 'failed', 'cancelled'].includes(status),
  })
}
