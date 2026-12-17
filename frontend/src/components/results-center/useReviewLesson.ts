import { computed, onBeforeUnmount, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import {
  reviewLessonsApi as api, extractPlan,
  type LessonBlock, type LessonCard, type LessonDeck, type LessonDraft, type LessonState, type LessonView,
} from '../../api/review-lessons'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { registerReviewLessonSave } from '../../composables/useSessionSwitch'
import { useJobStore } from '../../stores/jobs'
import { lessonRead } from './entry-reads'

export interface ReviewLessonProps { sessionId: number; className: string; focusQuestion?: string | null; classNames?: string[] }
const TIERS = ['精讲', '略讲', '不讲'] as const
function message(error: unknown) { return error instanceof ApiError || error instanceof Error ? error.message : '操作未完成，请保留当前编辑并重试。' }

function isArranged(card: LessonCard) {
  return card.arranged && card.tier !== '不讲' && card.items.some(item => item.parts.some(part => part.included))
}

function themeBlocks(deck: LessonDeck): LessonBlock[] {
  const remaining = new Set(deck.theme_order.filter(id => isArranged(deck.cards[id]!)))
  const topics = new Map<string, { title: string; kind: string; ids: Set<string> }>()
  for (const id of remaining) {
    for (const item of deck.cards[id]!.items.filter(i => i.parts.some(p => p.included))) {
      for (const topic of item.topics ?? []) {
        const group = topics.get(topic.key) ?? { ...topic, ids: new Set<string>() }
        group.ids.add(id)
        topics.set(topic.key, group)
      }
    }
  }
  const blocks: LessonBlock[] = []
  const assigned = new Set<string>()
  const ranked = [...topics].sort(([, a], [, b]) =>
    Number(a.kind !== 'cause') - Number(b.kind !== 'cause') || b.ids.size - a.ids.size)
  for (const [id, group] of ranked) {
    const cards = [...group.ids].filter(cid => remaining.has(cid))
    if (cards.length < 2) continue
    blocks.push({ id, title: group.title, cards, volume: '', rate: null, kind: 'block' })
    for (const cid of cards) { remaining.delete(cid); assigned.add(cid) }
  }
  const cards = deck.theme_order.filter(cid => !assigned.has(cid))
  if (cards.length) blocks.push({ id: 'theme-supplement', title: '补充题', cards, volume: '', rate: null, kind: 'supplement' })
  return blocks
}

export function useReviewLesson(props: ReviewLessonProps) {
  const draft = ref<LessonDraft | null>(null), deck = ref<LessonDeck | null>(null)
  const loading = ref(true), creating = ref(false), error = ref(''), saving = ref(false), saveError = ref('')
  const sourceChanged = ref(false), legacyDraft = ref(false)
  const syncingScores = ref(false), pendingExport = ref(false)
  const exportJob = ref<number | null>(null), notice = ref('')
  const preparing = ref(false)
  const selected = ref<{ type: 'block' | 'card'; id: string } | null>(null)
  const sid = ref(props.sessionId), cls = ref(props.className), jobs = useJobStore()
  const savedSignature = ref('')
  const saveUnconfirmed = ref<{ revision: number; signature: string } | null>(null)
  let savePromise: Promise<boolean> | null = null, saveTimer: ReturnType<typeof setTimeout> | null = null
  let actionPromise: Promise<boolean> | null = null
  let loadController: AbortController | null = null, scopeGeneration = 0

  const planSignature = computed(() => deck.value ? JSON.stringify(extractPlan(deck.value)) : '')
  const hasLocalEdits = computed(() => planSignature.value !== savedSignature.value)
  const dirty = computed(() => hasLocalEdits.value || saveUnconfirmed.value !== null)
  const actionBusy = computed(() => syncingScores.value || pendingExport.value || preparing.value)
  const outlineBlocks = computed(() => {
    const current = deck.value
    if (!current) return []
    const groups = current.view === 'themes' ? themeBlocks(current) : current.views[current.view]
    return groups.flatMap(block => {
      const cards = block.cards.map(id => current.cards[id]!).filter(Boolean)
      return cards.length ? [{ block, cards }] : []
    })
  })
  const outlineCards = computed(() => outlineBlocks.value.flatMap(entry => entry.cards))
  const cardCount = computed(() => outlineCards.value.length)
  const arrangedCards = computed(() => Object.values(deck.value?.cards ?? {}).filter(isArranged))
  const hasVariants = computed(() => arrangedCards.value.some(card => card.tier === '精讲' && card.variant_ids.length))
  const selectedCard = computed(() => selected.value?.type === 'card' ? card(selected.value.id) : null)
  const selectedBlock = computed(() => selected.value?.type === 'block'
    ? outlineBlocks.value.find(({ block }) => block.id === selected.value?.id) : undefined)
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
    deck.value = state.deck
    savedSignature.value = state.deck ? JSON.stringify(extractPlan(state.deck)) : ''
    saveUnconfirmed.value = null
    saveError.value = ''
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
    try {
      let state = await lessonRead.read(controller.signal, nextSid, nextClass)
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
    const first = outlineCards.value.find(c => c.tier !== '不讲') ?? outlineCards.value[0]
    selected.value = first ? { type: 'card', id: first.id } : null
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

  // 撤销只还原当前讲评稿的上一次大纲操作，仍由原来的保存流程确认。
  const undoLabel = ref('')
  let undoChange: (() => void) | null = null
  function remember(label: string, restore: () => void) {
    undoLabel.value = label
    undoChange = restore
  }
  watch(deck, () => {
    undoLabel.value = ''
    undoChange = null
  }, { flush: 'sync' })
  function undoOutline() {
    if (!undoChange || actionBusy.value) return
    undoChange()
    undoChange = null
    undoLabel.value = ''
  }
  function rememberCards(label: string, cards: LessonCard[]) {
    const before = cards.map(card => ({
      card, tier: card.tier, arranged: card.arranged,
      parts: card.items.flatMap(item => item.parts.map(part => ({ part, included: part.included }))),
    }))
    remember(label, () => {
      for (const { card, tier, arranged, parts } of before) {
        card.tier = tier
        card.arranged = arranged
        for (const { part, included } of parts) part.included = included
      }
    })
  }
  function cycleTier(cardId: string) {
    const c = card(cardId); if (!c) return
    rememberCards('切换讲法', [c])
    const prev = c.tier
    c.tier = TIERS[(TIERS.indexOf(c.tier) + 1) % TIERS.length]!
    if (c.tier === '不讲') return arrange(c, false)
    if (prev === '不讲') return arrange(c, true)
  }
  function setArranged(cardId: string, value: boolean) {
    const c = card(cardId); if (!c) return
    rememberCards('选题', [c])
    arrange(c, value)
  }
  function arrange(c: LessonCard, value: boolean) {
    if (value) {
      if (c.tier === '不讲') c.tier = '略讲'
      const parts = c.items.flatMap(item => item.parts)
      if (!parts.some(part => part.included)) parts.forEach(part => { part.included = true })
    }
    c.arranged = value
  }
  function batchTier(tier: '精讲' | '略讲') {
    const targets = Object.values(deck.value?.cards ?? {}).filter(c => c.tier === tier)
    if (!targets.length) return
    const value = !targets.every(c => c.arranged)
    rememberCards('批量选题', targets)
    targets.forEach(c => arrange(c, value))
  }
  function moveCard(view: LessonView, blockId: string, cardId: string, anchorId: string | null, before: boolean) {
    const current = deck.value
    const shown = outlineBlocks.value.find(({ block }) => block.id === blockId)?.block.cards
    const order = view === 'themes' ? current?.theme_order : current?.views[view].find(b => b.id === blockId)?.cards
    if (!order || !shown?.includes(cardId) || (anchorId !== null && !shown.includes(anchorId))) return
    const from = order.indexOf(cardId)
    if (from < 0) return
    let to: number
    if (anchorId === null) to = order.indexOf(shown.at(-1)!) + 1
    else {
      const at = order.indexOf(anchorId)
      if (at < 0) return
      to = at + (before ? 0 : 1)
    }
    if (to > from) to -= 1
    if (to === from) return
    const previous = [...order]
    remember('移动题卡', () => { order.splice(0, order.length, ...previous) })
    order.splice(from, 1)
    order.splice(to, 0, cardId)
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
    const previous = part.included
    remember('选择小问', () => { part.included = previous })
    part.included = value
  }

  function selectEntry(type: 'block' | 'card', id: string) {
    selected.value = { type, id }
  }

  function setView(view: LessonView) {
    if (!deck.value) return
    deck.value.view = view
    if (selected.value?.type === 'block' && !selectedBlock.value) chooseInitial()
  }

  function acceptSynced(state: LessonState) {
    const entry = selected.value
    accept(state)
    if (entry?.type === 'card' && outlineCards.value.some(c => c.id === entry.id)) selectEntry('card', entry.id)
    else if (entry?.type !== 'block' || !outlineBlocks.value.some(({ block }) => block.id === entry.id)) chooseInitial()
  }

  function withSavedLesson<T>(run: (current: LessonDraft) => Promise<T>): Promise<T | null> {
    if (!draft.value || actionBusy.value || loading.value) return Promise.resolve(null)
    const scope = currentScope()
    preparing.value = true
    error.value = ''
    let value: T | null = null
    actionPromise = (async () => {
      if (!await saveDraft() || !isCurrentSource(scope) || !draft.value) return false
      try {
        const old = draft.value
        const state = await api.syncScores(scope.sessionId, scope.className, old.revision)
        if (!isCurrentSource(scope) || !state.draft) return false
        if (state.draft.revision !== old.revision || state.draft.source_id !== old.source_id) acceptSynced(state)
        else applyDraftState(state)
        if (state.source_changed) throw new Error('成绩仍在更新，请稍后重试。')
        value = await run(state.draft)
        return scope.generation === scopeGeneration
      } catch (failure) {
        if (scope.generation === scopeGeneration) error.value = message(failure)
        return false
      }
    })().finally(() => {
      preparing.value = false
      actionPromise = null
    })
    return actionPromise.then(ok => ok ? value : null)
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
  return reactive({ draft, deck, loading, creating, error, saving, saveError, dirty, sourceChanged, legacyDraft,
    outlineBlocks, cardCount, arrangedCount, hasVariants, classNames, saveStatus, selectedCard, selectedBlock, selected,
    syncingScores, preparing, actionBusy, pendingExport, exportJob, exportState, notice, sid, cls,
    cycleTier, setArranged, batchTier, moveCard, setPartIncluded, selectEntry, setView, undoLabel, undoOutline,
    flush, load, create, exportLesson, cancelExport, withSavedLesson,
    htmlUrl: (jobId: number) => api.htmlUrl(sid.value, cls.value, jobId),
    terminal: (status: string) => ['succeeded', 'failed', 'cancelled'].includes(status),
  })
}
