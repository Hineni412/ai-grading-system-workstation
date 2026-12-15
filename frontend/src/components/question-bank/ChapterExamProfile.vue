<script setup lang="ts">
import { ArrowLeft, ChevronLeft, ChevronRight, Info, LayoutGrid, Library } from '@lucide/vue'
import { computed, defineAsyncComponent, inject, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'
import { examPickerKey } from '../../composables/useSessionSwitch'
import { useRoute, useRouter } from 'vue-router'

import {
  questionBankApi,
  type ChapterExamCellColumn,
  type ChapterExamProfile,
  type ChapterExamSection as ChapterExamSectionData,
  type ChapterExamChapter as Chapter,
  type ChapterExamSkillRow as Skill,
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
import AppDialog from '../design-system/AppDialog.vue'
import ChapterExamAtlas from './ChapterExamAtlas.vue'
import ChapterExamLibrary from './ChapterExamLibrary.vue'
import { chapterTotal, mainSection, positions, stageNames, subsetIds, tierNames, tiers, type ChapterView,
  type ExamEvidence, type ExamSubset } from './chapterExamData'
import StatePanel from '../design-system/StatePanel.vue'
import OverviewScopeBar from '../knowledge-overview/OverviewScopeBar.vue'
import QuestionLedger from './QuestionLedger.vue'
import QuestionBasketButton from './QuestionBasketButton.vue'
import QuestionSimilarSheet from './QuestionSimilarSheet.vue'
import ChapterExamOverview from './ChapterExamOverview.vue'
import ChapterExamSection from './ChapterExamSection.vue'
import ChapterExamTypicalViewer from './ChapterExamTypicalViewer.vue'
import { examTargetName, typicalCardsOf } from './chapterExamTypical'
import '../../styles/chapter-exam-profile.css'


const route = useRoute()
const router = useRouter()
const TypeMasteryDrawer = defineAsyncComponent(() => import('../knowledge-overview/TypeMasteryDrawer.vue'))
const typeDrawerOpen = ref(false)
const typeDrawerKey = ref('')
function inspectType(key: string) {
  typeDrawerKey.value = key
  typeDrawerOpen.value = true
}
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
const view = ref<ChapterView>('home')
const libraryOpen = ref(false)
const guideOpen = ref(false)
const choice = ref<{ section: string; key: string | null }>()
const allSections = computed(() => profile.value?.chapters.flatMap(chapter => chapter.sections) ?? [])
const total = computed(() => profile.value?.chapters.reduce((sum, ch) => sum + chapterTotal(ch), 0) ?? 0)
const cardCount = computed(() => allSections.value.reduce((sum, s) => sum + typicalCardsOf(s).length, 0))
const currentSection = computed(() => {
  const chapter = currentChapter.value
  if (!chapter) return
  return chapter.sections.find(section => section.id === queryText('section')) ?? mainSection(chapter)
})
const currentSkill = computed(() => {
  const section = currentSection.value
  if (!section) return
  const saved = choice.value
  const selected = saved?.section === section.id ? section.skills.find(row => row.key === saved.key) : undefined
  return selected ?? section.skills.find(row => row.typical.length) ?? section.skills[0]
})
const lessonIndex = computed(() => allSections.value.findIndex(s => s.id === currentSection.value?.id))
const scopeNote = '明显薄弱占比 = 明显薄弱人数 ÷（明显薄弱＋不稳＋掌握人数），证据不足的学生不进分母。'
const masteryNodes = computed(() => new Map<string, TrainingOverviewNode>(
  (masteryStore.overview?.nodes ?? [])
    .filter(node => node.kind === 'skill' || node.kind === 'type')
    .map(node => [node.knowledge_key, node]),
))
const masteryState = computed<ExamEvidence['state']>(() => {
  const state = masteryStore.loadState
  if (state === 'error') return 'error'
  if (state === 'ready' || state === 'stale-error') return 'ready'
  return 'loading'
})

const evidence = computed<ExamEvidence>(() => ({ nodes: masteryNodes.value, state: masteryState.value }))

function storageKey(): string {
  return `chapter-exam:last:${scope.selectedVolumeId}`
}

function persistLast(): void {
  const chapter = currentChapter.value
  if (!chapter || !scope.selectedVolumeId) return
  try {
    localStorage.setItem(storageKey(), JSON.stringify({
      chapterId: chapter.id,
      sectionId: currentSection.value?.id,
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
  view.value = 'home'
  choice.value = undefined
  libraryOpen.value = false
  guideOpen.value = false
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
  else if (drawerOpen.value || viewerStart.value || libraryOpen.value || guideOpen.value) return
  else if (view.value !== 'home' && !document.querySelector('[role="dialog"]')) switchView('home')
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

// 仅在显示题卡时读取题面，同章切换共用缓存。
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

const subset = ref<ExamSubset>()
function openCell(value: ExamSubset): void {
  subset.value = value
  drawerOpen.value = true
  applySubset()
}

function applySubset() {
  if (!subset.value) return
  const unique = subsetIds(subset.value)
  const title = subset.value.section.label
  if (questionReadVersion !== undefined) bank.cancelQuestionRead(questionReadVersion)
  cellIds.value = unique.slice(0, 500)
  cellHeading.value = `${title} · ${unique.length} 题${unique.length > 500 ? '（显示前 500 题）' : ''}`
  void bank.selectQuestion(null)
  bank.questions = []
  bank.total = 0
  bank.totalPages = 1
  if (unique.length) loadCell()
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
    subset.value = undefined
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

watch(() => currentChapter.value?.id, () => {
  bank.clearSelection()
  if (drawerOpen.value) onDrawerUpdate(false)
  else void bank.selectQuestion(null)
  similarSource.value = null
  viewerStart.value = null
})
watch([currentSection, currentChapter], () => {
  if (queryText('chapter') || queryText('section')) persistLast()
})

let homeOffset = 0
function switchView(next: ChapterView) {
  if (view.value === 'home') homeOffset = scrollEl.value?.scrollTop ?? 0
  view.value = next
  void nextTick(() => {
    if (scrollEl.value) scrollEl.value.scrollTop = next === 'home' ? homeOffset : 0
  })
}

function selectSection(section: ChapterExamSectionData, skill?: Skill) {
  const chapter = profile.value?.chapters.find(c => c.sections.some(s => s.id === section.id))
  if (!chapter) return
  if (skill) choice.value = { section: section.id, key: skill.key }
  else if (currentSection.value?.id !== section.id) choice.value = undefined
  if (currentSection.value?.id === section.id && currentChapter.value?.id === chapter.id) return
  void router.replace({
    query: { ...route.query, tab: 'exam', chapter: chapter.id, section: section.id, stage: undefined, question: undefined },
  })
}
function selectChapter(chapter: Chapter) {
  const section = mainSection(chapter)
  if (section) selectSection(section)
  else void router.replace({
    query: { ...route.query, tab: 'exam', chapter: chapter.id, section: undefined, stage: undefined, question: undefined },
  })
  switchView('home')
  homeOffset = 0
}
function fromAtlas(section: ChapterExamSectionData) {
  selectSection(section)
  homeOffset = 0
  switchView('home')
}
function fromLibrary(section: ChapterExamSectionData, skill: Skill) {
  libraryOpen.value = false
  selectSection(section, skill)
  switchView('lesson')
}
function goLesson(index: number) {
  const section = allSections.value[index]
  if (section) selectSection(section)
  if (scrollEl.value) scrollEl.value.scrollTop = 0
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
  <div v-else-if="profile" class="chapter-exam">
    <FeedbackBanner v-if="loadState === 'error'" tone="warning" description="章节考情更新失败，正在显示上次的结果。" action-label="重试" @action="loadProfile" />
    <div ref="scrollEl" class="ce-scroll">
      <div class="ce-toolbar">
        <button v-if="view!=='home'" class="ce-link" type="button" @click="switchView('home')">
          <ArrowLeft :size="16" />返回章节分析
        </button>
        <template v-if="view==='lesson'">
          <strong>{{ currentChapter?.label }}</strong>
          <div class="ce-jump">
            <button type="button" aria-label="上一节" :disabled="lessonIndex<1" @click="goLesson(lessonIndex-1)"><ChevronLeft :size="16" /></button>
            <select aria-label="选择备课小节" :value="currentSection?.id" @change="goLesson(($event.target as HTMLSelectElement).selectedIndex)">
              <optgroup v-for="c in profile.chapters" :key="c.id" :label="c.label">
                <option v-for="s in c.sections" :key="s.id" :value="s.id">{{ s.label }}</option>
              </optgroup>
            </select>
            <button type="button" aria-label="下一节" :disabled="lessonIndex+1>=allSections.length" @click="goLesson(lessonIndex+1)"><ChevronRight :size="16" /></button>
          </div>
        </template>
        <template v-else>
          <strong>{{ scope.selectedVolume?.label }}</strong>
          <span class="ce-legend">
            <span v-for="row in stages" :key="row.stage"><i :class="row.stage" />{{ stageNames[row.stage] }} {{ row.group_count }} {{ row.unit }}</span>
          </span>
          <span>主考题 {{ total.toLocaleString('zh-CN') }} 道</span>
          <button type="button" aria-label="统计口径" title="统计口径及合并卷组" class="ce-link" @click="guideOpen=true"><Info :size="16" /></button>
          <button v-if="view==='home'" type="button" class="ce-link ce-map-link" @click="switchView('atlas')">
            <LayoutGrid :size="15" />全册热力图
          </button>
        </template>
        <div class="ce-spacer" />
        <span v-if="view==='home' && masteryStore.overview" class="ce-session">本学期 {{ masteryStore.overview.exam_scope.sessions.length }} 场考试 + 已发布训练</span>
        <div v-if="view!=='home'" class="ce-scope"><OverviewScopeBar :weak-share-note="scopeNote" /></div>
        <button type="button" class="ce-link ce-library-link" @click="libraryOpen=true"><Library :size="16" />典型题卡 {{ cardCount }}</button>
      </div>
      <div v-show="view==='home'" class="ce-home">
        <ChapterExamOverview v-if="currentChapter" @inspect="inspectType" :profile="profile" :chapter="currentChapter" :section="currentSection"
          :skill="currentSkill" :evidence="evidence" :visible="view==='home'" @chapter="selectChapter"
          @select="selectSection" @cell="openCell" @guide="guideOpen=true">
          <div v-if="view==='home'" class="ce-scope"><OverviewScopeBar :weak-share-note="scopeNote" /></div>
        </ChapterExamOverview>
      </div>
      <ChapterExamAtlas v-show="view==='atlas'" :profile="profile" :selected="currentSection" :evidence="evidence" @select="fromAtlas" />
      <div v-show="view!=='atlas'">
        <ChapterExamSection v-if="currentSection" @inspect="inspectType" :section="currentSection" :skill="currentSkill"
          :lesson="view==='lesson'" :visible="view!=='atlas'" :evidence="evidence" :items="chapterItems"
          :item-states="itemStates" :card-revision="cardRevision" @cell="openCell"
          @select="selectSection(currentSection!,$event)" @read-card="requestCard" @similar="openSimilar"
          @browse="openBrowse" @lesson="switchView('lesson')" @library="libraryOpen=true" @popular="selectChapter(currentChapter!)" />
      </div>
    </div>
    <ChapterExamLibrary v-if="libraryOpen" :profile="profile" @close="libraryOpen=false" @select="fromLibrary" />
    <AppDialog v-model:open="guideOpen" title="统计口径" width="wide">
      <div class="ce-guide">
        <p>本册计入期中、期末真题 {{ profile.counted_question_count }} 道，其中 {{ total }} 道有本册主考章节。每道整题只归入一个主考小节。</p>
        <p><b>卷组</b>　同阶段的同源试卷合为一组。同组考到多个小节，统计整章出卷率时仅算一组。</p>
        <p><b>出卷率</b>　考过该章或该节的卷组数除以同阶段全部卷组数。变化为期末减期中，单位为百分点。</p>
        <p><b>每组题量</b>　主考题数除以同阶段全部卷组数，包括未考到的卷组。</p>
        <p><b>难度</b>　基础为 1 至不足 4，中档为 4 至不足 7，提高为 7 起。提高题占比按该阶段本章主考题数计算。</p>
        <p><b>题型与题号</b>　同一题型跨节出现时，本章合并统计，卷组去重。难度色段只含已分档的题。题号 20+ 合并第 20 题及以后，未标题号的题仍可从本节题单查看。</p>
        <p><b>优先讲</b>　主考至少 3 题且明显薄弱占比至少 30%。{{ scopeNote }} 班级筛选只影响学情和优先讲，不影响真题统计。</p>
        <details v-if="profile.merged_groups.length">
          <summary>查看合并的 {{ profile.merged_groups.length }} 个卷组</summary>
          <p v-for="(group,i) in profile.merged_groups" :key="i">{{ stageNames[group.stage] }}　{{ group.papers.map(p => p.title).join('、') }}</p>
        </details>
      </div>
    </AppDialog>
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
      <div v-if="subset" class="ce-filters" @change="applySubset">
        <select v-model="subset.skill" aria-label="题型或关键步骤">
          <option :value="undefined">本节全部</option>
          <option v-for="s in subset.section.skills" :key="s.key ?? 'unlinked'" :value="s">{{ examTargetName(s) }}</option>
        </select>
        <select v-model="subset.stage" aria-label="考试阶段">
          <option :value="undefined">全部阶段</option>
          <option v-for="s in stages" :key="s.stage" :value="s.stage">{{ stageNames[s.stage] }}</option>
        </select>
        <select v-model="subset.tier" aria-label="难度">
          <option :value="undefined">全部难度</option>
          <option v-for="t in tiers" :key="t" :value="t">{{ tierNames[t] }}</option>
        </select>
        <select v-model="subset.position" aria-label="题号">
          <option :value="undefined">全部题号</option>
          <option v-for="p in positions" :key="p" :value="p">第 {{ p }} 题</option>
        </select>
      </div>
      <p v-if="!cellIds.length" class="ce-blank">没有符合条件的真题，请调整筛选。</p>
      <QuestionLedger v-else show-restore :retry-list="loadCell" />
    </SheetContent>
  </Sheet>

  <QuestionSimilarSheet :source="similarSource" @close="closeSimilar" />

  <TypeMasteryDrawer v-if="typeDrawerKey" v-model:open="typeDrawerOpen" :target-key="typeDrawerKey"
    :volume-id="scope.selectedVolumeId" origin="chapter-exam" :show-typical="false" />
  <ChapterExamTypicalViewer
    v-if="viewerStart"
    :key="cardRevision"
    :cards="viewerCards"
    :start="viewerStart"
    :items="chapterItems"
    @close="closeBrowse"
  />
</template>
