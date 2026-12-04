import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import {
  reviewLessonsApi as api, extractPlan,
  type LessonDeck, type LessonDraft, type LessonState,
} from '../../api/review-lessons'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { registerReviewLessonSave } from '../../composables/useSessionSwitch'
import { useJobStore } from '../../stores/jobs'

export interface ReviewLessonProps { sessionId: number; className: string; focusQuestion?: string | null; classNames?: string[] }
const TIERS = ['精讲', '略讲', '不讲'] as const
function message(error: unknown) { return error instanceof ApiError || error instanceof Error ? error.message : '操作未完成，请保留当前编辑并重试。' }

export function useReviewLesson(props: ReviewLessonProps) {
  const draft = ref<LessonDraft | null>(null), deck = ref<LessonDeck | null>(null)
  const loading = ref(false), creating = ref(false), error = ref(''), saving = ref(false), saveError = ref('')
  const sourceChanged = ref(false), legacyDraft = ref(false)
  const syncingScores = ref(false), pendingExport = ref(false)
  const exportJob = ref<number | null>(null), notice = ref('')
  const structureVersion = ref(0)
  const selected = ref<{ type: 'block' | 'card'; id: string } | null>(null)
  const sid = ref(props.sessionId), cls = ref(props.className), jobs = useJobStore()
  const contentRequests = new Map<string, Promise<boolean>>()
  const contentError = ref('')
  const savedSignature = ref('')
  const saveUnconfirmed = ref<{ revision: number; signature: string } | null>(null)
  let savePromise: Promise<boolean> | null = null, saveTimer: ReturnType<typeof setTimeout> | null = null
  let actionPromise: Promise<boolean> | null = null
  let loadController: AbortController | null = null, scopeGeneration = 0

  const planSignature = computed(() => deck.value ? JSON.stringify(extractPlan(deck.value)) : '')
  const hasLocalEdits = computed(() => planSignature.value !== savedSignature.value)
  const dirty = computed(() => hasLocalEdits.value || saveUnconfirmed.value !== null)
  const actionBusy = computed(() => syncingScores.value || pendingExport.value)
  const outlineBlocks = computed(() => {
    const current = deck.value
    if (!current) return []
    return current.views[current.view].flatMap(block => {
      const cards = block.cards.flatMap(id => {
        const candidate = current.cards[id]
        return candidate && candidate.tier !== '不讲' ? [candidate] : []
      })
      return cards.length ? [{ block, cards }] : []
    })
  })
  const outlineCards = computed(() => outlineBlocks.value.flatMap(entry => entry.cards))
  const cardCount = computed(() => outlineCards.value.length)
  const arrangedCards = computed(() => Object.values(deck.value?.cards ?? {}).filter(card =>
    card.arranged && card.tier !== '不讲' && card.items.some(item => item.parts.some(part => part.included)),
  ))
  const arrangedCount = computed(() => arrangedCards.value.length)
  const classNames = computed(() => draft.value?.class_names ?? props.classNames ?? [])
  const saveStatus = computed(() => {
    if (saving.value) return '保存中…'
    if (saveUnconfirmed.value) return '保存结果待核对，当前编辑已保留'
    if (saveError.value) return '保存失败，当前编辑已保留'
    return dirty.value ? '有修改待保存' : draft.value ? '已保存' : ''
  })
  const exportState = computed(() => exportJob.value ? jobs.jobs[exportJob.value] : null)

  function card(id: string) { return deck.value?.cards[id] ?? null }
  function touch() { structureVersion.value += 1 }

  function currentScope() {
    return { sessionId: sid.value, className: cls.value, sourceId: draft.value?.source_id, generation: scopeGeneration }
  }
  function isCurrentSource(scope: ReturnType<typeof currentScope>): boolean {
    return scope.generation === scopeGeneration && scope.sourceId === draft.value?.source_id
  }
  function applyDraftState(state: LessonState) {
    if (state.draft && (state.draft.session_id !== sid.value || state.draft.class_name !== cls.value)) {
      throw new Error('讲评返回的考试或班级范围已变化，请重新读取。')
    }
    draft.value = state.draft
    sourceChanged.value = state.source_changed
    legacyDraft.value = state.legacy_draft
  }
  function accept(state: LessonState) {
    applyDraftState(state)
    contentRequests.clear()
    contentError.value = ''
    deck.value = state.deck
    savedSignature.value = state.deck ? JSON.stringify(extractPlan(state.deck)) : ''
    saveUnconfirmed.value = null
    saveError.value = ''
    touch()
  }

  function clearSaveTimer() {
    if (saveTimer !== null) clearTimeout(saveTimer)
    saveTimer = null
  }

  async function checkUnconfirmedSave(scope: ReturnType<typeof currentScope>): Promise<boolean> {
    const attempt = saveUnconfirmed.value
    if (!attempt) return true
    const state = await api.get(scope.sessionId, scope.className)
    if (!isCurrentSource(scope)) return false
    const saved = state.draft
    const matchesAttempt = saved?.revision === attempt.revision + 1 && state.deck !== null
      && JSON.stringify(extractPlan(state.deck)) === attempt.signature
    if (!saved || saved.source_id !== scope.sourceId
      || (saved.revision !== attempt.revision && !matchesAttempt)) {
      throw new Error('讲评稿已在其他位置更新。当前编辑已保留，请先核对已保存稿件。')
    }
    applyDraftState(state)
    if (matchesAttempt) savedSignature.value = attempt.signature
    saveUnconfirmed.value = null
    return true
  }

  async function saveDraft(): Promise<boolean> {
    clearSaveTimer()
    if (savePromise) return savePromise
    const workingDeck = deck.value
    if (!draft.value || !workingDeck || !dirty.value) return true
    const scope = currentScope()
    savePromise = (async () => {
      let attempt: { revision: number; signature: string } | null = null
      saving.value = true
      saveError.value = ''
      try {
        if (saveUnconfirmed.value && !await checkUnconfirmedSave(scope)) return false
        while (draft.value && hasLocalEdits.value) {
          const plan = extractPlan(workingDeck)
          attempt = { revision: draft.value.revision, signature: planSignature.value }
          const state = await api.save(scope.sessionId, scope.className, attempt.revision, plan)
          if (!isCurrentSource(scope)) return false
          if (!state.draft || state.draft.source_id !== scope.sourceId) {
            throw new Error('讲评保存返回的稿件范围已变化。')
          }
          applyDraftState(state)
          savedSignature.value = attempt.signature
          attempt = null
        }
        return true
      } catch (failure) {
        if (isCurrentSource(scope)) {
          const uncertain = !(failure instanceof ApiError) || failure.kind === 'contract'
            || failure.kind === 'server' || isAmbiguousWriteError(failure)
          if (attempt && uncertain) {
            saveUnconfirmed.value = attempt
          }
          saveError.value = message(failure)
        }
        return false
      }
    })().finally(() => {
      saving.value = false
      savePromise = null
      if (!dirty.value) clearSaveTimer()
    })
    return savePromise
  }

  async function flush(): Promise<boolean> {
    const generation = scopeGeneration
    while (actionPromise) {
      await actionPromise
      if (generation !== scopeGeneration || (saveError.value && dirty.value)) return false
    }
    if (!dirty.value) saveError.value = ''
    return saveDraft()
  }

  watch(planSignature, signature => {
    clearSaveTimer()
    if (saveUnconfirmed.value) return
    if (signature !== savedSignature.value) {
      saveTimer = setTimeout(() => {
        saveTimer = null
        if (!actionPromise) void saveDraft()
      }, 650)
    } else saveError.value = ''
  })

  async function load(nextSid = props.sessionId, nextClass = props.className) {
    const beforeSave = scopeGeneration
    if (!await flush() || beforeSave !== scopeGeneration
      || nextSid !== props.sessionId || nextClass !== props.className) return
    loadController?.abort()
    const controller = new AbortController(), generation = ++scopeGeneration
    loadController = controller; sid.value = nextSid; cls.value = nextClass; loading.value = true; error.value = ''
    draft.value = null; deck.value = null; notice.value = ''
    syncingScores.value = false
    savedSignature.value = ''
    saveUnconfirmed.value = null
    exportJob.value = null; creating.value = false
    selected.value = null
    contentRequests.clear()
    contentError.value = ''
    try {
      let state = await api.get(nextSid, nextClass, controller.signal)
      if (generation !== scopeGeneration || controller.signal.aborted) return
      if (state.draft && state.source_changed) {
        syncingScores.value = true
        try {
          state = await api.syncScores(nextSid, nextClass, state.draft.revision, controller.signal)
        } catch (failure) {
          if (generation === scopeGeneration && !controller.signal.aborted) {
            error.value = `成绩同步失败。${message(failure)}`
          }
        }
      }
      if (generation !== scopeGeneration || controller.signal.aborted) return
      accept(state); chooseInitial()
    } catch (failure) { if (generation === scopeGeneration && !controller.signal.aborted) error.value = message(failure) }
    finally {
      if (generation === scopeGeneration) {
        loading.value = false
        syncingScores.value = false
        loadController = null
      }
    }
  }
  function chooseInitial() {
    if (!deck.value) return
    const focus = props.focusQuestion
    if (focus) {
      const hit = outlineCards.value.find(c => c.items.some(i => i.id === focus))
      if (hit) { selectEntry('card', hit.id); return }
    }
    const first = outlineBlocks.value[0]?.block
    selected.value = first ? { type: 'block', id: first.id } : null
  }
  async function create() {
    if (creating.value || loading.value || draft.value) return
    creating.value = true; error.value = ''
    const scope = currentScope()
    try {
      const state = await api.create(scope.sessionId, scope.className)
      if (isCurrentSource(scope)) { accept(state); chooseInitial() }
    } catch (failure) { if (scope.generation === scopeGeneration) error.value = message(failure) }
    finally { if (scope.generation === scopeGeneration) creating.value = false }
  }

  /* ---------- plan mutations (mirror prototype rules) ---------- */

  function cycleTier(cardId: string) {
    const c = card(cardId); if (!c) return
    const prev = c.tier
    c.tier = TIERS[(TIERS.indexOf(c.tier) + 1) % TIERS.length]!
    if (c.tier === '不讲') return setArranged(cardId, false)
    if (prev === '不讲') return setArranged(cardId, true)
    touch()
  }
  function setArranged(cardId: string, value: boolean) {
    const c = card(cardId); if (!c) return
    if (value) {
      if (c.tier === '不讲') c.tier = '略讲'
      const parts = c.items.flatMap(item => item.parts)
      if (!parts.some(part => part.included)) parts.forEach(part => { part.included = true })
    }
    c.arranged = value; touch()
  }
  function batchTier(tier: '精讲' | '略讲') {
    const targets = Object.values(deck.value?.cards ?? {}).filter(c => c.tier === tier)
    if (!targets.length) return
    const value = !targets.every(c => c.arranged)
    targets.forEach(c => setArranged(c.id, value))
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
  async function loadContent(cardId: string) {
    const workingDeck = deck.value
    const currentCard = card(cardId)
    const scope = currentScope()
    if (!workingDeck || !currentCard || !scope.sourceId) return false
    const pending = contentRequests.get(cardId)
    if (pending) return pending
    const request = api.cardContent(scope.sessionId, scope.className, cardId, scope.sourceId)
      .then(value => {
        if (!isCurrentSource(scope) || deck.value !== workingDeck) return false
        currentCard.stem_html = value.stem_html
        currentCard.figures_q = value.figures_q
        currentCard.figures_a = value.figures_a
        currentCard.assets = value.assets
        touch()
        return true
      })
      .catch(() => {
        if (isCurrentSource(scope) && deck.value === workingDeck) {
          contentError.value = '题图暂时无法读取，请重新选择题卡后重试。'
        }
        return false
      })
      .then(loaded => {
        if (!loaded && contentRequests.get(cardId) === request) contentRequests.delete(cardId)
        return loaded
      })
    contentRequests.set(cardId, request)
    return request
  }
  async function ensureContents() {
    const workingDeck = deck.value
    if (!workingDeck) return false
    contentError.value = ''
    const loaded = await Promise.all(arrangedCards.value.map(c => loadContent(c.id)))
    return deck.value === workingDeck && loaded.every(Boolean)
  }
  function selectEntry(type: 'block' | 'card', id: string) {
    selected.value = { type, id }
    contentError.value = ''
    if (type === 'card') void loadContent(id)
  }

  function acceptSynced(state: LessonState) {
    const entry = selected.value
    accept(state)
    if (entry?.type === 'card' && outlineCards.value.some(c => c.id === entry.id)) selectEntry('card', entry.id)
    else if (entry?.type !== 'block' || !outlineBlocks.value.some(({ block }) => block.id === entry.id)) chooseInitial()
  }

  function exportLesson() {
    if (!draft.value || actionBusy.value || loading.value) return Promise.resolve(false)
    const scope = currentScope()
    pendingExport.value = true
    error.value = ''
    notice.value = ''
    actionPromise = (async () => {
      if (!await saveDraft() || !isCurrentSource(scope) || !draft.value) return false
      try {
        const { job, lesson } = await api.export(scope.sessionId, scope.className, draft.value.revision)
        jobs.track(job)
        if (!isCurrentSource(scope)) return false
        if (lesson) acceptSynced(lesson)
        else sourceChanged.value = false
        exportJob.value = job.id
        notice.value = 'HTML 课件已加入任务中心。完成后可以下载。'
        return true
      } catch (failure) {
        if (isCurrentSource(scope)) {
          error.value = message(failure)
          // Score sync may have saved successfully before the export failed.
          const state = await api.get(scope.sessionId, scope.className).catch(() => null)
          if (state?.draft && isCurrentSource(scope)) {
            if (state.draft.revision !== draft.value?.revision) acceptSynced(state)
            else sourceChanged.value = state.source_changed
          }
        }
        return false
      }
    })().finally(() => {
      pendingExport.value = false
      actionPromise = null
    })
    return actionPromise
  }

  async function cancelExport() { if (exportJob.value) await jobs.cancel(exportJob.value) }
  function unload(event: BeforeUnloadEvent) { if (dirty.value || saving.value) { event.preventDefault(); event.returnValue = '' } }
  window.addEventListener('beforeunload', unload)
  onBeforeRouteLeave(() => flush())
  onBeforeRouteUpdate(async (to, from) => {
    if (to.query.session !== from.query.session || to.query.class !== from.query.class || to.query.tab !== from.query.tab) return flush()
    return true
  })
  const unregisterSave = registerReviewLessonSave(flush)
  watch(() => [props.sessionId, props.className] as const, ([n, c]) => { void load(n, c) }, { immediate: true })
  onBeforeUnmount(() => {
    unregisterSave()
    scopeGeneration += 1
    loadController?.abort()
    clearSaveTimer()
    window.removeEventListener('beforeunload', unload)
  })
  return reactive({ draft, deck, loading, creating, error, contentError, saving, saveError, dirty, sourceChanged, legacyDraft,
    outlineBlocks, cardCount, arrangedCount, classNames, saveStatus, selected, structureVersion,
    syncingScores, actionBusy, pendingExport, exportJob, exportState, notice, sid, cls,
    cycleTier, setArranged, batchTier, moveCard, setPartIncluded, selectEntry, ensureContents,
    flush, load, create, exportLesson, cancelExport,
    htmlUrl: (jobId: number) => api.htmlUrl(sid.value, cls.value, jobId),
    terminal: (status: string) => ['succeeded', 'failed', 'cancelled'].includes(status),
  })
}
