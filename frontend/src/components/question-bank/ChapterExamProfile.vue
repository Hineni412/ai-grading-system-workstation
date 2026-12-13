<script setup lang="ts">
import { preferredScrollBehavior } from '../../lib/utils'
import { computed, inject, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { examPickerKey } from '../../composables/useSessionSwitch'
import { useRoute, useRouter } from 'vue-router'

import {
  questionBankApi,
  type ChapterExamCellColumn,
  type ChapterExamProfile,
  type ChapterExamSection as ChapterExamSectionData,
  type ChapterExamStage,
  type ChapterExamStageStats,
  type QuestionBankFilters,
  type QuestionBankListItem,
  type QuestionBankListResponse,
} from '../../api/question-bank'
import type { TrainingOverviewNode } from '../../api/training'
import { useAssemblyStore } from '../../stores/assembly'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useMasteryOverviewStore } from '../../stores/mastery-overview'
import { useQuestionBankStore } from '../../stores/question-bank'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import { moveChoice } from './question-navigation'
import StatePanel from '../design-system/StatePanel.vue'
import OverviewScopeBar from '../knowledge-overview/OverviewScopeBar.vue'
import QuestionLedger from './QuestionLedger.vue'
import QuestionBasketButton from './QuestionBasketButton.vue'
import QuestionSimilarSheet from './QuestionSimilarSheet.vue'
import ChapterExamOverview from './ChapterExamOverview.vue'
import ChapterExamSection from './ChapterExamSection.vue'
import ChapterExamTypicalViewer from './ChapterExamTypicalViewer.vue'
import { typicalCardsOf } from './chapterExamTypical'
import '../../styles/chapter-exam-profile.css'


const route = useRoute()
const router = useRouter()
const scope = useCurriculumScopeStore()
const bank = useQuestionBankStore()
const assembly = useAssemblyStore()
const masteryStore = useMasteryOverviewStore()

const profile = ref<ChapterExamProfile | null>(null)
const loadState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const errorMessage = ref('')
const examPicker = inject(examPickerKey, ref(false))
let controller: AbortController | null = null
const scrollEl = ref<HTMLElement | null>(null)
const drawerOpen = ref(false)
const cellHeading = ref('')
const cellIds = ref<number[]>([])
const spySection = ref<string | null>(null)
const spyVisible = new Set<string>()
let observer: IntersectionObserver | null = null
let urlTimer: ReturnType<typeof setTimeout> | undefined
let spyMuted = false
let spySettleTimer: ReturnType<typeof setTimeout> | undefined
let scrollTargetId: string | null | undefined
let scrollRealigns = 0
const chapterItems = shallowRef(new Map<number, QuestionBankListItem>())
const itemStates = ref(new Map<number, 'loading' | 'missing' | 'error'>())
const queuedItems = new Set<number>()
let cardRequest = new AbortController()
const cardRevision = ref(0)
let questionReadVersion: number | undefined

const similarSource = ref<QuestionBankListItem | null>(null)

const queryText = (key: string) => (typeof route.query[key] === 'string' ? String(route.query[key]) : '')
const stages = computed<ChapterExamStageStats[]>(() => profile.value?.stages ?? [])
const currentChapter = computed(() => {
  const chapters = profile.value?.chapters ?? []
  const sectionId = queryText('section')
  const bySection = sectionId
    ? chapters.find(chapter => chapter.sections.some(section => section.id === sectionId))
    : undefined
  const chapterId = queryText('chapter')
  return bySection ?? chapters.find(chapter => chapter.id === chapterId) ?? chapters[0]
})
const chapterSections = computed(
  () => (currentChapter.value?.sections ?? []).filter(section => section.main_count > 0),
)
const blockIds = computed(() => ['overview', ...chapterSections.value.map(section => section.id)])
const currentSection = computed(
  () => chapterSections.value.find(section => section.id === spySection.value),
)

const masteryNodes = computed(() => new Map<string, TrainingOverviewNode>(
  (masteryStore.overview?.nodes ?? [])
    .filter(node => node.kind === 'skill' || node.kind === 'type')
    .map(node => [node.knowledge_key, node]),
))
const masteryState = computed<'idle' | 'loading' | 'ready' | 'error'>(() => {
  const state = masteryStore.loadState
  if (state === 'error') return 'error'
  if (state === 'ready' || state === 'stale-error') return 'ready'
  return 'loading'
})

function storageKey(): string {
  return `chapter-exam:last:${scope.selectedVolumeId}`
}

function persistLast(): void {
  const chapter = currentChapter.value
  if (!chapter || !scope.selectedVolumeId) return
  try {
    localStorage.setItem(storageKey(), JSON.stringify({
      chapterId: chapter.id,
      sectionId: spySection.value,
    }))
  } catch { /* 存储不可用时静默忽略 */ }
}

function restoreLast(): void {
  if (queryText('chapter') || queryText('section')) return
  let saved: { chapterId?: string; sectionId?: string | null } | null = null
  try {
    const raw = localStorage.getItem(storageKey())
    saved = raw ? JSON.parse(raw) : null
  } catch {
    saved = null
  }
  const chapter = saved?.chapterId
    ? profile.value?.chapters.find(row => row.id === saved!.chapterId)
    : undefined
  if (!chapter) return
  const section = saved?.sectionId && chapter.sections.some(row => row.id === saved!.sectionId)
    ? saved!.sectionId
    : undefined
  void router.replace({
    query: { ...route.query, tab: 'exam', chapter: chapter.id, section, stage: undefined, question: undefined },
  })
}

async function loadProfile(): Promise<void> {
  controller?.abort()
  if (!scope.selectedVolumeId) {
    profile.value = null
    loadState.value = 'idle'
    return
  }
  const current = new AbortController()
  controller = current
  loadState.value = 'loading'
  errorMessage.value = ''
  try {
    const value = await bank.loadChapterExamProfile(scope.selectedVolumeId, current.signal)
    if (!current.signal.aborted) {
      profile.value = value
      loadState.value = 'ready'
      restoreLast()
    }
  } catch {
    if (!current.signal.aborted) {
      errorMessage.value = '章节考情暂时无法读取，请重试。'
      loadState.value = 'error'
    }
  }
}
watch(() => scope.selectedVolumeId, volumeId => {
  if (volumeId) void masteryStore.peek(volumeId, true)
  profile.value = volumeId ? bank.chapterExamProfiles.get(volumeId) ?? null : null
  if (profile.value) restoreLast()
  void loadProfile()
}, { immediate: true })
watch(() => bank.readRevision, () => {
  if (scope.selectedVolumeId) void masteryStore.peek(scope.selectedVolumeId, true)
  void loadProfile()
})
onBeforeUnmount(() => {
  cardRequest.abort()
  document.removeEventListener('keydown', onEscape)
  if (questionReadVersion !== undefined) bank.cancelQuestionRead(questionReadVersion)
  controller?.abort()
  observer?.disconnect()
  clearTimeout(urlTimer)
  clearTimeout(spySettleTimer)
  scrollEl.value?.removeEventListener('scrollend', settleSpy)
})
onMounted(() => document.addEventListener('keydown', onEscape))

function onEscape(event: KeyboardEvent): void {
  if (event.key !== 'Escape' || event.defaultPrevented) return
  if (event.target instanceof Element && event.target.closest('[role="dialog"], input, textarea, [contenteditable=true]')) return
  const popover = document.querySelector<HTMLDetailsElement>('.qb-label-popover[open], .qb-card-menu[open], .qb-paper-more[open]')
  if (popover) {
    popover.open = false
    popover.querySelector<HTMLElement>('summary')?.focus()
    event.preventDefault()
    return
  }
  if (similarSource.value) closeSimilar()
  else if (!document.querySelector('[role="dialog"][aria-modal="true"]')) void bank.selectQuestion(null)
}

function baseFilters(ids: number[]): QuestionBankFilters {
  return {
    page: 1,
    pageSize: 100,
    questionIds: ids,
    tagStatus: 'all',
    collapseDuplicates: false,
    includeSkills: true,
    sort: 'difficulty_asc',
  }
}

async function fetchAllPages(
  filters: QuestionBankFilters,
  signal?: AbortSignal,
): Promise<QuestionBankListResponse> {
  const first = await questionBankApi.listQuestions(filters, signal)
  const items = [...first.items]
  for (let page = 2; page <= first.total_pages; page += 1) {
    items.push(...(await questionBankApi.listQuestions({ ...filters, page }, signal)).items)
  }
  return { ...first, items, total_pages: 1 }
}

// 同次渲染的各小节共用一次题卡请求。
function requestCard(id: number): void {
  const state = itemStates.value.get(id)
  if (chapterItems.value.has(id) || state === 'loading' || state === 'missing') return
  itemStates.value.set(id, 'loading')
  queuedItems.add(id)
  if (queuedItems.size !== 1) return
  const signal = cardRequest.signal
  queueMicrotask(async () => {
    if (signal.aborted) return
    const ids = [...queuedItems]
    queuedItems.clear()
    try {
      const result = await fetchAllPages(baseFilters(ids), signal)
      if (signal.aborted) return
      const items = new Map(chapterItems.value)
      for (const row of result.items) items.set(row.id, row)
      chapterItems.value = items
      for (const id of ids) {
        if (items.has(id)) itemStates.value.delete(id)
        else itemStates.value.set(id, 'missing')
      }
    } catch {
      if (!signal.aborted) for (const id of ids) itemStates.value.set(id, 'error')
    }
  })
}

watch([currentChapter, () => bank.readRevision], () => {
  cardRequest.abort()
  cardRequest = new AbortController()
  queuedItems.clear()
  chapterItems.value = new Map()
  itemStates.value.clear()
  cardRevision.value++
}, { flush: 'sync' })

function openCell(title: string, ids: number[]): void {
  const unique = [...new Set(ids)]
  if (!unique.length) return
  cellIds.value = unique.slice(0, 500)
  cellHeading.value = `${title} · ${unique.length} 题${unique.length > 500 ? '（显示前 500 题）' : ''}`
  drawerOpen.value = true
  void bank.selectQuestion(null)
  bank.questions = []
  bank.total = 0
  bank.totalPages = 1
  loadCell()
}

function loadCell() {
  void bank.loadQuestions(baseFilters(cellIds.value), fetchAllPages)
  questionReadVersion = bank.questionReadVersion
}

function onDrawerUpdate(open: boolean): void {
  drawerOpen.value = open
  if (!open) {
    if (questionReadVersion !== undefined) bank.cancelQuestionRead(questionReadVersion)
    cellHeading.value = ''
    void bank.selectQuestion(null)
  }
}

async function ensureAssembly(): Promise<void> {
  if (assembly.loadState === 'idle') await assembly.load()
}

async function addSelectionToAssembly(): Promise<void> {
  if (bank.selectedCount === 0) return
  await ensureAssembly()
  if (assembly.loadState !== 'ready' && assembly.loadState !== 'empty') return
  await assembly.addQuestions(bank.selectedQuestionIds)
}

function openSimilar(question: QuestionBankListItem): void {
  similarSource.value = question
}

function closeSimilar(): void {
  similarSource.value = null
}

/* 放大浏览：全章典型题卡按小节顺序串成一条浏览序列。 */
const viewerStart = ref<{ cardKey: string; tier: ChapterExamCellColumn } | null>(null)
const viewerCards = computed(() => (currentChapter.value?.sections ?? []).flatMap(typicalCardsOf))
let viewerTrigger: HTMLElement | undefined

function openBrowse(cardKey: string, tier: ChapterExamCellColumn): void {
  viewerTrigger = document.activeElement instanceof HTMLElement ? document.activeElement : undefined
  viewerStart.value = { cardKey, tier }
}

function closeBrowse(): void {
  viewerStart.value = null
  const trigger = viewerTrigger
  viewerTrigger = undefined
  void nextTick(() => trigger?.focus({ preventScroll: true }))
}

function queueUrlWrite(): void {
  clearTimeout(urlTimer)
  urlTimer = setTimeout(() => {
    const chapter = currentChapter.value
    if (!chapter) return
    void router.replace({
      query: {
        ...route.query,
        tab: 'exam',
        chapter: chapter.id,
        section: spySection.value ?? undefined,
        stage: undefined,
      },
    })
  }, 300)
}

function setCurrent(id: string | null): void {
  if (spySection.value === id) return
  spySection.value = id
  persistLast()
  queueUrlWrite()
}

function blockEl(id: string): HTMLElement | null {
  return scrollEl.value?.querySelector<HTMLElement>(`[data-cep-block="${id.replace(/"/g, '')}"]`) ?? null
}

function doScroll(id: string | null, behavior: ScrollBehavior): void {
  const root = scrollEl.value
  if (!root) return
  if (!id) {
    root.scrollTo?.({ top: 0, behavior })
    return
  }
  blockEl(id)?.scrollIntoView?.({ behavior, block: 'start' })
}

function scrollToBlock(id: string | null, behavior: ScrollBehavior = preferredScrollBehavior()): void {
  if (!scrollEl.value) return
  scrollTargetId = id
  scrollRealigns = 0
  muteSpyWhileScrolling()
  doScroll(id, behavior)
}

function jumpTo(id: string | null): void {
  setCurrent(id)
  scrollToBlock(id)
}

function evaluateSpy(): void {
  const current = [...blockIds.value].reverse().find(id => spyVisible.has(id))
  if (current !== undefined) setCurrent(current === 'overview' ? null : current)
}

// 程序化滚动途中忽略 spy 结果：scrollend 或兜底计时后统一评估一次，避免滚动经过的小节被写进 URL。
function muteSpyWhileScrolling(): void {
  spyMuted = true
  clearTimeout(spySettleTimer)
  spySettleTimer = setTimeout(settleSpy, 800)
}

// 滚动后才渲染完的内容（典型题、公式）会让目标块漂移，落定后校正位置再评估。
function realignScrollTarget(): boolean {
  const root = scrollEl.value
  const id = scrollTargetId
  if (!root || id === undefined || scrollRealigns >= 3) return false
  const el = id === null ? null : blockEl(id)
  if (id !== null && !el) return false
  const offset = id === null
    ? root.scrollTop
    : el!.getBoundingClientRect().top - root.getBoundingClientRect().top
  if (Math.abs(offset) <= 24) return false
  scrollRealigns += 1
  muteSpyWhileScrolling()
  doScroll(id, 'auto')
  return true
}

function settleSpy(): void {
  clearTimeout(spySettleTimer)
  spySettleTimer = undefined
  if (!spyMuted) return
  spyMuted = false
  if (realignScrollTarget()) return
  scrollTargetId = undefined
  scrollRealigns = 0
  evaluateSpy()
}

function onSpy(entries: IntersectionObserverEntry[]): void {
  for (const entry of entries) {
    const id = (entry.target as HTMLElement).dataset.cepBlock
    if (!id) continue
    if (entry.isIntersecting) spyVisible.add(id)
    else spyVisible.delete(id)
  }
  if (!spyMuted) evaluateSpy()
}

function setupSpy(): void {
  observer?.disconnect()
  observer = null
  const root = scrollEl.value
  if (!root || typeof IntersectionObserver === 'undefined') return
  root.addEventListener('scrollend', settleSpy)
  observer = new IntersectionObserver(onSpy, { rootMargin: '-10% 0px -60% 0px' })
  root.querySelectorAll<HTMLElement>('[data-cep-block]').forEach(el => observer!.observe(el))
}

watch(currentChapter, (chapter, previous) => {
  if (!chapter || chapter === previous) return
  if (chapter.id === previous?.id) return
  spyVisible.clear()
  const raw = queryText('section')
  spySection.value = raw && chapterSections.value.some(section => section.id === raw) ? raw : null
  bank.clearSelection()
  void bank.selectQuestion(null)
  drawerOpen.value = false
  cellHeading.value = ''
  void nextTick(() => {
    setupSpy()
    scrollToBlock(spySection.value, 'auto')
  })
  persistLast()
}, { immediate: true })

watch(() => route.query.section, (raw) => {
  const id = typeof raw === 'string' && raw ? raw : null
  const valid = id && chapterSections.value.some(section => section.id === id) ? id : null
  if (valid === spySection.value) return
  spySection.value = valid
  persistLast()
  void nextTick(() => scrollToBlock(valid))
})

function selectChapter(id: string): void {
  void bank.selectQuestion(null)
  void router.replace({
    query: { ...route.query, tab: 'exam', chapter: id, section: undefined, stage: undefined, question: undefined },
  })
}

function chipLabel(section: ChapterExamSectionData): string {
  return section.label.split(/\s+/)[0] || section.label
}

function sectionCoverage(section: ChapterExamSectionData, stageKey: ChapterExamStage): string {
  const cell = section.coverage[stageKey]
  const percent = cell.percent === null ? '—' : `${cell.percent}%`
  return `${cell.groups}/${cell.of} 组（${percent}）`
}
</script>

<template>
  <StatePanel
    v-if="!scope.selectedVolumeId"
    kind="empty"
    title="请先选择教学学期"
    description="按教学学期查看各章在期中、期末卷中的出题情况。"
  ><template #actions><AppButton @click="examPicker = true">选择教学学期</AppButton></template></StatePanel>
  <StatePanel v-else-if="loadState === 'loading' && !profile" kind="loading" title="正在统计本册期中与期末卷…" />
  <StatePanel
    v-else-if="loadState === 'error' && !profile?.chapters.length"
    kind="error"
    :title="errorMessage"
    retry-label="重新加载"
    @retry="loadProfile"
  />
  <StatePanel v-else-if="loadState === 'ready' && profile && !profile.chapters.length" kind="empty"
    title="本学期没有可展示的章节" description="可切换教学学期，查看其他册别的章节考情。">
    <template #actions><AppButton @click="examPicker = true">切换教学学期</AppButton></template>
  </StatePanel>
  <div v-else-if="profile" class="chapter-exam qb-browse-pane">
    <FeedbackBanner v-if="loadState === 'error'" tone="warning" description="章节考情更新失败，正在显示上次的结果。" action-label="重试" @action="loadProfile" />
    <header class="cep-head">
      <nav class="cep-chapters" aria-label="教材章节" @keydown="moveChoice($event, 'horizontal')">
        <AppButton
          v-for="chapter in profile.chapters"
          :key="chapter.id"
          size="small"
          class="cep-chapter-tab"
          :class="{ 'is-selected': chapter.id === currentChapter?.id }"
          :aria-current="chapter.id === currentChapter?.id ? 'true' : undefined"
          :title="`本章主考 ${chapter.totals.midterm.main + chapter.totals.final.main} 题`"
          :aria-label="`${chapter.label} · 本章主考 ${chapter.totals.midterm.main + chapter.totals.final.main} 题`"
          @click="selectChapter(chapter.id)"
        >{{ chapter.label }}<small>{{ chapter.totals.midterm.main + chapter.totals.final.main }}</small></AppButton>
      </nav>
      <div class="cep-context">
        <nav v-if="currentChapter" class="cep-index" aria-label="小节索引" @keydown="moveChoice($event, 'horizontal')">
          <button
            type="button"
            class="qb-filter-chip cep-index-chip"
            :class="{ 'is-active': !currentSection }"
            :aria-current="!currentSection ? 'true' : undefined"
            @click="jumpTo(null)"
          >本章总览</button>
          <button
            v-for="section in currentChapter.sections"
            :key="section.id"
            type="button"
            class="qb-filter-chip cep-index-chip"
            :class="{ 'is-active': currentSection?.id === section.id }"
            :aria-current="currentSection?.id === section.id ? 'true' : undefined"
            :disabled="!section.main_count"
            :title="section.label"
            @click="jumpTo(section.id)"
          >{{ chipLabel(section) }}</button>
        </nav>
        <div class="cep-scope">
          <OverviewScopeBar weak-share-note="明显薄弱占比 = 明显薄弱人数 ÷（明显薄弱＋不稳＋掌握人数），证据不足的学生不进分母。" />
        </div>
      </div>
    </header>
    <div ref="scrollEl" class="cep-scroll">
      <section v-if="currentChapter" class="cep-block" data-cep-block="overview" aria-label="本章总览">
        <ChapterExamOverview
          :chapter="currentChapter"
          :stages="stages"
          :merged-groups="profile.merged_groups"
          :mastery="masteryNodes"
          :mastery-state="masteryState"
          @section="jumpTo"
          @cell="openCell"
        />
      </section>
      <section
        v-for="section in chapterSections"
        :key="section.id"
        class="cep-block cep-section-block"
        :data-cep-block="section.id"
      >
        <header class="cep-section-head">
          <h3 class="cep-block-title">{{ section.label }}</h3>
          <p class="cep-coverage">
            <span>本节主考 <b>{{ section.main_count }}</b> 题</span>
            <span>出卷率 · 期中 <b>{{ sectionCoverage(section, 'midterm') }}</b></span>
            <span>期末 <b>{{ sectionCoverage(section, 'final') }}</b></span>
          </p>
        </header>
        <ChapterExamSection
          :section="section"
          :is-current="section.id === currentSection?.id"
          :stages="stages"
          :mastery="masteryNodes"
          :mastery-state="masteryState"
          :items="chapterItems"
          :item-states="itemStates"
          :card-revision="cardRevision"
          @cell="openCell"
          @read-card="requestCard"
          @similar="openSimilar"
          @browse="openBrowse"
        />
      </section>
    </div>
    <footer v-if="bank.selectedCount && !drawerOpen" class="cep-selection" role="status">
      <span>已选 <strong>{{ bank.selectedCount }}</strong> 题</span>
      <span class="cep-selection__actions">
        <QuestionBasketButton variant="primary" size="small" @click="addSelectionToAssembly" />
        <AppButton type="button" variant="ghost" size="small" @click="bank.clearSelection">清空选择</AppButton>
      </span>
    </footer>
  </div>

  <Sheet :open="drawerOpen" @update:open="onDrawerUpdate">
    <SheetContent class="cep-cell-drawer gap-0" :aria-describedby="undefined">
      <SheetHeader class="cep-drawer-head">
        <SheetTitle as="h2">{{ cellHeading }}</SheetTitle>
      </SheetHeader>
      <FeedbackBanner v-if="assembly.message" tone="warning" :description="assembly.message" />
      <QuestionLedger show-restore :retry-list="loadCell" />
    </SheetContent>
  </Sheet>

  <QuestionSimilarSheet :source="similarSource" @close="closeSimilar" />

  <ChapterExamTypicalViewer
    v-if="viewerStart"
    :key="cardRevision"
    :cards="viewerCards"
    :start="viewerStart"
    :items="chapterItems"
    @close="closeBrowse"
  />
</template>
