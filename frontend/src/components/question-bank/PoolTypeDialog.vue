<script setup lang="ts">
import { moveChoice } from './question-navigation'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, ref, watch } from 'vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import { questionBankApi, type QuestionRepairPreview } from '../../api/question-bank'
import { ApiError } from '../../api/errors'
import { useConfirm } from '../../composables/useConfirm'
import { useJobStore } from '../../stores/jobs'
import { TERMINAL_JOB_STATUSES, jobApi, type JobResponse } from '../../api/jobs'
import QuestionHtmlBlock from './QuestionHtmlBlock.vue'
import {
  isQuestionIdList, matchesSubmittedQuestionIds, usePaidQuestionBankJob,
} from './use-paid-question-bank-job'

interface PoolTypeProposal {
  type_id: string; name: string; definition: string; include_scope: string; exclude_scope: string
  section_id: string; section_label: string; anchors: string[]; question_count: number
}
interface PoolJobResult {
  outcome?: string; volume_id?: string; model_calls?: number; reason?: string
  proposal?: { types?: PoolTypeProposal[]; assignments?: { question_ref: string; primary_type_id: string }[] }
  unassigned_question_ids?: number[]
  published_types?: { type_id: string; name: string; stable_key: string; section_label: string; question_count: number }[]
  assigned_count?: number; remaining_pool_ids?: number[]
  excluded?: { id: number; reason: string }[]
  dropped_types?: { type_id: string; name: string; reason: string }[]
}

const props = defineProps<{ open: boolean; preview: QuestionRepairPreview | null; reviewJobId?: number | null }>()
const emit = defineEmits<{ close: []; refreshed: [] }>()
const recoveryOpen = ref(false)
const open = computed(() => props.open || recoveryOpen.value)
const selectedReviewId = computed(() => recoveryOpen.value ? null : props.reviewJobId)
const jobs = useJobStore()
const { confirm } = useConfirm()
const state = ref<'confirm' | 'running' | 'review' | 'publishing' | 'done' | 'error'>('confirm')
const message = ref('')
const saving = ref(false)
const checked = ref<Set<string>>(new Set())
const activeTypeId = ref('')
const activeType = computed(() => proposalTypes.value.find(t => t.type_id === activeTypeId.value) ?? proposalTypes.value[0])
const publishJobId = ref<number | null>(null)
const activeJobId = ref<number | null>(null)
const job = computed(() => activeJobId.value ? jobs.jobs[activeJobId.value] : undefined)
const publishJob = computed(() => publishJobId.value ? jobs.jobs[publishJobId.value] : undefined)
const jobResult = computed(() => (job.value?.result ?? {}) as PoolJobResult)
const publishResult = computed(() => (publishJob.value?.result ?? {}) as PoolJobResult)

const poolItems = computed(() => (props.preview?.items ?? [])
  .filter(item => item.blocked_kind === 'type_pool')
  .slice(0, 60))
const poolIds = computed(() => poolItems.value.map(item => item.id))
const runningCount = computed(() => {
  const ids = job.value?.payload.question_ids
  return Array.isArray(ids) ? ids.length : poolIds.value.length
})
const reasonGroups = computed(() => {
  const groups = new Map<string, typeof poolItems.value>()
  for (const item of poolItems.value) {
    const reason = item.no_match?.types || item.blocked_reason || 'AI 未写明原因'
    if (!groups.has(reason)) groups.set(reason, [])
    groups.get(reason)!.push(item)
  }
  return [...groups.entries()].map(([reason, items]) => ({ reason, items }))
})
const proposalTypes = computed(() => jobResult.value.proposal?.types ?? [])
const checkedCount = computed(() => proposalTypes.value.filter(t => checked.value.has(t.type_id)).length)
const stemOf = (ref: string) => {
  const id = Number(ref.slice(1))
  const item = props.preview?.items.find(i => i.id === id)
  return item ? `第 ${item.question_number} 题 · ${item.stem_preview || ''}` : ref
}
const unassignedCount = computed(() => jobResult.value.unassigned_question_ids?.length ?? 0)

interface PoolInput { ids: number[]; fingerprint: string }
const paid = usePaidQuestionBankJob<PoolInput>({
  storageKey: () => 'qb-pool-pending:all',
  jobType: 'question_type_pool',
  readInput(saved) {
    if (typeof saved.fingerprint !== 'string' || !/^[0-9a-f]{64}$/.test(saved.fingerprint)
      || !isQuestionIdList(saved.ids)) return null
    return { ids: saved.ids, fingerprint: saved.fingerprint }
  },
  submit: (input, token) => questionBankApi.submitPoolType(input.ids, input.fingerprint, token),
  matchesRequest: (result, input, token) => result.payload.client_request_token === token
    && result.payload.input_fingerprint === input.fingerprint
    && matchesSubmittedQuestionIds(result, input.ids),
  onJob(result) {
    if (!selectedReviewId.value) showJob(result)
  },
  onRejection(error) {
    if (selectedReviewId.value) return
    if (error instanceof ApiError && error.status === 409 && error.code === 'pool_review_pending') {
      state.value = 'confirm'
      emit('refreshed')
      const reviewId = props.preview?.pool_review_job_id
      if (reviewId) void restoreReviewJob(reviewId)
      return
    }
    state.value = 'error'
    message.value = error instanceof ApiError && error.status === 409
      ? '分类储备已变化，请重新查看后确认。'
      : '整理任务未能提交，请重试。'
  },
  onSettledElsewhere() {
    if (selectedReviewId.value) return
    state.value = 'confirm'
    message.value = '上次确认已结束。请查看当前清单。'
  },
})
const { pending, action: paidAction, notice: paidNotice } = paid
const showPending = computed(() => !!pending.value && !selectedReviewId.value)
const recovering = computed(() => showPending.value && paidAction.value !== 'submitting')

function closeDialog() {
  recoveryOpen.value = false
  emit('close')
}

async function restoreReviewJob(id: number) {
  const signal = paid.viewSignal()
  const isCurrent = () => signal?.aborted === false && activeJobId.value === id
  activeJobId.value = id
  state.value = 'review'
  try {
    const value = await jobApi.getJob(id, signal)
    if (isCurrent()) {
      jobs.track(value, { announce: false })
      showJob(value)
    }
  } catch {
    if (isCurrent()) {
      state.value = 'error'
      message.value = '已保存的题型建议暂时无法读取，请重新打开。'
    }
  }
}

watch([open, selectedReviewId], ([isOpen, reviewId], [previousOpen]) => {
  if (previousOpen) {
    for (const active of [job.value, publishJob.value]) {
      if (active && !TERMINAL_JOB_STATUSES.has(active.status)) jobs.announce(active.id)
    }
  }
  const restoredRequest = paid.reset(isOpen)
  if (!isOpen) return
  state.value = 'confirm'
  message.value = ''
  activeJobId.value = null
  publishJobId.value = null
  saving.value = false
  checked.value = new Set()
  activeTypeId.value = ''
  const targetReviewId = reviewId ?? (restoredRequest ? null : props.preview?.pool_review_job_id)
  if (targetReviewId) {
    void restoreReviewJob(targetReviewId)
    return
  }
  if (restoredRequest) return
  const restored = Object.values(jobs.jobs).filter(j => j.job_type === 'question_type_pool')
    .sort((a, b) => b.id - a.id)[0]
  if (restored && !TERMINAL_JOB_STATUSES.has(restored.status)) showJob(restored)
}, { immediate: true })

function start() {
  const fingerprint = props.preview?.pool_fingerprint
  if (!fingerprint || !poolIds.value.length || state.value !== 'confirm') return
  void paid.submit({ ids: poolIds.value, fingerprint })
}

async function publish() {
  if (!activeJobId.value || !checkedCount.value || saving.value) return
  const signal = paid.viewSignal()
  const id = activeJobId.value
  const isCurrent = () => signal?.aborted === false && activeJobId.value === id
  saving.value = true
  try {
    const result = await questionBankApi.publishPoolType(id, [...checked.value])
    jobs.track(result, { announce: !isCurrent() })
    if (isCurrent()) { publishJobId.value = result.id; state.value = 'publishing' }
  } catch (error) {
    if (isCurrent()) {
      state.value = 'error'
      message.value = error instanceof ApiError && error.status === 409 ? '知识标准已变化，请重新整理。' : '发布未能提交，请重试。'
    }
  } finally { if (isCurrent()) saving.value = false }
}

function showJob(result: JobResponse) {
  activeJobId.value = result.id
  const current = job.value ?? result
  if (!TERMINAL_JOB_STATUSES.has(current.status)) { state.value = 'running'; return }
  if (current.status === 'succeeded') {
    if (jobResult.value.outcome === 'ready_for_review') {
      checked.value = new Set()
      state.value = 'review'
      return
    }
    if (jobResult.value.outcome === 'published' || jobResult.value.outcome === 'dismissed') {
      state.value = 'done'
      return
    }
  }
  state.value = 'error'
  message.value = current.error || jobResult.value.reason || '本次整理未能完成。'
}
watch(() => job.value?.status, () => {
  if (open.value && job.value && !showPending.value && state.value === 'running') showJob(job.value)
})
watch(() => props.preview?.pool_review_job_id, reviewId => {
  // 预演刷新带出待发布提案时直接进入勾选态（如提交被 409 拦下后的恢复）。
  if (open.value && !selectedReviewId.value && !showPending.value && typeof reviewId === 'number' && reviewId > 0
      && (state.value === 'confirm' || state.value === 'error')) {
    void restoreReviewJob(reviewId)
  }
})
async function dismiss() {
  if (!activeJobId.value || saving.value) return
  const signal = paid.viewSignal()
  const id = activeJobId.value
  const isCurrent = () => signal?.aborted === false && activeJobId.value === id
  if (!await confirm({ title: '放弃本次提案？',
    message: '放弃后这些题留在储备，之后可重新整理（会再次产生费用）',
    confirmLabel: '放弃提案', danger: true }) || !isCurrent() || saving.value) return
  saving.value = true
  try {
    await questionBankApi.dismissPoolType(id)
    if (isCurrent()) { emit('refreshed'); closeDialog() }
  } catch {
    if (isCurrent()) { state.value = 'error'; message.value = '放弃未能提交，请重试。' }
  } finally { if (isCurrent()) saving.value = false }
}
watch(() => publishJob.value?.status, status => {
  if (!open.value || state.value !== 'publishing') return
  if (status === 'succeeded') { state.value = 'done'; emit('refreshed') }
  else if (status && TERMINAL_JOB_STATUSES.has(status)) { state.value = 'error'; message.value = publishJob.value?.error || '发布失败，原活动标准保留。' }
})
</script>

<template>
  <AppButton v-if="pending && !open" size="small" @click="recoveryOpen = true">找回题型整理任务</AppButton>
  <AppDialog :open="open" :title="`整理新题型 · ${recovering || state === 'review' || state === 'done' ? '' : (state === 'running' ? runningCount : poolItems.length) + ' 题'}储备`" width="wide" @update:open="value => { if (!value) closeDialog() }">
    <template v-if="recovering">
      <p>上次确认整理 {{ pending?.input.ids.length }} 道储备题。找回任务只查询进度。</p>
      <p v-if="paidNotice" class="qb-repair-message" role="alert">{{ paidNotice }}</p>
    </template>

    <template v-else-if="state === 'confirm'">
      <p class="qb-repair-sub">全部试卷 · {{ poolItems.length }} 题（最多取 60 题）</p>
      <div class="qb-repair-summary"><strong>{{ poolItems.length }}</strong><span>道题交给 AI 整理新题型</span><span class="qb-repair-summary__meta">整理后先给你看，勾选后再发布。</span></div>
      <p v-if="poolItems.length < 15" class="qb-pool-warn">目前只有 {{ poolItems.length }} 题，AI 归纳出的题型可能不够稳；建议攒到约 15 题再整理，也可以现在尝试。</p>
      <details v-for="group in reasonGroups" :key="group.reason" class="qb-pool-group">
        <summary>{{ group.reason.slice(0, 48) }}{{ group.reason.length > 48 ? '…' : '' }} · {{ group.items.length }} 题</summary>
        <ul>
          <li v-for="item in group.items" :key="item.id">
            第 {{ item.question_number }} 题 · <QuestionHtmlBlock :text="item.stem_preview || item.paper_title" inline />
          </li>
        </ul>
      </details>
      <div class="qb-repair-cost">
        <p>使用模型：{{ preview?.model_name ?? '未配置模型' }}</p>
        <p>本次 1 次请求，按服务商计费，金额取决于题目长度和模型。失败或结果不确定时不会自动重发。</p>
      </div>
      <p v-if="paidNotice || message" class="qb-repair-message" role="alert">{{ paidNotice || message }}</p>
    </template>

    <template v-else-if="state === 'running'">
      <p class="qb-repair-sub">AI 正在整理 {{ runningCount }} 道储备题（单次请求）。</p>
      <progress :value="job?.progress ?? 0" max="1" />
      <p v-if="job?.detail" class="qb-repair-detail">{{ job.detail }}</p>
      <p v-if="job && jobs.syncErrors[job.id]" role="alert">进度暂时无法更新。<AppButton variant="secondary" size="small" @click="jobs.refresh(job.id)">更新进度</AppButton></p>
    </template>

    <template v-else-if="state === 'review'">
      <p class="qb-repair-sub">AI 提出 {{ proposalTypes.length }} 个新题型；勾选要发布的，其余留在储备。{{ unassignedCount ? `${unassignedCount} 题 AI 未归入，留在储备。` : '' }}</p>
      <div class="qb-focus-layout">
        <nav class="qb-focus-nav" aria-label="本批题型建议" @keydown="moveChoice">
          <button class="app-choice-mark" v-for="entry in proposalTypes" :key="entry.type_id" :class="{ 'is-active': activeType?.type_id === entry.type_id }" :aria-pressed="activeType?.type_id === entry.type_id" @click="activeTypeId = entry.type_id">
            <span>{{ entry.name }}</span><small>{{ entry.question_count }} 题{{ checked.has(entry.type_id) ? ' · 已勾选' : '' }}</small>
          </button>
        </nav>
        <section v-if="activeType" :key="activeType.type_id" class="qb-focus-detail">
          <h3>{{ activeType.name }}</h3>
          <p class="qb-focus-muted">{{ activeType.section_label }}</p>
          <dl class="qb-classification-definition"><dt>定义</dt><dd>{{ activeType.definition }}</dd><dt>纳入</dt><dd>{{ activeType.include_scope }}</dd><dt>排除</dt><dd>{{ activeType.exclude_scope }}</dd></dl>
          <p class="qb-pool-anchors">
            代表题：<template v-for="(anchor, index) in activeType.anchors" :key="index">
              {{ index ? '；' : '' }}<QuestionHtmlBlock :text="stemOf(anchor)" inline />
            </template>
          </p>
          <TCheckbox :checked="checked.has(activeType.type_id)" @change="checked.has(activeType.type_id) ? checked.delete(activeType.type_id) : checked.add(activeType.type_id); checked = new Set(checked)">确认发布这个题型</TCheckbox>
        </section>
      </div>
    </template>

    <template v-else-if="state === 'publishing'">
      <p class="qb-repair-sub">正在发布勾选的题型并归类题目（本地操作，不产生费用）。</p>
      <progress :value="publishJob?.progress ?? 0" max="1" />
    </template>

    <template v-else-if="state === 'done' && publishJob">
      <p class="qb-repair-sub">已发布 {{ publishResult.published_types?.length ?? 0 }} 个题型，{{ publishResult.assigned_count ?? 0 }} 题已归入。</p>
      <ul class="qb-pool-done">
        <li v-for="t in publishResult.published_types ?? []" :key="t.stable_key">{{ t.name }}（{{ t.section_label }}）· {{ t.question_count }} 题</li>
        <li v-for="d in publishResult.dropped_types ?? []" :key="d.type_id">{{ d.name }} 未发布：{{ d.reason }}</li>
        <li v-for="e in publishResult.excluded ?? []" :key="e.id">第 {{ e.id }} 题跳过：{{ e.reason }}</li>
      </ul>
      <p v-if="publishResult.remaining_pool_ids?.length" class="qb-repair-detail">其余 {{ publishResult.remaining_pool_ids.length }} 题留在分类储备。</p>
    </template>

    <p v-else-if="state === 'done'" class="qb-repair-sub">{{ jobResult.outcome === 'published' ? '本次题型提案已发布。' : '本次题型提案已放弃。' }}</p>

    <template v-else>
      <p class="qb-repair-message" role="alert">{{ message || '出现未知状态。' }}</p>
    </template>

    <template #footer>
      <template v-if="showPending">
        <AppButton variant="secondary" @click="closeDialog">关闭</AppButton>
        <AppButton variant="primary" :loading="!!paidAction"
          :loading-label="paidAction === 'submitting' ? '正在提交' : '正在找回本次任务'" @click="paid.find">找回本次任务</AppButton>
      </template>
      <AppButton v-else-if="state === 'running'" variant="primary" @click="closeDialog">转到后台</AppButton>
      <AppButton v-else-if="state === 'done' || (job && TERMINAL_JOB_STATUSES.has(job.status) && state === 'error')" variant="primary" @click="closeDialog">关闭</AppButton>
      <template v-else-if="state === 'review'">
        <AppButton variant="secondary" :disabled="!job || saving" @click="dismiss">放弃本次提案</AppButton>
        <AppButton variant="secondary" @click="closeDialog">暂不发布</AppButton>
        <AppButton variant="primary" :disabled="!checkedCount || saving" @click="publish">发布选中的 {{ checkedCount }} 个题型</AppButton>
      </template>
      <template v-else>
        <AppButton variant="secondary" @click="closeDialog">取消</AppButton>
        <AppButton v-if="state === 'confirm'" variant="primary" :disabled="!poolIds.length || !preview?.pool_fingerprint" @click="start">确认整理 {{ poolIds.length }} 题</AppButton>
      </template>
    </template>
  </AppDialog>
</template>
