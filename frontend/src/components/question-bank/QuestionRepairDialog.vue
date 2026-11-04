<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import { questionBankApi, analysisIntakeCostNote, repairRequestPlan, type QuestionRepairKind, type QuestionRepairPart, type QuestionRepairPreview } from '../../api/question-bank'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { useJobStore } from '../../stores/jobs'
import { useQuestionBankStore } from '../../stores/question-bank'
import { TERMINAL_JOB_STATUSES } from '../../api/jobs'
import {
  itemRepairSteps, processingCounts, repairReason, repairStepMeta, repairStepParts, repairStepsForKind, todoLane,
  type RepairItem, type RepairStepKey,
} from './repair-workflow'

const props = defineProps<{ open: boolean; kind: QuestionRepairKind }>()
const emit = defineEmits<{ close: []; refreshed: []; openQuestion: [ref: { questionId: number; paperId: number | null }] }>()
const jobs = useJobStore()
const bank = useQuestionBankStore()
const preview = ref<QuestionRepairPreview | null>(null)
const state = ref<'loading' | 'ready' | 'error' | 'submitting' | 'ambiguous' | 'running'>('loading')
const revalidating = ref(false)
const refreshFailed = ref(false)
const recoveryBusy = ref(false)
const message = ref('')
const activeJobId = ref<number | null>(null)
const job = computed(() => activeJobId.value ? jobs.jobs[activeJobId.value] : undefined)
const criteriaIds = computed(() => new Set((preview.value?.criteria_review ?? []).map(row => row.id)))
const ambiguousIds = ref<number[] | null>(null)
const frozenTotal = ref<number | null>(null)
const openStep = ref<RepairStepKey | null>(null)
const afterPreview = ref<QuestionRepairPreview | null>(null)

/* 提交集合 = AI 泳道题：未阻断且不在判定点退回清单，仍限 500 题。 */
const eligibleItems = computed(() => preview.value?.items.filter(item => !item.blocked_reason && !criteriaIds.value.has(item.id)) ?? [])
const targetIds = computed(() => eligibleItems.value.slice(0, 500).map(item => item.id))
const targetItems = computed(() => eligibleItems.value.slice(0, 500))
const costNote = computed(() => analysisIntakeCostNote(repairRequestPlan(targetItems.value)))
const titleCount = computed(() => (
  state.value === 'ambiguous' && ambiguousIds.value
    ? ambiguousIds.value.length
    : (frozenTotal.value ?? targetIds.value.length)
))
const stepKeys = computed(() => repairStepsForKind(props.kind))
const steps = computed(() => stepKeys.value
  .map(key => ({ key, meta: repairStepMeta[key], items: targetItems.value.filter(item => itemRepairSteps(item).includes(key)) }))
  .map(step => ({ ...step, count: step.items.length }))
  .filter(step => step.count > 0))
const multiStepNote = computed(() => steps.value.reduce((sum, step) => sum + step.count, 0) > targetIds.value.length)
const notSubmitted = computed(() => {
  const previewIds = new Set<number>()
  let manual = 0
  let pool = 0
  for (const item of preview.value?.items ?? []) {
    previewIds.add(item.id)
    if (item.blocked_kind === 'standard') continue
    const kind = todoLane(item, criteriaIds.value.has(item.id))
    if (kind === 'pool') pool += 1
    else if (kind !== 'ai') manual += 1
  }
  /* 判定点退回题可能已不在缺失清单里，与待处理页同口径补齐计数。 */
  for (const id of criteriaIds.value) if (!previewIds.has(id)) manual += 1
  return { manual, pool }
})
const stepPanel = computed(() => {
  const key = openStep.value
  const step = steps.value.find(entry => entry.key === key)
  if (!key || !step) return null
  const groups: { paper: string; items: RepairItem[] }[] = []
  for (const item of step.items) {
    let group = groups.find(entry => entry.paper === item.paper_title)
    if (!group) { group = { paper: item.paper_title, items: [] }; groups.push(group) }
    group.items.push(item)
  }
  const index = steps.value.indexOf(step)
  return { step, groups, header: `第 ${'①②③④'[index] ?? index + 1} 步 · ${step.meta.title} · ${step.count} 题` }
})
const remaining = computed(() => (job.value?.result.remaining ?? []) as { id: number; question_number: string; missing: QuestionRepairPart[]; reason: string }[])
const notes = computed(() => (job.value?.result.notes ?? []) as { id: number; question_number: string; message: string }[])
const jobDone = computed(() => !!job.value && job.value.status === 'succeeded')
const completion = computed(() => afterPreview.value?.completion_summary ?? preview.value?.completion_summary)
const results = computed(() => processingCounts(afterPreview.value ?? preview.value))

type DoneDest = 'ok' | 'pool' | 'manual' | 'unfixed'
const doneDestMeta: Record<Exclude<DoneDest, 'ok'>, string> = { pool: '转入分类储备', manual: '转入需要你处理', unfixed: '未补上' }
function doneDestination(id: number): Exclude<DoneDest, 'ok'> {
  const fresh = afterPreview.value?.items.find(item => item.id === id)
  if (!fresh) return 'unfixed'
  const lane = todoLane(fresh, criteriaIds.value.has(id))
  if (lane === 'pool') return 'pool'
  if (lane === 'ai') return 'unfixed'
  return 'manual'
}
function stepOutcome(stepKey: RepairStepKey, item: RepairItem): { dest: DoneDest; note: string } {
  const rem = remaining.value.find(entry => entry.id === item.id)
  if (!rem) return { dest: 'ok', note: '' }
  if (!rem.missing.some(part => repairStepParts[stepKey].includes(part))) return { dest: 'ok', note: '' }
  return { dest: doneDestination(item.id), note: rem.reason }
}
const doneSteps = computed(() => steps.value.map(step => {
  const counts: Record<DoneDest, number> = { ok: 0, pool: 0, manual: 0, unfixed: 0 }
  for (const item of step.items) counts[stepOutcome(step.key, item).dest] += 1
  return { ...step, counts }
}))
const doneSummary = computed(() => {
  const done = Number(job.value?.result.completed_count ?? 0)
  const parts = [`补上 ${done} 题`]
  const totals = { pool: 0, manual: 0, unfixed: 0 }
  for (const item of remaining.value) totals[doneDestination(item.id)] += 1
  if (totals.pool) parts.push(`${totals.pool} 题转入分类储备`)
  if (totals.manual) parts.push(`${totals.manual} 题转入需要你处理`)
  if (totals.unfixed) parts.push(`${totals.unfixed} 题未补上`)
  return `${parts.join('；')}。`
})
const stepPanelDone = computed(() => {
  const key = openStep.value
  const step = doneSteps.value.find(entry => entry.key === key)
  if (!key || !step) return null
  const groups: { paper: string; items: { item: RepairItem; dest: DoneDest; note: string }[] }[] = []
  for (const item of step.items) {
    let group = groups.find(entry => entry.paper === item.paper_title)
    if (!group) { group = { paper: item.paper_title, items: [] }; groups.push(group) }
    const outcome = stepOutcome(step.key, item)
    group.items.push({ item, dest: outcome.dest, note: outcome.note })
  }
  const index = doneSteps.value.indexOf(step)
  return { step, groups, header: `第 ${'①②③④'[index] ?? index + 1} 步 · ${step.meta.title} · ${step.count} 题` }
})
function toggleStep(key: RepairStepKey) { openStep.value = key }
watch(steps, value => { if (!value.some(step => step.key === openStep.value)) openStep.value = value[0]?.key ?? null })

let controller: AbortController | undefined
let returnTarget: HTMLElement | null = null
let token = ''
const storageKey = computed(() => `question-bank-repair:all:${props.kind}`)
function cachedPreview(): QuestionRepairPreview | null {
  const exact = bank.repairPreviews.get(props.kind)
  if (exact) return exact
  const all = bank.repairPreviews.get('all')
  if (props.kind !== 'analysis' || !all) return null
  const items = all.items.filter(item => item.missing.some(part =>
    part === 'tags' || part === 'evidence' || part === 'criteria')
    || item.completion?.basic === 'incomplete' || item.completion?.basic === 'source_review')
  const counts: QuestionRepairPreview['counts'] = {
    tags: 0, evidence: 0, criteria: 0, skills: 0, types: 0, knowledge_points: 0, attributes: 0,
  }
  for (const item of items) for (const part of item.missing) counts[part] += 1
  return {
    ...all,
    kind: 'analysis',
    fingerprint: '',
    items,
    counts,
    question_count: items.length,
    repairable_count: items.filter(item => !item.blocked_reason).length,
  }
}

async function load() {
  controller?.abort()
  const requestController = new AbortController()
  controller = requestController
  message.value = ''
  refreshFailed.value = false
  revalidating.value = false
  openStep.value = null
  const cached = cachedPreview()
  if (cached) {
    // 已有缓存先显示清单，后台核对最新状态，核对完成前不允许确认提交。
    preview.value = cached
    state.value = 'ready'
    revalidating.value = true
  } else {
    preview.value = null
    state.value = 'loading'
  }
  try {
    const value = await bank.loadRepairPreview(props.kind, requestController.signal)
    if (requestController.signal.aborted) return
    preview.value = value; state.value = 'ready'
    revalidating.value = false
  } catch {
    if (requestController.signal.aborted) return
    revalidating.value = false
    if (preview.value) {
      refreshFailed.value = true
      message.value = '无法核对最新状态，请重试。'
    } else {
      state.value = 'error'
      message.value = '缺失清单暂时无法读取，请重试。'
    }
  }
}
watch(() => bank.repairPreviews.get('all'), () => {
  if (!props.open || state.value !== 'loading') return
  const cached = cachedPreview()
  if (!cached) return
  preview.value = cached
  state.value = 'ready'
  revalidating.value = true
})
watch(() => props.open, (open, previous) => {
  if (!open) {
    if (previous && job.value && !TERMINAL_JOB_STATUSES.has(job.value.status)) jobs.announce(job.value.id)
    controller?.abort()
    return
  }
  returnTarget = document.activeElement instanceof HTMLElement ? document.activeElement : null
  frozenTotal.value = null
  openStep.value = null
  afterPreview.value = null
  const restored = Object.values(jobs.jobs).filter(j => j.job_type === 'question_bank_repair'
    && j.payload.kind === props.kind).sort((a, b) => b.id - a.id)[0]
  activeJobId.value = restored?.id ?? null
  const pending = localStorage.getItem(storageKey.value)
  if (pending) {
    try {
      const saved = JSON.parse(pending) as { preview: QuestionRepairPreview; token: string; ids?: unknown }
      if (!/^[0-9a-f]{32}$/.test(saved.token) || saved.preview.kind !== props.kind) throw new Error()
      ambiguousIds.value = Array.isArray(saved.ids)
        && saved.ids.every(id => Number.isSafeInteger(id) && Number(id) > 0)
        ? saved.ids as number[] : null
      preview.value = saved.preview; token = saved.token; state.value = 'ambiguous'
      message.value = '上次提交结果尚未确认；请找回原任务，避免重复请求。'
      return
    } catch { localStorage.removeItem(storageKey.value) }
  }
  if (restored && !TERMINAL_JOB_STATUSES.has(restored.status)) { state.value = 'running'; return }
  void load()
}, { immediate: true })
async function start() {
  if (!preview.value || !targetIds.value.length || revalidating.value || refreshFailed.value
    || (state.value !== 'ready' && state.value !== 'ambiguous')) return
  const original = preview.value
  const ids = state.value === 'ambiguous' && ambiguousIds.value ? ambiguousIds.value : targetIds.value
  if (!ids.length) return
  if (state.value !== 'ambiguous') token = crypto.randomUUID().replace(/-/g, '')
  frozenTotal.value = ids.length
  localStorage.setItem(storageKey.value, JSON.stringify({ preview: original, token, ids }))
  state.value = 'submitting'; message.value = ''
  try {
    const result = await questionBankApi.submitRepair(original, ids, token)
    activeJobId.value = result.id; jobs.track(result, { announce: false }); state.value = 'running'
    localStorage.removeItem(storageKey.value)
  } catch (error) {
    if (isAmbiguousWriteError(error)) { state.value = 'ambiguous'; message.value = '提交结果尚未确认。找回本次任务会沿用原请求编号。'; return }
    localStorage.removeItem(storageKey.value)
    state.value = 'error'
    message.value = error instanceof ApiError && error.status === 409 ? '缺失清单已变化，请重新统计后确认。' : '补齐任务未能提交，请重新统计后重试。'
  }
}
async function recoverSaved() {
  if (!job.value || recoveryBusy.value || !TERMINAL_JOB_STATUSES.has(job.value.status)) return
  recoveryBusy.value = true
  try {
    const restored = await questionBankApi.recoverTagging(job.value.id)
    jobs.track(restored)
    bank.invalidateRepairPreviews()
    message.value = '本地恢复已提交，可在任务中心查看；只补原返回可恢复的缺项，模型请求为 0 次。'
  } catch {
    message.value = '本地恢复未能提交，请刷新原任务后查看；没有追加模型请求。'
  } finally {
    recoveryBusy.value = false
  }
}
watch(() => job.value?.status, (status, previous) => {
  if (status && TERMINAL_JOB_STATUSES.has(status) && status !== previous) {
    bank.invalidateRepairPreviews()
    emit('refreshed')
    void bank.loadRepairPreview('all')
      .then(value => { afterPreview.value = value })
      .catch(() => {})
  }
})
function restoreFocus(event: Event) { event.preventDefault(); returnTarget?.focus({ preventScroll: true }) }
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <AppDialog :open="open" :title="'AI 整理 · 题库资料'" description="全部试卷 · 只补缺失资料" width="wide" class="qb-repair-dialog qb-repair-dialog-v3" @update:open="value => { if (!value) emit('close') }" @close-auto-focus="restoreFocus">
    <p v-if="state === 'loading'" role="status">正在统计题目和缺失部分…</p>
    <p v-if="message" role="alert">{{ message }}</p>
    <div v-if="completion" class="qb-focus-muted" aria-label="分析完成范围">
      <p>全部 {{ completion.question_count }} 道去重题：完成 {{ results.complete }} 道 · 完成·待归类 {{ results.awaiting }} 道 · 需处理 {{ results.attention }} 道。</p>
      <p>本次只补缺少的资料。已有前置技能、明确无匹配的分类保留，不要求重打。</p>
    </div>
    <template v-if="state === 'running' && job">
      <template v-if="jobDone && preview">
        <p class="qb-repair-lead">{{ doneSummary }}</p>
        <div v-if="doneSteps.length" class="qb-focus-layout"><nav class="qb-focus-nav" aria-label="整理结果"><button v-for="step in doneSteps" :key="step.key" :class="{ 'is-active': openStep === step.key }" @click="toggleStep(step.key)"><span>{{ step.meta.title }}</span><small>补上 {{ step.counts.ok }} / {{ step.count }} 题</small></button></nav><section v-if="stepPanelDone" class="qb-focus-detail"><h3>{{ stepPanelDone.step.meta.title }}</h3><p class="qb-focus-muted">{{ stepPanelDone.header }}</p><ul class="qb-evidence-list"><template v-for="group in stepPanelDone.groups" :key="group.paper"><li class="qb-evidence-paper">{{ group.paper }}</li><li v-for="entry in group.items" :key="entry.item.id"><div><b>第 {{ entry.item.question_number }} 题</b><span>{{ entry.item.stem_preview }}</span></div><small>{{ entry.dest === 'ok' ? '补上' : doneDestMeta[entry.dest] }}{{ entry.note ? '：'+entry.note : '' }}</small></li></template></ul></section></div>
      </template>
      <template v-else><p role="status">{{ job.status === 'queued' ? '等待开始' : job.status === 'running' ? '正在整理' : '本次整理已停止，已完成的部分保留' }} · {{ job.result.completed_count ?? 0 }} / {{ job.result.requested_count ?? titleCount }} 题</p><progress :value="job.progress" max="1" /><p>{{ job.detail }}</p></template>
      <p v-if="jobs.syncErrors[job.id]" role="alert">进度暂时无法更新，任务可能仍在进行。<AppButton variant="ghost" size="small" @click="jobs.refresh(job.id)">更新进度</AppButton></p>
      <ul v-if="remaining.length && !jobDone" class="qb-repair-results"><li v-for="item in remaining" :key="item.id">第 {{ item.question_number }} 题：{{ item.reason }}</li></ul>
      <ul v-if="notes.length" class="qb-repair-results"><li v-for="item in notes" :key="item.id">第 {{ item.question_number }} 题：{{ item.message }}</li></ul>
      <AppButton v-if="TERMINAL_JOB_STATUSES.has(job.status)" variant="secondary" @click="activeJobId = null; frozenTotal = null; load()">重新查看剩余缺失</AppButton>
      <AppButton v-if="TERMINAL_JOB_STATUSES.has(job.status)" variant="secondary" :disabled="recoveryBusy" @click="recoverSaved">本地恢复已有结果 · 不调用模型</AppButton>
    </template>
    <template v-else-if="preview">
      <p v-if="revalidating" role="status">正在核对最新状态…</p>
      <template v-if="targetIds.length">
        <p class="qb-repair-lead">本次 <strong>{{ titleCount }}</strong> 道题，保留已有合格分析与已确认关联。</p>
        <div class="qb-focus-layout"><nav class="qb-focus-nav" aria-label="本次补齐范围"><button v-for="step in steps" :key="step.key" :class="{ 'is-active': openStep === step.key }" @click="toggleStep(step.key)"><span>{{ step.meta.title }}</span><small>{{ step.count }} 题</small></button></nav><section v-if="stepPanel" class="qb-focus-detail"><h3>{{ stepPanel.step.meta.title }} · {{ stepPanel.step.count }} 题</h3><p>{{ stepPanel.step.meta.do }}。</p><p class="qb-focus-muted">{{ stepPanel.step.meta.keep }}。未补齐的部分：{{ stepPanel.step.meta.miss }}。</p><ul class="qb-evidence-list"><template v-for="group in stepPanel.groups" :key="group.paper"><li class="qb-evidence-paper">{{ group.paper }}</li><li v-for="item in group.items" :key="item.id"><b>第 {{ item.question_number }} 题</b><span>{{ item.stem_preview || '题面暂无法读取' }}<br><small>{{ item.attention_reason || repairReason(item) }}</small></span></li></template></ul></section></div>
        <p v-if="multiStepNote" class="qb-focus-muted">同一题可能缺少多类资料，总数按不同题目计。</p>
        <div class="qb-repair-cost"><p>使用模型：{{ preview.model_name || '未配置模型' }}。{{ costNote }}</p><p v-if="steps.some(step => step.key === 'types_junior')">全初中题型匹配包含 {{ preview.junior_type_candidate_count ?? '—' }} 个候选，费用通常高于本册匹配。</p></div>
        <p v-if="notSubmitted.manual || notSubmitted.pool" class="qb-focus-muted">本次不提交：需人工核对 {{ notSubmitted.manual }} 题，分类储备 {{ notSubmitted.pool }} 题。</p>
        <p v-if="eligibleItems.length > 500" class="qb-focus-muted">每次最多处理 500 道题，其余题目保留。</p>
      </template>
      <p v-else>当前没有可由 AI 补齐的题目。分类储备积累后可以统一整理，资料待核对的题目需要你确认。</p>
    </template>
    <AppButton v-if="state === 'error' || refreshFailed" variant="secondary" @click="load">重新统计</AppButton>
    <template #footer>
      <AppButton variant="secondary" @click="emit('close')">{{ state === 'running' && job && !TERMINAL_JOB_STATUSES.has(job.status) ? '转到后台' : '关闭' }}</AppButton>
      <AppButton v-if="targetIds.length && (state === 'ready' || state === 'submitting' || state === 'ambiguous')" variant="primary" :disabled="revalidating || refreshFailed || state === 'submitting'" @click="start">{{ state === 'ambiguous' ? '找回本次任务' : state === 'submitting' ? '正在提交…' : '确认补齐 · '+titleCount+' 题' }}</AppButton>
    </template>
  </AppDialog>
</template>
