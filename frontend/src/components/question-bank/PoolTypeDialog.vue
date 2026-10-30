<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, ref, watch } from 'vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import { questionBankApi, type QuestionRepairPreview } from '../../api/question-bank'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { useConfirm } from '../../composables/useConfirm'
import { useJobStore } from '../../stores/jobs'
import { TERMINAL_JOB_STATUSES, jobApi } from '../../api/jobs'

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

const props = defineProps<{ open: boolean; preview: QuestionRepairPreview | null }>()
const emit = defineEmits<{ close: []; refreshed: [] }>()
const jobs = useJobStore()
const { confirm } = useConfirm()
const state = ref<'confirm' | 'ambiguous' | 'running' | 'review' | 'publishing' | 'done' | 'error'>('confirm')
const message = ref('')
const submitting = ref(false)
const checked = ref<Set<string>>(new Set())
const activeTypeId = ref('')
const activeType = computed(() => proposalTypes.value.find(t => t.type_id === activeTypeId.value) ?? proposalTypes.value[0])
const publishJobId = ref<number | null>(null)
const activeJobId = ref<number | null>(null)
const job = computed(() => activeJobId.value ? jobs.jobs[activeJobId.value] : undefined)
const publishJob = computed(() => publishJobId.value ? jobs.jobs[publishJobId.value] : undefined)
const jobResult = computed(() => (job.value?.result ?? {}) as PoolJobResult)
const publishResult = computed(() => (publishJob.value?.result ?? {}) as PoolJobResult)
const ambiguousIds = ref<number[] | null>(null)
const submitCount = computed(() => ambiguousIds.value?.length ?? poolIds.value.length)
let token = ''
const storageKey = computed(() => 'qb-pool-pending:all')

const poolItems = computed(() => (props.preview?.items ?? [])
  .filter(item => item.blocked_kind === 'type_pool')
  .slice(0, 60))
const poolIds = computed(() => poolItems.value.map(item => item.id))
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

watch(() => props.open, (open, previous) => {
  if (!open) {
    if (previous && job.value && !TERMINAL_JOB_STATUSES.has(job.value.status)) jobs.announce(job.value.id)
    if (previous && publishJob.value && !TERMINAL_JOB_STATUSES.has(publishJob.value.status)) jobs.announce(publishJob.value.id)
    return
  }
  state.value = 'confirm'; message.value = ''; activeJobId.value = null; publishJobId.value = null
  // 恢复：本册已就绪的整理结果直接进入待发布状态。
  const reviewId = props.preview?.pool_review_job_id
  if (typeof reviewId === 'number' && reviewId > 0) {
    activeJobId.value = reviewId; void restoreReviewJob(reviewId); state.value = 'review'; return
  }
  const restored = Object.values(jobs.jobs).filter(j => j.job_type === 'question_type_pool')
    .sort((a, b) => b.id - a.id)[0]
  if (restored && !TERMINAL_JOB_STATUSES.has(restored.status)) { activeJobId.value = restored.id; state.value = 'running'; return }
  const pending = localStorage.getItem(storageKey.value)
  if (pending) {
    try {
      const saved = JSON.parse(pending) as { token: string; ids: unknown; fingerprint: string }
      if (!/^[0-9a-f]{32}$/.test(saved.token) || saved.fingerprint !== props.preview?.pool_fingerprint
          || !Array.isArray(saved.ids) || !saved.ids.every(id => Number.isSafeInteger(id) && Number(id) > 0)) throw new Error()
      token = saved.token; ambiguousIds.value = saved.ids as number[]; state.value = 'ambiguous'
      message.value = '上次提交结果尚未确认；请找回原任务，避免重复请求。'
      return
    } catch { localStorage.removeItem(storageKey.value) }
  }
}, { immediate: true })

async function restoreReviewJob(id: number) {
  try {
    const value = await jobApi.getJob(id)
    if (props.open && activeJobId.value === id) jobs.track(value, { announce: false })
  } catch { state.value = 'error'; message.value = '已保存的题型建议暂时无法读取，请重新打开。' }
}

async function start() {
  const ids = state.value === 'ambiguous' && ambiguousIds.value ? ambiguousIds.value : poolIds.value
  if (!props.preview?.pool_fingerprint || !ids.length || submitting.value) return
  if (state.value !== 'ambiguous') token = crypto.randomUUID().replace(/-/g, '')
  localStorage.setItem(storageKey.value, JSON.stringify({ token, ids, fingerprint: props.preview.pool_fingerprint }))
  submitting.value = true; message.value = ''
  try {
    const result = await questionBankApi.submitPoolType(ids, props.preview.pool_fingerprint, token)
    activeJobId.value = result.id; jobs.track(result, { announce: false }); state.value = 'running'
    localStorage.removeItem(storageKey.value)
  } catch (error) {
    if (isAmbiguousWriteError(error)) { state.value = 'ambiguous'; message.value = '提交结果尚未确认。找回本次任务会沿用原请求编号。'; return }
    if (error instanceof ApiError && error.status === 409 && error.code === 'pool_review_pending') {
      localStorage.removeItem(storageKey.value)
      emit('refreshed')
      const rid = props.preview?.pool_review_job_id
      if (typeof rid === 'number' && rid > 0) { activeJobId.value = rid; void restoreReviewJob(rid); state.value = 'review' }
      else state.value = 'confirm'
      return
    }
    localStorage.removeItem(storageKey.value)
    state.value = 'error'
    message.value = error instanceof ApiError && error.status === 409 ? '分类储备已变化，请重新查看后确认。' : '整理任务未能提交，请重试。'
  } finally { submitting.value = false }
}

async function publish() {
  if (!activeJobId.value || !checkedCount.value || submitting.value) return
  submitting.value = true
  try {
    const result = await questionBankApi.publishPoolType(activeJobId.value, [...checked.value])
    publishJobId.value = result.id; jobs.track(result, { announce: false }); state.value = 'publishing'
  } catch (error) {
    state.value = 'error'
    message.value = error instanceof ApiError && error.status === 409 ? '知识标准已变化，请重新整理。' : '发布未能提交，请重试。'
  } finally { submitting.value = false }
}

const checkedInitDone = ref(false)
watch(() => job.value?.id, () => { checkedInitDone.value = false })
// 恢复待发布提案时也要补齐默认全选，否则发布按钮停在 0。
watch(proposalTypes, list => {
  if (!checkedInitDone.value && state.value === 'review' && list.length) {
    checked.value = new Set(); checkedInitDone.value = true
  }
})
watch(() => job.value?.status, status => {
  if (status === 'succeeded' && jobResult.value.outcome === 'ready_for_review' && state.value === 'running') {
    checked.value = new Set(); checkedInitDone.value = true; state.value = 'review'
  } else if (status && TERMINAL_JOB_STATUSES.has(status) && status !== 'succeeded' && state.value === 'running') {
    state.value = 'error'; message.value = job.value?.error || jobResult.value.reason || '整理任务失败。'
  }
})
watch(() => props.preview?.pool_review_job_id, reviewId => {
  // 预演刷新带出待发布提案时直接进入勾选态（如提交被 409 拦下后的恢复）。
  if (props.open && typeof reviewId === 'number' && reviewId > 0
      && (state.value === 'confirm' || state.value === 'error')) {
    activeJobId.value = reviewId; void restoreReviewJob(reviewId); state.value = 'review'
  }
})
async function dismiss() {
  if (!activeJobId.value || submitting.value) return
  if (!await confirm({ title: '放弃本次提案？',
    message: '放弃后这些题留在储备，之后可重新整理（会再次产生费用）',
    confirmLabel: '放弃提案', danger: true })) return
  submitting.value = true
  try {
    await questionBankApi.dismissPoolType(activeJobId.value)
    emit('refreshed'); emit('close')
  } catch { state.value = 'error'; message.value = '放弃未能提交，请重试。' }
  finally { submitting.value = false }
}
watch(() => publishJob.value?.status, status => {
  if (status === 'succeeded') { state.value = 'done'; emit('refreshed') }
  else if (status && TERMINAL_JOB_STATUSES.has(status)) { state.value = 'error'; message.value = publishJob.value?.error || '发布失败，原活动标准保留。' }
})
</script>

<template>
  <AppDialog :open="open" :title="`整理新题型 · ${state === 'review' || state === 'done' ? '' : poolItems.length + ' 题'}储备`" width="wide" @update:open="value => { if (!value) emit('close') }">
    <template v-if="state === 'confirm' || state === 'ambiguous'">
      <p class="qb-repair-sub">全部试卷 · {{ poolItems.length }} 题（最多取 60 题）</p>
      <div class="qb-repair-summary"><strong>{{ poolItems.length }}</strong><span>道题交给 AI 整理新题型</span><span class="qb-repair-summary__meta">整理后先给你看，勾选后再发布。</span></div>
      <p v-if="poolItems.length < 15" class="qb-pool-warn">目前只有 {{ poolItems.length }} 题，AI 归纳出的题型可能不够稳；建议攒到约 15 题再整理，也可以现在尝试。</p>
      <details v-for="group in reasonGroups" :key="group.reason" class="qb-pool-group">
        <summary>{{ group.reason.slice(0, 48) }}{{ group.reason.length > 48 ? '…' : '' }} · {{ group.items.length }} 题</summary>
        <ul><li v-for="item in group.items" :key="item.id">第 {{ item.question_number }} 题 · {{ item.stem_preview || item.paper_title }}</li></ul>
      </details>
      <div class="qb-repair-cost">
        <p>使用模型：{{ preview?.model_name ?? '未配置模型' }}</p>
        <p>本次 1 次请求，按服务商计费，金额取决于题目长度和模型。失败或结果不确定时不会自动重发。</p>
      </div>
      <p v-if="message" class="qb-repair-message" role="alert">{{ message }}</p>
    </template>

    <template v-else-if="state === 'running'">
      <p class="qb-repair-sub">AI 正在整理 {{ poolIds.length }} 道储备题（单次请求）。</p>
      <progress :value="job?.progress ?? 0" max="1" />
      <p v-if="job?.detail" class="qb-repair-detail">{{ job.detail }}</p>
      <p v-if="job && jobs.syncErrors[job.id]" role="alert">进度暂时无法更新。<AppButton variant="ghost" size="small" @click="jobs.refresh(job.id)">更新进度</AppButton></p>
    </template>

    <template v-else-if="state === 'review'">
      <p class="qb-repair-sub">AI 提出 {{ proposalTypes.length }} 个新题型；勾选要发布的，其余留在储备。{{ unassignedCount ? `${unassignedCount} 题 AI 未归入，留在储备。` : '' }}</p>
      <div class="qb-focus-layout"><nav class="qb-focus-nav" aria-label="本批题型建议"><button v-for="entry in proposalTypes" :key="entry.type_id" :class="{ 'is-active': activeType?.type_id === entry.type_id }" @click="activeTypeId = entry.type_id"><span>{{ entry.name }}</span><small>{{ entry.question_count }} 题{{ checked.has(entry.type_id) ? ' · 已勾选' : '' }}</small></button></nav><section v-if="activeType" class="qb-focus-detail"><h3>{{ activeType.name }}</h3><p class="qb-focus-muted">{{ activeType.section_label }}</p><dl class="qb-classification-definition"><dt>定义</dt><dd>{{ activeType.definition }}</dd><dt>纳入</dt><dd>{{ activeType.include_scope }}</dd><dt>排除</dt><dd>{{ activeType.exclude_scope }}</dd></dl><p>代表题：{{ activeType.anchors.map(stemOf).join('；') }}</p><TCheckbox :checked="checked.has(activeType.type_id)" @change="checked.has(activeType.type_id) ? checked.delete(activeType.type_id) : checked.add(activeType.type_id); checked = new Set(checked)">确认发布这个题型</TCheckbox></section></div>
    </template>

    <template v-else-if="state === 'publishing'">
      <p class="qb-repair-sub">正在发布勾选的题型并归类题目（本地操作，不产生费用）。</p>
      <progress :value="publishJob?.progress ?? 0" max="1" />
    </template>

    <template v-else-if="state === 'done'">
      <p class="qb-repair-sub">已发布 {{ publishResult.published_types?.length ?? 0 }} 个题型，{{ publishResult.assigned_count ?? 0 }} 题已归入。</p>
      <ul class="qb-pool-done">
        <li v-for="t in publishResult.published_types ?? []" :key="t.stable_key">{{ t.name }}（{{ t.section_label }}）· {{ t.question_count }} 题</li>
        <li v-for="d in publishResult.dropped_types ?? []" :key="d.type_id">{{ d.name }} 未发布：{{ d.reason }}</li>
        <li v-for="e in publishResult.excluded ?? []" :key="e.id">第 {{ e.id }} 题跳过：{{ e.reason }}</li>
      </ul>
      <p v-if="publishResult.remaining_pool_ids?.length" class="qb-repair-detail">其余 {{ publishResult.remaining_pool_ids.length }} 题留在分类储备。</p>
    </template>

    <template v-else>
      <p class="qb-repair-message" role="alert">{{ message || '出现未知状态。' }}</p>
    </template>

    <template #footer>
      <AppButton v-if="state === 'running'" variant="primary" @click="emit('close')">转到后台</AppButton>
      <AppButton v-else-if="state === 'done' || (job && TERMINAL_JOB_STATUSES.has(job.status) && state === 'error')" variant="primary" @click="emit('close')">关闭</AppButton>
      <template v-else-if="state === 'review'">
        <AppButton variant="secondary" :disabled="submitting" @click="dismiss">放弃本次提案</AppButton>
        <AppButton variant="secondary" @click="emit('close')">暂不发布</AppButton>
        <AppButton variant="primary" :disabled="!checkedCount || submitting" @click="publish">发布选中的 {{ checkedCount }} 个题型</AppButton>
      </template>
      <template v-else>
        <AppButton variant="secondary" @click="emit('close')">取消</AppButton>
        <AppButton variant="primary" :disabled="!poolIds.length || submitting" @click="start">{{ ambiguousIds ? '找回本次任务' : submitting ? '正在提交…' : `确认整理 ${submitCount} 题` }}</AppButton>
      </template>
    </template>
  </AppDialog>
</template>
