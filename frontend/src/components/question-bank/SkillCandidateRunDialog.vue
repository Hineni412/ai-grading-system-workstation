<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { DialogRoot, DialogPortal, DialogOverlay, DialogContent, DialogTitle, DialogDescription } from 'reka-ui'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import {
  questionBankApi,
  type SkillCandidateRunInfo,
  type SkillGapPreview,
} from '../../api/question-bank'
import { ApiError, isAmbiguousWriteError } from '../../api/errors'
import { useJobStore } from '../../stores/jobs'
import { TERMINAL_JOB_STATUSES } from '../../api/jobs'

const props = defineProps<{ open: boolean; volumeId: string; activeRunId: string | null }>()
const emit = defineEmits<{ close: []; changed: []; review: [] }>()

const TERMINAL_RUN_STATUSES = new Set(['completed', 'partial', 'failed', 'cancelled', 'stale'])
const jobs = useJobStore()
const preview = ref<SkillGapPreview | null>(null)
const run = ref<SkillCandidateRunInfo | null>(null)
const suggestionCount = ref<number | null>(null)
const state = ref<'loading' | 'ready' | 'error' | 'submitting' | 'ambiguous' | 'running'>('loading')
const submittingAgain = ref(false)
const message = ref('')
const showItems = ref(false)
let controller: AbortController | undefined
let returnTarget: HTMLElement | null = null
let token = ''
let pendingFingerprint = ''
let retryToken = ''

const storageKey = computed(() => `question-bank-skill-candidates:${props.volumeId}`)
const trackedJob = computed(() => {
  if (!run.value) return undefined
  return Object.values(jobs.jobs)
    .filter((entry) => entry.job_type === 'skill_candidate' && entry.payload.run_id === run.value!.run_id)
    .sort((a, b) => b.id - a.id)[0]
})
const activeJob = computed(() => trackedJob.value && !TERMINAL_JOB_STATUSES.has(trackedJob.value.status) ? trackedJob.value : undefined)
const progress = computed(() => {
  const jobResult = trackedJob.value?.result?.progress as Record<string, number> | undefined
  if (jobResult && Number.isInteger(jobResult.total)) return { total: jobResult.total ?? 0, processed: jobResult.processed ?? 0, completed: jobResult.completed ?? 0, failed: jobResult.failed ?? 0 }
  const current = run.value?.progress
  return current ? { total: current.total, processed: current.processed, completed: current.completed, failed: current.failed } : { total: 0, processed: 0, completed: 0, failed: 0 }
})
const running = computed(() => !!run.value && (Boolean(activeJob.value) || !TERMINAL_RUN_STATUSES.has(run.value.status)))
const failedBatches = computed(() => run.value?.batches.filter((batch) => batch.status === 'failed') ?? [])
const plannedCount = computed(() => preview.value ? Math.min(preview.value.counts.ready, preview.value.max_per_run) : 0)

function savePending(payload: Record<string, unknown>) { localStorage.setItem(storageKey.value, JSON.stringify(payload)) }
function clearPending() { localStorage.removeItem(storageKey.value) }

async function loadPreview() {
  controller?.abort()
  const request = new AbortController()
  controller = request
  const wasAmbiguous = state.value === 'ambiguous'
  state.value = 'loading'; preview.value = null
  if (!wasAmbiguous) message.value = ''
  try {
    const value = await questionBankApi.skillGapPreview(props.volumeId, request.signal)
    if (request.signal.aborted) return
    preview.value = value
    state.value = wasAmbiguous ? 'ambiguous' : 'ready'
  } catch {
    if (!request.signal.aborted) { state.value = 'error'; message.value = '关键步骤缺口暂时无法统计，请重试。' }
  }
}

async function loadRun(runId: string, restoreJob = true) {
  controller?.abort()
  const request = new AbortController()
  controller = request
  const wasAmbiguous = state.value === 'ambiguous'
  try {
    const value = await questionBankApi.skillCandidateRun(runId, request.signal)
    if (request.signal.aborted) return
    if (value.curriculum_volume_id !== props.volumeId) { void loadPreview(); return }
    run.value = value
    if (restoreJob && value.active_job) jobs.track(value.active_job, { announce: false })
    if (!wasAmbiguous) { state.value = 'running'; message.value = '' }
    if (!running.value) await finish(runId, request.signal)
  } catch {
    if (!request.signal.aborted && !wasAmbiguous) {
      if (!run.value) state.value = 'error'
      message.value = '整理任务进度暂时无法读取，请稍后重试。'
    }
  }
}

async function finish(runId: string, signal: AbortSignal) {
  try {
    const list = await questionBankApi.skillCandidates(props.volumeId, signal)
    if (!signal.aborted) suggestionCount.value = list.suggestions.filter(item => item.run_id === runId).length
  } catch { if (!signal.aborted) suggestionCount.value = null }
  if (!signal.aborted) emit('changed')
}

async function start() {
  if (!preview.value || state.value === 'submitting') return
  submittingAgain.value = state.value === 'ambiguous'
  if (state.value !== 'ambiguous') {
    token = crypto.randomUUID().replace(/-/g, '')
    pendingFingerprint = preview.value.fingerprint
  }
  savePending({ fingerprint: pendingFingerprint, token })
  state.value = 'submitting'; message.value = ''
  try {
    const result = await questionBankApi.startSkillCandidateRun(props.volumeId, pendingFingerprint, token)
    clearPending()
    run.value = result.run
    jobs.track(result.job, { announce: false })
    state.value = 'running'
  } catch (error) {
    if (isAmbiguousWriteError(error)) {
      state.value = 'ambiguous'
      message.value = '提交结果尚未确认。重新提交会沿用原请求编号，不会重复扣费。'
      return
    }
    clearPending()
    if (error instanceof ApiError && error.status === 409) {
      if (error.code === 'skill_candidate_revision_conflict') {
        message.value = '关键步骤缺口已变化，请重新统计后确认。'
        void loadPreview()
        return
      }
      if (error.code === 'skill_candidate_busy') {
        message.value = '已有整理任务在进行。'
        try {
          const summary = await questionBankApi.skillCandidateSummary(props.volumeId)
          if (summary.active_run) void loadRun(summary.active_run.run_id)
          else state.value = 'error'
        } catch { state.value = 'error' }
        return
      }
    }
    state.value = 'error'
    message.value = '整理任务未能提交，请重新统计后重试。'
  }
}

async function retryFailed() {
  if (!run.value || state.value === 'submitting') return
  if (state.value !== 'ambiguous') retryToken = crypto.randomUUID().replace(/-/g, '')
  savePending({ retry: run.value.run_id, token: retryToken })
  state.value = 'submitting'; message.value = ''
  try {
    const result = await questionBankApi.retrySkillCandidateRun(run.value.run_id, retryToken)
    clearPending()
    run.value = result.run
    suggestionCount.value = null
    jobs.track(result.job, { announce: false })
    state.value = 'running'
  } catch (error) {
    if (isAmbiguousWriteError(error)) {
      state.value = 'ambiguous'
      message.value = '重试提交结果尚未确认。重新提交会沿用原请求编号，不会重复扣费。'
      return
    }
    clearPending()
    state.value = 'running'
    message.value = '重试未能提交，请稍后再试。'
  }
}

watch(() => props.open, (open, previous) => {
  if (!open) {
    if (previous && activeJob.value) jobs.announce(activeJob.value.id)
    controller?.abort(); return
  }
  returnTarget = document.activeElement instanceof HTMLElement ? document.activeElement : null
  preview.value = null
  run.value = null
  state.value = 'loading'
  message.value = ''
  suggestionCount.value = null
  const pendingRaw = localStorage.getItem(storageKey.value)
  if (pendingRaw) {
    try {
      const saved = JSON.parse(pendingRaw) as { fingerprint?: string; token: string; retry?: string }
      if (!/^[0-9a-f]{32}$/.test(saved.token)) throw new Error()
      if (typeof saved.retry === 'string') {
        token = ''; pendingFingerprint = ''; retryToken = saved.token
        state.value = 'ambiguous'
        message.value = '上次重试提交结果尚未确认；重新提交会沿用原请求编号。'
        void loadRun(saved.retry)
        return
      }
      if (typeof saved.fingerprint === 'string') {
        token = saved.token; pendingFingerprint = saved.fingerprint
        state.value = 'ambiguous'
        message.value = '上次提交结果尚未确认；重新提交会沿用原请求编号，不会重复扣费。'
        void loadPreview()
        return
      }
      throw new Error()
    } catch { clearPending() }
  }
  if (props.activeRunId) { void loadRun(props.activeRunId); return }
  const restored = Object.values(jobs.jobs)
    .filter((entry) => entry.job_type === 'skill_candidate' && !TERMINAL_JOB_STATUSES.has(entry.status))
    .sort((a, b) => b.id - a.id)[0]
  const restoredRunId = typeof restored?.payload.run_id === 'string' ? restored.payload.run_id : ''
  if (restoredRunId) { void loadRun(restoredRunId); return }
  void loadPreview()
}, { immediate: true })

watch(() => {
  const job = props.open ? trackedJob.value : undefined
  return job && [job.id, job.status, job.stage, job.detail, job.cancel_requested].join('|')
}, (_, previous) => {
  const job = trackedJob.value
  const runId = run.value?.run_id
  if (props.open && runId && job && (previous || (running.value && TERMINAL_JOB_STATUSES.has(job.status)))) {
    void loadRun(runId, false)
  }
})

function restoreFocus(event: Event) { event.preventDefault(); returnTarget?.focus({ preventScroll: true }) }
onBeforeUnmount(() => { controller?.abort() })
</script>

<template>
  <DialogRoot :open="open" @update:open="!$event && emit('close')"><DialogPortal>
    <DialogOverlay class="qb-modal-layer fx-overlay" @click.self="emit('close')">
      <DialogContent class="qb-skill-run-dialog qb-import-dialog fx-dialog" @close-auto-focus="restoreFocus">
        <header>
          <DialogTitle as="h2">整理成关键步骤候选</DialogTitle>
          <AppIconButton label="关闭整理面板" icon="close" @click="emit('close')" />
        </header>
        <DialogDescription>把挂不上关键步骤的判定点整理成候选，供你逐一审核。</DialogDescription>
        <p v-if="state === 'loading'" role="status">正在统计关键步骤缺口，此步骤不调用模型…</p>
        <p v-if="message" role="alert" class="qb-feedback is-error app-notice">{{ message }}</p>

        <template v-if="state === 'ambiguous' && run && !preview">
          <footer>
            <AppButton variant="secondary" @click="emit('close')">关闭</AppButton>
            <AppButton variant="primary" @click="retryFailed">重新提交</AppButton>
          </footer>
        </template>
        <template v-else-if="state === 'running' && run">
          <p role="status">
            <template v-if="running">正在整理，已处理 {{ progress.processed }} / {{ progress.total }} 次请求</template>
            <template v-else-if="run.status === 'cancelled'">任务已取消，已完成的章节保留结果。</template>
            <template v-else-if="suggestionCount !== null">整理完成，已生成 {{ suggestionCount }} 条建议<template v-if="failedBatches.length">，{{ failedBatches.length }} 个章节失败</template>。</template>
            <template v-else>整理结束<template v-if="failedBatches.length">，{{ failedBatches.length }} 个章节失败</template>。</template>
          </p>
          <progress v-if="running" :value="progress.processed" :max="Math.max(progress.total, 1)" />
          <p v-if="run.stale" class="qb-feedback is-warning app-notice">标准已更新，本次结果仅供查看。</p>
          <ul v-if="failedBatches.length" class="qb-skill-run-failed">
            <li v-for="batch in failedBatches" :key="batch.batch_id">第 {{ batch.chapter_key }} 章：{{ batch.error?.message || '整理未完成' }}</li>
          </ul>
          <footer>
            <AppButton v-if="running && (!activeJob || message)" variant="secondary" @click="loadRun(run.run_id)">刷新整理进度</AppButton>
            <AppButton v-if="running" variant="primary" @click="emit('close')">转到后台</AppButton>
            <template v-else>
              <AppButton v-if="failedBatches.length && run.retryable" variant="secondary"
                @click="retryFailed">重试失败的部分</AppButton>
              <p v-if="failedBatches.length && run.retryable" class="qb-skill-run-cost">
                将重新发送 {{ failedBatches.length }} 次请求，会产生费用。
              </p>
              <AppButton variant="primary" @click="emit('review')">去审核</AppButton>
            </template>
          </footer>
        </template>

        <template v-else-if="preview && (state === 'ready' || state === 'ambiguous' || state === 'submitting')">
          <p class="qb-skill-run-summary">
            本次将整理 <strong>{{ plannedCount }}</strong> 个判定点，按章分成
            <strong>{{ preview.planned_requests }}</strong> 次 AI 请求。
          </p>
          <p v-if="preview.counts.ready > preview.max_per_run">
            每次最多整理 {{ preview.max_per_run }} 个，剩余的可在本次结束后继续。
          </p>
          <ul class="qb-skill-run-chapters">
            <li v-for="batch in preview.batches" :key="batch.chapter_key">
              {{ batch.chapter_label }} · {{ batch.gap_count }} 个判定点
            </li>
          </ul>
          <details class="qb-skill-run-items">
            <summary @click="showItems = !showItems">查看逐条判定点 · {{ preview.items.length }} 条</summary>
            <ul>
              <li v-for="item in preview.items" :key="item.gap_key">
                {{ item.paper_title }} 第{{ item.question_number }}题 · {{ item.target }}
              </li>
            </ul>
          </details>
          <p class="qb-skill-run-cost">
            确认后将使用题库打标所用的 AI 模型发送 {{ preview.planned_requests }} 次请求，会产生费用。每次请求只发送一次，失败不会自动重发。只发送题目和判定点文字，不发送学生信息。
          </p>
          <footer>
            <AppButton variant="secondary" @click="emit('close')">取消</AppButton>
            <AppButton variant="primary" :disabled="!preview.counts.ready" :loading="state === 'submitting'"
              loading-label="正在提交整理任务" @click="start">
              {{ state === 'ambiguous' || (state === 'submitting' && submittingAgain) ? '重新提交' : '确认并开始整理' }}
            </AppButton>
          </footer>
        </template>
        <AppButton v-if="state === 'error'" variant="secondary" @click="loadPreview">重新统计</AppButton>
      </DialogContent>
    </DialogOverlay>
  </DialogPortal></DialogRoot>
</template>
