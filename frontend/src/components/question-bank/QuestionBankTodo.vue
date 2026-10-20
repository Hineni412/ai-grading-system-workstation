<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronDown } from '@lucide/vue'
import { questionBankApi, type QuestionBankListItem, type QuestionRepairKind, type QuestionSkillIndex, type SkillCandidateSummary } from '../../api/question-bank'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useQuestionBankStore } from '../../stores/question-bank'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionAnnotationPanel from './QuestionAnnotationPanel.vue'
import QuestionBankStandardSummary from './QuestionBankStandardSummary.vue'
import SkillCandidateRunDialog from './SkillCandidateRunDialog.vue'
import SkillCandidateReview from './SkillCandidateReview.vue'
import { repairPartLabels, repairStage, type RepairItem } from './repair-workflow'
import '../../styles/skill-candidates.css'
import '../../styles/question-bank-workflow.css'

const props = defineProps<{ index: QuestionSkillIndex | null; pendingCount: number }>()
const emit = defineEmits<{ openQuestion: [ref: { questionId: number; paperId: number | null }]; skill: [key: string]; taxonomy: []; repair: [kind: QuestionRepairKind] }>()
const scope = useCurriculumScopeStore()
const bank = useQuestionBankStore()
const summaryRef = ref<InstanceType<typeof QuestionBankStandardSummary> | null>(null)
const candidateSummary = ref<SkillCandidateSummary | null>(null)
const maintenanceLoaded = ref(false)
const runDialogOpen = ref(false)
const reviewOpen = ref(false)
const gapActive = computed(() => !!candidateSummary.value?.active_run)
const reviewDisabled = computed(() => !candidateSummary.value || (!candidateSummary.value.pending_suggestion_count && !candidateSummary.value.approved_unpublished_skill_count))
const repairPreview = computed(() => scope.selectedVolumeId ? bank.repairPreviews.get(`${scope.selectedVolumeId}:all`) ?? null : null)
const skillsRequired = computed(() => repairPreview.value?.skills_required === true)
const previewFailed = ref(false)
const previewLoading = ref(false)
const itemLimit = ref(20)
const selectedId = ref<number | null>(null)

type TodoKind = 'ai' | 'parked' | 'criteria' | 'source'
interface TodoRow { id: number; kind: TodoKind; question_number: string; paper_title: string; problem: string; missingTypes: boolean }
const kindLabels: Record<TodoKind, string> = { ai: 'AI 可补', criteria: '判定点待核对', source: '资料待核对', parked: '暂时无法归类' }
const taskTitles: Record<TodoKind, string> = { ai: '等待 AI 补齐', parked: '暂时无法归类', criteria: '判定点已退回', source: '需核对资料' }
const criteriaItems = ref<QuestionBankListItem[]>([])
const reviewError = ref(false)
const parkedKinds = new Set(['type_pending', 'no_match'])

function parkedProblem(item: RepairItem): string {
  const parts = item.missing
    .filter(part => part === 'types' || part === 'knowledge_points' || part === 'skills')
    .map(part => repairPartLabels[part])
  return `AI 未找到合适${parts.join('、') || '题型'}`
}
function rowFor(item: RepairItem, inCriteria: boolean): TodoRow {
  const base = { id: item.id, question_number: item.question_number, paper_title: item.paper_title, missingTypes: item.missing.includes('types') }
  if (inCriteria) return { ...base, kind: 'criteria', problem: '判定点已退回，待确认' }
  const stage = repairStage(item)
  if (stage === 'review' || item.blocked_kind === 'standard') return { ...base, kind: 'source', problem: item.blocked_reason }
  if (stage === 'organize' && parkedKinds.has(item.blocked_kind ?? '')) return { ...base, kind: 'parked', problem: parkedProblem(item) }
  return { ...base, kind: 'ai', problem: item.legacy_unclassified ? '旧未归类，待 AI 确认题型' : `等待 AI 补：缺${item.missing.map(part => repairPartLabels[part]).join('、')}` }
}
const allRows = computed<TodoRow[]>(() => {
  const criteriaIds = new Set(criteriaItems.value.map(question => question.id))
  const rows = (repairPreview.value?.items ?? []).map(item => rowFor(item, criteriaIds.has(item.id)))
  const seen = new Set(rows.map(row => row.id))
  for (const question of criteriaItems.value) {
    if (seen.has(question.id)) continue
    rows.push({ id: question.id, kind: 'criteria', question_number: question.question_number,
      paper_title: question.paper_title ?? '', problem: '判定点已退回，待确认', missingTypes: !question.labels?.primary_type })
  }
  return rows
})
const activeRows = computed(() => allRows.value.filter(row => row.kind !== 'parked'))
const parkedRows = computed(() => allRows.value.filter(row => row.kind === 'parked'))
type TodoFilter = 'all' | TodoKind
const filter = ref<TodoFilter>('all')
const chips = computed(() => [
  { key: 'all' as const, label: `全部 ${activeRows.value.length}` },
  ...(['ai', 'criteria', 'source'] as const)
    .map(kind => ({ key: kind, count: activeRows.value.filter(row => row.kind === kind).length }))
    .filter(entry => entry.count > 0)
    .map(entry => ({ key: entry.key, label: `${kindLabels[entry.key]} ${entry.count}` })),
])
const rows = computed(() => (
  filter.value === 'all' ? activeRows.value
    : filter.value === 'parked' ? parkedRows.value
      : activeRows.value.filter(row => row.kind === filter.value)
))
const displayRows = computed(() => rows.value.slice(0, itemLimit.value))
const selectedRow = computed(() => rows.value.find(row => row.id === selectedId.value) ?? null)
const panelTask = computed(() => (selectedRow.value && bank.detail?.id === selectedRow.value.id
  ? { kind: selectedRow.value.kind, title: taskTitles[selectedRow.value.kind], reason: selectedRow.value.problem, missingTypes: selectedRow.value.missingTypes }
  : undefined))
function choose(row: TodoRow) {
  if (row.id === selectedId.value) return
  selectedId.value = row.id
  void bank.selectQuestion(row.id)
}
watch(rows, list => {
  if (!list.length) {
    if (selectedId.value !== null) { selectedId.value = null; void bank.selectQuestion(null) }
    return
  }
  const first = list[0]
  if (first && !list.some(row => row.id === selectedId.value)) {
    selectedId.value = first.id
    void bank.selectQuestion(first.id)
  }
})
watch(filter, () => { itemLimit.value = 20 })
watch(() => bank.selectedQuestionId, id => {
  if (id && id !== selectedId.value && allRows.value.some(row => row.id === id)) selectedId.value = id
})
async function afterSaved() {
  const current = rows.value
  const savedId = selectedRow.value?.id ?? null
  const index = current.findIndex(row => row.id === savedId)
  const followId = (index >= 0 ? current[index + 1] : undefined)?.id ?? current[0]?.id ?? null
  bank.invalidateRepairPreviews(scope.selectedVolumeId || undefined)
  bank.invalidateReadSnapshots()
  await Promise.all([loadPreview(), loadReview()])
  if (!repairPreview.value && !previewFailed.value) await loadPreview()
  const target = rows.value.find(row => row.id === savedId) ?? rows.value.find(row => row.id === followId) ?? rows.value[0] ?? null
  selectedId.value = target?.id ?? null
  await bank.selectQuestion(target?.id ?? null)
}

let reviewController: AbortController | null = null
let previewSequence = 0
async function loadPreview() {
  const volumeId = scope.selectedVolumeId
  if (!volumeId) return
  const sequence = ++previewSequence
  previewLoading.value = true
  previewFailed.value = false
  try { await bank.loadRepairPreview(volumeId, 'all') }
  catch { if (sequence === previewSequence) previewFailed.value = true }
  finally { if (sequence === previewSequence) previewLoading.value = false }
}
async function loadReview() {
  reviewController?.abort()
  const volumeId = scope.selectedVolumeId
  if (!volumeId) return
  const request = new AbortController()
  reviewController = request
  reviewError.value = false
  try {
    const result = await questionBankApi.listQuestions({ page: 1, pageSize: 100, curriculumVolumeIds: [volumeId], criteriaNeedsReview: true }, request.signal)
    if (!request.signal.aborted) criteriaItems.value = result.items
  } catch { if (!request.signal.aborted) reviewError.value = true }
}
function afterCandidateChange() { void summaryRef.value?.refresh(); void loadPreview(); void loadReview() }
function openMaintenance(event: Event) {
  if (event.currentTarget instanceof HTMLDetailsElement && event.currentTarget.open) maintenanceLoaded.value = true
}
const underused = computed(() => [...new Map(props.index?.chapters.flatMap(chapter => [...chapter.cross_section_skills, ...chapter.sections.flatMap(section => section.skills)]).filter(skill => skill.question_count < 5).map(skill => [skill.stable_key, skill])).values()])
const underusedLimit = ref(20)
watch(() => scope.selectedVolumeId, () => {
  previewSequence++
  reviewController?.abort()
  criteriaItems.value = []
  previewFailed.value = false
  reviewError.value = false
  filter.value = 'all'
  selectedId.value = null
  itemLimit.value = 20
  maintenanceLoaded.value = false
  candidateSummary.value = null
  runDialogOpen.value = false
  reviewOpen.value = false
  void loadPreview()
  void loadReview()
}, { immediate: true })
watch(() => repairPreview.value?.fingerprint, (value, previous) => { if (previous && value && value !== previous) void loadReview() })
onBeforeUnmount(() => { previewSequence++; reviewController?.abort() })
</script>

<template>
  <section class="qb-todo qb-workflow">
    <StatePanel v-if="!scope.selectedVolumeId" kind="empty" title="请先选择教学学期" description="在左侧栏“当前考试”中选择教学学期。" />
    <template v-else>
      <header class="qb-todo-heading">
        <h2>题目处理 · 待处理 {{ activeRows.length }} 题</h2>
        <AppButton v-if="repairPreview?.repairable_count" variant="primary" @click="emit('repair', 'all')">交给 AI 补齐 · {{ repairPreview.repairable_count }} 题</AppButton>
      </header>
      <div class="qb-todo-list">
        <StatePanel v-if="!repairPreview && previewLoading" kind="loading" title="正在读取题目处理进度…" />
        <StatePanel v-else-if="!repairPreview && previewFailed" kind="error" title="待处理题目暂时无法读取" description="请重试，不会因此重新分析题目。" retry-label="重试" @retry="loadPreview" />
        <template v-if="repairPreview">
          <p v-if="previewFailed" class="qb-workflow-read-error" role="alert">最新清单读取失败，当前保留上次结果。<AppButton variant="ghost" size="small" @click="loadPreview">重试</AppButton></p>
          <nav class="qb-todo-filters" aria-label="按处理状态筛选">
            <button v-for="entry in chips" :key="entry.key" type="button" class="qb-filter-chip" :class="{ 'is-active': filter === entry.key }" :aria-pressed="filter === entry.key" @click="filter = entry.key">{{ entry.label }}</button>
            <button v-if="parkedRows.length" type="button" class="qb-filter-chip is-parked" :class="{ 'is-active': filter === 'parked' }" :aria-pressed="filter === 'parked'" @click="filter = 'parked'">暂时无法归类 {{ parkedRows.length }}</button>
          </nav>
          <p v-if="reviewError" class="qb-workflow-read-error" role="alert">判定点待核对清单读取失败。<AppButton variant="ghost" size="small" @click="loadReview">重试</AppButton></p>
          <StatePanel v-if="!rows.length" kind="empty" :title="filter === 'all' ? '当前没有待处理题目' : '当前筛选没有题目'" :description="filter === 'all' && parkedRows.length ? `另有暂时无法归类 ${parkedRows.length} 题，不计入待处理，可在上方筛选中查看。` : undefined" />
          <div v-else class="qb-todo-columns">
            <div class="qb-todo-rows" aria-label="待处理题目">
              <button v-for="row in displayRows" :key="row.id" type="button" class="qb-todo-row" :class="{ 'is-selected': selectedRow?.id === row.id }" :aria-pressed="selectedRow?.id === row.id" @click="choose(row)"><span class="qb-todo-row__head"><strong>第 {{ row.question_number }} 题</strong><small>{{ kindLabels[row.kind] }}</small></span><span class="qb-todo-row__paper">{{ row.paper_title }}</span><span class="qb-todo-row__problem">{{ row.problem }}</span></button>
              <div class="qb-workflow-list-footer"><span>显示 {{ displayRows.length }} / {{ rows.length }} 题</span><AppButton v-if="displayRows.length < rows.length" variant="ghost" size="small" @click="itemLimit += 20">查看更多</AppButton></div>
            </div>
            <div class="qb-todo-pane">
              <template v-if="selectedRow">
                <div class="qb-todo-pane__tools"><span class="qb-todo-pane__paper">{{ selectedRow.paper_title }}</span><button type="button" class="qb-link" @click="emit('openQuestion', { questionId: selectedRow.id, paperId: null })">在试卷中查看</button></div>
                <p v-if="bank.detailState === 'loading'" role="status">正在打开题目详情…</p>
                <div v-else-if="bank.detailState === 'error'" role="alert">{{ bank.detailError }} <AppButton variant="ghost" size="small" @click="bank.selectQuestion(selectedRow.id)">重新打开</AppButton></div>
                <QuestionAnnotationPanel v-else-if="bank.detail" :key="selectedRow.id" :question="bank.detail" :task="panelTask" @saved="afterSaved" />
              </template>
            </div>
          </div>
        </template>
        <details :key="scope.selectedVolumeId" class="qb-todo-group qb-todo-fold" @toggle="openMaintenance">
          <summary><ChevronDown class="qb-caret" aria-hidden="true" /><strong>辅助维护</strong><span>{{ skillsRequired ? '关键步骤缺口、标准与新词' : '标准与新词' }}</span></summary>
          <template v-if="maintenanceLoaded">
            <template v-if="skillsRequired">
              <p>关键步骤缺口按涉及题数展示。一道题可有多个缺口判定点，此处题数不与待补齐题数相加。</p>
              <section class="qb-todo-maintenance">
                <header><h2>关键步骤缺口</h2><span v-if="candidateSummary" class="qb-todo-count">{{ candidateSummary.gap_question_count }} 题</span></header>
                <p v-if="candidateSummary">涉及 {{ candidateSummary.gap_question_count }} 题、{{ candidateSummary.counts.ready + candidateSummary.counts.pending_review }} 个判定点。AI 补挂后仍无法归入关键步骤，需要整理并审核。</p>
                <div class="qb-todo-maintenance-actions"><button v-if="candidateSummary" class="qb-link" :disabled="gapActive || !candidateSummary.counts.ready" @click="runDialogOpen = true">{{ gapActive ? '正在整理…' : '整理成关键步骤候选' }}</button><button v-if="candidateSummary" class="qb-link" :disabled="reviewDisabled" @click="reviewOpen = true">审核关键步骤候选 · {{ candidateSummary.pending_suggestion_count }} 项</button></div>
              </section>
            </template>
            <QuestionBankStandardSummary ref="summaryRef" :volume-id="scope.selectedVolumeId" :skills-required="skillsRequired" @candidate="candidateSummary = $event" />
            <section class="qb-todo-maintenance"><header><h2>新词例外</h2><span>{{ pendingCount }} 条</span><button class="qb-link" @click="emit('taxonomy')">去处理 →</button></header><p>分析中遇到的未收录表述，确认后归入知识点或细条目。</p></section>
            <details v-if="skillsRequired" class="qb-todo-maintenance"><summary>题量少的关键步骤 · {{ underused.length }} 项</summary><p>当前题量少于 5 道的关键步骤。</p><article v-for="skill in underused.slice(0, underusedLimit)" :key="skill.stable_key"><span>{{ skill.display_name }} · {{ skill.question_count }} 题</span><AppButton variant="secondary" @click="emit('skill', skill.stable_key)">查看题目 →</AppButton></article><button v-if="underusedLimit < underused.length" class="qb-link" @click="underusedLimit += 20">查看更多</button></details>
          </template>
        </details>
      </div>
      <p class="qb-todo-note">查看清单和人工审核不产生模型费用。交给 AI 补齐前会先列出题目和缺失部分，确认后才开始。</p>
      <SkillCandidateRunDialog :open="runDialogOpen" :volume-id="scope.selectedVolumeId" :active-run-id="candidateSummary?.active_run?.run_id ?? null" @close="runDialogOpen = false" @changed="afterCandidateChange" @review="runDialogOpen = false; reviewOpen = true" />
      <SkillCandidateReview :open="reviewOpen" :volume-id="scope.selectedVolumeId" :index="index" @close="reviewOpen = false" @changed="afterCandidateChange" @open-question="emit('openQuestion', $event)" />
    </template>
  </section>
</template>
