<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import { questionBankApi, type QuestionRepairKind, type QuestionRepairPart, type QuestionRepairPreview } from '../../api/question-bank'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { useJobStore } from '../../stores/jobs'
import { useQuestionBankStore } from '../../stores/question-bank'
import { TERMINAL_JOB_STATUSES } from '../../api/jobs'
import {
  itemRepairSteps, repairStepMeta, repairStepParts, repairStepsForKind, todoLane,
  type RepairItem, type RepairStepKey,
} from './repair-workflow'

const props = defineProps<{ open: boolean; volumeId: string; volumeLabel: string; kind: QuestionRepairKind }>()
const emit = defineEmits<{ close: []; refreshed: []; openQuestion: [ref: { questionId: number; paperId: number | null }] }>()
const jobs = useJobStore()
const bank = useQuestionBankStore()
const preview = ref<QuestionRepairPreview | null>(null)
const state = ref<'loading' | 'ready' | 'error' | 'submitting' | 'ambiguous' | 'running'>('loading')
const revalidating = ref(false)
const refreshFailed = ref(false)
const criteriaFailed = ref(false)
const message = ref('')
const activeJobId = ref<number | null>(null)
const job = computed(() => activeJobId.value ? jobs.jobs[activeJobId.value] : undefined)
const criteriaIds = ref<Set<number>>(new Set())
const criteriaLoading = ref(false)
const ambiguousIds = ref<number[] | null>(null)
const frozenTotal = ref<number | null>(null)
const openStep = ref<RepairStepKey | null>(null)
const afterPreview = ref<QuestionRepairPreview | null>(null)

/* 提交集合 = AI 泳道题：未阻断且不在判定点退回清单，仍限 500 题。 */
const eligibleItems = computed(() => preview.value?.items.filter(item => !item.blocked_reason && !criteriaIds.value.has(item.id)) ?? [])
const targetIds = computed(() => eligibleItems.value.slice(0, 500).map(item => item.id))
const targetItems = computed(() => eligibleItems.value.slice(0, 500))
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
const outcomeChips = computed(() => {
  const seen = new Set<string>()
  for (const step of steps.value) if (!seen.has(step.meta.miss)) seen.add(step.meta.miss)
  return [...seen]
})
const remaining = computed(() => (job.value?.result.remaining ?? []) as { id: number; question_number: string; missing: QuestionRepairPart[]; reason: string }[])
const notes = computed(() => (job.value?.result.notes ?? []) as { id: number; question_number: string; message: string }[])
const jobDone = computed(() => !!job.value && job.value.status === 'succeeded')

type DoneDest = 'ok' | 'pool' | 'manual' | 'unfixed'
const doneDestMeta: Record<Exclude<DoneDest, 'ok'>, string> = { pool: '转入新题型储备', manual: '转入需要你处理', unfixed: '未补上' }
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
  if (totals.pool) parts.push(`${totals.pool} 题转入新题型储备`)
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
function toggleStep(key: RepairStepKey) { openStep.value = openStep.value === key ? null : key }

let controller: AbortController | undefined
let returnTarget: HTMLElement | null = null
let token = ''
const storageKey = computed(() => `question-bank-repair:${props.volumeId}:${props.kind}`)
function cachedPreview(): QuestionRepairPreview | null {
  const exact = bank.repairPreviews.get(`${props.volumeId}:${props.kind}`)
  if (exact) return exact
  const all = bank.repairPreviews.get(`${props.volumeId}:all`)
  if (props.kind !== 'analysis' || !all) return null
  const items = all.items.filter(item => item.missing.some(part =>
    part === 'tags' || part === 'evidence' || part === 'criteria'))
  const counts: QuestionRepairPreview['counts'] = {
    tags: 0, evidence: 0, criteria: 0, skills: 0, types: 0, knowledge_points: 0,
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

async function loadCriteria(signal: AbortSignal) {
  criteriaFailed.value = false
  criteriaLoading.value = true
  try {
    const result = await questionBankApi.listQuestions({ page: 1, pageSize: 100, curriculumVolumeIds: [props.volumeId], criteriaNeedsReview: true }, signal, 60_000)
    if (!signal.aborted) criteriaIds.value = new Set(result.items.map(question => question.id))
  } catch {
    if (!signal.aborted) criteriaFailed.value = true
  } finally {
    if (!signal.aborted) criteriaLoading.value = false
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
  void loadCriteria(requestController.signal)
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
    const value = await bank.loadRepairPreview(props.volumeId, props.kind, requestController.signal)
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
watch(() => bank.repairPreviews.get(`${props.volumeId}:all`), () => {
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
    && j.payload.curriculum_volume_id === props.volumeId && j.payload.kind === props.kind).sort((a, b) => b.id - a.id)[0]
  activeJobId.value = restored?.id ?? null
  const pending = localStorage.getItem(storageKey.value)
  if (pending) {
    try {
      const saved = JSON.parse(pending) as { preview: QuestionRepairPreview; token: string; ids?: unknown }
      if (!/^[0-9a-f]{32}$/.test(saved.token) || saved.preview.curriculum_volume_id !== props.volumeId || saved.preview.kind !== props.kind) throw new Error()
      ambiguousIds.value = Array.isArray(saved.ids)
        && saved.ids.every(id => Number.isSafeInteger(id) && Number(id) > 0)
        ? saved.ids as number[] : null
      preview.value = saved.preview; token = saved.token; state.value = 'ambiguous'
      message.value = '上次提交结果尚未确认；请找回原任务，避免重复请求。'
      void loadCriteria(new AbortController().signal)
      return
    } catch { localStorage.removeItem(storageKey.value) }
  }
  if (restored && !TERMINAL_JOB_STATUSES.has(restored.status)) { state.value = 'running'; void loadCriteria(new AbortController().signal); return }
  void load()
}, { immediate: true })
async function start() {
  const criteriaBlocked = state.value !== 'ambiguous' && (criteriaFailed.value || criteriaLoading.value)
  if (!preview.value || !targetIds.value.length || revalidating.value || refreshFailed.value || criteriaBlocked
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
watch(() => job.value?.status, (status, previous) => {
  if (status && TERMINAL_JOB_STATUSES.has(status) && status !== previous) {
    bank.invalidateRepairPreviews(props.volumeId)
    emit('refreshed')
    void bank.loadRepairPreview(props.volumeId, 'all')
      .then(value => { afterPreview.value = value })
      .catch(() => {})
  }
})
function restoreFocus(event: Event) { event.preventDefault(); returnTarget?.focus({ preventScroll: true }) }
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <AppDialog
    :open="open"
    :title="frozenTotal !== null || preview ? `交给 AI 补齐 · ${titleCount} 题` : 'AI 补齐清单'"
    :description="`${volumeLabel}${kind === 'skills' ? ' · 未挂关键步骤题目' : kind === 'analysis' ? ' · 分析未完成题目' : ''}`"
    class="qb-repair-dialog"
    @update:open="(value: boolean) => { if (!value) emit('close') }"
    @close-auto-focus="restoreFocus"
  >
        <p v-if="state === 'loading'" role="status">正在统计题目和缺失部分…</p>
        <p v-if="message" role="alert">{{ message }}</p>
        <p v-if="criteriaFailed" class="qb-repair-check" role="alert">判定点待核对清单暂时无法读取，请重试。</p>
        <template v-if="state === 'running' && job">
          <template v-if="jobDone && preview">
            <p class="qb-repair-lead">{{ doneSummary }}</p>
            <div v-if="doneSteps.length" class="qb-repair-steps">
              <template v-for="(step, index) in doneSteps" :key="step.key">
                <div class="qb-repair-step" :class="{ 'is-active': openStep === step.key }">
                  <div class="qb-repair-step__head"><span class="qb-repair-step__num">{{ index + 1 }}</span><strong>{{ step.meta.title }}</strong><small>{{ step.count }} 题</small></div>
                  <div class="qb-repair-bar">
                    <i v-if="step.counts.ok" class="seg-ok" :style="{ width: `${step.counts.ok / step.count * 100}%` }" />
                    <i v-if="step.counts.pool" class="seg-pool" :style="{ width: `${step.counts.pool / step.count * 100}%` }" />
                    <i v-if="step.counts.manual" class="seg-manual" :style="{ width: `${step.counts.manual / step.count * 100}%` }" />
                    <i v-if="step.counts.unfixed" class="seg-unfixed" :style="{ width: `${step.counts.unfixed / step.count * 100}%` }" />
                  </div>
                  <p class="qb-repair-legend">
                    <span v-if="step.counts.ok"><i class="seg-ok" />补上 {{ step.counts.ok }}</span>
                    <span v-if="step.counts.pool"><i class="seg-pool" />转入储备 {{ step.counts.pool }}</span>
                    <span v-if="step.counts.manual"><i class="seg-manual" />需处理 {{ step.counts.manual }}</span>
                    <span v-if="step.counts.unfixed"><i class="seg-unfixed" />未补上 {{ step.counts.unfixed }}</span>
                  </p>
                  <button type="button" class="qb-link qb-repair-step__view" @click="toggleStep(step.key)">{{ openStep === step.key ? '收起' : '查看' }} {{ step.count }} 题</button>
                </div>
                <span v-if="index < doneSteps.length - 1" class="qb-repair-arrow" aria-hidden="true">→</span>
              </template>
            </div>
            <div v-if="stepPanelDone" class="qb-repair-panel">
              <div class="qb-repair-panel__head">{{ stepPanelDone.header }}</div>
              <ul class="qb-repair-panel__list">
                <template v-for="group in stepPanelDone.groups" :key="group.paper">
                  <li class="paper-group">{{ group.paper }}</li>
                  <li v-for="entry in group.items" :key="entry.item.id" class="q-row">
                    <b>第 {{ entry.item.question_number }} 题</b><span class="stem-line">{{ entry.item.stem_preview || '（题面暂无法读取）' }}</span><span class="outcome-tag" :class="`is-${entry.dest}`">{{ entry.dest === 'ok' ? '补上' : doneDestMeta[entry.dest] }}{{ entry.note ? `：${entry.note}` : '' }}</span>
                  </li>
                </template>
              </ul>
            </div>
          </template>
          <template v-else>
            <p role="status">{{ job.status === 'queued' ? '等待开始' : job.status === 'running' ? `正在补齐 ${job.result.completed_count ?? 0} / ${job.result.requested_count ?? titleCount} 题` : job.status === 'succeeded' ? `已补齐 ${job.result.completed_count ?? 0} / ${job.result.requested_count ?? titleCount} 题` : job.status === 'cancelled' ? '任务已取消，已完成的部分已保留' : '本次补齐未完成，已完成的部分已保留' }}</p>
            <progress :value="job.progress" max="1" />
            <p>{{ job.detail }}</p>
            <div v-if="steps.length" class="qb-repair-steps">
              <template v-for="(step, index) in steps" :key="step.key">
                <div class="qb-repair-step">
                  <div class="qb-repair-step__head"><span class="qb-repair-step__num">{{ index + 1 }}</span><strong>{{ step.meta.title }}</strong><small>{{ step.count }} 题</small></div>
                  <p class="qb-repair-step__line"><b>AI 做什么：</b>{{ step.meta.do }}</p>
                </div>
                <span v-if="index < steps.length - 1" class="qb-repair-arrow" aria-hidden="true">→</span>
              </template>
            </div>
          </template>
          <p v-if="jobs.syncErrors[job.id]" role="alert">进度暂时无法更新，任务可能仍在进行。<AppButton variant="ghost" size="small" @click="jobs.refresh(job.id)">更新进度</AppButton></p>
          <ul v-if="remaining.length && !jobDone" class="qb-repair-results"><li v-for="item in remaining" :key="item.id">第 {{ item.question_number }} 题：{{ item.reason }}</li></ul>
          <ul v-if="notes.length" class="qb-repair-results"><li v-for="item in notes" :key="item.id">第 {{ item.question_number }} 题：{{ item.message }}</li></ul>
          <AppButton v-if="TERMINAL_JOB_STATUSES.has(job.status)" variant="secondary" @click="activeJobId = null; frozenTotal = null; load()">重新查看剩余缺失</AppButton>
        </template>
        <template v-else-if="preview">
          <p v-if="revalidating" class="qb-repair-check" role="status">正在核对最新状态…</p>
          <p v-if="criteriaLoading" class="qb-repair-check" role="status">正在核对判定点待核对清单…</p>
          <template v-if="targetIds.length">
            <div class="qb-repair-summary"><b>{{ titleCount }}</b><span>道题交给 AI</span><small>分 {{ steps.length }} 步进行，已有内容不改</small></div>
            <div class="qb-repair-steps">
              <template v-for="(step, index) in steps" :key="step.key">
                <div class="qb-repair-step" :class="{ 'is-active': openStep === step.key }">
                  <div class="qb-repair-step__head"><span class="qb-repair-step__num">{{ index + 1 }}</span><strong>{{ step.meta.title }}</strong><small>{{ step.count }} 题</small></div>
                  <p class="qb-repair-step__line"><b>AI 做什么：</b>{{ step.meta.do }}</p>
                  <p class="qb-repair-step__line"><b>不改什么：</b>{{ step.meta.keep }}</p>
                  <p class="qb-repair-step__miss">找不到时 → {{ step.meta.miss }}</p>
                  <button type="button" class="qb-link qb-repair-step__view" @click="toggleStep(step.key)">{{ openStep === step.key ? '收起' : '查看' }} {{ step.count }} 题</button>
                </div>
                <span v-if="index < steps.length - 1" class="qb-repair-arrow" aria-hidden="true">→</span>
              </template>
            </div>
            <p v-if="multiStepNote" class="qb-repair-muted">同一题可能出现在多步，总数按题计。</p>
            <div v-if="stepPanel" class="qb-repair-panel">
              <div class="qb-repair-panel__head">{{ stepPanel.header }}</div>
              <ul class="qb-repair-panel__list">
                <template v-for="group in stepPanel.groups" :key="group.paper">
                  <li class="paper-group">{{ group.paper }}</li>
                  <li v-for="item in group.items" :key="item.id" class="q-row"><b>第 {{ item.question_number }} 题</b><span class="stem-line">{{ item.stem_preview || '（题面暂无法读取）' }}</span></li>
                </template>
              </ul>
            </div>
            <p class="qb-repair-muted">补完以后</p>
            <div class="qb-repair-outcomes">
              <span class="qb-repair-chip is-green">补上 → 直接生效</span>
              <span v-for="chip in outcomeChips" :key="chip" class="qb-repair-chip is-warm">{{ chip }}</span>
            </div>
            <div class="qb-repair-cost">
              <p class="qb-repair-cost__model">使用模型：{{ preview.model_name || '未配置模型' }}</p>
              <p v-if="steps.some(step => step.key === 'types_junior')">到全初中题型里找：每题附带全初中 {{ preview.junior_type_candidate_count ?? '—' }} 个题型候选，单题费用高于本册题型确认。</p>
              <p>按服务商计费，金额取决于题目长度和模型。失败或结果不确定时不会自动重发。</p>
            </div>
            <p v-if="notSubmitted.manual || notSubmitted.pool" class="qb-repair-muted">另有<template v-if="notSubmitted.manual">{{ notSubmitted.manual }} 题需要你处理</template><template v-if="notSubmitted.manual && notSubmitted.pool">、</template><template v-if="notSubmitted.pool">{{ notSubmitted.pool }} 题在新题型储备</template>，不提交。</p>
            <p v-if="eligibleItems.length > 500" class="qb-repair-muted">每次最多处理 500 道，剩余题目可在本次结束后继续补齐。</p>
          </template>
          <p v-else>当前没有可由 AI 补齐的题目。请按具体原因整理题型或标准，或打开题目核对资料。</p>
        </template>
        <AppButton v-if="state === 'error' || refreshFailed" variant="secondary" @click="load">重新统计</AppButton>
        <template #footer>
          <AppButton v-if="state === 'running' && job && !TERMINAL_JOB_STATUSES.has(job.status)" variant="primary" @click="emit('close')">转到后台</AppButton>
          <template v-else-if="state === 'submitting' || state === 'ambiguous' || state === 'ready'">
            <AppButton variant="secondary" @click="emit('close')">{{ targetIds.length ? '取消' : '关闭' }}</AppButton>
            <AppButton v-if="targetIds.length" variant="primary" :disabled="revalidating || refreshFailed || (state !== 'ambiguous' && (criteriaFailed || criteriaLoading)) || state === 'submitting'" @click="start">{{ state === 'ambiguous' ? '找回本次任务' : state === 'submitting' ? '正在提交…' : `确认补齐 ${titleCount} 题` }}</AppButton>
          </template>
          <AppButton v-else-if="job && TERMINAL_JOB_STATUSES.has(job.status)" variant="primary" @click="emit('close')">关闭</AppButton>
        </template>
  </AppDialog>
</template>
