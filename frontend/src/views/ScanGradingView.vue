<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter } from 'vue-router'

import { TERMINAL_JOB_STATUSES } from '../api/jobs'
import { fetchReviewQuestions, type ReviewQuestionSummary } from '../api/review'
import { fetchScoreImportState } from '../api/score-import'
import AppButton from '../components/design-system/AppButton.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import StepProgress, { type StepProgressStep } from '../components/design-system/StepProgress.vue'
import ScanGradeStage from '../components/scan-grading/ScanGradeStage.vue'
import ScanPreflightStage from '../components/scan-grading/ScanPreflightStage.vue'
import ScanReviewStage from '../components/scan-grading/ScanReviewStage.vue'
import ScanViewerDialog from '../components/scan-grading/ScanViewerDialog.vue'
import {
  SCAN_STAGE_ORDER,
  summarizeIntervention,
  type InterventionState,
  type ReviewOverviewPosition,
  type ScanStageId,
} from '../components/scan-grading/scan-stage'
import { useScanPreflight } from '../components/scan-grading/useScanPreflight'
import { useConfirm } from '../composables/useConfirm'
import { useResultsCenterStore } from '../stores/results-center'
import { useScanGradingStore } from '../stores/scan-grading'
import { useSessionStore } from '../stores/session'
import '../styles/scan-grading.css'

const route = useRoute()
const router = useRouter()
const store = useScanGradingStore()
const resultsStore = useResultsCenterStore()
const sessionStore = useSessionStore()
const sessionId = computed(() => Number(route.params.sessionId))
const examName = computed(() => sessionStore.sessions.find(session => session.id === sessionId.value)?.name ?? '')
const gradingSubmissionPending = ref(false)
const isImportSession = ref(false)
const interventionQuestions = ref<ReviewQuestionSummary[]>([])
const interventionState = ref<InterventionState>('idle')
const summaryStale = ref(false)
const main = ref<HTMLElement>()
const stageScroll = new Map<ScanStageId, number>()
const reviewReturnPosition = ref<ReviewOverviewPosition | null>(null)
let routeRequest = 0
let summaryRequest = 0
let restoringSession: number | null = null
onBeforeUnmount(() => {
  routeRequest += 1
  summaryRequest += 1
})
// 答卷核对与原卷查看器的状态；组件卸载（切换阶段）时保留，换场次时由它自己重置。
const preflight = useScanPreflight(sessionId)
const { confirm } = useConfirm()
const localMatches = computed(() => store.sessionId === sessionId.value ? preflight.selectedMatches.value.length : 0)
const uploading = computed(() => store.sessionId === sessionId.value && store.busyAction === 'upload')
function leaveWithPicks(): boolean | Promise<boolean> {
  const messages = []
  if (uploading.value) messages.push('答卷正在上传。离开后可能有文件未加入，请返回核对文件列表。')
  if (preflight.savingDecisionCount.value) messages.push('归属正在保存，结果尚未确认。请返回核对后再决定是否重试。')
  else if (localMatches.value) messages.push(`还有 ${localMatches.value} 份答卷的学生选择未保存。离开后会丢失这些选择。`)
  if (!messages.length) return true
  return confirm({
    title: '离开答卷核对？',
    message: messages.join(''),
    confirmLabel: '离开',
    cancelLabel: '留在本页',
    danger: true,
  })
}
onBeforeRouteLeave(leaveWithPicks)
onBeforeRouteUpdate((to) => Number(to.params.sessionId) === sessionId.value || leaveWithPicks())
function warnBeforeClose(event: BeforeUnloadEvent): void {
  if (!uploading.value && !localMatches.value && !preflight.savingDecisionCount.value) return
  event.preventDefault()
  event.returnValue = true
}
onBeforeUnmount(() => window.removeEventListener('beforeunload', warnBeforeClose))
const gradingStarting = computed(() => !store.gradingRun && (
  gradingSubmissionPending.value
  || store.busyAction === 'grading'
  || store.activeJobId !== null
))
const activeStage = ref<ScanStageId>('prepare')
watch(activeStage, async (stage, previous) => {
  const workspace = main.value?.closest<HTMLElement>('.main-workspace')
  if (!workspace || restoringSession !== null) return
  stageScroll.set(previous, workspace.scrollTop)
  const moveFocus = main.value?.contains(document.activeElement)
  await nextTick()
  if (stage !== activeStage.value || !workspace.isConnected) return
  workspace.scrollTop = stageScroll.get(stage) ?? 0
  if (moveFocus && document.activeElement === document.body) {
    workspace.querySelector<HTMLElement>('.scan-stage-rail [aria-current="step"]')?.focus({ preventScroll: true })
  }
})
const stageTransition = ref<'fx-stage-forward' | 'fx-stage-back'>('fx-stage-forward')
const interventionSummary = computed(() => summarizeIntervention(interventionQuestions.value))
// defaultStage 只按真实进度计算；activeStage 跟随它，也允许用户手动切换面板。
const defaultStage = computed<ScanStageId>(() => {
  if (store.replacementBatch || store.replacementRecovery || preflight.preflightActive.value || preflight.inputChanged.value) return 'prepare'
  if (store.gradingPresentation.finished
    && (store.gradingRun || !['failed', 'cancelled'].includes(store.gradingState))) return 'review'
  if (store.gradingState || gradingStarting.value) return 'grade'
  if (store.matchReady && !preflight.pendingCount.value) return 'grade'
  return 'prepare'
})
watch(defaultStage, (next, previous) => {
  // 核对完最后一份异常时留在预检页，由教师点“下一步”进入批改。
  if (previous === 'prepare' && next === 'grade' && activeStage.value === 'prepare'
    && !store.gradingRun && !gradingStarting.value) return
  stageTransition.value = SCAN_STAGE_ORDER.indexOf(next) >= SCAN_STAGE_ORDER.indexOf(activeStage.value)
    ? 'fx-stage-forward' : 'fx-stage-back'
  activeStage.value = next
}, { immediate: true })
const interventionPending = computed(() => (
  interventionSummary.value.ungraded + interventionSummary.value.failed + interventionSummary.value.review
))
const stageSteps = computed<StepProgressStep[]>(() => {
  const uploadState = store.uploadBatch?.state
  const preparing = (uploadState === 'draft' && (store.uploadBatch?.file_count ?? 0) > 0)
    || Boolean(store.replacementBatch || store.replacementRecovery) || preflight.preflightActive.value
  const prepareStatus = store.matchReady && !preflight.pendingCount.value ? 'done'
    : preparing || Boolean(store.preflight)
      ? 'in_progress' : 'todo'
  const gradeStatus = store.gradingPresentation.finished ? 'done'
    : store.gradingState || store.savedGradingState || gradingStarting.value ? 'in_progress' : 'todo'
  const reviewStatus = interventionState.value !== 'ready' ? 'todo'
    : interventionPending.value > 0 ? 'in_progress'
      : interventionSummary.value.total > 0 ? 'done' : 'todo'
  return [
    {
      id: 'prepare', label: '答卷与预检',
      status: prepareStatus,
      available: Boolean(store.workspace),
      hint: preflight.preflightActive.value ? '预检进行中' : prepareStatus === 'done' ? '已核对'
        : prepareStatus === 'in_progress' ? '需核对' : '待上传',
    },
    {
      id: 'grade', label: '批改',
      status: gradeStatus,
      available: !store.replacementBatch && !store.replacementRecovery
        && Boolean(store.matchReady || store.gradingState || gradingStarting.value),
      hint: gradingStarting.value ? '正在启动批改' : store.gradingPresentation.label,
    },
    {
      id: 'review', label: '复核',
      status: reviewStatus,
      available: !store.replacementBatch && !store.replacementRecovery
        && Boolean(store.matchReady || (store.preflight && store.gradingPresentation.finished)),
      hint: interventionState.value === 'error' ? '复核摘要读取失败，可重试'
        : reviewStatus === 'in_progress' ? `待处理 ${interventionPending.value} 项`
        : reviewStatus === 'done' ? '已处理完' : '待建立',
    },
  ]
})
function selectStage(id: string): void {
  const next = id as ScanStageId
  if (!SCAN_STAGE_ORDER.includes(next)) return
  if (!stageSteps.value.find((step) => step.id === next)?.available) return
  stageTransition.value = SCAN_STAGE_ORDER.indexOf(next) >= SCAN_STAGE_ORDER.indexOf(activeStage.value)
    ? 'fx-stage-forward' : 'fx-stage-back'
  activeStage.value = next
}

async function loadInterventionSummary(id: number): Promise<void> {
  if (restoringSession === id || isImportSession.value) return
  const request = ++summaryRequest
  // 助手提交没有应用内任务通知，重进页面或预检变化时同步核对本场进度。
  if (store.matchReady && !store.gradingState) {
    void sessionStore.refreshGradingState(id).catch(() => {})
  }
  summaryStale.value = false
  if (interventionState.value !== 'ready') interventionState.value = 'loading'
  try {
    const questions = await fetchReviewQuestions(id, { scope: 'all' })
    if (request !== summaryRequest || sessionId.value !== id) return
    interventionQuestions.value = questions
    interventionState.value = 'ready'
    store.rememberInterventionSummary(id, questions)
  } catch {
    if (request !== summaryRequest || sessionId.value !== id) return
    if (interventionState.value === 'ready') summaryStale.value = true
    else interventionState.value = 'error'
  }
}

async function loadRoute(): Promise<void> {
  const id = sessionId.value
  const request = ++routeRequest
  summaryRequest += 1
  restoringSession = null
  reviewReturnPosition.value = null
  summaryStale.value = false
  stageScroll.clear()
  interventionQuestions.value = []
  interventionState.value = 'idle'
  if (!Number.isSafeInteger(id) || id <= 0) return
  restoringSession = id
  isImportSession.value = false
  let kind: string | undefined = sessionStore.sessions.find(session => session.id === id)?.kind
  try {
    kind ??= (await fetchScoreImportState(id)).kind
  } catch { /* kind probe failed: keep the normal scan flow */ }
  if (request !== routeRequest) return
  isImportSession.value = kind === 'zhixue_import'
  if (isImportSession.value) {
    restoringSession = null
    return
  }
  const cached = store.cachedInterventionSummary(id)
  interventionQuestions.value = cached ?? []
  interventionState.value = cached ? 'ready' : 'idle'
  await store.load(id)
  if (request !== routeRequest) return
  restoringSession = null
  if (store.sessionId !== id || !store.workspace) return
  activeStage.value = defaultStage.value
  const { scanReviewSession, scanReviewScrollTop: savedTop, scanReviewQuestion, scanReviewSpotCheck,
    scanReviewFilter, scanReviewComparing } = router.options.history.state
  const scanReviewScrollTop = scanReviewSession === id ? savedTop : null
  // 仅在进入时定位工作台点选的步骤，后续仍按教师切换和批改进度显示。
  if (typeof route.query.stage === 'string') {
    selectStage(route.query.stage)
    void router.replace({ query: { ...route.query, stage: undefined }, hash: route.hash })
  } else if (typeof scanReviewScrollTop === 'number') {
    selectStage('review')
  }
  const summaryLoad = loadInterventionSummary(id)
  if (typeof scanReviewScrollTop !== 'number' || activeStage.value !== 'review') return
  // 处理完最后一项后入口会消失，等摘要刷新后再恢复焦点。
  await summaryLoad
  if (request !== routeRequest || activeStage.value !== 'review') return
  reviewReturnPosition.value = {
    scrollTop: scanReviewScrollTop,
    questionId: typeof scanReviewQuestion === 'string' ? scanReviewQuestion : null,
    spotCheck: scanReviewSpotCheck === true,
    filter: scanReviewFilter === 'pending' || scanReviewFilter === 'spot' ? scanReviewFilter : 'all',
    comparing: scanReviewComparing === true,
  }
}

onMounted(() => {
  window.addEventListener('beforeunload', warnBeforeClose)
  void loadRoute()
})
watch(sessionId, () => {
  gradingSubmissionPending.value = false
  void loadRoute()
})
watch(() => store.gradingRun, (run) => {
  if (run) gradingSubmissionPending.value = false
})
watch(() => store.workspace?.grading_job?.status ?? null, (status) => {
  if (status && TERMINAL_JOB_STATUSES.has(status) && !store.gradingRun) {
    gradingSubmissionPending.value = false
    if (sessionId.value > 0) void loadInterventionSummary(sessionId.value)
  }
})
watch(
  () => `${store.gradingState}:${store.preflight?.revision ?? -1}`,
  (marker, previous) => {
    if (
      marker !== previous
      && store.preflight
      && sessionId.value > 0
      && (
        previous === undefined
        || store.gradingPresentation.finished
        || marker.split(':').slice(-1)[0] !== previous.split(':').slice(-1)[0]
      )
    ) {
      void loadInterventionSummary(sessionId.value)
    }
  },
)
// 复核面板显示且摘要就绪时读取成绩；摘要重载（批改完成等）会再次触发。
watch(
  () => activeStage.value === 'review' && store.sessionId === sessionId.value
    && interventionState.value === 'ready'
    && interventionSummary.value.total > 0 ? sessionId.value : null,
  (id) => {
    if (id && id > 0) {
      void resultsStore.ensure(id)
      void resultsStore.verifyScores(id)
    }
  },
)
</script>

<template>
  <article class="scan-grading">
    <PageHeader title="考试批改">
      <template v-if="!isImportSession && store.sessionId === sessionId && store.workspace" #meta>
        <span v-if="examName" class="page-header__text" :title="examName">{{ examName }}</span>
        <span v-if="activeStage !== 'prepare'">答卷图像：{{ store.imageSourceLabel }}</span>
      </template>
      <template #actions>
        <StepProgress
          v-if="!isImportSession && store.sessionId === sessionId"
          class="scan-stage-rail"
          aria-label="考试批改阶段"
          :steps="stageSteps"
          :current="activeStage"
          @select="selectStage"
        />
      </template>
      <template v-if="!isImportSession && store.sessionId === sessionId && store.workspace" #feedback>
        <FeedbackBanner v-if="store.errorMessage || store.preflightRefreshFailed" role="alert" tone="error"
          :description="store.errorMessage || '预检结果读取失败，请刷新预检结果。'"
          :action-label="!store.busyAction && !store.replacementBatch && !store.replacementRecovery ? '刷新工作区' : undefined"
          @action="store.refreshPreflight" />
        <FeedbackBanner v-if="activeStage !== 'prepare' && localMatches" tone="warning"
          :description="`还有 ${localMatches} 份答卷的学生选择未保存，批改只使用已保存的归属。`" action-label="返回核对" @action="selectStage('prepare')" />
        <FeedbackBanner v-if="summaryStale && activeStage === 'review'" tone="warning" description="复核摘要更新失败，仍显示上一次的结果。"
          action-label="重新读取" @action="loadInterventionSummary(sessionId)" />
      </template>
    </PageHeader>

    <div class="scan-grading__body">
      <main ref="main" class="scan-grading__main">
    <StatePanel
      v-if="isImportSession"
      kind="empty"
      title="这是智学网成绩导入考试"
      description="这场考试通过上传智学网成绩表录入成绩，没有答卷扫描和批改步骤。"
    >
      <template #actions>
        <AppButton as-child><RouterLink :to="`/sessions/${sessionId}/import`">去导入成绩</RouterLink></AppButton>
      </template>
    </StatePanel>
    <StatePanel v-else-if="store.sessionId === sessionId && store.loadState === 'error' && !store.workspace"
      kind="error" title="批改工作区读取失败" :description="store.errorMessage" retry-label="重新加载" @retry="loadRoute" />
    <StatePanel v-else-if="store.sessionId !== sessionId || !store.workspace" kind="loading" title="正在读取批改工作区" />
    <template v-else>
    <Transition :name="stageTransition">
      <ScanPreflightStage
        v-if="activeStage === 'prepare'" key="prepare"
        :recon="preflight"
        @select-stage="selectStage"
      />
      <ScanGradeStage
        v-else-if="activeStage === 'grade'" key="grade"
        :session-id="sessionId"
        :grading-starting="gradingStarting"
        @select-stage="selectStage"
        @submission-pending="gradingSubmissionPending = true"
        @submission-failed="gradingSubmissionPending = false"
      />
      <ScanReviewStage
        v-else key="review"
        :session-id="sessionId"
        :questions="interventionQuestions"
        :state="interventionState"
        :summary="interventionSummary"
        :return-position="reviewReturnPosition"
        @retry="loadInterventionSummary(sessionId)"
        @position-restored="reviewReturnPosition = null"
        @select-stage="selectStage"
      />
    </Transition>
    </template>
      </main>
    </div>

    <ScanViewerDialog :recon="preflight" />
  </article>
</template>
