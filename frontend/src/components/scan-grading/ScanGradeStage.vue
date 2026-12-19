<script setup lang="ts">
import { Checkbox as TCheckbox } from 'tdesign-vue-next'
import { computed, nextTick, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import type {
  GradingPhaseCount,
  GradingPlanMetrics,
  SelectableGradingMode,
} from '../../api/scan-grading'
import { classAnalysisApi } from '../../api/class-analysis'
import { jobApi, TERMINAL_JOB_STATUSES } from '../../api/jobs'
import type { ReportPipelineStatus } from '../../api/report-pipeline'
import AppButton from '../design-system/AppButton.vue'
import FeedbackBanner from '../design-system/FeedbackBanner.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StatusBadge, { type StatusTone } from '../design-system/StatusBadge.vue'
import { useJobStore } from '../../stores/jobs'
import { useScanGradingStore } from '../../stores/scan-grading'
import { useConfirm } from '../../composables/useConfirm'
import {
  cachedPipelineStatus,
  invalidatePipelineStatus,
  requestPipelineStatus,
} from '../results-center/pipeline-status-cache'
import { processedGradingPapers, type ScanStageId } from './scan-stage'

const props = defineProps<{
  sessionId: number
  gradingStarting: boolean
}>()
const emit = defineEmits<{
  'select-stage': [id: ScanStageId]
  'submission-pending': []
  'submission-failed': []
}>()

const router = useRouter()
const store = useScanGradingStore()
const jobStore = useJobStore()
const { confirm } = useConfirm()

const confirmPending = ref(false)

// 每一场考试的「复核完成后自动整理」开关与管线状态；与成绩中心共用读取缓存。
const pipelineStatus = ref<ReportPipelineStatus | null>(null)
const pipelineStatusLoading = ref(false)
const pipelineSaving = ref(false)
const pipelineError = ref('')
const pipelineLoadFailed = ref(false)
let pipelineRequestId = 0

const pipelineJob = computed(() => (
  Object.values(jobStore.jobs)
    .filter((job) => (
      job.job_type === 'class_analysis_generate'
      && job.payload.session_id === props.sessionId
    ))
    .sort((left, right) => right.id - left.id)[0] ?? null
))
const pipelineActive = computed(() => (
  (pipelineJob.value !== null && !TERMINAL_JOB_STATUSES.has(pipelineJob.value.status))
  || pipelineStatus.value?.active_job_id != null
))
const pipelineToggleDisabled = computed(() => (
  pipelineStatus.value === null || pipelineSaving.value || pipelineStatusLoading.value || Boolean(pipelineWarning.value)
))
const pipelineWarning = computed(() => pipelineError.value ||
  (pipelineLoadFailed.value ? '自动整理设置读取失败，请重新读取后核对开关状态。' : ''))
function retryPipeline() {
  pipelineError.value = ''
  void loadPipelineStatus(props.sessionId, true)
}
const pipelineEligibleCount = computed(() => planNumber(
  store.gradingPlan?.counts,
  ['eligible_papers', 'ready_to_grade', 'matched_papers'],
))
const pipelineFollowupLine = computed(() => {
  const status = pipelineStatus.value
  if (status === null || pipelineWarning.value || !status.configured) return ''
  if (status.auto_generate) {
    return status.review_pending > 0
      ? `还有 ${status.review_pending} 项待复核，全部复核完成后自动整理。`
      : '复核已完成；尚未整理的部分可在成绩中心「AI 整理」手动发起。'
  }
  return '已关闭自动整理；需要时在成绩中心「AI 整理」手动发起。'
})

async function loadPipelineStatus(sessionId: number, fresh = false): Promise<void> {
  const requestId = ++pipelineRequestId
  pipelineLoadFailed.value = false
  if (fresh) invalidatePipelineStatus(sessionId)
  else pipelineStatus.value = cachedPipelineStatus(sessionId)
  pipelineStatusLoading.value = true
  try {
    const value = await requestPipelineStatus(sessionId)
    if (requestId !== pipelineRequestId || props.sessionId !== sessionId) return
    pipelineStatus.value = value
    void ensurePipelineJobTracked(value.active_job_id)
  } catch {
    if (requestId === pipelineRequestId && props.sessionId === sessionId) pipelineLoadFailed.value = true
  } finally {
    if (requestId === pipelineRequestId) pipelineStatusLoading.value = false
  }
}

async function ensurePipelineJobTracked(id: number | null): Promise<void> {
  if (id === null) return
  const existing = jobStore.jobs[id]
  if (existing !== undefined && !TERMINAL_JOB_STATUSES.has(existing.status)) return
  try {
    const job = await jobApi.getJob(id)
    if (jobStore.jobs[id] !== undefined) return
    jobStore.track(job)
  } catch {
    // 任务可能已结束或被清理；下次刷新状态时按最新结果展示。
  }
}

async function onAutoGenerateChange(enabled: boolean): Promise<void> {
  if (pipelineToggleDisabled.value) return
  const sessionId = props.sessionId
  pipelineSaving.value = true
  pipelineError.value = ''
  try {
    await classAnalysisApi.updateSettings(sessionId, enabled)
    invalidatePipelineStatus(sessionId)
    if (props.sessionId !== sessionId) return
    if (pipelineStatus.value) {
      pipelineStatus.value = { ...pipelineStatus.value, auto_generate: enabled }
    }
  } catch {
    if (props.sessionId === sessionId) pipelineError.value = '自动整理设置未确认保存，请重新读取后核对。'
  } finally {
    pipelineSaving.value = false
  }
}

interface GradingModeOption {
  mode: SelectableGradingMode
  label: string
  note: string
}

const gradingModes: GradingModeOption[] = [
  {
    mode: 'ai',
    label: 'AI 批改',
    note: '按题批改整页答卷，开始前可核对预计请求次数。',
  },
  {
    mode: 'manual',
    label: '人工批改',
    note: '直接进入按题评分，批改不调用 AI。',
  },
]

const pendingCount = computed(() => store.preflight?.pending_issue_count ?? 0)
const invalidCount = computed(() => store.preflight?.summary.invalid_papers ?? 0)
const missingBackCount = computed(() => store.preflight?.summary.pending_missing_pages ?? 0)
const runTerminal = computed(() => store.gradingPresentation.finished)
const gradingCanRestart = computed(() => !store.gradingRun && ['failed', 'cancelled'].includes(store.gradingState))

const canPreviewPlan = computed(() => store.matchReady
  && (!store.gradingState || gradingCanRestart.value) && !props.gradingStarting
  && !store.busyAction && store.planState !== 'loading')
const canConfirmPlan = computed(() => Boolean(
  store.gradingPlan
  && store.gradingPlan.mode === store.selectedMode
  && store.gradingPlan.status === 'ready'
  && store.planState === 'ready'
  && store.matchReady
  && (pendingCount.value === 0 || confirmPending.value)
  && !store.busyAction
  && !pipelineSaving.value
  && !props.gradingStarting,
))
const runProcessed = computed(() => {
  return store.gradingRun ? processedGradingPapers(store.gradingRun) : 0
})
const runStatusTone = computed<StatusTone>(() => {
  const state = store.gradingState
  if (state === 'failed') return 'danger'
  if (['paused', 'interrupted', 'cancelled', 'pause_requested', 'cancel_requested', 'partial', 'review_required'].includes(state)) return 'warning'
  return store.gradingPresentation.active ? 'ai' : 'success'
})
const runCounts = computed(() => {
  const counts = store.gradingRun?.counts
  if (!counts) return []
  return [
    { label: '已保存', count: counts.graded, tone: 'success' },
    { label: '处理中', count: counts.grading, tone: 'ai' },
    { label: '待批改', count: counts.pending, tone: 'neutral' },
    { label: '跳过', count: counts.skipped, tone: 'warning' },
    { label: '失败', count: counts.failed, tone: 'danger' },
    { label: '归属冲突', count: counts.conflict, tone: 'warning' },
  ].filter(({ count, label }) => count > 0 || label === '已保存')
})

const currentPhase = computed(() => {
  if (!store.gradingPresentation.active) return null
  if (store.gradingJob?.stage === 'grading_saving') return 'save'
  const phases = store.gradingRun?.phase_progress
  if (!phases?.objective) return 'queue'
  if (phases.objective.processed < phases.objective.total) return 'objective'
  if (!phases.subjective || phases.subjective.processed < phases.subjective.total) return 'subjective'
  return 'save'
})
const stoppedPhaseLabel = computed(() => ({
  paused: '已暂停', interrupted: '已中断', cancelled: '已停止', failed: '已停止',
})[store.gradingState] ?? '已停止')

interface RunPhase {
  id: 'queue' | 'objective' | 'subjective' | 'save'
  label: string
  status: string
  tone: StatusTone
  count?: GradingPhaseCount
  unit?: string
  hint?: string
}

function modelPhase(id: 'objective' | 'subjective', label: string, unit: string, hint: string): RunPhase {
  const run = store.gradingRun
  const count = run?.phase_progress?.[id]
  const current = currentPhase.value === id
  const base = { id, label, unit, hint }
  if (count?.total === 0 || (runTerminal.value && run?.counts.total && run.counts.skipped === run.counts.total)) {
    return { ...base, status: '无需处理', tone: 'neutral' }
  }
  if (!count) {
    if (current) return { ...base, status: '准备中', tone: 'ai' }
    if (store.gradingPresentation.active) return { ...base, status: '待开始', tone: 'neutral' }
    return { ...base, status: run?.phase_progress ? '未开始' : '未记录明细', tone: 'neutral' }
  }
  if (count.processed === count.total) return { ...base, count, status: '已处理', tone: 'success' }
  return { ...base, count, status: current ? '进行中' : stoppedPhaseLabel.value, tone: current ? 'ai' : 'warning' }
}

const runPhases = computed<RunPhase[]>(() => {
  const run = store.gradingRun
  if (!run || run.mode === 'full_paper') return []
  const { total, graded } = run.counts
  const active = store.gradingPresentation.active
  const saving = currentPhase.value === 'save'
  const ended = run.state === 'completed'
  return [
    {
      id: 'queue', label: '答卷入队', unit: '份',
      status: total ? '已入队' : active ? '准备中' : '无答卷',
      tone: total ? 'success' : active ? 'ai' : 'neutral',
      count: total ? { processed: total, total } : undefined,
      hint: '本轮答卷',
    },
    modelPhase('objective', '客观题识别', '份', '按本次执行中需识别的答卷计'),
    modelPhase('subjective', '解答题分批', '批', run.mode === 'ai' ? '每批对应一份答卷的一道解答大题' : '按本轮解答题批次计'),
    {
      id: 'save', label: '结果保存', unit: '份',
      status: ended ? '已结束' : saving ? '保存中' : active ? '待保存' : stoppedPhaseLabel.value,
      tone: saving ? 'ai' : ended && total > 0 && graded === total ? 'success' : 'neutral',
      count: total ? { processed: graded, total } : undefined,
      hint: '已保存结果 / 本轮答卷',
    },
  ]
})

function percent(processed: number, total: number): number {
  return total > 0 ? Math.floor(100 * processed / total) : 0
}
const selectedModeOption = computed(() => gradingModes.find((item) => item.mode === store.selectedMode) ?? null)
const confirmPlanLabel = computed(() => {
  if (store.selectedMode === 'manual') return '进入人工批改'
  return '确认并开始 AI 批改'
})
const requestTotal = computed(() => {
  if (store.selectedMode === 'manual') return 0
  return planNumber(store.gradingPlan?.requests, ['total', 'total_requests', 'request_count'])
})

function chooseMode(mode: SelectableGradingMode): void {
  if (!canPreviewPlan.value) return
  void store.previewPlan(mode)
}
function retryPlan(): void {
  if (store.selectedMode && canPreviewPlan.value) void store.previewPlan(store.selectedMode)
}
async function startAutomated(): Promise<void> {
  const session = props.sessionId
  emit('submission-pending')
  const submission = store.begin(confirmPending.value)
  await nextTick()
  if (store.sessionId === session && props.sessionId === session) emit('select-stage', 'grade')
  await submission
  if (store.sessionId !== session || props.sessionId !== session) return
  if (store.errorMessage && !store.gradingRun && store.activeJobId === null) {
    emit('submission-failed')
  }
}
async function confirmPlan(): Promise<void> {
  const plan = store.gradingPlan
  if (!plan || !canConfirmPlan.value) return
  if (plan.mode === 'manual') {
    await router.push({
      path: '/grading',
      query: {
        session: String(props.sessionId),
        scope: 'all',
        entry: 'manual',
      },
    })
    return
  }
  if (plan.mode === 'ai') await startAutomated()
}
function planNumber(source: GradingPlanMetrics | undefined, keys: string[]): number | null {
  if (!source) return null
  for (const key of keys) {
    const raw = source[key]
    const value = typeof raw === 'number'
      ? raw
      : typeof raw === 'string' && raw.trim() !== ''
        ? Number(raw)
        : Number.NaN
    if (Number.isFinite(value) && value >= 0) return value
  }
  return null
}
function formatPlanNumber(source: GradingPlanMetrics | undefined, keys: string[]): string {
  const value = planNumber(source, keys)
  return value === null ? '—' : value.toLocaleString('zh-CN')
}
function issueText(message: string, count?: number): string {
  return count === undefined ? message : `${message}（${count} 项）`
}
async function cancelRun(): Promise<void> {
  const runId = store.gradingRun?.run_id
  const session = props.sessionId
  if (await confirm({
    title: '取消本次运行？',
    message: '取消后，本次运行会结束；已经完成的成绩会保留，未完成部分以后可重新发起。',
    confirmLabel: '取消运行',
    danger: true,
  })) {
    if (session === store.sessionId && runId === store.gradingRun?.run_id
      && store.gradingRun?.allowed_actions.includes('cancel')) void store.cancel()
  }
}
function openResults(): void {
  void router.push({
    path: '/results',
    query: { session: String(props.sessionId) },
  })
}
function selectStage(id: ScanStageId): void {
  emit('select-stage', id)
}

watch(
  () => `${store.uploadBatch?.batch_id ?? ''}:${store.uploadBatch?.revision ?? -1}:${store.preflight?.revision ?? -1}`,
  () => { confirmPending.value = false },
)

watch(
  () => props.sessionId,
  (sessionId) => {
    confirmPending.value = false
    pipelineStatus.value = null
    pipelineError.value = ''
    void loadPipelineStatus(sessionId)
  },
  { immediate: true },
)

watch(runTerminal, (terminal) => {
  if (terminal) void loadPipelineStatus(props.sessionId, true)
})

watch(
  () => pipelineJob.value?.status,
  (status, previous) => {
    if (status && TERMINAL_JOB_STATUSES.has(status) && status !== previous) {
      void loadPipelineStatus(props.sessionId, true)
    }
  },
)
</script>

<template>
  <section class="scan-stage" aria-labelledby="grade-title">
    <div class="scan-stage__heading">
      <h2 id="grade-title">{{ store.gradingRun ? '批改进度' : '批改' }}</h2>
      <div v-if="store.gradingRun" role="status">
        <StatusBadge :tone="runStatusTone" :label="store.gradingPresentation.label" />
      </div>
      <strong v-else-if="store.gradingState || store.savedGradingState">{{ store.gradingPresentation.label }}</strong>
    </div>
    <div v-if="store.gradingRun" class="run-console">
      <div class="run-progress-board">
        <section class="run-overview" aria-label="答卷处理总览">
          <div class="run-overview__main">
            <div class="run-overview__amount">
              <div>
                <p>本轮已处理答卷<template v-if="store.gradingPresentation.active && store.gradingRun.counts.total > runProcessed">
                  · 还剩 {{ store.gradingRun.counts.total - runProcessed }} 份
                </template></p>
                <strong>{{ runProcessed }}</strong>
                <span> / {{ store.gradingRun.counts.total }} 份</span>
              </div>
              <strong v-if="store.gradingRun.counts.total" class="run-overview__percent">
                {{ percent(runProcessed, store.gradingRun.counts.total) }}%
              </strong>
            </div>
            <progress class="run-meter"
              :value="store.gradingRun.counts.total || !store.gradingPresentation.active ? runProcessed : undefined"
              :max="store.gradingRun.counts.total || 1"
              :aria-valuetext="`已处理 ${runProcessed} / ${store.gradingRun.counts.total} 份答卷`"
              aria-label="批改运行进度" />
          </div>
          <dl class="run-overview__counts">
            <div v-for="item in runCounts" :key="item.label" :data-tone="item.tone">
              <dt>{{ item.label }}</dt>
              <dd><strong>{{ item.count }}</strong> 份</dd>
            </div>
          </dl>
        </section>
        <details v-if="runPhases.length" class="run-phases">
          <summary>AI 批改流水
            <span v-if="currentPhase">{{ runPhases.find(phase => phase.id === currentPhase)?.label }}</span>
          </summary>
          <p v-if="store.gradingRun.phase_progress">识别和分批按本次执行统计，已处理包含转复核的项目</p>
          <ol class="run-phases__list" role="list">
            <li v-for="phase in runPhases" :key="phase.id" class="run-phase"
              :data-phase="phase.id" :data-tone="phase.tone"
              :aria-current="currentPhase === phase.id ? 'step' : undefined">
              <div class="run-phase__heading">
                <h4>{{ phase.label }}</h4>
                <span v-if="phase.count">{{ phase.status }}</span>
              </div>
              <template v-if="phase.count">
                <div class="run-phase__amount">
                  <div>
                    <strong>{{ phase.count.processed }}</strong>
                    <span v-if="phase.id !== 'queue'"> / {{ phase.count.total }}</span>
                    <span> {{ phase.unit }}</span>
                  </div>
                  <strong v-if="phase.id !== 'queue'">{{ percent(phase.count.processed, phase.count.total) }}%</strong>
                </div>
                <progress class="run-meter" :value="phase.count.processed" :max="phase.count.total"
                  :aria-label="`${phase.label}进度`" />
              </template>
              <p v-else class="run-phase__message">{{ phase.status }}</p>
              <p class="run-phase__hint">{{ phase.hint }}</p>
            </li>
          </ol>
        </details>
      </div>
      <div
        v-if="(store.gradingRun.incomplete_item_count ?? 0) > 0"
        class="scan-warning app-notice"
        role="alert"
        data-incomplete-warning
      >
        <strong>有 {{ store.gradingRun.incomplete_item_count }} 个小题没有 AI 评分结果。</strong>
        这些题会保留为未评分。<template v-if="store.gradingRun.allowed_actions.includes('retry_failed')">可仅重试失败项，或到复核页评分。</template>
        <template v-else>可到复核页查看并评分。</template>
      </div>
      <div class="scan-stage__actions">
        <AppButton v-if="runTerminal" variant="primary" data-action="go-review" @click="selectStage('review')">去复核</AppButton>
        <AppButton v-if="store.gradingRun.allowed_actions.includes('pause')" data-action="pause" :disabled="!!store.busyAction"
          :loading="store.busyAction === 'pause'" loading-label="正在请求暂停" @click="store.control('pause')">安全暂停（可继续）</AppButton>
        <AppButton v-if="store.gradingRun.allowed_actions.includes('resume')" data-action="resume" :disabled="!!store.busyAction"
          :loading="store.busyAction === 'resume'" loading-label="正在请求继续" @click="store.control('resume')">继续本次运行</AppButton>
        <AppButton v-if="store.gradingRun.allowed_actions.includes('retry_failed')" data-action="retry-failed" :disabled="!!store.busyAction"
          :loading="store.busyAction === 'retry-failed'" loading-label="正在提交重试" @click="store.control('retry-failed')">仅重试失败项</AppButton>
        <AppButton v-if="store.gradingRun.allowed_actions.includes('supplement_new_matches')" data-action="supplement" variant="secondary"
          :disabled="!store.canSupplement" :loading="store.busyAction === 'supplement'" loading-label="正在提交补批" @click="store.supplement">补批后来匹配的答卷</AppButton>
        <AppButton v-if="store.gradingRun.allowed_actions.includes('cancel')" data-action="cancel" variant="danger"
          :disabled="!!store.busyAction" :loading="store.busyAction === 'cancel'" loading-label="正在请求取消" @click="cancelRun">取消本次运行（不可继续）</AppButton>
      </div>
      <p
        v-if="store.gradingRun.allowed_actions.includes('pause') || store.gradingRun.allowed_actions.includes('cancel')"
        class="run-control-help"
      >安全暂停后可继续。取消后未完成的答卷需重新发起。已保存的成绩都会保留。</p>
      <section v-if="runTerminal" class="pipeline-followup" aria-label="后续整理" data-pipeline-followup>
        <div v-if="pipelineActive || pipelineStatus?.complete" class="pipeline-followup__row">
          <p>{{ pipelineActive ? '正在整理错因和个人报告…' : '错因和个人报告已整理完成' }}</p>
          <AppButton variant="secondary" data-action="open-results-pipeline" @click="openResults">去成绩中心查看</AppButton>
        </div>
        <template v-else>
          <TCheckbox class="pipeline-auto__toggle" data-pipeline-auto-toggle :checked="pipelineStatus?.auto_generate ?? false" :disabled="pipelineToggleDisabled" @change="checked => onAutoGenerateChange(checked)">
            复核完成后自动整理错因和个人报告
          </TCheckbox>
          <p v-if="pipelineFollowupLine">{{ pipelineFollowupLine }}</p>
          <p v-if="pipelineStatus && !pipelineStatus.configured">未配置通用模型，自动整理不会发起。</p>
        </template>
        <FeedbackBanner v-if="pipelineWarning" tone="warning" :description="pipelineWarning"
          action-label="重新读取" @action="retryPipeline" />
        <p v-else-if="pipelineStatusLoading || pipelineSaving" role="status" class="pipeline-auto__note">
          {{ pipelineSaving ? '正在保存自动整理设置…' : '正在读取自动整理设置…' }}
        </p>
      </section>
    </div>
    <StatePanel v-else-if="gradingStarting" data-grading-starting kind="loading"
      :title="store.activeJobId !== null ? '启动请求已接收' : '正在启动批改'"
      description="正在建立本次批改进度，请勿重复提交。" />
    <div v-else-if="store.savedGradingState && runTerminal" class="scan-start-summary">
      <strong>本轮已批改 {{ store.preflight?.summary.ready_to_grade }} 份</strong>
      <AppButton variant="primary" data-action="go-review" @click="selectStage('review')">去复核</AppButton>
      <AppButton variant="secondary" data-open-grading-results @click="openResults">查看成绩</AppButton>
    </div>
    <StatePanel v-else-if="store.gradingState && !gradingCanRestart" data-grading-completed-without-run kind="empty" :title="store.gradingPresentation.label" description="本次未生成完整的运行记录，请查看已保存的成绩。">
      <template #actions><AppButton variant="primary" data-open-grading-results @click="openResults">查看成绩</AppButton></template>
    </StatePanel>
    <div v-else class="scan-grade-start">
      <section class="scan-grade-start__intro" aria-label="批改范围与方式">
        <h3>选择批改方式</h3>
        <div v-if="store.preflight" class="scan-start-summary">
          <strong>本轮可批改 {{ store.preflight.summary.ready_to_grade ?? 0 }} 份</strong>
          <span v-if="pendingCount">待处理异常 {{ pendingCount }} 份</span>
          <span v-if="invalidCount">已标无效 {{ invalidCount }} 份</span>
          <span v-if="missingBackCount">缺反面或孤页 {{ missingBackCount }} 份</span>
          <span v-if="store.preflight.summary.absent_candidates">缺考候选 {{ store.preflight.summary.absent_candidates }} 人</span>
          <AppButton v-if="pendingCount || !store.matchReady" variant="ghost" size="small" @click="selectStage('prepare')">返回预检核对</AppButton>
        </div>
        <div class="grading-modes" role="group" aria-label="选择批改方式">
          <button v-for="option in gradingModes" :key="option.mode" type="button"
            :data-grading-mode="option.mode" :data-selected="store.selectedMode === option.mode"
            :aria-controls="store.selectedMode ? 'grading-plan' : undefined"
            :aria-pressed="store.selectedMode === option.mode" :disabled="!canPreviewPlan"
            @click="chooseMode(option.mode)">
            <strong>{{ option.label }}</strong>
            <em>{{ option.note }}</em>
          </button>
        </div>
        <div v-if="store.gradingPlan && store.planState === 'ready'" class="grading-plan__metrics">
          <div>
            <span>可处理答卷</span>
            <strong>{{ formatPlanNumber(store.gradingPlan.counts, ['eligible_papers', 'ready_to_grade', 'matched_papers']) }} 份</strong>
          </div>
          <div>
            <span>教师已锁分</span>
            <strong>{{ formatPlanNumber(store.gradingPlan.counts, ['teacher_locked_items', 'teacher_final_items']) }} 项 · 保留最终分</strong>
          </div>
          <div>
            <span>{{ store.selectedMode === 'manual' ? '待人工评分' : '本轮 AI 评分' }}</span>
            <strong>{{ formatPlanNumber(store.gradingPlan.counts,
              store.selectedMode === 'manual'
                ? ['manual_target_items', 'pending_items', 'total_score_items']
                : ['ai_target_items', 'pending_items', 'total_score_items']) }} 项</strong>
          </div>
        </div>
      </section>
      <div v-if="!store.selectedMode" class="grading-plan grading-plan--empty">
        <h3>执行前确认</h3>
        <p>选择批改方式后，在这里核对本轮预计请求和报告设置。预览不会调用 AI。</p>
      </div>
      <section v-else id="grading-plan" class="grading-plan"
        :data-status="store.gradingPlan?.status === 'ready' && !canConfirmPlan ? 'waiting' : store.gradingPlan?.status ?? store.planState"
        aria-labelledby="grading-plan-title" aria-live="polite">
        <header class="grading-plan__header">
          <div>
            <span>执行前确认</span>
            <h3 id="grading-plan-title">{{ selectedModeOption?.label }}计划</h3>
          </div>
          <strong v-if="store.planState === 'loading'">正在计算</strong>
          <strong v-else-if="canConfirmPlan">可以执行</strong>
          <strong v-else-if="store.gradingPlan?.status === 'ready'">
            {{ gradingStarting ? '正在启动' : pipelineSaving ? '正在保存' : pendingCount && !confirmPending ? '待确认跳过异常卷' : '等待确认' }}
          </strong>
          <strong v-else-if="store.gradingPlan?.status === 'blocked'">暂不可执行</strong>
          <strong v-else-if="store.planState === 'error'">读取失败</strong>
          <strong v-else>需要重新预览</strong>
        </header>

        <p v-if="store.planState === 'loading'" class="grading-plan__state" role="status">
          正在核对可处理答卷、教师已完成项目和预计 AI 请求…
        </p>
        <div v-else-if="store.planState === 'error'" class="grading-plan__state grading-plan__state--error app-notice">
          <p>{{ store.planErrorMessage || '计划没有读取成功，请重新预览。' }}</p>
          <AppButton variant="secondary" :disabled="!canPreviewPlan" @click="retryPlan">重新预览</AppButton>
        </div>
        <div v-else-if="store.planState === 'idle'" class="grading-plan__state">
          <AppButton variant="secondary" :disabled="!canPreviewPlan" @click="retryPlan">重新预览</AppButton>
        </div>

        <template v-else-if="store.gradingPlan">
          <div class="grading-plan__requests">
            <strong>本轮批改预计 AI 请求</strong>
            <b>{{ requestTotal === null ? '—' : requestTotal.toLocaleString('zh-CN') + ' 次' }}</b>
          </div>
          <p v-if="store.selectedMode === 'manual'" class="grading-plan__batching">
            按题查看全班答题区域，教师保存的分数作为最终结果。
          </p>
          <p v-else class="grading-plan__batching">
            客观题整区 {{ formatPlanNumber(store.gradingPlan.requests, ['objective_sheet', 'objective_requests']) }} 次 ·
            解答题 {{ formatPlanNumber(store.gradingPlan.requests, ['subjective_batches', 'subjective_requests']) }} 次
            （每位考生每道解答题一次，整页答卷。本批使用{{ store.imageSourceLabel }}）。<span data-teacher-score-priority-note>AI 批改已锁分的题目用于对照，教师最终分继续有效。</span>
          </p>

          <div class="grading-plan__batching pipeline-auto" data-pipeline-auto-plan>
            <TCheckbox class="pipeline-auto__toggle" data-pipeline-auto-toggle :checked="pipelineStatus?.auto_generate ?? false" :disabled="pipelineToggleDisabled" @change="checked => onAutoGenerateChange(checked)">
              复核完成后自动整理错因和个人报告
            </TCheckbox>
            <p class="pipeline-auto__note">
              个人报告与跨场卡点合计每名学生最多 1 次请求<template v-if="pipelineEligibleCount !== null">（本场最多 {{ pipelineEligibleCount }} 次）</template>，相同证据复用。单题讲评每道失分题另需约 1 次。未配置通用模型时不会发起。
            </p>
            <FeedbackBanner v-if="pipelineWarning" tone="warning" :description="pipelineWarning"
              action-label="重新读取" @action="retryPipeline" />
            <p v-else-if="pipelineStatusLoading" role="status" class="pipeline-auto__note">正在读取自动整理设置…</p>
          </div>

          <ul v-if="store.gradingPlan.warnings.length" class="grading-plan__issues grading-plan__issues--warning app-notice">
            <li v-for="issue in store.gradingPlan.warnings" :key="`warning:${issue.code}:${issue.message}`">
              {{ issueText(issue.message, issue.count) }}
            </li>
          </ul>
          <ul v-if="store.gradingPlan.blockers.length" class="grading-plan__issues grading-plan__issues--blocked app-notice">
            <li v-for="issue in store.gradingPlan.blockers" :key="`blocker:${issue.code}:${issue.message}`">
              {{ issueText(issue.message, issue.count) }}
            </li>
          </ul>

          <TCheckbox v-if="pendingCount && store.matchReady" class="scan-confirm" v-model="confirmPending" data-confirm-pending>
            确认本轮跳过 {{ pendingCount }} 份异常答卷，之后可继续匹配和补批。
          </TCheckbox>
          <div class="grading-plan__confirm">
            <p v-if="store.gradingPlan.status === 'blocked'">请先处理上方问题，再重新预览计划。</p>
            <p v-else-if="pipelineSaving">正在保存自动整理设置…</p>
            <p v-else-if="pendingCount && !confirmPending">请先确认跳过异常答卷，或返回预检核对。</p>
            <p v-else-if="store.selectedMode === 'manual'">人工批改不调用 AI。复核后的自动整理按上方设置执行。</p>
            <p v-else>确认后开始批改<template v-if="requestTotal !== null">，预计调用 AI {{ requestTotal.toLocaleString('zh-CN') }} 次</template>。</p>
            <AppButton v-if="store.gradingPlan.status === 'blocked'" :disabled="!canPreviewPlan" @click="retryPlan">重新预览</AppButton>
            <AppButton
              v-else
              variant="primary"
              data-confirm-grading-plan
              :disabled="!canConfirmPlan"
              ripple
              @click="confirmPlan"
            >
              {{ confirmPlanLabel }}
            </AppButton>
          </div>
        </template>
      </section>
    </div>
  </section>
</template>
