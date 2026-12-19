<script setup lang="ts">
import { repairRead, summaryRead } from './entry-reads'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { PopoverClose, PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { useJobStore } from '../../stores/jobs'
import type { ClassificationField } from '../../api/question-bank-classification'
import { isClassificationPendingKey, pendingClassificationFields, trackedClassificationRecovery } from './classification-reserve-submission'
import { ClipboardCheck } from '@lucide/vue'
import type { QuestionRepairKind, QuestionRepairPreview } from '../../api/question-bank'
import { useQuestionBankStore } from '../../stores/question-bank'
import { moveChoice } from './question-navigation'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionAnnotationPanel from './QuestionAnnotationPanel.vue'
import { groupTodoItems, itemRepairSteps, repairStepMeta, repairStepOrder, todoKindLabels, todoManualKinds, type TodoManualKind, type TodoRow, type RepairStepKey } from './repair-workflow'
import '../../styles/question-bank-workflow.css'

const emit = defineEmits<{ openQuestion: [ref: { questionId: number; paperId: number | null }]; repair: [kind: QuestionRepairKind]; summary: [preview: QuestionRepairPreview | null] }>()
const bank = useQuestionBankStore()
const repairPreview = ref<QuestionRepairPreview | null>(null)
// Legacy paid work stays reachable without loading the old classification ledger.
const ClassificationReserveDialog = defineAsyncComponent(() => import('./ClassificationReserveDialog.vue'))
const PoolTypeDialog = defineAsyncComponent(() => import('./PoolTypeDialog.vue'))
const jobs = useJobStore()
const pendingFields = ref(pendingClassificationFields())
const recovery = ref<{ field: ClassificationField; label: string; id: number | null } | null>(null)
const poolId = ref<number | null>(null)
const recoverable = computed(() => [
  ...Object.values(jobs.jobs).filter(job => jobs.references.has(job.id))
    .map(trackedClassificationRecovery).filter(task => task !== null),
  ...(repairPreview.value?.classification_review_jobs ?? []).map(job => ({
    id: job.job_id, field: job.field, label: job.label,
  })),
].sort((a, b) => b.id - a.id))
const poolReviews = computed(() => repairPreview.value?.type_review_jobs ?? [])
function refreshPending() { pendingFields.value = pendingClassificationFields() }
function onStorage(event: StorageEvent) {
  if (event.key === null || isClassificationPendingKey(event.key)) refreshPending()
}
window.addEventListener('storage', onStorage)
const pagePreview = ref<QuestionRepairPreview | null>(null)
const pageLoading = ref(false)
const pageFailed = ref(false)
let pageController: AbortController | null = null
const previewLoading = ref(false)
const previewFailed = ref(false)
const mode = ref<'manual' | 'ai'>('manual')
const lanes = computed(() => groupTodoItems(pagePreview.value))
const laneCounts = computed(() => repairPreview.value?.todo_counts ?? lanes.value.counts)
const aiCount = computed(() => repairPreview.value?.todo_counts?.ai ?? 0)
const manualCount = computed(() => todoManualKinds.reduce((sum, kind) => sum + laneCounts.value[kind], 0))
const manualKinds = computed(() => todoManualKinds.filter(kind => laneCounts.value[kind]))
const activeStep = ref<RepairStepKey>('analysis')
const aiSteps = computed(() => repairStepOrder.map(key => ({ key, meta: repairStepMeta[key],
  count: repairPreview.value?.repair_step_counts?.[key] ?? 0,
  items: lanes.value.ai.filter(item => itemRepairSteps(item).includes(key)) })).filter(step => step.count))
const currentStep = computed(() => aiSteps.value.find(step => step.key === activeStep.value) ?? aiSteps.value[0])
const taskTitles: Record<TodoManualKind, string> = { criteria: '判定点已退回', source: '需核对资料' }
type TodoFilter = 'all' | TodoManualKind
const filter = ref<TodoFilter>('all')
const selectedId = ref<number | null>(null)
const saveMessage = ref('')
let refreshDetailId: number | null = null
const rows = computed(() => lanes.value.rows.filter(row => filter.value === 'all' || row.kind === filter.value))
const rowList = ref<HTMLElement | null>(null)
const rowTotal = computed(() => pagePreview.value?.page_total ?? 0)
const selectedRow = computed(() => rows.value.find(row => row.id === selectedId.value))
const panelTask = computed(() => selectedRow.value && bank.detail?.id === selectedRow.value.id ?
  { kind: selectedRow.value.kind, title: taskTitles[selectedRow.value.kind], reason: selectedRow.value.problem } : undefined)
function choose(row: TodoRow) {
  if (row.id === selectedId.value) return
  saveMessage.value = ''
  selectedId.value = row.id; void bank.selectQuestion(row.id)
}
function setFilter(kind: TodoFilter) {
  filter.value = kind
}
watch(rows, (list, previous) => {
  if (mode.value !== 'manual') return
  const current = selectedId.value ?? bank.selectedQuestionId
  const index = previous.findIndex(row => row.id === current)
  const target = list.find(row => row.id === current) ?? list[index] ?? list[0]
  const reload = current !== null && current === refreshDetailId
  refreshDetailId = null
  selectedId.value = target?.id ?? null
  if (!reload && bank.selectedQuestionId === selectedId.value) return
  void bank.selectQuestion(selectedId.value)
})
watch(() => bank.selectedQuestionId, id => {
  if (id && id !== selectedId.value && lanes.value.rows.some(row => row.id === id)) selectedId.value = id
})
watch(mode, value => { if (value === 'manual' && selectedId.value && bank.detail?.id !== selectedId.value) void bank.selectQuestion(selectedId.value) })
let sequence = 0
let initialized = false
function setMode(value: typeof mode.value) { initialized = true; mode.value = value }
async function loadPreview() {
  const seq = ++sequence
  previewLoading.value = true; previewFailed.value = false
  const summary = summaryRead.take() ?? await summaryRead.read().catch(() => null)
  if (seq !== sequence) return
  previewFailed.value = !summary
  if (summary) repairPreview.value = summary
  emit('summary', summary)
  previewLoading.value = false
  if (summary && (!initialized || !(mode.value === 'manual' ? manualCount.value : aiCount.value))) {
    mode.value = manualCount.value || !aiCount.value ? 'manual' : 'ai'
    initialized = true
  }
}
let loadedScope = ''
let failedAppend = false
async function loadPage(append = false) {
  const lane = mode.value === 'manual' ? (filter.value === 'all' ? 'manual' : filter.value)
    : mode.value === 'ai' ? 'ai' : null
  pageController?.abort()
  if (!lane) {
    pageLoading.value = false
    return
  }
  const controller = new AbortController()
  pageController = controller
  const scope = lane === 'ai' ? `ai:${currentStep.value?.key}` : lane
  if (scope !== loadedScope) pagePreview.value = null
  const firstNewRow = rows.value.length
  const loadMoreButton = document.activeElement
  const page = append ? (pagePreview.value?.page ?? 1) + 1 : 1
  pageLoading.value = true; pageFailed.value = false
  try {
    const value = await repairRead.read(controller.signal, lane, page,
      mode.value === 'ai' ? currentStep.value?.key : undefined)
    if (controller.signal.aborted) return
    loadedScope = scope
    pagePreview.value = append && pagePreview.value ? { ...value,
      skill_catalog: value.skill_catalog ?? pagePreview.value.skill_catalog,
      items: [...pagePreview.value.items, ...value.items],
      criteria_review: [...pagePreview.value.criteria_review, ...value.criteria_review] } : value
    if (append && rows.value.length > firstNewRow) {
      await nextTick()
      if (controller.signal.aborted || (document.activeElement !== document.body && document.activeElement !== loadMoreButton)) return
      rowList.value?.querySelectorAll<HTMLButtonElement>('.qb-todo-row')[firstNewRow]?.focus()
    }
  } catch {
    if (!controller.signal.aborted) { failedAppend = append; pageFailed.value = true }
  }
  finally { if (!controller.signal.aborted) pageLoading.value = false }
}
watch([mode, filter, () => currentStep.value?.key, repairPreview], () => void loadPage())
function afterSaved(id: number, skill?: string) {
  // api-data-written already invalidates the store. Only decide what to show
  // when that refresh comes back, without taking over a later selection.
  if (id !== selectedId.value) return
  refreshDetailId = id
  const number = selectedRow.value?.question_number
  saveMessage.value = skill ? `第 ${number} 题已关联「${skill}」` : `第 ${number} 题判定点已保存`
}
function reloadQuestion() {
  refreshDetailId = selectedId.value
  void loadPreview()
}
watch(() => bank.readRevision, () => { void loadPreview() })
void loadPreview()
onBeforeUnmount(() => {
  window.removeEventListener('storage', onStorage)
  sequence++
  pageController?.abort()
})
</script>

<template>
  <section class="qb-workflow qb-todo-v3" :class="{ 'is-question-review': mode === 'manual' }">
    <header class="qb-workflow-heading">
      <h2>待处理题目</h2>
      <PopoverRoot v-if="pendingFields.length || recoverable.length || poolReviews.length">
        <PopoverTrigger as-child>
          <AppButton variant="disclosure" size="small">找回分类整理任务</AppButton>
        </PopoverTrigger>
        <PopoverPortal>
          <PopoverContent class="qb-recovery-menu fx-popover" aria-label="找回分类整理任务" align="end" :side-offset="8">
            <section v-if="pendingFields.length">
              <h3>待找回的确认</h3>
              <PopoverClose v-for="entry in pendingFields" :key="entry.field" as-child>
                <AppButton variant="ghost" size="small" @click="recovery = { ...entry, id: null }">
                  {{ entry.label }} · {{ entry.question_count }} 题
                </AppButton>
              </PopoverClose>
            </section>
            <section v-if="recoverable.length || poolReviews.length">
              <h3>已找到的原任务</h3>
              <PopoverClose v-for="task in recoverable" :key="task.id" as-child>
                <AppButton variant="ghost" size="small" @click="recovery = task">任务 {{ task.id }} · {{ task.label }}</AppButton>
              </PopoverClose>
              <PopoverClose v-for="task in poolReviews" :key="task.job_id" as-child>
                <AppButton variant="ghost" size="small" @click="poolId = task.job_id">任务 {{ task.job_id }} · 题型</AppButton>
              </PopoverClose>
            </section>
          </PopoverContent>
        </PopoverPortal>
      </PopoverRoot>
    </header>
    <StatePanel v-if="!repairPreview && previewLoading" kind="loading" title="正在读取题目处理进度…" />
    <StatePanel v-else-if="!repairPreview && previewFailed" kind="error" title="待处理题目暂时无法读取" retry-label="重试" @retry="loadPreview" />
    <template v-if="repairPreview">
      <StatePanel v-if="previewFailed" compact kind="error" title="题目统计暂时无法更新" description="当前保留上次读取的统计。" retry-label="重试" @retry="loadPreview" />
      <div v-if="manualCount || aiCount" class="qb-todo-controls">
      <nav class="qb-todo-filters" aria-label="处理方式" @keydown="moveChoice($event, 'horizontal')">
        <button v-if="manualCount" class="qb-filter-chip" :class="{ 'is-active': mode === 'manual' }" :aria-pressed="mode === 'manual'" @click="setMode('manual')">人工核对 {{ manualCount }} 题</button>
        <button v-if="aiCount" class="qb-filter-chip" :class="{ 'is-active': mode === 'ai' }" :aria-pressed="mode === 'ai'" @click="setMode('ai')">补齐缺少资料 {{ aiCount }} 题</button>
      </nav>
      <nav v-if="mode === 'manual' && (manualKinds.length > 1 || filter !== 'all')" class="qb-todo-filters" aria-label="按问题筛选" @keydown="moveChoice($event, 'horizontal')"><button class="qb-filter-chip" :class="{ 'is-active': filter === 'all' }" :aria-pressed="filter === 'all'" @click="setFilter('all')">全部 {{ manualCount }}</button><button v-for="kind in manualKinds" :key="kind" class="qb-filter-chip" :class="{ 'is-active': filter === kind }" :aria-pressed="filter === kind" @click="setFilter(kind)">{{ todoKindLabels[kind] }} {{ laneCounts[kind] }}</button></nav>
      </div>
      <template v-if="mode === 'manual'">
          <StatePanel v-if="pageLoading && !rows.length" kind="loading" title="正在读取待核对题目…" />
          <StatePanel v-else-if="pageFailed && !rows.length" kind="error" title="题目清单暂时无法读取" retry-label="重试" @retry="loadPage()" />
          <AppButton v-else-if="!rows.length && filter !== 'all'" variant="secondary" @click="setFilter('all')">查看全部待核对题目</AppButton>
          <div v-else-if="rows.length" class="qb-todo-columns">
            <div ref="rowList" class="qb-todo-rows" aria-label="待核对题目" @keydown="moveChoice">
              <button v-for="row in rows" :key="row.id" class="qb-todo-row app-choice-mark"
                :class="{ 'is-selected': selectedRow?.id === row.id }" :aria-pressed="selectedRow?.id === row.id" @click="choose(row)">
                <span class="qb-todo-row__head">
                  <strong>第 {{ row.question_number }} 题</strong>
                  <small>{{ todoKindLabels[row.kind] }}</small>
                </span>
                <span class="qb-todo-row__paper" :title="row.paper_title">{{ row.paper_title }}</span>
                <span class="qb-todo-row__problem">{{ row.problem }}</span>
              </button>
              <StatePanel v-if="pageFailed" compact kind="error" title="题目清单暂时无法更新" retry-label="重试" @retry="loadPage(failedAppend)" />
              <div class="qb-workflow-list-footer">
                <span>显示 {{ rows.length }} / {{ rowTotal }} 题</span>
                <AppButton v-if="!pageFailed && rows.length < rowTotal" variant="ghost" size="small" :loading="pageLoading" @click="loadPage(true)">查看更多</AppButton>
              </div>
            </div>
            <div :key="selectedRow?.id" class="qb-todo-pane">
              <template v-if="selectedRow">
                <div class="qb-todo-pane__tools">
                  <span class="qb-todo-pane__paper" :title="selectedRow.paper_title">{{ selectedRow.paper_title }}</span>
                  <button class="qb-link app-text-action" @click="emit('openQuestion', { questionId: selectedRow.id, paperId: null })">在试卷中查看</button>
                </div>
                <QuestionAnnotationPanel v-if="bank.selectedQuestionId === selectedRow.id" :question="bank.detail"
                  :task="panelTask" @saved="afterSaved" @reload="reloadQuestion" />
              </template>
            </div>
          </div>
      </template>
      <template v-else-if="mode === 'ai'">
        <div v-if="aiCount" class="qb-focus-layout">
          <nav class="qb-focus-nav" aria-label="缺少的资料" @keydown="moveChoice">
            <button class="app-choice-mark" v-for="step in aiSteps" :key="step.key" :class="{ 'is-active': currentStep?.key === step.key }"
              :aria-pressed="currentStep?.key === step.key" @click="activeStep = step.key">
              <span>{{ step.meta.title }}</span><small>{{ step.count }} 题</small>
            </button>
          </nav>
          <section v-if="currentStep" class="qb-focus-detail">
            <h3>{{ currentStep.meta.title }} · {{ currentStep.count }} 题</h3>
            <p>{{ currentStep.meta.do }}。如果未能补齐，{{ currentStep.meta.miss }}。</p>
            <AppButton variant="primary" @click="emit('repair', 'all')">查看 AI 整理清单 · {{ aiCount }} 题</AppButton>
            <p class="qb-focus-muted">清单包含全部缺项，同一题只计一次。</p>
            <StatePanel v-if="pageLoading" compact kind="loading" title="正在读取本项题目…" />
            <StatePanel v-else-if="pageFailed" compact kind="error" title="题目清单暂时无法读取" retry-label="重试" @retry="loadPage()" />
            <div v-if="currentStep.items.length" class="qb-question-chips" aria-label="本项题目示例">
              <span v-for="item in currentStep.items.slice(0, 8)" :key="item.id">{{ item.paper_title }} · 第 {{ item.question_number }} 题<br><small>{{ item.attention_reason }}</small></span>
            </div>
          </section>
        </div>
      </template>
    </template>
    <p v-if="saveMessage && mode === 'manual'" class="qb-workflow-footnote" role="status"><ClipboardCheck :size="15" />{{ saveMessage }}</p>
    <ClassificationReserveDialog v-if="recovery" open :field="recovery.field" :label="recovery.label" :review-job-id="recovery.id"
      @close="recovery = null; refreshPending()" @pending-changed="refreshPending" @refreshed="loadPreview"
      @open-question="id => { recovery = null; refreshPending(); emit('openQuestion', { questionId: id, paperId: null }) }" />
    <PoolTypeDialog v-if="poolId" open :preview="repairPreview" :review-job-id="poolId" @close="poolId = null" @refreshed="loadPreview" />
  </section>
</template>

<style scoped>
.qb-recovery-menu {
  z-index: 80;
  max-block-size: min(400px, var(--reka-popover-content-available-height));
  overflow: auto;
  padding: var(--space-3);
  background: var(--color-bg-surface);
  border-radius: var(--radius-panel);
  box-shadow: var(--shadow-overlay);
}
.qb-recovery-menu section { display: grid; gap: var(--space-1); }
.qb-recovery-menu h3 { margin: var(--space-2); font-size: var(--font-size-caption); }
</style>
