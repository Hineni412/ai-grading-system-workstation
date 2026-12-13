<script lang="ts">
// 只保留本次页面跳转的位置，不保存考试资料或在其他学期复用。
type ExamDetails = 'steps' | 'tools' | null
let lastVisit: {
  sessionId: number | null; volumeId: string | null; expanded: ExamDetails; showWaiting: boolean
  scrollTop: number; buttonId: string; step?: string
} | undefined
</script>

<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { onBeforeRouteLeave, useRouter } from 'vue-router'
import { FileInput, Plus } from '@lucide/vue'
import type { RecentSessionSummary } from '../api/workbench'
import PageHeader from '../components/design-system/PageHeader.vue'
import AppButton from '../components/design-system/AppButton.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import WorkbenchTodoList from '../components/workbench/WorkbenchTodoList.vue'
import WorkbenchCurrentExam from '../components/workbench/WorkbenchCurrentExam.vue'
import WorkbenchSemesterInsight from '../components/workbench/WorkbenchSemesterInsight.vue'
import WorkbenchRecentExams from '../components/workbench/WorkbenchRecentExams.vue'
import { activeJobs, buildTodoRows, buildExamSteps, overviewReadIssue, setupPath, type TodoReadIssue } from '../components/workbench/workbench-home'
import { taskSessionId } from '../components/shell/task-center-format'
import { TERMINAL_JOB_STATUSES } from '../api/jobs'
import { fetchRegionReadiness, type RegionReadiness } from '../api/template-regions'
import { getSessionQuestionBankAnalysisStatus, type SessionQuestionBankAnalysisStatus } from '../api/session-question-bank-sync'
import { trainingApi, type TrainingPaperListResponse } from '../api/training'
import { examPickerKey, useSessionSwitch } from '../composables/useSessionSwitch'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import { useSessionStore } from '../stores/session'
import { useWorkbenchStore } from '../stores/workbench'
import { useMasteryOverviewStore } from '../stores/mastery-overview'
import { useJobStore } from '../stores/jobs'
import '../styles/workbench.css'

const router = useRouter()
const sessionStore = useSessionStore()
const curriculumScope = useCurriculumScopeStore()
const workbenchStore = useWorkbenchStore()
const mastery = useMasteryOverviewStore()
const jobStore = useJobStore()
const { switchSession, startNewSession } = useSessionSwitch()
const examPicker = inject(examPickerKey, ref(false))
const readiness = ref<RegionReadiness | null>(null)
const analysis = ref<SessionQuestionBankAnalysisStatus | null>(null)
const training = ref<TrainingPaperListResponse | null>(null)
const trainingState = ref('loading')
const readinessState = ref('idle')
const analysisState = ref('idle')
const recentSnapshot = shallowRef<RecentSessionSummary[]>([])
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
let disposed = false

const todayLabel = new Intl.DateTimeFormat('zh-CN', { month: 'long', day: 'numeric', weekday: 'long' }).format(new Date())
const hour = new Date().getHours()
const greeting = hour < 11 ? '早上好' : hour < 14 ? '中午好' : hour < 18 ? '下午好' : '晚上好'
const currentTermLabel = computed(() => curriculumScope.selectedVolume?.label ?? '未限定教学学期')
const jobs = computed(() => activeJobs(Object.values(jobStore.jobs)))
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
const showAgenda = computed(() => sessionStore.selectedSessionId !== null || trainingState.value === 'loading' || failures.value.length > 0
  || jobs.value.length > 0 || need.value.length > 0 || waiting.value.length > 0)

async function loadTraining() {
  trainingController?.abort()
  const controller = new AbortController()
  trainingController = controller
  trainingState.value = 'loading'
  training.value = null
  try {
    const result = await trainingApi.listTrainingPapers(0, controller.signal)
    if (controller.signal.aborted) return
    training.value = result; trainingState.value = 'ready'
  } catch {
    if (controller.signal.aborted) return
    trainingState.value = 'error'
  }
}
void nextTick().then(() => { if (!disposed) void loadTraining() })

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

// 任务消失时按已保存结果重新读取，不能把进度条到达终点当作批改或复核完成。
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

function loadExam() {
  const id = sessionStore.selectedSessionId
  void loadOverview()
  if (id !== null) {
    void loadReadiness(id)
    void loadAnalysis(id)
  }
}
watch([() => sessionStore.selectedSessionId, () => curriculumScope.selectedVolumeId], ([id, volume], previous) => {
  // 切换考试时保留同行按钮和焦点。换学期后不能借用之前范围的列表。
  if (volume !== previous[1]) recentSnapshot.value = []
  previousSelection.value = undefined
  selectionError.value = ''
  expanded.value = null
  readinessController?.abort(); analysisController?.abort()
  readiness.value = null; analysis.value = null
  readinessState.value = 'idle'; analysisState.value = 'idle'
  workbenchStore.resetForSession(id)
  loadExam()
}, { immediate: true })
// 下一次 DOM 渲染后读取学情，首页其他内容不等待这项汇总。
watch(() => curriculumScope.selectedVolumeId, async volumeId => {
  await nextTick()
  if (!disposed && curriculumScope.selectedVolumeId === volumeId) void mastery.peek(volumeId, false, 'summary')
}, { immediate: true, flush: 'post' })
onBeforeUnmount(() => { disposed = true; readinessController?.abort(); analysisController?.abort(); trainingController?.abort(); mastery.stopReading() })

onBeforeRouteLeave(() => {
  const button = document.activeElement
  const workspace = page.value?.closest('.main-workspace')
  lastVisit = button instanceof HTMLButtonElement && (button.id || button.dataset.stepId) && page.value?.contains(button) && workspace ? {
    sessionId: sessionStore.selectedSessionId, volumeId: curriculumScope.selectedVolumeId,
    expanded: expanded.value, showWaiting: showWaiting.value, scrollTop: workspace.scrollTop,
    buttonId: button.id, step: button.dataset.stepId,
  } : undefined
})
// 如果上方待办增多，只在键盘焦点被挤出可见区域时跟随它滚动。
watch(todoLoading, loading => {
  const active = document.activeElement
  if (!loading && active instanceof HTMLButtonElement && active.matches('.workbench-exams-name button')) {
    active.scrollIntoView({ block: 'nearest' })
  }
}, { flush: 'post' })
const returning = lastVisit
lastVisit = undefined
if (returning && returning.sessionId === sessionStore.selectedSessionId && returning.volumeId === curriculumScope.selectedVolumeId) {
  expanded.value = returning.expanded
  showWaiting.value = returning.showWaiting
  const stop = watch(() => !todoLoading.value && (!returning.buttonId.startsWith('workbench-target-')
    || !['idle', 'loading'].includes(mastery.loadState)), async ready => {
    if (!ready) return
    stop()
    await nextTick()
    const workspace = page.value?.closest('.main-workspace')
    if (!workspace || sessionStore.selectedSessionId !== returning.sessionId || curriculumScope.selectedVolumeId !== returning.volumeId) return
    if (document.activeElement !== document.body && document.activeElement?.id !== 'workbench-title') return
    const button = returning.step ? page.value?.querySelector<HTMLElement>(`[data-step-id="${returning.step}"]`)
      : document.getElementById(returning.buttonId)
    workspace.scrollTop = returning.scrollTop
    if (button && page.value?.contains(button) && button.getClientRects().length) {
      button.focus({ preventScroll: true })
      button.scrollIntoView({ block: 'nearest' })
    }
  }, { flush: 'post' })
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
  if (!await switchSession(id) || sessionStore.selectedSessionId !== id) return
  if (path) openPath(path)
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
      <template #meta>{{ greeting }}，{{ todayLabel }}</template>
      <template v-if="!emptyExamScope" #actions>
        <AppButton size="small" @click="startNewSession('zhixue_import')"><template #leading><FileInput :size="15" aria-hidden="true" /></template>导入已有考试</AppButton>
        <AppButton size="small" :variant="sessionStore.selectedSessionId === null && !need.length ? 'primary' : 'secondary'" @click="startNewSession()"><template #leading><Plus :size="15" aria-hidden="true" /></template>新建考试</AppButton>
      </template>
    </PageHeader>
    <div class="workbench-content">
      <div class="workbench-grid">
        <div class="workbench-stream">
          <WorkbenchTodoList v-if="showAgenda" v-model:show-waiting="showWaiting" :need="need" :waiting="waiting" :overflow="overflow"
            :exam-name="workbenchStore.overview?.current_session?.name ?? ''"
            :jobs="jobs" :loading="todoLoading" :failures="failures" @open="openPath" @retry="retry" />
          <StatePanel v-if="sessionStore.loadState === 'error'" kind="error" title="考试列表暂时无法读取"
            description="已保存的选择没有丢失。" retry-label="重新读取考试列表" @retry="sessionStore.initialize()" />
          <StatePanel v-else-if="emptyExamScope" kind="empty" class="workbench-start"
            :title="curriculumScope.selectedVolumeId ? '本学期还没有考试' : '还没有考试'"
            description="新建考试可批改扫描答卷，已有智学网成绩表可导入分析。">
            <template #actions>
              <AppButton variant="primary" @click="startNewSession()"><template #leading><Plus :size="16" aria-hidden="true" /></template>新建考试</AppButton>
              <AppButton @click="startNewSession('zhixue_import')"><template #leading><FileInput :size="16" aria-hidden="true" /></template>导入已有考试</AppButton>
              <AppButton v-if="sessionStore.sessions.length" size="small" variant="ghost" @click="examPicker = true">切换考试或学期</AppButton>
            </template>
          </StatePanel>
          <WorkbenchRecentExams v-else :items="recent" :session-id="sessionStore.selectedSessionId"
            :state="recentState" :selection-error="selectionError" :current-action="currentAction"
            :undo-label="previousSelection === undefined ? '' : previousSelection === null ? '取消选择' : '切回上一场'"
            @select="selectExam" @retry="retryRecent" @choose="examPicker = true"
            @undo="previousSelection !== undefined && selectExam(previousSelection, undefined, true)" />
        </div>
        <aside class="workbench-sidebar">
          <WorkbenchCurrentExam v-if="!emptyExamScope && sessionStore.loadState !== 'error'" v-model:expanded="expanded"
            :overview="workbenchStore.overview" :state="workbenchStore.overviewState"
            :session-id="sessionStore.selectedSessionId" :steps="steps" :current="currentStep" :suggestions="cardSuggestions"
            :reports="reports" :readiness-failed="readinessState === 'error'" :readiness-loading="readinessState === 'loading'"
            @open="openPath" @choose="examPicker = true" @select="selectStep" @retry="loadOverview" @retry-readiness="retry('readiness')" />
          <WorkbenchSemesterInsight :overview="mastery.overview" :state="mastery.loadState"
            :volume-id="curriculumScope.selectedVolumeId" :term-label="currentTermLabel" :scope="mastery.scopeSelection"
            :publication-pending="mastery.publicationPending" :term-failed="curriculumScope.loadState === 'error'"
            @open="openPath" @choose-term="examPicker = true" @retry-term="curriculumScope.initialize()"
            @retry="mastery.load(curriculumScope.selectedVolumeId, true, false, 'summary')" />
        </aside>
      </div>
    </div>
  </section>
</template>
