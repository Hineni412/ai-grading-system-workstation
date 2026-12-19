<script lang="ts">
// 只保留本次页面跳转的位置，不保存考试资料或在其他学期复用。
type ExamDetails = 'steps' | 'tools' | null
interface WorkbenchVisit {
  sessionId: number | null; volumeId: string | null; expanded: ExamDetails; showWaiting: boolean
  scrollTop: number; buttonId: string; step?: string
  banner?: BannerPosition; evidence: EvidencePosition; chosen: string[] | null
  previousSelection?: number | null
  viewedSession?: number
}
let lastVisit: WorkbenchVisit | undefined
</script>

<script setup lang="ts">
import { computed, defineAsyncComponent, inject, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'
import { FileInput, Plus } from '@lucide/vue'
import type { RecentSessionSummary } from '../api/workbench'
import PageHeader from '../components/design-system/PageHeader.vue'
import AppButton from '../components/design-system/AppButton.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import WorkbenchTodoList from '../components/workbench/WorkbenchTodoList.vue'
import WorkbenchCurrentExam from '../components/workbench/WorkbenchCurrentExam.vue'
import WorkbenchBanner from '../components/workbench/WorkbenchBanner.vue'
import { useWorkbenchReport } from '../components/workbench/useWorkbenchReport'
import { initialWorkbenchKey } from '../components/workbench/initial-workbench'
import { causeKey, type BannerPosition, type EvidencePosition, type Cause } from '../components/workbench/workbench-report'
import WorkbenchRecentExams from '../components/workbench/WorkbenchRecentExams.vue'
import { activeJobs, buildTodoRows, buildExamSteps, overviewReadIssue, setupPath, workbenchGreeting, type TodoReadIssue } from '../components/workbench/workbench-home'
import { taskSessionId } from '../components/shell/task-center-format'
import { TERMINAL_JOB_STATUSES } from '../api/jobs'
import { fetchRegionReadiness, type RegionReadiness } from '../api/template-regions'
import { getSessionQuestionBankAnalysisStatus, type SessionQuestionBankAnalysisStatus } from '../api/session-question-bank-sync'
import { listTrainingPapers } from '../api/training-paper-list'
import type { TrainingPaperListResponse } from '../api/training'
import { examPickerKey, useSessionSwitch } from '../composables/useSessionSwitch'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useConfigWorkspaceStore } from '../stores/config-workspace'
import { useSessionStore } from '../stores/session'
import { useWorkbenchStore } from '../stores/workbench'
import { useResultsCenterStore } from '../stores/results-center'
import { useJobStore } from '../stores/jobs'
import { prepareDestination } from '../router/warmup'
import '../styles/workbench.css'

const WorkbenchFollowUp = defineAsyncComponent(() => import('../components/workbench/WorkbenchFollowUp.vue'))
const WorkbenchCauses = defineAsyncComponent(() => import('../components/workbench/WorkbenchCauses.vue'))
const router = useRouter()
const sessionStore = useSessionStore()
const curriculumScope = useCurriculumScopeStore()
const workbenchStore = useWorkbenchStore()
const jobStore = useJobStore()
const { switchSession, startNewSession } = useSessionSwitch()
const returning = lastVisit
lastVisit = undefined
// 最近考试的“看成绩”临时打开另一场，点考试名称才切换首页。保留之后主动更换的考试和未保存的配置。
if (returning?.viewedSession && returning.viewedSession === sessionStore.selectedSessionId
  && returning.volumeId === curriculumScope.selectedVolumeId && returning.sessionId !== null
  && sessionStore.sessions.some(s => s.id === returning.sessionId)
  && useConfigWorkspaceStore().selectSession(returning.sessionId)) {
  sessionStore.selectSession(returning.sessionId)
}
const examPicker = inject(examPickerKey, ref(false))
const jobs = computed(() => activeJobs(Object.values(jobStore.jobs)))
const initial = inject(initialWorkbenchKey, undefined)?.()
const reads = initial && initial.id === sessionStore.selectedSessionId && initial.volume === curriculumScope.selectedVolumeId
  ? initial.reads : undefined
// 首屏接口已携带同一份逐题成绩，沿用成绩中心对后续改分和任务完成的失效处理。
const scoresStore = useResultsCenterStore()
const initialScores = reads?.results
if (initialScores && !jobs.value.length) {
  void scoresStore.load(initialScores.session_id, async () => initialScores)
}
const restored = sessionStore.loadState === 'ready' && !jobs.value.length
  ? workbenchStore.recentCompleted(sessionStore.currentSession, curriculumScope.selectedVolumeId) : undefined
const ready = restored ?? reads
const readiness = shallowRef<RegionReadiness | null>(ready?.readiness ?? null)
const analysis = shallowRef<SessionQuestionBankAnalysisStatus | null>(ready?.analysis ?? null)
const training = shallowRef<TrainingPaperListResponse | null>(ready?.training ?? null)
const trainingState = ref(training.value ? 'ready' : 'loading')
const readinessState = ref(ready ? 'ready' : 'idle')
const analysisState = ref(ready ? 'ready' : 'idle')
const recentSnapshot = shallowRef<RecentSessionSummary[]>(
  !jobs.value.length ? workbenchStore.takeRecent(sessionStore.selectedSessionId, curriculumScope.selectedVolumeId) : [],
)
const recent = computed(() => workbenchStore.overview?.recent_sessions ?? recentSnapshot.value)
const recentState = computed(() => workbenchStore.overviewState === 'error' && recent.value.length
  ? 'stale-error' : workbenchStore.overviewState)
const previousSelection = ref<number | null>()
const selectionError = ref('')
const page = ref<HTMLElement>()
const expanded = ref<ExamDetails>(null)
const showWaiting = ref(false)
let readinessController: AbortController | null = null
let analysisController: AbortController | null = null
let trainingController: AbortController | null = null

const greeting = workbenchGreeting()
const inputs = computed(() => ({ sessionId: sessionStore.selectedSessionId, overview: workbenchStore.overview,
  readiness: readiness.value, analysis: analysis.value, jobs: jobs.value, training: training.value }))
const todo = computed(() => buildTodoRows(inputs.value))
const need = computed(() => todo.value.need)
const waiting = computed(() => todo.value.waiting ?? [])
const overflow = computed(() => todo.value.overflow ?? 0)
const suggestions = computed(() => todo.value.suggestions)
const reports = computed(() => todo.value.reports)
const isLatest = computed(() => sessionStore.selectedSessionId !== null
  && workbenchStore.overview?.recent_sessions[0]?.session.id === sessionStore.selectedSessionId)
const cardSuggestions = computed(() => (isLatest.value ? suggestions.value : []))
const currentAction = computed(() => need.value.find(row => ['setup', 'upload', 'import'].includes(row.id)))
const steps = computed(() => buildExamSteps(inputs.value))
const currentStep = computed(() => steps.value.find(step => step.status !== 'done')?.id ?? 'results')
const fresh = computed(() => workbenchStore.overviewState === 'ready' && sessionStore.loadState === 'ready'
  && workbenchStore.overview?.current_session?.id === sessionStore.selectedSessionId)
const { finished, previous, busy, currentReport, currentCauses, causes, follow, pending, pendingIssue,
  loading: reportLoading, issue: reportIssue } = useWorkbenchReport(inputs, fresh, restored, reads)
const hero = computed(() => fresh.value && workbenchStore.overview?.current_session ? workbenchStore.overview : null)
const bannerSession = computed(() => hero.value?.current_session
  ?? (workbenchStore.overviewState === 'loading' ? sessionStore.currentSession : null))
const mainTask = computed(() => hero.value && !finished.value
  ? need.value.find(row => row.group === 'exam' && row.id !== 'bank' && !(busy.value && row.id === 'review')) : undefined)
const remaining = computed(() => need.value.filter(row => row !== mainTask.value))
const banner = ref<InstanceType<typeof WorkbenchBanner>>()
const causePanel = ref<InstanceType<typeof WorkbenchCauses>>()
const followPanel = ref<InstanceType<typeof WorkbenchFollowUp>>()
const bannerPosition = ref<BannerPosition>()
const evidence = ref<EvidencePosition>({})
const chosenKeys = ref<string[] | null>(null)
const chosen = computed({
  get(): Cause[] {
    const data = currentCauses.value
    if (!data) return []
    if (!chosenKeys.value) return data.picks
    const available = [...data.suggested, ...(data.small ? [data.small] : [])]
    return chosenKeys.value.flatMap(key => available.filter(c => causeKey(c) === key))
  },
  set(items: Cause[]) { chosenKeys.value = items.map(causeKey) },
})
const lessonTarget = ref<HTMLElement>()
const showFollow = computed(() => previous.value && causes.value?.follow)
watch([() => sessionStore.selectedSessionId, () => curriculumScope.selectedVolumeId], () => {
  chosenKeys.value = null
  evidence.value = {}
  bannerPosition.value = undefined
})
function openLesson() {
  const questions = [...new Set(chosen.value.flatMap(c => c.questions))]
  void router.push({ path: '/results', query: {
    tab: 'lesson', session: sessionStore.selectedSessionId, question: questions[0], priority: questions,
  } })
}
const failures = computed(() => {
  const issues: TodoReadIssue[] = []
  const overviewIssue = overviewReadIssue(workbenchStore.overviewState, '考试待办')
  if (overviewIssue && sessionStore.selectedSessionId !== null) issues.push({
    source: 'overview', message: overviewIssue, stale: workbenchStore.overviewState === 'stale-error',
  })
  if (readinessState.value === 'error') issues.push({ source: 'readiness', message: '考试配置状态暂时无法读取' })
  if (analysisState.value === 'error') issues.push({ source: 'analysis', message: '题库资料状态暂时无法读取' })
  if (trainingState.value === 'error') issues.push({ source: 'training', message: '训练卷状态暂时无法读取' })
  return issues
})
const todoLoading = computed(() => workbenchStore.overviewState === 'loading'
  || trainingState.value === 'loading' || readinessState.value === 'loading' || analysisState.value === 'loading')
const emptyExamScope = computed(() => sessionStore.loadState === 'ready' && sessionStore.selectedSessionId === null
  && workbenchStore.overviewState === 'empty' && workbenchStore.overview?.recent_sessions.length === 0)
// 已有本场进度时，单独读取训练卷不应插入空待办卡，再把当前考试推回原位。
const showAgenda = computed(() => (!hero.value && todoLoading.value) || failures.value.length > 0
  || jobs.value.length > 0 || remaining.value.length > 0 || waiting.value.length > 0)

async function loadTraining() {
  trainingController?.abort()
  const controller = new AbortController()
  trainingController = controller
  trainingState.value = 'loading'
  training.value = null
  try {
    const result = await listTrainingPapers(0, controller.signal)
    if (controller.signal.aborted) return
    training.value = result; trainingState.value = 'ready'
  } catch {
    if (controller.signal.aborted) return
    trainingState.value = 'error'
  }
}
// 从成绩页回来，先核对本场进度和题框。训练卷和题库提示不参与判定当前分数。
const deferSecondaryReads = !ready && sessionStore.loadState === 'ready' && sessionStore.selectedSessionId !== null
  && (workbenchStore.overview?.current_session?.id === sessionStore.selectedSessionId || !!recentSnapshot.value.length)
if (!training.value && !deferSecondaryReads) void loadTraining()

async function loadReadiness(id: number) {
  readinessController?.abort()
  const controller = new AbortController()
  readinessController = controller
  readinessState.value = 'loading'
  try {
    const result = await fetchRegionReadiness(id, controller.signal)
    if (controller.signal.aborted || sessionStore.selectedSessionId !== id) return
    if (result.session_id !== id) throw new Error('考试配置与当前考试不一致')
    readiness.value = result; readinessState.value = 'ready'
  } catch {
    if (controller.signal.aborted) return
    readiness.value = null; readinessState.value = 'error'
  }
}
async function loadAnalysis(id: number) {
  analysisController?.abort()
  const controller = new AbortController()
  analysisController = controller
  analysisState.value = 'loading'
  try {
    const result = await getSessionQuestionBankAnalysisStatus(id, controller.signal)
    if (controller.signal.aborted || sessionStore.selectedSessionId !== id) return
    analysis.value = result; analysisState.value = 'ready'
  } catch {
    if (controller.signal.aborted) return
    analysis.value = null; analysisState.value = 'error'
  }
}
function loadOverview() {
  return workbenchStore.loadOverview(sessionStore.selectedSessionId, curriculumScope.selectedVolumeId)
}

// 跨窗口返回、浏览器从历史记录恢复时，重新确认当前进度和成绩。
function refreshOnReturn() {
  if (!document.hidden && sessionStore.loadState === 'ready' && sessionStore.selectedSessionId !== null
    && workbenchStore.overviewState !== 'loading') void loadOverview()
}
function restorePage(event: PageTransitionEvent) {
  if (event.persisted) refreshOnReturn()
}
window.addEventListener('focus', refreshOnReturn)
window.addEventListener('pageshow', restorePage)
onBeforeUnmount(() => {
  window.removeEventListener('focus', refreshOnReturn)
  window.removeEventListener('pageshow', restorePage)
})
if (restored && sessionStore.selectedSessionId !== null) void scoresStore.verifyScores(sessionStore.selectedSessionId)

// 任务消失时按已保存结果重新读取，不能把进度条到达终点当作批改或复核完成。
watch(() => scoresStore.workbenchRevision, () => {
  if (sessionStore.selectedSessionId !== null) void loadOverview()
})
watch(jobs, (_current, previous) => {
  const changed = previous.some(job => {
    if (!['grading_run', 'grading', 'scan_analysis', 'class_analysis_generate', 'individual_report'].includes(job.job_type)) return false
    const updated = jobStore.jobs[job.id]
    if (!updated || updated.status === job.status) return false
    const id = taskSessionId(updated) ?? taskSessionId(job)
    if (id === null || (id !== sessionStore.selectedSessionId && !recent.value.some(row => row.session.id === id))) return false
    return TERMINAL_JOB_STATUSES.has(updated.status) || updated.status === 'paused' || job.status === 'paused'
  })
  if (changed) void loadOverview()
})

watch(() => workbenchStore.overview, (overview) => {
  if (!overview) return
  recentSnapshot.value = overview.recent_sessions
  for (const { session } of overview.recent_sessions) {
    sessionStore.updateGradingState(session.id, session.grading_state)
  }
  if (overview.current_session) {
    sessionStore.updateGradingState(overview.current_session.id, overview.current_session.grading_state)
  }
})

// 首次启动先等考试列表确认选择，避免先查一次“未选考试”再重绘整个工作台。
watch([() => sessionStore.loadState === 'ready' ? sessionStore.selectedSessionId : undefined,
  () => curriculumScope.selectedVolumeId], ([id, volume], previous, onCleanup) => {
  if (ready && !previous.length) {
    if (reads) void workbenchStore.loadOverview(sessionStore.selectedSessionId, volume, reads.overview)
    return
  }
  // 切换考试时保留同行按钮和焦点。换学期后不能借用之前范围的列表。
  if (previous.length && volume !== previous[1]) recentSnapshot.value = []
  previousSelection.value = undefined
  selectionError.value = ''
  expanded.value = null
  readinessController?.abort(); analysisController?.abort()
  readiness.value = null; analysis.value = null
  readinessState.value = 'idle'; analysisState.value = 'idle'
  if (id === undefined) {
    workbenchStore.resetForSession(null)
    return
  }
  const progress = loadOverview()
  if (id !== null) {
    void loadReadiness(id)
    if (deferSecondaryReads && !previous.length) {
      let current = true
      onCleanup(() => { current = false })
      analysisState.value = 'loading'
      void progress.then(() => {
        if (!current) return
        void loadTraining()
        void loadAnalysis(id)
      })
      return
    }
    void loadAnalysis(id)
  }
  // 切换考试或学期已取消上面的等待，仍需读取独立的训练卷列表。
  if (deferSecondaryReads && !trainingController) void loadTraining()
}, { immediate: true })
onBeforeUnmount(() => { readinessController?.abort(); analysisController?.abort(); trainingController?.abort() })

let recentVisit: WorkbenchVisit | undefined
function captureVisit(): WorkbenchVisit | undefined {
  const button = document.activeElement
  const workspace = page.value?.closest('.main-workspace')
  const trigger = button instanceof HTMLButtonElement && page.value?.contains(button) ? button : undefined
  return workspace ? {
    sessionId: sessionStore.selectedSessionId, volumeId: curriculumScope.selectedVolumeId,
    expanded: expanded.value, showWaiting: showWaiting.value, scrollTop: workspace.scrollTop,
    buttonId: trigger?.id ?? '', step: trigger?.dataset.stepId,
    banner: banner.value?.position(), evidence: { ...evidence.value }, chosen: chosenKeys.value,
    previousSelection: previousSelection.value,
  } : undefined
}
onBeforeRouteLeave(to => {
  lastVisit = to.path === '/results' && recentVisit?.viewedSession === sessionStore.selectedSessionId
    ? recentVisit : captureVisit()
})
// 切换考试后上方内容可能增减，只在考试名称被挤出可见区域时跟随焦点滚动。
watch(todoLoading, loading => {
  const active = document.activeElement
  if (!loading && active instanceof HTMLButtonElement && active.matches('.workbench-exams-name button')) {
    active.scrollIntoView({ block: 'nearest' })
  }
}, { flush: 'post' })
if (returning && returning.sessionId === sessionStore.selectedSessionId && returning.volumeId === curriculumScope.selectedVolumeId) {
  expanded.value = returning.expanded
  showWaiting.value = returning.showWaiting
  previousSelection.value = returning.previousSelection
  bannerPosition.value = returning.banner
  evidence.value = returning.evidence
  chosenKeys.value = returning.chosen
  const stop = watch(() => !todoLoading.value && !reportLoading.value && (!currentCauses.value || !!causePanel.value)
    && (!showFollow.value || !!followPanel.value), async (ready, _, onCleanup) => {
    if (!ready) return
    let cancelled = false
    onCleanup(() => { cancelled = true })
    await nextTick()
    await new Promise<void>(resolve => requestAnimationFrame(() => resolve()))
    if (cancelled) return
    stop()
    const workspace = page.value?.closest('.main-workspace')
    if (!workspace || sessionStore.selectedSessionId !== returning.sessionId || curriculumScope.selectedVolumeId !== returning.volumeId) return
    const active = document.activeElement
    if (active !== document.body && active?.id !== 'workbench-title' && !active?.closest('a[href="/workbench"]')) return
    const button = returning.step ? page.value?.querySelector<HTMLElement>(`[data-step-id="${returning.step}"]`)
      : document.getElementById(returning.buttonId)
    workspace.scrollTop = returning.scrollTop
    if (button && page.value?.contains(button) && button.getClientRects().length) {
      button.focus({ preventScroll: true })
    }
  }, { flush: 'post', immediate: true })
}

function openPath(path: string) { void router.push(path) }
function retry(source: TodoReadIssue['source']) {
  const id = sessionStore.selectedSessionId
  if (source === 'training') void loadTraining()
  else if (source === 'overview') void loadOverview()
  else if (id !== null && source === 'analysis') void loadAnalysis(id)
  else if (id !== null && source === 'readiness') void loadReadiness(id)
}
function selectStep(step: string) {
  const id = sessionStore.selectedSessionId
  if (id === null) return
  const isImport = workbenchStore.overview?.current_session?.kind === 'zhixue_import'
  if (isImport && step === 'setup') { openPath('/sessions'); return }
  openPath(step === 'import' ? `/sessions/${id}/import`
    : step === 'setup' ? setupPath(id, readiness.value) : step === 'review' ? '/grading'
    : step === 'results' ? '/results' : `/sessions/${id}/grading-run?stage=${step}`)
}
async function selectExam(id: number | null, path?: string, undo = false) {
  const before = sessionStore.selectedSessionId
  if (id !== null && !sessionStore.sessions.some(session => session.id === id)) {
    selectionError.value = '考试列表已变化，请重新读取后选择。'
    return
  }
  const visit = path === '/results' && id !== null && before !== null && before !== id ? captureVisit() : undefined
  if (!await switchSession(id) || sessionStore.selectedSessionId !== id) return
  if (visit && id !== null) {
    recentVisit = { ...visit, viewedSession: id }
    try { await router.push({ path: '/results', query: { session: id } }) }
    finally { recentVisit = undefined }
  } else if (path) openPath(path)
  else if (undo) {
    await nextTick()
    const target = document.getElementById(`workbench-exam-${id ?? before}`)
    target?.focus({ preventScroll: true })
  } else if (before !== id) previousSelection.value = before
}
async function retryRecent() {
  if (selectionError.value) {
    try { await sessionStore.refreshList() }
    catch { selectionError.value = '考试列表暂时无法读取'; return }
    selectionError.value = ''
  }
  await loadOverview()
}
</script>
<template>
  <section ref="page" class="workbench-view" aria-labelledby="workbench-title">
    <PageHeader title="工作台" title-id="workbench-title">
      <template #meta>{{ greeting }}</template>
      <template v-if="!emptyExamScope" #actions>
        <AppButton id="workbench-import" size="small" @click="startNewSession('zhixue_import')"><template #leading><FileInput :size="15" aria-hidden="true" /></template>导入已有考试</AppButton>
        <AppButton id="workbench-new" size="small" :variant="sessionStore.selectedSessionId === null && !need.length ? 'primary' : 'secondary'" @click="startNewSession()"><template #leading><Plus :size="15" aria-hidden="true" /></template>新建考试</AppButton>
      </template>
    </PageHeader>
    <div class="workbench-content">
      <div class="workbench-grid">
        <div class="workbench-primary">
          <WorkbenchBanner v-if="bannerSession" ref="banner" :restore="bannerPosition" :key="bannerSession.id" :session="bannerSession" :overview="hero" :action="mainTask"
            @prepare-results="prepareDestination(router, '/results')"
            :step="steps.find(step => step.id === currentStep)" :busy="busy" :finished="finished" :pending="pending"
            :report="currentReport" :picks="finished ? chosen : []" :candidate="currentCauses?.candidate"
            :small-group="currentCauses?.small"
            :blocked="examPicker"
            :issue="reportIssue" @choose="examPicker = true" @select="selectStep" @open="openPath"
            @lesson="openLesson" @retry="loadOverview" />
          <div ref="lessonTarget" class="workbench-lesson-slot" />
          <StatePanel v-if="sessionStore.loadState === 'error'" kind="error" title="考试列表暂时无法读取"
            description="已保存的选择没有丢失。" retry-label="重新读取考试列表" @retry="sessionStore.initialize()" />
          <StatePanel v-else-if="emptyExamScope" kind="empty" class="workbench-start" compact
            :title="curriculumScope.selectedVolumeId ? '本学期还没有考试' : '还没有考试'"
            description="新建考试可批改扫描答卷，已有智学网成绩表可导入分析。">
            <template #actions>
              <AppButton variant="primary" @click="startNewSession()"><template #leading><Plus :size="16" aria-hidden="true" /></template>新建考试</AppButton>
              <AppButton @click="startNewSession('zhixue_import')"><template #leading><FileInput :size="16" aria-hidden="true" /></template>导入已有考试</AppButton>
              <AppButton v-if="sessionStore.sessions.length" size="small" variant="ghost" @click="examPicker = true">切换考试或学期</AppButton>
            </template>
          </StatePanel>
          <WorkbenchRecentExams v-else :items="recent" :session-id="sessionStore.selectedSessionId"
            @prepare-results="prepareDestination(router, '/results')"
            :state="recentState" :selection-error="selectionError" :current-action="currentAction"
            :undo-label="previousSelection === undefined ? '' : previousSelection === null ? '取消选择' : '切回上一场'"
            @select="selectExam" @retry="retryRecent" @choose="examPicker = true"
            @undo="previousSelection !== undefined && selectExam(previousSelection, undefined, true)" />
        </div>
        <div class="workbench-secondary">
          <WorkbenchCauses v-if="currentCauses && hero" ref="causePanel" v-model:chosen="chosen" v-model:position="evidence"
            :lesson-target="lessonTarget" :data="currentCauses" :session="hero.current_session!.id" @open="openPath" />
          <WorkbenchFollowUp v-else-if="showFollow && previous && causes" ref="followPanel" :session="previous.id"
            :name="previous.name" :data="causes" :checks="follow" @open="openPath" />
          <aside v-else-if="hero && finished" class="workbench-panel workbench-side">
            <header class="workbench-panel-heading"><h2>{{ hero.current_session?.kind === 'zhixue_import' ? '本场学情' : '本场错因' }}</h2></header>
            <StatePanel v-if="reportLoading" kind="loading" title="正在读取本场学情" compact />
            <StatePanel v-else-if="reportIssue" kind="error" :title="reportIssue" compact retry-label="重新读取" @retry="loadOverview" />
            <StatePanel v-else kind="empty" :title="'已导入 ' + hero.progress?.matched_papers + ' 人的成绩'" compact
              description="成绩表没有解题步骤，无法确定共同错法。可先查看各题得分率和选项分布。">
              <template #actions><AppButton size="small" @click="openPath('/results?tab=analysis')">查看逐题分析</AppButton></template>
            </StatePanel>
          </aside>
          <WorkbenchTodoList v-if="showAgenda"
            v-model:show-waiting="showWaiting"
            :secondary="!!hero" :need="remaining" :waiting="waiting" :overflow="overflow"
            :exam-name="workbenchStore.overview?.current_session?.name ?? ''"
            :jobs="jobs" :loading="todoLoading" :failures="failures" @open="openPath" @retry="retry" />
          <StatePanel v-if="!finished && (pendingIssue || reportIssue)" kind="error" compact
            :title="pendingIssue ? '按题复核数量有变化或暂时无法读取' : reportIssue"
            retry-label="重新读取" @retry="loadOverview" />
          <WorkbenchCurrentExam v-if="!emptyExamScope && sessionStore.loadState !== 'error'" v-model:expanded="expanded"
            :compact="!!hero && !!(finished || showFollow)"
            :overview="workbenchStore.overview" :state="workbenchStore.overviewState"
            :session-id="sessionStore.selectedSessionId" :steps="steps" :current="currentStep" :suggestions="cardSuggestions"
            :reports="reports" :readiness-failed="readinessState === 'error'" :readiness-loading="readinessState === 'loading'"
            @open="openPath" @choose="examPicker = true" @select="selectStep" @retry="loadOverview" @retry-readiness="retry('readiness')" />
        </div>
      </div>
    </div>
  </section>
</template>
