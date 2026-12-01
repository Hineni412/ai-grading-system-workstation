<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Sparkles } from '@lucide/vue'
import { findLatestJob, jobApi, TERMINAL_JOB_STATUSES, type JobResponse } from '../../api/jobs'
import { reportPipelineApi, reportPipelineOutcome, type ReportPipelineStatus } from '../../api/report-pipeline'
import { useJobStore } from '../../stores/jobs'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { formatTokenCount } from '../file-center/report-format'
import { cachedPipelineStatus, requestPipelineStatus } from './pipeline-status-cache'

const props = withDefaults(defineProps<{
  sessionId: number
  activeJob: JobResponse | null
  statusRevision?: number
  importSession?: boolean
}>(), { importSession: false })

const jobs = useJobStore()
const open = ref(false)
const loading = ref(false)
const revalidating = ref(false)
const submitting = ref(false)
const status = ref<ReportPipelineStatus | null>(null)
const restoredOutcome = ref<JobResponse | null>(null)
const error = ref('')
const regenerateExisting = ref(false)
const selectedScope = ref<'causes' | 'reports' | 'themes'>('causes')
let controller: AbortController | null = null

const running = computed(() => (
  props.activeJob !== null && !TERMINAL_JOB_STATUSES.has(props.activeJob.status)
))
const pipelineActive = computed(() => (
  running.value || status.value?.active_job_id != null
))
const totalCalls = computed(() => (
  (status.value?.causes.call_count ?? 0)
  + (status.value?.personal_reports.call_count ?? 0)
  + (status.value?.themes.call_count ?? 0)
))
const totalTokens = computed(() => (
  (status.value?.causes.estimated_tokens ?? 0)
  + (status.value?.personal_reports.estimated_tokens ?? 0)
  + (status.value?.themes.estimated_tokens ?? 0)
))
// 错法主题归类：有未归类错法时写条数，只在本次新整理后顺带归类时写笼统说明。
const themeText = computed(() => {
  const themes = status.value?.themes
  if (!themes || themes.call_count === 0) return ''
  return themes.pending_patterns > 0
    ? `错法主题归类 ${themes.pending_patterns} 条（约 ${themes.call_count} 次调用）。`
    : `整理后的错法归成主题（约 ${themes.call_count} 次调用）。`
})
// 资料齐全的导入考试可免费匹配选择题错因。
const noModelNeeded = computed(() => props.importSession && totalCalls.value === 0
  && Boolean(status.value?.causes.pending_questions))
const sendsPersonalImages = computed(() => (status.value?.personal_reports.call_count ?? 0) > 0)
const lastOutcome = computed(() => {
  const job = props.activeJob ?? restoredOutcome.value
  if (!job || !TERMINAL_JOB_STATUSES.has(job.status)) return ''
  return reportPipelineOutcome(job.result)
    || (job.status === 'failed' ? '本次整理中断' : job.status === 'cancelled' ? '本次整理已取消' : '')
})

const badgeCount = computed(() => {
  const value = status.value
  if (!value || !value.configured || value.complete) return 0
  return value.causes.call_count + value.personal_reports.call_count + value.themes.call_count
})

function showStatus(value: ReportPipelineStatus) {
  status.value = value
  const id = value.active_job_id
  if (id === null || jobs.references.has(id)) return
  void jobApi.getJob(id).then(job => {
    if (!jobs.references.has(id)) jobs.track(job, { announce: false })
  }).catch(() => {})
}

// 预取：场次首次显示或整理依据变化时读取，重进优先复用有效结果。
async function prefetchStatus(sessionId: number): Promise<void> {
  const revision = props.statusRevision
  try {
    const value = await requestPipelineStatus(sessionId)
    if (props.sessionId === sessionId && props.statusRevision === revision && !regenerateExisting.value) showStatus(value)
  } catch { /* 预取失败不打扰用户，打开弹窗时再提示 */ }
}

watch([() => props.sessionId, () => props.statusRevision], ([sessionId], [previousSession]) => {
  if (sessionId !== previousSession) {
    controller?.abort()
    open.value = false
    regenerateExisting.value = false
    restoredOutcome.value = null
    status.value = cachedPipelineStatus(sessionId)
  }
  if (!cachedPipelineStatus(sessionId)) void prefetchStatus(sessionId)
}, { immediate: true })

async function openDialog() {
  const sessionId = props.sessionId
  const revision = props.statusRevision
  open.value = true
  regenerateExisting.value = false
  error.value = ''
  const cached = cachedPipelineStatus(props.sessionId) ?? status.value
  status.value = cached
  loading.value = !cached
  revalidating.value = !!cached
  controller?.abort()
  const next = new AbortController()
  controller = next
  if (!props.activeJob && !restoredOutcome.value && [...jobs.references.values()].some(ref =>
    ref.jobType === 'class_analysis_generate' && ref.terminal)) {
    void findLatestJob(sessionId, 'class_analysis_generate', next.signal).then(job => {
      if (!next.signal.aborted && props.sessionId === sessionId && job && jobs.references.has(job.id)) restoredOutcome.value = job
    }).catch(() => {})
  }
  try {
    const value = await requestPipelineStatus(sessionId)
    if (controller === next && props.sessionId === sessionId && props.statusRevision === revision
      && !next.signal.aborted && !regenerateExisting.value) showStatus(value)
  } catch {
    if (controller === next && props.sessionId === sessionId && !next.signal.aborted) error.value = 'AI 整理状态暂时无法读取，请重试。'
  } finally {
    if (controller === next && !next.signal.aborted) {
      loading.value = false
      revalidating.value = false
    }
  }
}

function close() {
  if (submitting.value) return
  controller?.abort()
  controller = null
  if (regenerateExisting.value) status.value = cachedPipelineStatus(props.sessionId)
  regenerateExisting.value = false
  revalidating.value = false
  open.value = false
  error.value = ''
}

async function updateScope(checked: boolean) {
  const sessionId = props.sessionId
  regenerateExisting.value = checked
  error.value = ''
  revalidating.value = true
  controller?.abort()
  const next = new AbortController()
  controller = next
  try {
    const value = await reportPipelineApi.getStatus(sessionId, next.signal, regenerateExisting.value)
    if (controller === next && props.sessionId === sessionId && !next.signal.aborted) status.value = value
  } catch {
    if (controller === next && props.sessionId === sessionId && !next.signal.aborted) {
      status.value = null
      error.value = '更新范围的调用预估未能读取，请关闭后重试。'
    }
  } finally {
    if (controller === next) revalidating.value = false
  }
}

async function confirm() {
  if (loading.value || revalidating.value || submitting.value || pipelineActive.value
    || (status.value?.configured !== true && !noModelNeeded.value) || status.value?.complete) return
  submitting.value = true
  error.value = ''
  try {
    const job = regenerateExisting.value
      ? await reportPipelineApi.start(props.sessionId, undefined, true)
      : await reportPipelineApi.start(props.sessionId)
    jobs.track(job)
    open.value = false
    status.value = null
  } catch {
    error.value = 'AI 整理未能提交，请稍后重试。'
  } finally {
    submitting.value = false
  }
}

onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <AppButton
    variant="secondary"
    data-testid="report-pipeline-open"
    :title="badgeCount > 0 ? `预计调用模型 ${badgeCount} 次` : undefined"
    @click="openDialog"
  >
    <template #leading>
      <Sparkles :size="14" :stroke-width="2" aria-hidden="true" />
    </template>
    {{ running ? 'AI 整理中…' : 'AI 整理' }}{{ badgeCount > 0 ? ` · ${badgeCount}` : '' }}
  </AppButton>
  <AppDialog
    v-if="open"
    open
    title="AI 整理 · 错因与个人报告"
    width="wide"
    :dismissible="!submitting"
    data-testid="report-pipeline-dialog"
    @update:open="close"
  >
    <form @submit.prevent="confirm">
      <StatePanel v-if="loading" kind="loading" title="正在读取整理状态…" />
      <p v-else-if="error && !status" class="file-center__warning app-notice" role="alert">{{ error }}</p>

      <template v-else-if="status">
        <p v-if="revalidating" role="status" data-testid="pipeline-revalidating">正在核对最新状态…</p>
        <p
          v-if="!status.configured && !noModelNeeded"
          class="file-center__warning app-notice"
          role="alert"
          data-testid="pipeline-not-configured"
        >
          未配置内容生成模型，请前往 设置 → AI 与数据 绑定后重试。
        </p>
        <p v-if="noModelNeeded" class="excel-settings-dialog__explanation" data-testid="pipeline-no-model-needed">
          本场只按作答选项整理选择题错因，不调用模型；导入的考试不生成个人报告。
        </p>

        <TCheckbox class="excel-settings-dialog__explanation" data-testid="pipeline-update-existing" :checked="regenerateExisting" :disabled="revalidating || submitting || pipelineActive" @change="checked => updateScope(checked)">

          更新本场已保存结果
        </TCheckbox>
        <p class="excel-settings-dialog__explanation">
          {{ regenerateExisting ? '本次重新整理已保存的错因和当前可生成的个人报告。更新成功后替换原内容。' : '本次补齐尚未保存的内容，并重试此前未保存成功的题目。已有内容继续使用。' }}
        </p>
        <div class="report-ai-focus">
          <nav aria-label="本次整理内容">
            <button type="button" :class="{ 'is-active': selectedScope === 'causes' }" :aria-pressed="selectedScope === 'causes'" @click="selectedScope = 'causes'"><span>错因整理</span><small>{{ status.causes.pending_questions }} 题</small></button>
            <button v-if="!importSession" type="button" :class="{ 'is-active': selectedScope === 'reports' }" :aria-pressed="selectedScope === 'reports'" @click="selectedScope = 'reports'"><span>个人报告</span><small>{{ status.personal_reports.pending }} 人</small></button>
            <button type="button" :class="{ 'is-active': selectedScope === 'themes' }" :aria-pressed="selectedScope === 'themes'" @click="selectedScope = 'themes'"><span>错法主题</span><small>{{ status.themes.pending_patterns }} 条</small></button>
          </nav>
          <section>
            <template v-if="selectedScope === 'causes'">
              <h3>整理学生为什么做错</h3>
              <p>{{ importSession ? '按作答选项整理已关联题库的选择题错因。' : '结合本场题目和作答证据整理错因。' }}</p>
              <p v-if="status.causes.pending_question_ids.length" data-testid="pipeline-cause-questions">
                本次题目 {{ status.causes.pending_question_ids.join('、') }}
              </p>
            </template>
            <template v-else-if="selectedScope === 'reports'"><h3>生成个人报告</h3><p>整理每位学生的本场表现；可复用的报告继续使用。</p></template>
            <template v-else><h3>把相近错法归为主题</h3><p>将本场错法整理为便于教学查看的主题。{{ themeText }}</p></template>
            <p v-if="importSession" data-testid="pipeline-breakdown">错因整理 {{ status.causes.pending_questions }} 题；导入的考试不生成个人报告。</p>
            <p v-else data-testid="pipeline-breakdown">错因 {{ status.causes.pending_questions }} 题 · 个人报告 {{ status.personal_reports.pending }} 人，其中 {{ status.personal_reports.cache_hits }} 份复用已生成内容。</p>
          </section>
        </div>
        <p class="report-ai-usage" aria-label="整理内容概览"><span data-testid="pipeline-service">{{ status.service_name ?? '未配置' }}</span> · <span data-testid="pipeline-model">{{ status.model_name ?? '未配置' }}</span> · 预计调用 <strong data-testid="pipeline-call-count">{{ totalCalls }} 次</strong> · 文本 token 约 <span data-testid="pipeline-tokens">{{ formatTokenCount(totalTokens) }}</span></p>
        <p
          v-if="status.review_pending > 0"
          class="excel-settings-dialog__explanation"
          data-testid="pipeline-review-pending"
        >
          还有 {{ status.review_pending }} 项待复核；建议先完成复核，再选择更新已保存结果。
        </p>
        <p
          v-if="status.complete"
          class="excel-settings-dialog__explanation"
          data-testid="pipeline-complete"
        >
          当前没有需要补做的部分。
        </p>
        <p
          v-if="pipelineActive"
          class="excel-settings-dialog__explanation"
          data-testid="pipeline-running"
        >
          正在整理中，完成后各页面自动更新。
        </p>
        <p v-if="!noModelNeeded" class="excel-settings-dialog__explanation">
          {{ sendsPersonalImages
            ? '个人报告会向上述服务发送题目资料与可用的答卷图片。图片用量另计，请使用支持图片的内容生成模型。'
            : '错因整理和主题归类使用文本资料。' }}
          实际费用取决于服务商定价。
        </p>
        <p v-if="error" class="file-center__warning app-notice" role="alert">{{ error }}</p>
        <p v-if="lastOutcome" class="excel-settings-dialog__explanation" data-testid="pipeline-last-outcome">
          上次任务：{{ lastOutcome }}。
        </p>

        <p class="excel-settings-dialog__explanation" data-testid="pipeline-auto-generate">
          复核完成后自动整理：{{ status.auto_generate ? '已开启' : '已关闭' }}（在考试批改页修改）
        </p>
      </template>

      <div class="excel-settings-dialog__actions">
        <span>{{ noModelNeeded ? '本次匹配可在本机完成。' : '确认后才会发起模型调用。' }}</span>
        <div>
          <AppButton variant="secondary" @click="close">取消</AppButton>
          <AppButton
            variant="primary"
            type="submit"
            data-testid="pipeline-confirm"
            :disabled="
              loading
              || revalidating
              || submitting
              || pipelineActive
              || (status?.configured !== true && !noModelNeeded)
              || status?.complete === true
            "
          >
            确认整理
          </AppButton>
        </div>
      </div>
    </form>
  </AppDialog>
</template>

<style scoped>
.report-ai-focus { display: grid; grid-template-columns: 190px minmax(0, 1fr); gap: 28px; margin: 20px 0; }
.report-ai-focus nav { display: flex; flex-direction: column; gap: 4px; border-right: 1px solid var(--color-border-default); padding-right: 16px; }
.report-ai-focus button { display: flex; justify-content: space-between; gap: 12px; padding: 12px; border: 0; border-radius: var(--radius-control); background: transparent; color: var(--color-text-secondary); font: inherit; text-align: left; cursor: pointer; }
.report-ai-focus button.is-active { color: var(--color-accent); background: var(--color-accent-subtle); }
.report-ai-focus button:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 2px; }
.report-ai-focus h3 { margin: 8px 0 12px; font-size: var(--font-size-h3); }
.report-ai-focus p { color: var(--color-text-secondary); line-height: 1.8; margin: 0 0 12px; }
.report-ai-usage { font-size: var(--font-size-caption); color: var(--color-text-secondary); line-height: 1.8; }
</style>
