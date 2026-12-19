<script setup lang="ts">
import { moveChoice } from './question-navigation'
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import AppDialog from '../design-system/AppDialog.vue'
import AppButton from '../design-system/AppButton.vue'
import { classificationApi, type ClassificationField, type ClassificationPreparation, type ClassificationResult } from '../../api/question-bank-classification'
import { TERMINAL_JOB_STATUSES, jobApi } from '../../api/jobs'
import { isQuestionIdList, usePaidQuestionBankJob } from './use-paid-question-bank-job'
import {
  classificationPendingKey, classificationRecoveryRequest,
  matchesClassificationRequest, readClassificationPreparation,
} from './classification-reserve-submission'
import { useJobStore } from '../../stores/jobs'

const props = defineProps<{ open: boolean; field: ClassificationField; label: string; reviewJobId: number | null; modelName?: string | null; questionMeta?: Record<string, { number: string; paper: string }> }>()
const emit = defineEmits<{ close: []; refreshed: []; pendingChanged: []; openQuestion: [questionId: number] }>()
const jobs = useJobStore()
const preparation = ref<ClassificationPreparation | null>(null)
const sourceId = ref<number | null>(null)
const publishId = ref<number | null>(null)
const selected = ref<string[]>([])
const activeGroup = ref('')
const busy = ref(false)
const message = ref('')
const reusedRequest = ref(false)
let reviewRead: AbortController | null = null
const source = computed(() => sourceId.value ? jobs.jobs[sourceId.value] : null)
const publication = computed(() => publishId.value ? jobs.jobs[publishId.value] : null)
const result = computed(() => (source.value?.result ?? {}) as ClassificationResult)
const published = computed(() => (publication.value?.result ?? {}) as ClassificationResult)
const groups = computed(() => result.value.groups ?? [])
const current = computed(() => groups.value.find(g => g.id === activeGroup.value) ?? groups.value[0])
const publishable = computed(() => groups.value.filter(g => g.action !== 'keep'))
const running = computed(() => [source.value, publication.value].find(j => j && !TERMINAL_JOB_STATUSES.has(j.status)))
const ready = computed(() => ['ready_for_review', 'dismissed'].includes(result.value.outcome ?? '') && !publication.value)
const done = computed(() => published.value.outcome === 'published' || result.value.outcome === 'published')
const finalResult = computed(() => published.value.outcome === 'published' ? published.value : result.value)
const sourceQuestionIds = computed(() => {
  const ids = source.value?.payload.question_ids
  return isQuestionIdList(ids) ? [...new Set(ids)] : []
})
const sourceQuestionLabels = computed(() => sourceQuestionIds.value.map(id => {
  const question = props.questionMeta?.[id]
  return question ? `${question.paper} · 第 ${question.number} 题` : `题目 ${id}`
}))
const recoveryRequest = computed(() => classificationRecoveryRequest(source.value, props.field))
const savedReturnJobId = computed(() => props.open && recoveryRequest.value ? sourceId.value : null)
const savedReturnState = ref<'checking' | 'available' | 'missing' | 'error'>('checking')
const savedReturnMessages = {
  checking: '正在核对原返回的保存状态…',
  available: '已找到原返回，可在本地接收。',
  missing: '本地暂无可接收的原返回。',
  error: '暂时无法读取原返回的保存状态。',
}

const paid = usePaidQuestionBankJob<{ preparation: ClassificationPreparation }>({
  storageKey: () => classificationPendingKey(props.field),
  jobType: 'classification_organize',
  readInput(saved) {
    const restored = readClassificationPreparation(saved.preparation, props.field)
    return restored ? { preparation: restored } : null
  },
  submit: (input, token) => classificationApi.organize(input.preparation, token),
  matchesRequest: (job, input, token) => matchesClassificationRequest(job, input.preparation, token),
  onJob(job, _input, token) {
    if (!props.open || props.reviewJobId !== null) return
    reusedRequest.value = job.payload.client_request_token !== token
    sourceId.value = job.id
    preparation.value = null
    message.value = ''
  },
  onRejection(error) {
    if (!props.open || props.reviewJobId !== null) return
    preparation.value = null
    message.value = error instanceof Error ? error.message : '整理未能提交，请重新查看范围。'
  },
  onSettledElsewhere() {
    if (props.open && props.reviewJobId === null) void loadScope()
  },
})
const { pending, action: paidAction, notice: paidNotice } = paid
const showPending = computed(() => props.reviewJobId === null && !source.value && pending.value !== null)
const pendingPreparation = computed(() => showPending.value ? pending.value?.input.preparation : undefined)
watch(pending, () => emit('pendingChanged'))

function viewSignal() {
  return reviewRead?.signal ?? paid.viewSignal()
}

async function loadSavedReturn() {
  const jobId = savedReturnJobId.value
  const signal = viewSignal()
  if (!jobId || !signal || signal.aborted) return
  savedReturnState.value = 'checking'
  try {
    const available = await classificationApi.savedReturnAvailable(jobId, signal)
    if (!signal.aborted && savedReturnJobId.value === jobId) savedReturnState.value = available ? 'available' : 'missing'
  } catch {
    if (!signal.aborted && savedReturnJobId.value === jobId) savedReturnState.value = 'error'
  }
}
watch(savedReturnJobId, id => { if (id) void loadSavedReturn() })

async function loadScope() {
  const signal = viewSignal()
  if (!signal || busy.value) return
  const field = props.field
  const reviewId = props.reviewJobId
  busy.value = true
  message.value = ''
  try {
    if (reviewId !== null) {
      const job = await jobApi.getJob(reviewId, signal)
      if (!signal.aborted) {
        sourceId.value = job.id
        jobs.track(job, { announce: false })
      }
      return
    }
    const prepared = await classificationApi.prepare(field, [])
    if (!signal.aborted) {
      preparation.value = readClassificationPreparation(prepared, field)
      if (!preparation.value) message.value = '本次整理范围暂时无法读取。'
    }
  } catch (error) {
    if (!signal.aborted) message.value = error instanceof Error ? error.message : '分类资料暂时无法读取'
  } finally {
    if (!signal.aborted) busy.value = false
  }
}

function announceRunning() {
  for (const job of [source.value, publication.value]) {
    if (job && !TERMINAL_JOB_STATUSES.has(job.status)) jobs.announce(job.id)
  }
}

watch([() => props.open, () => props.field, () => props.reviewJobId], ([open, , reviewId], previous) => {
  if (previous?.[0]) announceRunning()
  const restored = paid.reset(open && reviewId === null)
  reviewRead?.abort()
  reviewRead = open && reviewId !== null ? new AbortController() : null
  busy.value = false
  message.value = ''
  preparation.value = null
  sourceId.value = null
  publishId.value = null
  selected.value = []
  activeGroup.value = ''
  reusedRequest.value = false
  if (open && (reviewId !== null || !restored)) void loadScope()
}, { immediate: true })
watch(groups, value => {
  if (!activeGroup.value) activeGroup.value = value[0]?.id ?? ''
  // New formal vocabulary is never preselected on behalf of a teacher.
  selected.value = selected.value.filter(id => value.some(g => g.id === id && g.action !== 'keep'))
})
watch(() => [source.value?.status, publication.value?.status], () => {
  if (source.value && TERMINAL_JOB_STATUSES.has(source.value.status)) emit('refreshed')
  if (publication.value && TERMINAL_JOB_STATUSES.has(publication.value.status)) {
    emit('refreshed')
    if (publication.value.status !== 'succeeded') {
      message.value = publication.value.error || publication.value.detail || '发布未完成，原内容保留。可以重试本地确认。'
      publishId.value = null
    }
  }
})
function toggle(id: string) {
  selected.value = selected.value.includes(id) ? selected.value.filter(v => v !== id) : [...selected.value, id]
}

function organize() {
  if (preparation.value && !busy.value && !source.value && props.reviewJobId === null) {
    void paid.submit({ preparation: preparation.value })
  }
}
async function dismiss() {
  const id = sourceId.value
  const signal = viewSignal()
  if (!id || !signal || busy.value || !ready.value) return
  busy.value = true; message.value = ''
  try {
    const job = await classificationApi.dismiss(id)
    jobs.track(job, { announce: false })
    emit('refreshed')
    if (!signal.aborted) emit('close')
  } catch (error) {
    if (!signal.aborted) message.value = error instanceof Error ? error.message : '暂时无法保留本批储备'
  } finally {
    if (!signal.aborted) busy.value = false
  }
}
async function publish() {
  const id = sourceId.value
  const signal = viewSignal()
  const groups = publishable.value.filter(group => selected.value.includes(group.id)).map(group => group.id)
  if (!id || !signal || !groups.length || busy.value || !ready.value) return
  busy.value = true; message.value = ''
  try {
    const job = await classificationApi.publish(id, groups)
    if (!signal.aborted) publishId.value = job.id
    jobs.track(job, { announce: signal.aborted })
  } catch (error) {
    if (!signal.aborted) message.value = error instanceof Error ? error.message : '暂时无法读取发布结果。'
  } finally {
    if (!signal.aborted) busy.value = false
  }
}

async function recoverSavedResult() {
  const original = source.value
  const request = recoveryRequest.value
  const signal = viewSignal()
  if (!original || !request || !signal || busy.value || savedReturnState.value !== 'available') return
  busy.value = true
  message.value = ''
  try {
    const job = await classificationApi.recover(request)
    if (job.id !== original.id || job.job_type !== original.job_type) {
      if (!signal.aborted) message.value = '返回的任务与原任务不一致。'
      return
    }
    jobs.track(job, { announce: false })
    if (!signal.aborted && job.status !== 'succeeded') {
      message.value = job.error || '暂未收到可接收的整理结果。'
      void loadSavedReturn()
    }
  } catch (error) {
    if (!signal.aborted) {
      message.value = error instanceof Error ? error.message : '暂时无法接收已保存的结果。'
      void loadSavedReturn()
    }
  } finally {
    if (!signal.aborted) busy.value = false
  }
}

onBeforeUnmount(() => {
  reviewRead?.abort()
  if (props.open) announceRunning()
})
</script>

<template>
  <AppDialog :open="open" :title="ready ? '确认分类建议 · '+label : 'AI 整理 · '+label" width="wide" class="qb-classification-dialog" @update:open="value => { if (!value) emit('close') }">
    <p v-if="message" role="alert" class="qb-workflow-read-error">{{ message }}</p>
    <p v-if="paidNotice && reviewJobId === null && !source" role="status">{{ paidNotice }}</p>
    <p v-if="busy && !source && !preparation && !showPending" role="status">正在读取本批题目与字段…</p>
    <template v-if="source">
      <p>任务 {{ source.id }} · {{ result.label || label }} · {{ sourceQuestionIds.length }} 道不同题目<span v-if="reusedRequest"> · 本次新增模型请求 0 次</span></p>
      <p v-if="savedReturnJobId" role="status" class="qb-saved-return" :class="{ 'is-error': savedReturnState === 'error' }">
        {{ savedReturnMessages[savedReturnState] }}
      </p>
      <details v-if="sourceQuestionIds.length" class="qb-focus-muted">
        <summary>查看任务题目范围</summary>
        <ul><li v-for="(id, index) in sourceQuestionIds" :key="id">{{ sourceQuestionLabels[index] }}</li></ul>
      </details>
    </template>
    <div v-if="running" class="qb-classification-progress" role="status"><h3>{{ running.stage || '正在处理' }}</h3><progress :value="running.progress" max="1" /><p>{{ running.detail }}</p></div>
    <template v-else-if="done">
      <h3>分类已确认</h3>
      <p v-if="finalResult.confirmed_count !== undefined">已确认 {{ finalResult.confirmed_count }} 组，新增 {{ finalResult.published_count ?? 0 }} 个正式词条，处理 {{ finalResult.assigned_count ?? 0 }} 道题目。</p>
      <p v-for="entry in finalResult.excluded ?? []" :key="entry.id">题目 {{ entry.id }}：{{ entry.reason }}</p>
    </template>
    <p v-else-if="result.outcome === 'no_suggestions'">本次没有可确认的建议，现有资料继续储备。</p>
    <div v-else-if="ready && groups.length" class="qb-focus-layout">
      <nav class="qb-focus-nav" aria-label="本次分类建议" @keydown="moveChoice">
        <p class="qb-focus-nav__caption">{{ publishable.length }} 组可确认 · 请逐组核对</p>
        <button class="app-choice-mark" v-for="group in groups" :key="group.id" type="button" :class="{ 'is-active': current?.id === group.id }" :aria-pressed="current?.id === group.id" @click="activeGroup = group.id">
          <span class="qb-classification-group-title">
            <span>{{ group.name || '继续储备' }}</span>
            <span class="qb-selection-note" :class="{ 'is-hidden': !selected.includes(group.id) }">已勾选</span>
          </span>
          <small>{{ group.action === 'new' ? '新增建议' : group.action === 'existing' ? '归入已有' : group.action === 'not_applicable' ? '无需关键步骤' : '等待新证据' }} · {{ group.question_count }} 题</small>
        </button>
      </nav>
      <section v-if="current" :key="current.id" class="qb-focus-detail">
        <h3>{{ current.name || '暂不新增分类' }}</h3><p v-if="current.section_label" class="qb-focus-muted">{{ current.section_label }}</p>
        <p>{{ current.reason }}</p>
        <dl v-if="current.definition" class="qb-classification-definition"><dt>定义</dt><dd>{{ current.definition }}</dd><dt>纳入</dt><dd>{{ current.include_scope }}</dd><dt>排除</dt><dd>{{ current.exclude_scope }}</dd></dl>
        <TCheckbox v-if="current.action !== 'keep'" class="qb-classification-check" :checked="selected.includes(current.id)" @change="toggle(current.id)">确认这一组{{ current.action === 'new' ? '，发布新词条并关联题目' : current.action === 'not_applicable' ? '，无需独立关键步骤，退出待归类' : '，使用已有分类关联题目' }}</TCheckbox>
        <h4>归并依据 · {{ current.question_count }} 道不同题目</h4>
        <ul class="qb-evidence-list"><li v-for="entry in current.evidence" :key="entry.id"><button type="button" class="qb-link app-text-action" @click="emit('openQuestion', entry.question_id)">{{ questionMeta?.[String(entry.question_id)] ? (questionMeta[String(entry.question_id)]!.paper+' · 第 '+questionMeta[String(entry.question_id)]!.number+' 题') : ('查看题目 '+entry.question_id) }}</button><span>{{ entry.target || '按题面与判定资料归并' }}</span></li></ul>
      </section>
    </div>
    <template v-else-if="pendingPreparation">
      <p>上次确认整理「{{ pendingPreparation.label }}」的 {{ pendingPreparation.question_count }} 道不同题目。原确认最多发送 {{ pendingPreparation.planned_requests }} 次请求。找回只查询原任务。</p>
    </template>
    <template v-else-if="preparation && !source">
      <div class="qb-focus-layout qb-classification-preflight"><div class="qb-preflight-number"><b>{{ preparation.question_count }}</b><span>道不同题目</span><small>{{ preparation.item_count }} 项字段证据</small></div><section class="qb-focus-detail"><h3>先选已有词，再归并新词建议</h3><p>本次只整理“{{ preparation.label }}”。至少 3 道不同题目支持的新分类才形成新增建议。已有分类匹配和无需关键步骤的审定，不受这个题数门槛限制。</p><p>AI 的结果先保存为草稿。你勾选确认后，正式词条和题目关联才会生效。</p><p class="qb-focus-muted">使用模型：{{ preparation.model_name || modelName || '题库当前配置的模型' }}。本批最多发送 {{ preparation.planned_requests }} 次请求，按服务商计费。结果未知时不会自动重发。</p></section></div>
    </template>
    <template v-else-if="source && !running && !ready && !done"><p role="alert">{{ source.error || source.detail || '本次整理没有可确认结果。保留原任务，不会自动追加请求。' }}</p></template>
    <template #footer>
      <AppButton variant="secondary" @click="emit('close')">{{ running ? '转到后台' : '关闭' }}</AppButton>
      <AppButton v-if="showPending" variant="primary" :loading="!!paidAction"
        :loading-label="paidAction === 'submitting' ? '正在提交' : '正在找回本次任务'" @click="paid.find">找回本次任务</AppButton>
      <AppButton v-else-if="preparation && !source" variant="primary" :disabled="busy" @click="organize">确认整理 · {{ preparation.question_count }} 题</AppButton>
      <AppButton v-else-if="message && !source" variant="primary" :disabled="busy" @click="loadScope">{{ reviewJobId === null ? '重新查看范围' : '重新读取提案' }}</AppButton>
      <AppButton v-if="savedReturnJobId && savedReturnState === 'error'" variant="secondary" :disabled="busy" @click="loadSavedReturn">重新读取接收状态</AppButton>
      <AppButton v-else-if="savedReturnJobId && savedReturnState === 'available'" variant="primary" :disabled="busy" @click="recoverSavedResult">接收已保存结果</AppButton>
      <AppButton v-if="ready" variant="ghost" :disabled="busy" @click="dismiss">本批暂不采用</AppButton>
      <AppButton v-if="ready" variant="primary" :disabled="busy || !selected.length" @click="publish">确认所选 {{ selected.length }} 组</AppButton>
    </template>
  </AppDialog>
</template>

<style scoped>
.qb-classification-group-title {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: baseline;
  gap: var(--space-2);
  width: 100%;
  overflow-wrap: anywhere;
}
.qb-selection-note { white-space: nowrap; }
.qb-selection-note.is-hidden { visibility: hidden; }
.qb-saved-return { color: var(--color-text-secondary); }
.qb-saved-return.is-error { color: var(--color-danger); }
</style>
