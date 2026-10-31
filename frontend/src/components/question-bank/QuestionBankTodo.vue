<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Sparkles, Layers, ClipboardCheck, CircleHelp } from '@lucide/vue'
import type { QuestionRepairKind, QuestionRepairPreview, QuestionSkillIndex } from '../../api/question-bank'
import { classificationApi, type ClassificationOverview, type ClassificationField, type ClassificationReviewJob, type TypeReviewJob } from '../../api/question-bank-classification'
import { useQuestionBankStore } from '../../stores/question-bank'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionAnnotationPanel from './QuestionAnnotationPanel.vue'
import ClassificationReserveDialog from './ClassificationReserveDialog.vue'
import PoolTypeDialog from './PoolTypeDialog.vue'
import SkillCandidateReview from './SkillCandidateReview.vue'
import { groupTodoItems, processingCounts, itemRepairSteps, repairStepMeta, repairStepOrder, todoKindLabels, todoManualKinds, type TodoKind, type TodoRow, type RepairStepKey } from './repair-workflow'
import '../../styles/question-bank-workflow.css'

defineProps<{ index: QuestionSkillIndex | null; pendingCount: number }>()
const emit = defineEmits<{ openQuestion: [ref: { questionId: number; paperId: number | null }]; skill: [key: string]; taxonomy: []; repair: [kind: QuestionRepairKind] }>()
const bank = useQuestionBankStore()
const kept = ref<QuestionRepairPreview | null>(null)
const storedPreview = computed(() => bank.repairPreviews.get('all') ?? null)
watch(storedPreview, value => { if (value) kept.value = value })
const repairPreview = computed(() => storedPreview.value ?? kept.value)
const overview = ref<ClassificationOverview | null>(null)
const previewLoading = ref(false)
const previewFailed = ref(false)
const reserveFailed = ref(false)
const legacyVolume = ref<string | null>(null)
const mode = ref<'manual' | 'ai' | 'reserve' | 'complete'>('manual')
const manualMode = ref<'questions' | 'classifications'>('questions')
const lanes = computed(() => groupTodoItems(repairPreview.value))
const results = computed(() => processingCounts(repairPreview.value))
const aiCount = computed(() => lanes.value.ai.length)
const manualCount = computed(() => todoManualKinds.reduce((sum, kind) => sum + lanes.value.counts[kind], 0))
const reviewCount = computed(() => (overview.value?.review_jobs ?? []).reduce((n, j) => n + j.proposal_count, 0)
  + (overview.value?.type_review_jobs ?? []).reduce((n, j) => n + j.proposal_count, 0)
  + (overview.value?.legacy_skill_reviews ?? []).reduce((n, j) => n + j.proposal_count, 0))
const reviewJobs = computed(() => [
  ...(overview.value?.review_jobs ?? []).map(job => ({ ...job, kind: 'classification' as const })),
  ...(overview.value?.type_review_jobs ?? []).map(job => ({ ...job, field: 'types' as const, label: '题型', question_count: 0, kind: 'type' as const })),
])
const activeReviewId = ref<number | null>(null)
const currentReview = computed(() => reviewJobs.value.find(j => j.job_id === activeReviewId.value) ?? reviewJobs.value[0])
watch(reviewCount, n => { if (n && !manualCount.value) manualMode.value = 'classifications' })
const activeField = ref<ClassificationField>('types')
const reserveFields = computed(() => (overview.value?.fields ?? []).filter(field => field.question_count > 0))
const reserveField = computed(() => reserveFields.value.find(field => field.key === activeField.value) ?? reserveFields.value[0])
const activeStep = ref<RepairStepKey>('analysis')
const aiSteps = computed(() => repairStepOrder.map(key => ({ key, meta: repairStepMeta[key],
  items: lanes.value.ai.filter(item => itemRepairSteps(item).includes(key)) })).filter(step => step.items.length))
const currentStep = computed(() => aiSteps.value.find(step => step.key === activeStep.value) ?? aiSteps.value[0])
const taskTitles: Record<TodoKind, string> = { criteria: '判定点已退回', source: '需核对资料', no_link: '关联待核对', pool: '分类储备' }
type TodoFilter = 'all' | TodoKind
const filter = ref<TodoFilter>('all')
const itemLimit = ref(20)
const selectedId = ref<number | null>(null)
const lastRow = ref<TodoRow | null>(null)
const rows = computed(() => lanes.value.rows.filter(row => row.kind !== 'pool' && (filter.value === 'all' || row.kind === filter.value)))
const displayRows = computed(() => rows.value.slice(0, itemLimit.value))
const selectedRow = computed(() => rows.value.find(row => row.id === selectedId.value) ?? (lastRow.value?.id === selectedId.value ? lastRow.value : null))
const panelTask = computed(() => selectedRow.value && bank.detail?.id === selectedRow.value.id ?
  { kind: selectedRow.value.kind, title: taskTitles[selectedRow.value.kind], reason: selectedRow.value.problem } : undefined)
function choose(row: TodoRow) {
  if (row.id === selectedId.value) return
  selectedId.value = row.id; void bank.selectQuestion(row.id)
}
function setFilter(kind: TodoFilter) {
  filter.value = kind; itemLimit.value = 20
  if (!rows.value.some(row => row.id === selectedId.value)) {
    const first = rows.value[0]; selectedId.value = first?.id ?? null; void bank.selectQuestion(selectedId.value)
  }
}
watch(selectedRow, row => { if (row) lastRow.value = row })
watch(rows, list => {
  if (selectedId.value !== null && (list.some(row => row.id === selectedId.value) || lastRow.value?.id === selectedId.value)) return
  const first = list[0]; selectedId.value = first?.id ?? null
  if (first && mode.value === 'manual') void bank.selectQuestion(first.id)
})
watch(() => bank.selectedQuestionId, id => {
  if (id && id !== selectedId.value && lanes.value.rows.some(row => row.id === id)) selectedId.value = id
})
watch(mode, value => { if (value === 'manual' && selectedId.value && bank.detail?.id !== selectedId.value) void bank.selectQuestion(selectedId.value) })
const dialogOpen = ref(false)
const dialogField = ref<ClassificationField>('types')
const dialogLabel = ref('题型')
const reviewJobId = ref<number | null>(null)
const typeDialogOpen = ref(false)
const typeReviewId = ref<number | null>(null)
const typePreview = computed(() => repairPreview.value ? { ...repairPreview.value, pool_review_job_id: typeReviewId.value } : null)
function organizeField() {
  if (!reserveField.value) return
  dialogField.value = reserveField.value.key; dialogLabel.value = reserveField.value.label
  reviewJobId.value = null; dialogOpen.value = true
}
function openReview(job: ClassificationReviewJob | TypeReviewJob, kind: string) {
  if (kind === 'type') { typeReviewId.value = job.job_id; typeDialogOpen.value = true; return }
  const value = job as ClassificationReviewJob
  dialogField.value = value.field; dialogLabel.value = value.label; reviewJobId.value = value.job_id; dialogOpen.value = true
}
let sequence = 0
let initialized = false
function setMode(value: typeof mode.value) { initialized = true; mode.value = value }
async function loadPreview() {
  const seq = ++sequence
  previewLoading.value = true; previewFailed.value = false; reserveFailed.value = false
  const outcomes = await Promise.allSettled([bank.loadRepairPreview('all'), classificationApi.overview()])
  if (seq !== sequence) return
  previewFailed.value = outcomes[0].status === 'rejected'
  if (outcomes[1].status === 'fulfilled') overview.value = outcomes[1].value
  else reserveFailed.value = true
  previewLoading.value = false
  if (!initialized && repairPreview.value) {
    mode.value = results.value.attention ? (manualCount.value ? 'manual' : 'ai') : results.value.awaiting ? 'reserve' : 'complete'
    if (reviewCount.value && !manualCount.value) manualMode.value = 'classifications'
    initialized = true
  }
}
async function afterSaved() {
  const current = rows.value
  const saved = selectedRow.value?.id
  const idx = current.findIndex(row => row.id === saved)
  const follow = current[idx + 1]?.id ?? current[0]?.id
  bank.invalidateRepairPreviews(); bank.invalidateReadSnapshots()
  await loadPreview()
  const target = rows.value.find(row => row.id === saved) ?? rows.value.find(row => row.id === follow) ?? rows.value[0]
  selectedId.value = target?.id ?? null; await bank.selectQuestion(selectedId.value)
}
function afterChanged() { bank.invalidateRepairPreviews(); bank.invalidateReadSnapshots(); void loadPreview() }
watch(() => bank.readRevision, () => { void loadPreview() })
void loadPreview()
onBeforeUnmount(() => { sequence++ })
</script>

<template>
  <section class="qb-workflow qb-todo-v3">
    <header class="qb-workflow-heading"><div><h2>题目处理结果 · 全部试卷</h2><p>前置技能也是正常关联。题型或关键步骤有明确无匹配说明时，保留为待归类。</p></div><span class="qb-focus-muted">{{ repairPreview?.completion_summary?.question_count ?? repairPreview?.scanned_count ?? '—' }} 道去重题<template v-if="reviewCount"> · {{ reviewCount }} 组分类建议可确认</template></span></header>
    <StatePanel v-if="!repairPreview && previewLoading" kind="loading" title="正在读取题目处理进度…" />
    <StatePanel v-else-if="!repairPreview && previewFailed" kind="error" title="待处理题目暂时无法读取" retry-label="重试" @retry="loadPreview" />
    <template v-if="repairPreview">
      <details v-if="repairPreview.completion_summary" class="qb-result-details qb-focus-muted" aria-label="分项完成统计">
        <summary>查看分析细节</summary>
        <p>全部 {{ repairPreview.completion_summary.question_count }} 道去重题：基础分析完整 {{ repairPreview.completion_summary.basic_complete_count }} 道 · 训练归类可用 {{ repairPreview.completion_summary.training_ready_count }} 道 · 步骤诊断待整理 {{ repairPreview.completion_summary.diagnostics_pending_count }} 道。</p>
        <p>分类已匹配 {{ repairPreview.completion_summary.classification_matched_count }} 道 · 原范围已核对无匹配 {{ repairPreview.completion_summary.classification_unmatched_count }} 道 · 尚无完整结论 {{ repairPreview.completion_summary.classification_pending_count }} 道。各用途可能重叠，不能相加；基础完整不表示全部标签已匹配或数学内容已人工核实。</p>
      </details>
      <p v-if="previewFailed || reserveFailed" class="qb-workflow-read-error" role="alert">{{ reserveFailed ? '分类储备暂时无法更新。' : '题目清单暂时无法更新。' }}当前保留上次结果。<AppButton variant="ghost" size="small" @click="loadPreview">重试</AppButton></p>
      <nav class="qb-workflow-modes" aria-label="题目处理状态">
        <button :class="{ 'is-active': mode === 'complete' }" :aria-pressed="mode === 'complete'" @click="setMode('complete')"><ClipboardCheck :size="19" /><span>完成</span><b>{{ results.complete }} 题</b></button>
        <button :class="{ 'is-active': mode === 'reserve' }" :aria-pressed="mode === 'reserve'" @click="setMode('reserve')"><Layers :size="19" /><span>完成·待归类</span><b>{{ results.awaiting }} 题</b></button>
        <button :class="{ 'is-active': mode === 'manual' || mode === 'ai' }" :aria-pressed="mode === 'manual' || mode === 'ai'" @click="setMode(manualCount || reviewCount ? 'manual' : 'ai')"><Sparkles :size="19" /><span>需处理</span><b>{{ results.attention }} 题</b></button>
      </nav>
      <nav v-if="mode === 'manual' || mode === 'ai'" class="qb-todo-filters" aria-label="处理方式">
        <button class="qb-filter-chip" :class="{ 'is-active': mode === 'manual' }" @click="setMode('manual')">人工核对 {{ manualCount }} 题<template v-if="reviewCount"> · 确认分类建议</template></button>
        <button class="qb-filter-chip" :class="{ 'is-active': mode === 'ai' }" @click="setMode('ai')">补齐缺少资料 {{ aiCount }} 题</button>
      </nav>
      <template v-if="mode === 'manual'">
        <nav class="qb-todo-filters" aria-label="人工处理类别"><button class="qb-filter-chip" :class="{ 'is-active': manualMode === 'questions' }" @click="manualMode = 'questions'">核对题目 {{ manualCount }} 题</button><button class="qb-filter-chip" :class="{ 'is-active': manualMode === 'classifications' }" @click="manualMode = 'classifications'">确认分类建议 {{ reviewCount }} 组</button></nav>
        <template v-if="manualMode === 'classifications'">
          <div v-if="overview?.legacy_skill_reviews?.length" class="qb-legacy-reviews"><span>历史关键步骤建议</span><button v-for="entry in overview.legacy_skill_reviews" :key="entry.volume_id" class="qb-link" @click="legacyVolume = entry.volume_id">查看 {{ entry.proposal_count }} 组已保存建议</button></div>
          <StatePanel v-if="!reviewJobs.length && !overview?.legacy_skill_reviews?.length" kind="empty" title="暂无需要确认的分类建议" description="分类储备经过 AI 批量整理后，建议会出现在这里。" />
          <div v-if="reviewJobs.length" class="qb-focus-layout"><nav class="qb-focus-nav" aria-label="待确认的整理批次"><button v-for="entry in reviewJobs" :key="entry.job_id" :class="{ 'is-active': currentReview?.job_id === entry.job_id }" @click="activeReviewId = entry.job_id"><span>{{ entry.label }}</span><small>{{ entry.proposal_count }} 组建议 · 整理批次 {{ entry.job_id }}</small></button></nav><section v-if="currentReview" class="qb-focus-detail"><h3>确认{{ currentReview.label }}建议</h3><p>逐组核对归并理由和题目依据。只有你勾选的建议会发布，其他内容继续储备。</p><AppButton variant="primary" @click="openReview(currentReview, currentReview.kind)">查看并确认 {{ currentReview.proposal_count }} 组</AppButton></section></div>
        </template>
        <template v-else>
          <nav v-if="manualCount" class="qb-todo-filters" aria-label="按问题筛选"><button class="qb-filter-chip" :class="{ 'is-active': filter === 'all' }" @click="setFilter('all')">全部 {{ manualCount }}</button><button v-for="kind in todoManualKinds.filter(k => lanes.counts[k])" :key="kind" class="qb-filter-chip" :class="{ 'is-active': filter === kind }" @click="setFilter(kind)">{{ todoKindLabels[kind] }} {{ lanes.counts[kind] }}</button></nav>
          <StatePanel v-if="!rows.length" kind="empty" title="当前没有需要核对的题目" :description="reviewCount ? '还有分类建议等待确认，可切换到“确认分类建议”。' : '资料待核对或判定点退回的题目会出现在这里。'" />
          <div v-else class="qb-todo-columns"><div class="qb-todo-rows" aria-label="待核对题目"><button v-for="row in displayRows" :key="row.id" class="qb-todo-row" :class="{ 'is-selected': selectedRow?.id === row.id }" :aria-pressed="selectedRow?.id === row.id" @click="choose(row)"><span class="qb-todo-row__head"><strong>第 {{ row.question_number }} 题</strong><small>{{ todoKindLabels[row.kind] }}</small></span><span class="qb-todo-row__paper">{{ row.paper_title }}</span><span class="qb-todo-row__problem">{{ row.problem }}</span></button><div class="qb-workflow-list-footer"><span>显示 {{ displayRows.length }} / {{ rows.length }} 题</span><AppButton v-if="displayRows.length < rows.length" variant="ghost" size="small" @click="itemLimit += 20">查看更多</AppButton></div></div><div class="qb-todo-pane"><template v-if="selectedRow"><div class="qb-todo-pane__tools"><span>{{ selectedRow.paper_title }}</span><button class="qb-link" @click="emit('openQuestion', { questionId: selectedRow.id, paperId: null })">在试卷中查看</button></div><p v-if="bank.detailState === 'loading'" role="status">正在打开题目详情…</p><p v-else-if="bank.detailState === 'error'" role="alert">{{ bank.detailError }}<AppButton variant="ghost" size="small" @click="bank.selectQuestion(selectedRow.id)">重试</AppButton></p><QuestionAnnotationPanel v-else-if="bank.detail" :key="selectedRow.id" :question="bank.detail" :task="panelTask" @saved="afterSaved" /></template></div></div>
        </template>
      </template>
      <template v-else-if="mode === 'ai'">
        <StatePanel v-if="!aiCount" kind="empty" title="当前没有可交给 AI 补齐的题目" />
        <div v-else class="qb-focus-layout"><nav class="qb-focus-nav" aria-label="缺少的资料"><button v-for="step in aiSteps" :key="step.key" :class="{ 'is-active': currentStep?.key === step.key }" @click="activeStep = step.key"><span>{{ step.meta.title }}</span><small>{{ step.items.length }} 题</small></button></nav><section v-if="currentStep" class="qb-focus-detail"><h3>{{ currentStep.meta.title }}</h3><p>{{ currentStep.meta.do }}。</p><p class="qb-focus-muted">如果未能补齐，{{ currentStep.meta.miss }}。</p><div class="qb-question-chips"><span v-for="item in currentStep.items.slice(0, 8)" :key="item.id">{{ item.paper_title }} · 第 {{ item.question_number }} 题<br><small>{{ item.attention_reason }}</small></span></div><AppButton variant="primary" @click="emit('repair', 'all')">查看 AI 整理清单 · {{ aiCount }} 题</AppButton></section></div>
      </template>
      <template v-else-if="mode === 'reserve'">
        <p class="qb-reserve-intro">分析已有结果，现有词表暂未匹配。这不算失败，也不要求再次打标；需要完善分类时，再查看已有建议或整理储备。</p>
        <button v-if="reviewCount" class="qb-link" @click="setMode('manual'); manualMode = 'classifications'">查看 {{ reviewCount }} 组分类建议</button>
        <StatePanel v-if="overview && !reserveFields.length" kind="empty" title="当前没有分类储备" description="AI 没有找到合适词条的题目会先积累在这里。" />
        <div v-if="reserveFields.length" class="qb-focus-layout"><nav class="qb-focus-nav" aria-label="分类字段"><button v-for="field in reserveFields" :key="field.key" :class="{ 'is-active': field.key === reserveField?.key }" @click="activeField = field.key"><span>{{ field.label }}</span><small>{{ field.question_count }} 题</small></button></nav><section v-if="reserveField" class="qb-focus-detail"><h3>{{ reserveField.label }}储备</h3><p class="qb-focus-muted">{{ reserveField.question_count }} 道不同题目 · {{ reserveField.item_count }} 项记录</p><p v-if="!reserveField.question_count">当前没有待归并的{{ reserveField.label }}。</p><template v-else><p>AI 会先寻找已有分类，再将含义相同的内容归并。新增分类至少需要 3 道不同题目的依据，证据不足的内容继续储备。</p><AppButton variant="primary" :disabled="reserveFailed || reserveField.question_count < 3" @click="organizeField">{{ reserveField.question_count < 3 ? '积累到 3 题后整理' : '查看范围并整理' }}</AppButton><p v-if="reserveField.question_count > 60" class="qb-focus-muted">本批先整理前 60 道题目，其余保留。</p><ul class="qb-evidence-list"><li v-for="item in reserveField.items.slice(0, 12)" :key="item.key"><div><b>{{ item.proposed_name || ('第 '+item.question_number+' 题') }}</b><small>{{ item.paper_title || ('涉及 '+item.question_ids.length+' 道题目') }}</small></div><span>{{ item.reason }}</span></li></ul></template></section></div>
      </template>
      <template v-else>
        <p>题目和分析资料已保存。本册技能与前置技能都按正常关联保留。</p>
        <RouterLink class="qb-link" to="/question-bank?tab=paper">查看已入库试卷</RouterLink>
      </template>
      <p v-if="lanes.standardNotices.length" class="qb-workflow-local-notice" role="status">{{ lanes.standardNotices[0] }}。相关 AI 操作暂不可用。</p>
    </template>
    <p class="qb-workflow-footnote"><CircleHelp :size="15" />查看清单、核对题目和确认建议不调用模型。AI 整理会先列出范围，确认后开始。</p>
    <ClassificationReserveDialog :open="dialogOpen" :field="dialogField" :label="dialogLabel" :review-job-id="reviewJobId" :model-name="repairPreview?.model_name" :question-meta="overview?.question_meta" @open-question="id => { dialogOpen = false; emit('openQuestion', { questionId: id, paperId: null }) }" @close="dialogOpen = false" @refreshed="afterChanged" />
    <SkillCandidateReview v-if="legacyVolume" :open="!!legacyVolume" :volume-id="legacyVolume" :index="index" @close="legacyVolume = null" @changed="afterChanged" @open-question="emit('openQuestion', $event)" />
    <PoolTypeDialog :open="typeDialogOpen" :preview="typePreview" @close="typeDialogOpen = false" @refreshed="afterChanged" />
  </section>
</template>
