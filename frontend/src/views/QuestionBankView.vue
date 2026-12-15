<script setup lang="ts">
import { vContentChange } from '../lib/utils'
import { Tabs, TabPanel, Tag, Checkbox as TCheckbox } from 'tdesign-vue-next'
import { ChartColumnIncreasing, Files, GraduationCap, ListTodo, Tags, Sparkles } from '@lucide/vue'
import AppDialog from '../components/design-system/AppDialog.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import AppButton from '../components/design-system/AppButton.vue'
import AppHelpTooltip from '../components/design-system/AppHelpTooltip.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import { useRoute, useRouter } from 'vue-router'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useAssemblyStore } from '../stores/assembly'
import QuestionBasketDrawer from '../components/question-bank/QuestionBasketDrawer.vue'
import QuestionBasketButton from '../components/question-bank/QuestionBasketButton.vue'
import { assemblyBasketOpen } from '../composables/assembly-basket'
import QuestionBankTodo from '../components/question-bank/QuestionBankTodo.vue'
import QuestionLedger from '../components/question-bank/QuestionLedger.vue'
import QuestionRestoreNotice from '../components/question-bank/QuestionRestoreNotice.vue'
import QuestionTagBrowser from '../components/question-bank/QuestionTagBrowser.vue'
import { parseTagSelection, selectionQuery, type TagPosition } from '../components/question-bank/question-tag-filters'
import ChapterExamProfile from '../components/question-bank/ChapterExamProfile.vue'
import ExamReferencePanel from '../components/question-bank/ExamReferencePanel.vue'
import PaperTags from '../components/question-bank/PaperTags.vue'
import QuestionRepairDialog from '../components/question-bank/QuestionRepairDialog.vue'

import { captureList, moveChoice, restoreList, type ListPosition } from '../components/question-bank/question-navigation'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'

import { questionBankApi, type QuestionBankListItem, type QuestionBankPaper, type QuestionSkillIndex, type QuestionRepairKind, type QuestionRepairPreview } from '../api/question-bank'
import PaperLibrary from '../components/question-bank/PaperLibrary.vue'
import { useJobStore } from '../stores/jobs'
import { useMasteryOverviewStore } from '../stores/mastery-overview'
import { useQuestionBankStore } from '../stores/question-bank'
import { useTaxonomyReviewStore } from '../stores/taxonomy-review'
import '../styles/question-bank.css'

const QuestionImportJobs = defineAsyncComponent(
  () => import('../components/question-bank/QuestionImportJobs.vue'),
)
const TaxonomyCandidateReview = defineAsyncComponent(
  () => import('../components/question-bank/TaxonomyCandidateReview.vue'),
)
const CriteriaReviewPanel = defineAsyncComponent(
  () => import('../components/question-bank/CriteriaReviewPanel.vue'),
)

const route = useRoute()
const router = useRouter()
const scope = useCurriculumScopeStore()
const assembly = useAssemblyStore()
const bank = useQuestionBankStore()
const mastery = useMasteryOverviewStore()
const index = ref<QuestionSkillIndex | null>(null)
const indexLoading = ref(false)
const indexError = ref('')
let indexController: AbortController | null = null
type BankTab = 'entrance' | 'exam' | 'tag' | 'paper' | 'todo'
const TAB_STORAGE_KEY = 'ai-grading:question-bank-tab:v1'
function storedTab(): BankTab {
  try {
    const value = localStorage.getItem(TAB_STORAGE_KEY)
    if (value === 'entrance' || value === 'exam' || value === 'tag' || value === 'paper' || value === 'todo') return value
  } catch { /* unavailable */ }
  return 'exam'
}
function queryTab(query: typeof route.query): BankTab | null {
  const explicit = String(query.tab ?? '')
  if (explicit === 'skill') return 'tag'
  if (explicit === 'entrance' || explicit === 'exam' || explicit === 'tag' || explicit === 'paper' || explicit === 'todo') return explicit
  if (query.skill !== undefined || query.topic !== undefined || query.tagDim !== undefined || query.sec !== undefined || query.type !== undefined || query.kp !== undefined) return 'tag'
  if (query.paper !== undefined) return 'paper'
  return null
}
const VIEW_TABS = [
  { key: 'exam', label: '章节考情', icon: ChartColumnIncreasing },
  { key: 'entrance', label: '中考考情', icon: GraduationCap },
  { key: 'tag', label: '按标签', icon: Tags },
  { key: 'paper', label: '按试卷', icon: Files },
  { key: 'todo', label: '处理结果', icon: ListTodo },
] as const
const tab = computed<BankTab>(() => queryTab(route.query) ?? storedTab())
watch(() => route.query, query => {
  if (queryTab(query) !== null) return
  void router.replace({ query: { ...query, tab: storedTab() } })
}, { immediate: true })
watch(tab, value => {
  try { localStorage.setItem(TAB_STORAGE_KEY, value) } catch { /* unavailable */ }
}, { immediate: true })
watch(() => route.query, query => {
  if (tab.value !== 'tag') return
  if (query.skill === 'unlinked') void router.replace({ query: { ...query, tab: 'todo', skill: undefined } })
  else if (query.tab === 'skill') void router.replace({ query: { ...query, tab: 'tag' } })
}, { immediate: true })
watch(tab, value => {
  if (value !== 'tag' && value !== 'exam' && value !== 'entrance' && bank.papersState === 'idle') void bank.loadPapers()
}, { immediate: true })
const repairOpen = ref(false)
const repairKind = ref<QuestionRepairKind>('all')
function openRepair(kind: QuestionRepairKind = 'all') { repairKind.value = kind; repairOpen.value = true }
const repairPreview = ref<QuestionRepairPreview | null>(null)
const summaryLoading = ref(false)
let summaryController: AbortController | null = null
const manualTodoCount = computed(() => ['criteria', 'source', 'no_link'].reduce((sum, kind) =>
  sum + (repairPreview.value?.todo_counts?.[kind as 'criteria' | 'source' | 'no_link'] ?? 0), 0))
const todoCount = computed(() => repairPreview.value?.completion_summary?.needs_attention_count ?? null)
const todoReviewCount = computed(() => repairPreview.value?.classification_review_count ?? 0)
const todoHint = computed(() => {
  if (todoCount.value === null) return summaryLoading.value ? '正在读取全部试卷的处理结果' : '处理结果暂未读到，点击查看'
  return `全部试卷：需处理 ${todoCount.value} 题，可补齐资料 ${repairPreview.value?.todo_counts?.ai ?? 0} 题，需人工核对 ${manualTodoCount.value} 题；另有 ${todoReviewCount.value} 组分类建议可确认`
})
async function prefetchRepairPreview() {
  summaryController?.abort()
  // The processing page reads the same summary and publishes it to the badge.
  if (tab.value === 'todo') { summaryLoading.value = true; return }
  const controller = new AbortController()
  summaryController = controller
  summaryLoading.value = true
  try {
    const value = await questionBankApi.repairSummary(controller.signal)
    if (!controller.signal.aborted) repairPreview.value = value
  } catch { if (!controller.signal.aborted) repairPreview.value = null }
  finally { if (!controller.signal.aborted) summaryLoading.value = false }
}
function showTodoSummary(value: QuestionRepairPreview | null) {
  summaryController?.abort()
  summaryLoading.value = false
  repairPreview.value = value
}
watch(tab, (value, previous) => {
  if (value === 'todo') summaryController?.abort()
  else if (previous === 'todo' && summaryLoading.value) void prefetchRepairPreview()
})
watch(() => scope.selectedVolumeId, () => { repairOpen.value = false }, { immediate: true })
watch(() => bank.readRevision, prefetchRepairPreview)
function afterRepairRefresh() {
  bank.invalidateRepairPreviews()
  bank.invalidateReadSnapshots()
  void bank.loadPapers()
}
async function loadIndex() {
  indexController?.abort()
  if (!scope.selectedVolumeId || tab.value === 'entrance') { index.value = null; return }
  const controller = new AbortController()
  indexController = controller
  indexLoading.value = true
  indexError.value = ''
  try { const value = await bank.loadSkillIndex(scope.selectedVolumeId, controller.signal); if (!controller.signal.aborted) index.value = value }
  catch { if (!controller.signal.aborted) indexError.value = '题目统计暂时无法读取，请重试。' }
  finally { if (!controller.signal.aborted) indexLoading.value = false }
}
watch(() => scope.selectedVolumeId, (value, previous) => { index.value = value ? bank.skillIndexes.get(value) ?? null : null; if (previous && value !== previous) void bank.selectQuestion(null); void loadIndex() }, { immediate: true })
watch(() => bank.papers, () => void loadIndex())
watch(() => bank.readRevision, () => void loadIndex())
watch(tab, value => {
  if (value !== 'entrance' && scope.selectedVolumeId && !index.value) void loadIndex()
})
onBeforeUnmount(() => { indexController?.abort(); summaryController?.abort(); mastery.stopReading() })
const tagBrowser = ref<InstanceType<typeof QuestionTagBrowser> | null>(null)
const tagPosition = shallowRef<TagPosition>()
const paperPane = ref<HTMLElement | null>(null)
const paperNumbers = ref<HTMLElement | null>(null)
const questionNotice = ref('')
// 仅在本页内往返时恢复，切册、换卷或收到更新后不沿用旧题目的勾选。
type SavedSelection = { checked: number[]; revision: number; question?: number }
let lastTag: SavedSelection & { position: TagPosition; tags: ReturnType<typeof parseTagSelection> } | undefined
let lastPaper: SavedSelection & ListPosition & { id: number; navTop: number } | undefined
watch(() => scope.selectedVolumeId, () => {
  lastTag = undefined
  lastPaper = undefined
  tagPosition.value = undefined
})
watch(tab, (next, previous) => {
  questionNotice.value = ''
  const checked = [...bank.selectedQuestionIds]
  const revision = bank.readRevision
  const question = bank.selectedQuestionId ?? undefined
  if (previous === 'tag' && tagBrowser.value) {
    const position = tagBrowser.value.capture()
    lastTag = { position, tags: lastTags, checked, revision, question: position.pending ? undefined : question }
  } else if (previous === 'paper' && paperPane.value && bank.appliedFilters.paperIds?.[0]) {
    lastPaper = { id: bank.appliedFilters.paperIds[0], checked, revision, question,
      ...captureList(paperPane.value.querySelector<HTMLElement>('.qb-question-list')),
      navTop: paperNumbers.value?.scrollTop ?? 0 }
  }
  bank.clearSelection()
  if (next === 'tag') {
    // 题单与按试卷共用，切换后不能把上一份试卷当成筛选失败时的缓存。
    bank.questions = []
    bank.total = 0
    bank.totalPages = 1
    const same = lastTag && JSON.stringify(lastTag.tags) === JSON.stringify(parseTagSelection(route.query))
    tagPosition.value = same ? lastTag?.position : undefined
    if (same && lastTag?.revision === revision) bank.selectedQuestionIds = [...lastTag.checked]
  }
})
let lastTags = parseTagSelection(route.query)
watch(() => route.query, query => {
  if (tab.value === 'tag') lastTags = parseTagSelection(query)
})
function setTab(next: BankTab) {
  if (tab.value === next) return
  if (next === 'tag') {
    const question = lastTag?.revision === bank.readRevision ? lastTag.question : undefined
    void router.push({ query: { ...selectionQuery({}, lastTag?.tags ?? parseTagSelection({})), question } })
    return
  }
  const paper = next === 'paper' ? route.query.paper ?? lastPaper?.id : undefined
  const question = lastPaper && lastPaper.id === Number(paper) && lastPaper.revision === bank.readRevision
    ? lastPaper.question : undefined
  void router.push({ query: { tab: next, paper, question } })
}
function openSkill(key: string) {
  const type = index.value?.types?.some(type => type.value === key) || (!key.startsWith('sk_') && /_t\d+$/.test(key))
  void router.push({ query: { tab: 'tag', ...(type ? { type: key } : { skill: key }) } })
}
watch(() => route.query.question, value => {
  const id = Number(value)
  if (Number.isSafeInteger(id) && id > 0 && bank.selectedQuestionId !== id) void bank.selectQuestion(id)
  else if (!value && bank.selectedQuestionId) void bank.selectQuestion(null)
}, { immediate: true })
watch(() => bank.selectedQuestionId, id => {
  const question = id ? String(id) : undefined
  if (route.query.question !== question) void router.replace({ query: { ...route.query, question } })
})
watch([() => bank.selectedQuestionId, () => bank.listState, tab], async ([id, state]) => {
  if (!id || state !== 'ready') return
  await nextTick()
  const card = document.getElementById(`qb-question-${id}`)
  const list = card?.closest('.qb-tag-results') ?? card?.closest('.qb-question-list')
  if (!card || !list || card.contains(document.activeElement) || bank.selectedQuestionId !== id) return
  paperNumbers.value?.querySelector('.is-active')?.scrollIntoView({ block: 'nearest' })
  const bounds = card.getBoundingClientRect(), viewport = list.getBoundingClientRect()
  if (bounds.top < viewport.top || bounds.top >= viewport.bottom) card.scrollIntoView({ block: 'start' })
  card.querySelector<HTMLElement>('.qb-inline-card__title')?.focus({ preventScroll: true })
})

const jobStore = useJobStore()
const taxonomyReview = useTaxonomyReviewStore()
const activePaper = computed(() => bank.papers.find(paper => paper.id === Number(route.query.paper)) ?? null)
const showImport = ref(false)
const importJobs = ref<InstanceType<typeof QuestionImportJobs> | null>(null)
const basketOpen = assemblyBasketOpen
const showTaxonomyReview = ref(false)
const showCriteriaReview = ref(false)
const reviewReturnFocus = ref<HTMLElement | null>(null)
function captureReviewFocus() {
  const active = document.activeElement instanceof HTMLElement ? document.activeElement : null
  reviewReturnFocus.value = active?.closest('details')?.querySelector<HTMLElement>('summary') ?? active
}

onMounted(() => {
  // The library only needs the pending count. The full controlled catalog is
  // loaded on demand when the teacher opens the review workspace.
  // 任务恢复与试卷列表并行发起，不再固定等待，卡片状态能尽早显示。
  void taxonomyReview.loadSummary()
  prefetchRepairPreview()
  void scope.initialize()
  void jobStore.initialize()
  if (assembly.loadState === 'idle') void assembly.load()
})

function openPaper(paper: QuestionBankPaper, questionId?: number): void {
  void router.push({ query: { tab: 'paper', paper: String(paper.id), question: questionId ? String(questionId) : undefined } })
}
const paperIncomplete = ref(new Set<number>())
const paperStatus = ref<'loading' | 'ready' | 'error'>('loading')
let paperController: AbortController | null = null
let paperReadVersion: number | undefined
onBeforeUnmount(() => {
  paperController?.abort()
  if (paperReadVersion !== undefined) bank.cancelQuestionRead(paperReadVersion)
})
function loadPaper() {
  if (paperReadVersion !== undefined) bank.cancelQuestionRead(paperReadVersion)
  paperReadVersion = undefined
  paperController?.abort()
  if (tab.value !== 'paper') return
  const paper = activePaper.value
  if (!paper) return
  const controller = new AbortController()
  paperController = controller
  if (bank.appliedFilters.paperIds?.length !== 1 || bank.appliedFilters.paperIds[0] !== paper.id || bank.appliedFilters.sort !== 'paper_order') {
    bank.clearSelection()
    bank.questions = []; bank.total = 0; bank.totalPages = 1
  }
  paperIncomplete.value = new Set()
  void bank.loadQuestions({ page: 1, pageSize: 100, paperIds: [paper.id], tagStatus: 'all', sort: 'paper_order', includeSkills: true }, async (filters, signal) => {
    const first = await questionBankApi.listQuestions(filters, signal)
    const items = [...first.items]
    for (let page = 2; page <= first.total_pages; page++) items.push(...(await questionBankApi.listQuestions({ ...filters, page }, signal)).items)
    await nextTick()
    return { ...first, items, total_pages: 1 }
  }).then(async () => {
    if (controller.signal.aborted || bank.listState !== 'ready') return
    const position = lastPaper?.id === paper.id && lastPaper.revision === bank.readRevision ? lastPaper : undefined
    lastPaper = undefined
    if (!position) return
    const available = new Set(bank.questions.map(item => item.id))
    bank.selectedQuestionIds = position.checked.filter(id => available.has(id))
    await nextTick()
    if (controller.signal.aborted || (route.query.question && Number(route.query.question) !== position.question)) return
    restoreList(paperPane.value?.querySelector<HTMLElement>('.qb-question-list'), position)
    paperNumbers.value?.scrollTo({ top: position.navTop })
  })
  paperReadVersion = bank.questionReadVersion
  void loadPaperStatus()
}

async function loadPaperStatus() {
  const signal = paperController?.signal
  const paper = activePaper.value
  if (!signal || signal.aborted || !paper) return
  paperStatus.value = 'loading'
  try {
    const filters = { paperIds: [paper.id], analysisStatus: 'incomplete' as const, pageSize: 500 }
    const first = await questionBankApi.listQuestionRefs(filters, signal)
    const ids = first.items.map(item => item.id)
    for (let page = 2; page <= first.total_pages; page++) {
      const next = await questionBankApi.listQuestionRefs({ ...filters, page }, signal)
      ids.push(...next.items.map(item => item.id))
    }
    if (signal.aborted) return
    paperIncomplete.value = new Set(ids)
    paperStatus.value = 'ready'
  } catch {
    if (!signal.aborted) paperStatus.value = 'error'
  }
}
watch([() => route.query.paper, tab, () => bank.papers], loadPaper, { immediate: true })
function navigateQuestion(id: number) {
  if (bank.selectedQuestionId !== id) void bank.selectQuestion(id)
  else document.getElementById(`qb-question-${id}`)?.scrollIntoView({ block: 'start' })
}
async function addPaper() {
  const ids = [...new Set(bank.questions.map(question => question.id))]
  if (assembly.loadState === 'idle') await assembly.load()
  if (assembly.loadState === 'ready' || assembly.loadState === 'empty') await assembly.addQuestions(ids)
}
function questionState(question: QuestionBankListItem) {
  if (paperStatus.value !== 'ready') return paperStatus.value === 'loading' ? '状态读取中' : '状态待核对'
  if (paperIncomplete.value.has(question.id)) return '分析未完成'
  if (question.criteria_needs_review) return '判定点待审核'
  if (!question.labels?.primary_type) return '缺题型'
  const covered = question.labels.knowledge_coverage ?? question.labels.knowledge_points.length > 0
  return covered ? '完整' : '缺知识点'
}
const paperEntries = computed(() => bank.questions.map(question => {
  const state = questionState(question)
  const label = `第 ${question.question_number} 题 · ${state}`
  const missingTag = state === '缺题型' || state === '缺知识点'
  const mark = state === '完整' ? '✓' : state === '判定点待审核' ? '!' : missingTag ? '◇' : state === '状态待核对' ? '?' : '…'
  return { question, state, label, mark, missingTag }
}))
const todoPanel = ref<InstanceType<typeof QuestionBankTodo> | null>(null)
async function openTaxonomyReview() {
  showImport.value = false
  // 新词观察只作为分类储备输入，沿用处理结果中的统一审核入口。
  if (tab.value !== 'todo') await router.push({ query: { tab: 'todo' } })
  await nextTick()
  todoPanel.value?.showReserve()
}

function openCriteriaReview(): void {
  captureReviewFocus()
  showImport.value = false
  showTaxonomyReview.value = false
  showCriteriaReview.value = true
}

async function openCriteriaQuestion(question: QuestionBankListItem): Promise<void> {
  if (bank.papersState !== 'ready') await bank.loadPapers()
  const paper = bank.papers.find((item) => item.id === question.paper_id)
  if (!paper || question.paper_id == null) {
    questionNotice.value = '暂时找不到这道题的来源试卷，请刷新试卷目录后重试。'
    return
  }
  showCriteriaReview.value = false
  openPaper(paper, question.id)
}

async function openCandidateQuestion(ref: { questionId: number; paperId: number | null }): Promise<void> {
  if (bank.papersState !== 'ready') await bank.loadPapers()
  let paperId = ref.paperId
  if (paperId == null) {
    try { paperId = (await questionBankApi.getQuestion(ref.questionId)).paper_id } catch { paperId = null }
  }
  const paper = bank.papers.find((item) => item.id === paperId)
  if (!paper) {
    questionNotice.value = '暂时找不到这道题的来源试卷，请刷新试卷目录后重试。'
    return
  }
  showCriteriaReview.value = false
  openPaper(paper, ref.questionId)
}

</script>

<template>
  <section class="question-bank">
    <PageHeader title="题库管理">
      <template #meta>
        <template v-if="tab === 'paper' || tab === 'todo'">全部试卷</template>
        <template v-else-if="tab === 'entrance' && scope.selectedVolumeId">累计至本册</template>
        <template v-else-if="index">
          本册试卷 {{ index.question_count }} 题
          <AppHelpTooltip label="题库标签覆盖">
            <p>按试卷登记的教材册别统计。</p>
            <p>题型覆盖 {{ index.coverage?.types ?? 0 }} / {{ index.question_count }} 题</p>
            <p>知识点覆盖 {{ index.coverage?.knowledge_points ?? 0 }} / {{ index.question_count }} 题</p>
          </AppHelpTooltip>
        </template>
        <template v-else-if="scope.selectedVolumeId">{{ indexError ? '题量暂时无法读取' : '正在读取题量…' }}</template>
      </template>
      <template #navigation>
        <Tabs :value="tab" class="qb-view-tabs" aria-label="题库视图" @change="setTab($event as BankTab)">
          <TabPanel v-for="item in VIEW_TABS" :key="item.key" :value="item.key">
            <template #label>
              <button type="button" class="qb-view-tab" :aria-current="tab === item.key ? 'page' : undefined" :title="item.key === 'todo' ? todoHint : undefined" @click.stop="setTab(item.key)">
                <component :is="item.icon" :size="15" :stroke-width="2" aria-hidden="true" />
                <span>{{ item.label }}</span>
                <span v-if="item.key === 'todo'" class="qb-todo-tab-count" :class="{ 'is-empty': todoCount === 0 && todoReviewCount === 0, 'has-review': todoCount === 0 && todoReviewCount > 0 }" :aria-label="todoHint">{{ todoCount === 0 && todoReviewCount ? '待确认' : todoCount === null ? '—' : todoCount > 99 ? '99+' : todoCount }}</span>
              </button>
            </template>
          </TabPanel>
        </Tabs>
      </template>
      <template #actions>
        <QuestionRestoreNotice v-if="(tab !== 'tag' || !index || !scope.selectedVolumeId) && (tab !== 'paper' || !activePaper)" />
        <AppButton variant="secondary" @click="openRepair('all')"><template #leading><Sparkles :size="14" :stroke-width="2" aria-hidden="true" /></template>AI 整理</AppButton>
        <div id="qb-library-actions" />
      </template>
      <template #feedback>
        <FeedbackBanner v-if="questionNotice" tone="warning" :description="questionNotice" dismissible @dismiss="questionNotice = ''" />
      </template>
    </PageHeader>
    <div class="qb-workspace-wrap">
    <div v-content-change="tab" class="qb-workspace">
    <QuestionTagBrowser v-if="tab === 'tag'" :key="scope.selectedVolumeId ?? ''" ref="tagBrowser" :position="tagPosition" :index="index" :loading="indexLoading" :error="indexError" @retry="loadIndex" @upload="showImport = true" />
    <div v-show="tab === 'paper'" class="qb-paper-layout">
      <aside class="qb-paper-sidebar qb-browse-pane"><PaperLibrary :defer-analysis="tab === 'todo'" :active-paper-id="activePaper?.id" :header-target="'#qb-library-actions'" :pending-taxonomy-count="taxonomyReview.pendingCount" :pending-taxonomy-state="taxonomyReview.loadState" @open="openPaper" @import="showImport = true" @review-taxonomy="openTaxonomyReview" @review-criteria="openCriteriaReview" /></aside>
      <main v-if="tab === 'paper'" ref="paperPane" class="qb-paper-detail qb-browse-pane">
        <template v-if="activePaper">
          <header class="qb-paper-heading">
            <div>
              <div class="flex flex-wrap items-baseline gap-x-3">
                <h2>{{ activePaper.title }}</h2>
                <QuestionRestoreNotice />
              </div>
              <p class="qb-paper-heading__meta">
                <PaperTags :paper="activePaper" />
                <span v-if="activePaper.grade || activePaper.semester">{{ [activePaper.grade, activePaper.semester].filter(Boolean).join(' · ') }}</span>
                <span>{{ activePaper.question_count }} 题</span>
                <span v-if="activePaper.is_exam_reference" class="qb-paper-heading__reference">★ 深圳中考参照</span>
                <span v-if="paperStatus === 'error'" class="qb-number-legend" role="alert">
                  题号状态暂时无法读取
                  <AppButton size="small" variant="ghost" @click="loadPaperStatus">重试</AppButton>
                </span>
                <span v-else-if="paperStatus === 'loading'" class="qb-number-legend" role="status">正在读取题号状态…</span>
                <span v-else class="qb-number-legend" aria-label="题号状态说明"><span>✓ 完整</span><span>! 待审</span><span>◇ 缺标签</span><span>… 未完成</span></span>
              </p>
            </div>
            <QuestionBasketButton label="整卷加入试卷篮" :disabled="bank.listState !== 'ready' || assembly.loadState === 'loading' || assembly.loadState === 'error'" variant="secondary" @click="addPaper" />
          </header>
          <nav ref="paperNumbers" class="qb-number-nav" aria-label="试卷题号" @keydown="moveChoice($event, 'horizontal', false)">
            <TCheckbox class="qb-paper-select-all" :checked="bank.questions.length > 0 && bank.selectedOnPageCount === bank.questions.length" :indeterminate="bank.selectedOnPageCount > 0 && bank.selectedOnPageCount < bank.questions.length" :disabled="bank.listState !== 'ready' || bank.questions.length === 0" @change="checked => bank.selectCurrentPage(checked)">全选题目</TCheckbox>
            <button v-for="{ question, state, label, mark, missingTag } in paperEntries" :key="`${question.id}:${question.question_number}`"
              :aria-current="bank.selectedQuestionId === question.id ? 'true' : undefined" :title="label" :aria-label="label"
              :class="{ 'is-active': bank.selectedQuestionId === question.id, 'is-warning': state === '判定点待审核',
                'is-unlinked': missingTag, 'is-incomplete': state === '分析未完成' }"
              @click="navigateQuestion(question.id)">
              {{ question.question_number }} <small>{{ mark }}</small>
            </button>
          </nav>
          <QuestionLedger paper-mode selection-in-tray :retry-list="loadPaper" />
        </template>
        <StatePanel v-else-if="bank.papersState === 'loading'" kind="loading" title="正在读取试卷目录…" />
        <StatePanel v-else-if="bank.papersState === 'error'" kind="error" title="试卷目录暂时无法读取" retry-label="重试" @retry="bank.loadPapers()" />
        <StatePanel v-else-if="!bank.papers.length" kind="empty" title="还没有入库试卷">
          <template #actions><AppButton @click="showImport = true">上传试卷</AppButton></template>
        </StatePanel>
        <StatePanel v-else kind="empty" :title="route.query.paper ? '这份试卷已不在目录中' : '在左侧选择一份试卷'" description="打开试卷后，可按题号查看详情，或整卷加入试卷篮。" />
      </main>
    </div>
    <ChapterExamProfile v-if="tab === 'exam'" />
    <ExamReferencePanel v-if="tab === 'entrance'" />
    <QuestionBankTodo v-if="tab === 'todo'" ref="todoPanel" :index="index" :pending-count="taxonomyReview.pendingCount" @summary="showTodoSummary" @question="openCriteriaQuestion" @open-question="openCandidateQuestion" @skill="openSkill" @criteria="openCriteriaReview" @taxonomy="openTaxonomyReview" @repair="openRepair" />
    </div>
    <QuestionBasketDrawer v-model:open="basketOpen" context="bank" />
    </div>
    <footer class="qb-basket-tray" aria-label="试卷篮摘要">
      <strong>试卷篮 <span aria-live="polite">{{ assembly.selectedQuestionCount }}</span> 题</strong>
      <div id="qb-batch-actions" />
      <div v-if="assembly.loadState === 'error' || assembly.saveState === 'error' || assembly.saveState === 'conflict' || assembly.message" class="qb-basket-tray__status" role="alert">
        {{ assembly.saveState === 'error' || assembly.saveState === 'conflict' ? '试卷篮未保存。' : '' }}{{ assembly.message }}
        <AppButton v-if="assembly.loadState === 'error'" variant="secondary" size="small" @click="assembly.load()">重试</AppButton>
      </div>
      <span v-else-if="assembly.saveState === 'saving' || assembly.loadState === 'loading'" role="status">{{ assembly.saveState === 'saving' ? '正在保存试卷篮…' : '正在读取试卷篮…' }}</span>
      <div v-else class="qb-basket-tray__items">
        <Tag v-for="question in assembly.orderedQuestions.slice(0, 4)" :key="question.id" size="small" theme="primary" variant="light" :title="`${question.paper_title || '未命名试卷'} · 第 ${question.question_number || question.id} 题`">第 {{ question.question_number || question.id }} 题 · {{ question.question_type || '题目' }}</Tag>
        <small v-if="assembly.selectedQuestionCount > 4">另有 {{ assembly.selectedQuestionCount - 4 }} 题</small>
        <small v-else-if="!assembly.selectedQuestionCount">从题卡加入题目，在这里集中查看。</small>
      </div>
      <AppButton :variant="basketOpen ? 'secondary' : 'primary'" size="small" :aria-expanded="basketOpen" @click="basketOpen = !basketOpen">{{ basketOpen ? '收起试卷篮' : '查看试卷篮' }}</AppButton>
    </footer>
    <QuestionRepairDialog :open="repairOpen" :kind="repairKind" @close="repairOpen = false" @refreshed="afterRepairRefresh" @open-question="repairOpen = false; openCandidateQuestion($event)" />
    <AppDialog :open="showImport" title="上传试卷与任务" class="qb-import-dialog" @update:open="(value: boolean) => { showImport = value }">
      <QuestionImportJobs
        ref="importJobs"
        :pending-taxonomy-count="taxonomyReview.pendingCount"
        :pending-taxonomy-state="taxonomyReview.loadState"
        @review-taxonomy="openTaxonomyReview"
      />
      <template v-if="importJobs?.hasRunningJobs" #footer>
        <AppButton variant="primary" @click="showImport = false">转到后台</AppButton>
      </template>
    </AppDialog>

    <TaxonomyCandidateReview
      v-if="showTaxonomyReview"
      :open="showTaxonomyReview"
      :return-focus="reviewReturnFocus"
      @close="showTaxonomyReview = false"
    />
    <CriteriaReviewPanel
      v-if="showCriteriaReview"
      :open="showCriteriaReview"
      :return-focus="reviewReturnFocus"
      @close="showCriteriaReview = false"
      @open-question="openCriteriaQuestion"
    />
  </section>
</template>
