<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { ChevronDown } from '@lucide/vue'
import { questionBankApi, type QuestionBankListItem, type QuestionRepairKind, type QuestionRepairPreview, type QuestionSkillIndex, type SkillCandidateSummary } from '../../api/question-bank'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useQuestionBankStore } from '../../stores/question-bank'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionAnnotationPanel from './QuestionAnnotationPanel.vue'
import QuestionBankStandardSummary from './QuestionBankStandardSummary.vue'
import PoolTypeDialog from './PoolTypeDialog.vue'
import SkillCandidateRunDialog from './SkillCandidateRunDialog.vue'
import SkillCandidateReview from './SkillCandidateReview.vue'
import {
  itemRepairSteps, noMatchReason, repairStepMeta, repairStepOrder,
  todoKindLabels, todoLane, todoManualKinds,
  type RepairItem, type TodoKind,
} from './repair-workflow'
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
const storedPreview = computed(() => scope.selectedVolumeId ? bank.repairPreviews.get(`${scope.selectedVolumeId}:all`) ?? null : null)
const kept = ref<{ volumeId: string; preview: QuestionRepairPreview } | null>(null)
watch(storedPreview, value => { if (value) kept.value = { volumeId: scope.selectedVolumeId || '', preview: value } })
const repairPreview = computed(() => storedPreview.value ?? (kept.value?.volumeId === scope.selectedVolumeId ? kept.value.preview : null))
const skillsRequired = computed(() => repairPreview.value?.skills_required === true)
const previewFailed = ref(false)
const previewLoading = ref(false)
const itemLimit = ref(20)
const selectedId = ref<number | null>(null)

interface TodoRow { id: number; kind: TodoKind; question_number: string; paper_title: string; problem: string }
const taskTitles: Record<TodoKind, string> = {
  criteria: '判定点已退回', source: '需核对资料', no_link: 'AI 找不到合适关联', pool: '新题型储备',
}
const manualLaneNotes: Record<string, string> = {
  criteria: '退回说明待你确认，可直接确认或修改判定点',
  source: '题面、判定点或资料需要人工核对',
  no_link: 'AI 已核对当前标准，没有合适条目',
}
const criteriaItems = ref<QuestionBankListItem[]>([])
const reviewError = ref(false)
const criteriaIds = computed(() => new Set(criteriaItems.value.map(question => question.id)))

function itemProblem(item: RepairItem, kind: TodoKind): string {
  if (kind === 'criteria') return '判定点已退回，待确认'
  if (kind === 'pool') return item.blocked_reason || item.no_match?.types || item.type_pending_reason || ''
  if (kind === 'no_link') {
    return item.missing.map(part => noMatchReason(item, part)).filter(Boolean).join('；') || item.blocked_reason
  }
  return item.blocked_reason
}
const lanes = computed(() => {
  const ai: RepairItem[] = []
  const rows: TodoRow[] = []
  const counts: Record<TodoKind, number> = { criteria: 0, source: 0, no_link: 0, pool: 0 }
  const seen = new Set<number>()
  for (const item of repairPreview.value?.items ?? []) {
    seen.add(item.id)
    const kind = todoLane(item, criteriaIds.value.has(item.id))
    if (kind === 'ai') { ai.push(item); continue }
    counts[kind] += 1
    rows.push({ id: item.id, kind, question_number: item.question_number, paper_title: item.paper_title, problem: itemProblem(item, kind) })
  }
  for (const question of criteriaItems.value) {
    if (seen.has(question.id)) continue
    counts.criteria += 1
    rows.push({
      id: question.id, kind: 'criteria', question_number: question.question_number,
      paper_title: question.paper_title ?? '', problem: '判定点已退回，待确认',
    })
  }
  return { ai, rows, counts }
})
const aiCount = computed(() => lanes.value.ai.length)
const manualCount = computed(() => todoManualKinds.reduce((sum, kind) => sum + lanes.value.counts[kind], 0))
const poolCount = computed(() => lanes.value.counts.pool)
const poolEligibleCount = computed(() => (repairPreview.value?.items ?? [])
  .filter(item => item.blocked_kind === 'type_pool' && !criteriaIds.value.has(item.id)).length)
const typePendingCount = computed(() => poolCount.value - poolEligibleCount.value)
const poolReviewJobId = computed(() => repairPreview.value?.pool_review_job_id ?? null)
const poolDialogOpen = ref(false)
watch(() => scope.selectedVolumeId, () => { poolDialogOpen.value = false })
async function afterPoolRefresh() {
  bank.invalidateRepairPreviews(scope.selectedVolumeId || undefined)
  bank.invalidateReadSnapshots()
  await Promise.all([loadPreview(), loadReview()])
}
const aiSteps = computed(() => repairStepOrder
  .map(key => ({ key, meta: repairStepMeta[key], count: lanes.value.ai.filter(item => itemRepairSteps(item).includes(key)).length }))
  .filter(step => step.count > 0))
type TodoFilter = 'all' | TodoKind
const filter = ref<TodoFilter>('all')
const chips = computed(() => [
  { key: 'all' as const, label: `全部 ${manualCount.value}`, pool: false },
  ...todoManualKinds
    .filter(kind => lanes.value.counts[kind] > 0)
    .map(kind => ({ key: kind as TodoKind, label: `${todoKindLabels[kind]} ${lanes.value.counts[kind]}`, pool: false })),
  ...(poolCount.value > 0 ? [{ key: 'pool' as const, label: `新题型储备 ${poolCount.value}`, pool: true }] : []),
])
const rows = computed(() => (
  filter.value === 'all' ? lanes.value.rows.filter(row => row.kind !== 'pool')
    : lanes.value.rows.filter(row => row.kind === filter.value)
))
const displayRows = computed(() => rows.value.slice(0, itemLimit.value))
const lastRow = ref<TodoRow | null>(null)
const selectedRow = computed(() => rows.value.find(row => row.id === selectedId.value) ?? (lastRow.value?.id === selectedId.value ? lastRow.value : null))
const panelTask = computed(() => (selectedRow.value && bank.detail?.id === selectedRow.value.id
  ? { kind: selectedRow.value.kind, title: taskTitles[selectedRow.value.kind], reason: selectedRow.value.problem }
  : undefined))
function setFilter(kind: TodoFilter) {
  filter.value = kind
  itemLimit.value = 20
  if (selectedId.value !== null && !rows.value.some(row => row.id === selectedId.value)) {
    const first = rows.value[0] ?? null
    selectedId.value = first?.id ?? null
    void bank.selectQuestion(first?.id ?? null)
  }
}
function choose(row: TodoRow) {
  if (row.id === selectedId.value) return
  selectedId.value = row.id
  void bank.selectQuestion(row.id)
}
watch(selectedRow, row => { if (row) lastRow.value = row })
watch(rows, list => {
  if (selectedId.value !== null) {
    if (list.some(row => row.id === selectedId.value) || lastRow.value?.id === selectedId.value) return
    const first = list[0] ?? null
    selectedId.value = first?.id ?? null
    void bank.selectQuestion(first?.id ?? null)
    return
  }
  const first = list[0] ?? null
  if (first) { selectedId.value = first.id; void bank.selectQuestion(first.id) }
})
watch(() => bank.selectedQuestionId, id => {
  if (id && id !== selectedId.value && lanes.value.rows.some(row => row.id === id)) selectedId.value = id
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
watch(() => bank.readRevision, () => { void loadPreview(); void loadReview() })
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
const reviewLoading = ref(false)
async function loadReview() {
  reviewController?.abort()
  const volumeId = scope.selectedVolumeId
  if (!volumeId) return
  const request = new AbortController()
  reviewController = request
  reviewError.value = false
  reviewLoading.value = true
  try {
    const result = await questionBankApi.listQuestions({ page: 1, pageSize: 100, curriculumVolumeIds: [volumeId], criteriaNeedsReview: true }, request.signal, 60_000)
    if (!request.signal.aborted) criteriaItems.value = result.items
  } catch { if (!request.signal.aborted) reviewError.value = true }
  finally { if (reviewController === request) reviewLoading.value = false }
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
  kept.value = null
  lastRow.value = null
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
        <div>
          <h2>题目处理 · 待处理 {{ aiCount + manualCount }} 题</h2>
          <p class="qb-todo-sub">可交给 AI {{ aiCount }} 题，需要你处理 {{ manualCount }} 题；新题型储备 {{ poolCount }} 题另计。</p>
        </div>
      </header>
      <div class="qb-todo-list">
        <StatePanel v-if="!repairPreview && previewLoading" kind="loading" title="正在读取题目处理进度…" />
        <StatePanel v-else-if="!repairPreview && previewFailed" kind="error" title="待处理题目暂时无法读取" description="请重试，不会因此重新分析题目。" retry-label="重试" @retry="loadPreview" />
        <template v-if="repairPreview">
          <p v-if="previewFailed" class="qb-workflow-read-error" role="alert">最新清单读取失败，当前保留上次结果。<AppButton variant="ghost" size="small" @click="loadPreview">重试</AppButton></p>
          <div class="qb-todo-lanes">
            <section class="qb-todo-lane qb-todo-lane--ai">
              <header class="qb-todo-lane__head"><h3>可交给 AI · {{ aiCount }} 题</h3></header>
              <div class="qb-todo-lane__body">
                <p v-if="!aiCount" class="qb-todo-lane__empty">当前没有可交给 AI 的题</p>
                <template v-else>
                  <div class="qb-todo-lane__rows">
                    <div v-for="step in aiSteps" :key="step.key" class="qb-todo-lane__row">
                      <strong>{{ step.meta.title }} · {{ step.count }} 题</strong>
                      <span>{{ step.meta.do }}</span>
                    </div>
                  </div>
                  <div class="qb-todo-lane__foot">
                    <span class="qb-todo-lane__note">已有内容不改</span>
                    <AppButton variant="primary" @click="emit('repair', 'all')">交给 AI 补齐 · {{ aiCount }} 题</AppButton>
                  </div>
                </template>
              </div>
            </section>
            <section class="qb-todo-lane qb-todo-lane--pool">
              <header class="qb-todo-lane__head"><h3>新题型储备 · {{ poolCount }} 题</h3></header>
              <div class="qb-todo-lane__body">
                <p class="qb-todo-lane__desc">全初中都没有合适题型的题先放这里，攒够后让 AI 整理新题型，你勾选后发布。</p>
                <template v-if="poolCount">
                  <div class="qb-pool-progress">
                    <progress :value="Math.min(poolEligibleCount, 15)" max="15" />
                    <span class="qb-todo-lane__note">已攒 {{ poolEligibleCount }} 题，建议攒到约 15 题再整理</span>
                  </div>
                  <p v-if="poolReviewJobId" class="qb-pool-review-line">AI 已整理出新题型，等你勾选发布</p>
                  <p v-if="typePendingCount > 0" class="qb-todo-lane__note">另有 {{ typePendingCount }} 题所在章尚无候选题型，按章整理时处理</p>
                </template>
                <div class="qb-todo-lane__foot">
                  <button v-if="poolCount" type="button" class="qb-link" @click="setFilter('pool')">查看这些题</button>
                  <AppButton v-if="poolReviewJobId" variant="primary" @click="poolDialogOpen = true">查看并发布</AppButton>
                  <AppButton v-else-if="poolEligibleCount" :variant="poolEligibleCount >= 15 ? 'primary' : 'secondary'" @click="poolDialogOpen = true">整理新题型 · {{ poolEligibleCount }} 题</AppButton>
                </div>
              </div>
            </section>
            <section class="qb-todo-lane qb-todo-lane--manual">
              <header class="qb-todo-lane__head"><h3>需要你处理 · {{ manualCount }} 题</h3><span class="qb-todo-lane__note">AI 做不了，需要你确认</span></header>
              <div class="qb-todo-lane__body">
                <p v-if="!manualCount" class="qb-todo-lane__empty">需要你处理的题已全部处理完</p>
                <div v-else class="qb-todo-lane__rows">
                  <button v-for="kind in todoManualKinds.filter(k => lanes.counts[k] > 0)" :key="kind" type="button" class="qb-todo-lane__row" :class="{ 'is-active': filter === kind }" @click="setFilter(kind)">
                    <strong>{{ todoKindLabels[kind] }} · {{ lanes.counts[kind] }} 题</strong>
                    <span>{{ manualLaneNotes[kind] }}</span>
                  </button>
                </div>
              </div>
            </section>
          </div>
          <PoolTypeDialog :open="poolDialogOpen" :volume-id="scope.selectedVolumeId || ''" :volume-label="scope.selectedVolume?.label || ''" :preview="repairPreview" @close="poolDialogOpen = false" @refreshed="afterPoolRefresh" />
          <nav class="qb-todo-filters" aria-label="按处理状态筛选">
            <button v-for="entry in chips" :key="entry.key" type="button" class="qb-filter-chip" :class="{ 'is-active': filter === entry.key, 'is-pool': entry.pool }" :aria-pressed="filter === entry.key" @click="setFilter(entry.key)">{{ entry.label }}</button>
          </nav>
          <p v-if="reviewError" class="qb-workflow-read-error" role="alert">判定点待核对清单读取失败。<AppButton variant="ghost" size="small" @click="loadReview">重试</AppButton></p>
          <p v-else-if="reviewLoading" class="qb-todo-lane__note" role="status">正在读取「判定点已退回」的题，读取完成后会补进列表。</p>
          <StatePanel v-if="!rows.length" kind="empty" :title="filter === 'pool' ? '新题型储备为空' : '需要你处理的题已全部处理完'" />
          <div v-else class="qb-todo-columns">
            <div class="qb-todo-rows" aria-label="待处理题目">
              <button v-for="row in displayRows" :key="row.id" type="button" class="qb-todo-row" :class="{ 'is-selected': selectedRow?.id === row.id }" :data-kind="row.kind" :aria-pressed="selectedRow?.id === row.id" @click="choose(row)"><span class="qb-todo-row__head"><strong>第 {{ row.question_number }} 题</strong><small>{{ todoKindLabels[row.kind] }}</small></span><span class="qb-todo-row__paper">{{ row.paper_title }}</span><span class="qb-todo-row__problem">{{ row.problem }}</span></button>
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
