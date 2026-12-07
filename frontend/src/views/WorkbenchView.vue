<script setup lang="ts">
import { computed, inject, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { FileInput, Plus } from '@lucide/vue'
import brandMark from '../assets/brand-mark.svg'
import PageHeader from '../components/design-system/PageHeader.vue'
import AppButton from '../components/design-system/AppButton.vue'
import WorkbenchTodoList from '../components/workbench/WorkbenchTodoList.vue'
import WorkbenchCurrentExam from '../components/workbench/WorkbenchCurrentExam.vue'
import WorkbenchSemesterInsight from '../components/workbench/WorkbenchSemesterInsight.vue'
import WorkbenchRecentExams from '../components/workbench/WorkbenchRecentExams.vue'
import { activeJobs, buildTodoRows, buildExamSteps, overviewReadIssue, setupPath, type TodoReadIssue } from '../components/workbench/workbench-home'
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
const trainingState = ref('idle')
const readinessState = ref('idle')
const analysisState = ref('idle')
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
const reportsStale = computed(() => workbenchStore.overview?.personal_reports?.stale ?? 0)
const reportsCurrent = computed(() => workbenchStore.overview?.personal_reports?.current ?? 0)
const steps = computed(() => buildExamSteps(inputs.value))
const currentStep = computed(() => steps.value.find(step => step.status !== 'done')?.id ?? 'results')
const failures = computed(() => {
  const issues: TodoReadIssue[] = []
  const overviewIssue = overviewReadIssue(workbenchStore.overviewState, '考试待办')
  if (overviewIssue) issues.push({ source: 'overview', message: overviewIssue })
  if (readinessState.value === 'error') issues.push({ source: 'readiness', message: '考试配置状态暂时无法读取' })
  if (analysisState.value === 'error') issues.push({ source: 'analysis', message: '题库资料状态暂时无法读取' })
  if (trainingState.value === 'error') issues.push({ source: 'training', message: '训练卷状态暂时无法读取' })
  return issues
})
const todoLoading = computed(() => (workbenchStore.overviewState === 'loading' && !workbenchStore.overview)
  || trainingState.value === 'loading' || readinessState.value === 'loading' || analysisState.value === 'loading')
const emptyExamScope = computed(() => sessionStore.loadState === 'ready' && sessionStore.selectedSessionId === null
  && workbenchStore.overviewState === 'empty' && workbenchStore.overview?.recent_sessions.length === 0)
const showAgenda = computed(() => !emptyExamScope.value || todoLoading.value || failures.value.length > 0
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

watch(() => workbenchStore.overview, (overview) => {
  if (!overview) return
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
watch(() => sessionStore.selectedSessionId, id => {
  readinessController?.abort(); analysisController?.abort()
  readiness.value = null; analysis.value = null
  readinessState.value = 'idle'; analysisState.value = 'idle'
  workbenchStore.resetForSession(id)
  loadExam()
}, { immediate: true })
watch(() => curriculumScope.selectedVolumeId, loadExam)
// 下一次 DOM 渲染后读取学情，首页其他内容不等待这项汇总。
watch(() => curriculumScope.selectedVolumeId, async volumeId => {
  await nextTick()
  if (!disposed && curriculumScope.selectedVolumeId === volumeId) void mastery.peek(volumeId, false, 'summary')
}, { immediate: true, flush: 'post' })
onBeforeUnmount(() => { disposed = true; readinessController?.abort(); analysisController?.abort(); trainingController?.abort(); mastery.stopReading() })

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
async function selectExam(id: number, path?: string) {
  if (!await switchSession(id)) return
  if (path) openPath(path)
}
</script>
<template>
  <section class="workbench-view" aria-labelledby="workbench-title">
    <PageHeader title="工作台" title-id="workbench-title">
      <template #meta><span>{{ greeting }}，{{ todayLabel }}</span><span class="workbench-term">{{ currentTermLabel }}</span></template>
      <template v-if="!emptyExamScope" #actions>
        <AppButton variant="secondary" @click="startNewSession('zhixue_import')"><template #leading><FileInput :size="15" :stroke-width="2" aria-hidden="true" /></template>导入已有考试</AppButton>
        <AppButton :variant="sessionStore.selectedSessionId === null ? 'primary' : 'secondary'" @click="startNewSession()"><template #leading><Plus :size="15" :stroke-width="2" aria-hidden="true" /></template>新建考试</AppButton>
      </template>
    </PageHeader>
    <div class="workbench-content">
      <div class="workbench-grid">
        <div class="workbench-stream">
          <WorkbenchTodoList v-if="showAgenda" :need="need" :waiting="waiting" :overflow="overflow"
            :exam-name="workbenchStore.overview?.current_session?.name ?? ''"
            :jobs="jobs" :loading="todoLoading" :failures="failures" @open="openPath" @retry="retry" />
          <section v-if="emptyExamScope" class="workbench-start" aria-labelledby="workbench-start-title">
            <div>
              <h2 id="workbench-start-title">{{ curriculumScope.selectedVolumeId ? '本学期还没有考试' : '还没有考试' }}</h2>
              <p>新建考试开始阅卷，或导入已有成绩查看分析。</p>
              <div class="workbench-start-actions">
                <AppButton variant="primary" @click="startNewSession()"><template #leading><Plus :size="16" aria-hidden="true" /></template>新建考试</AppButton>
                <AppButton @click="startNewSession('zhixue_import')"><template #leading><FileInput :size="16" aria-hidden="true" /></template>导入已有考试</AppButton>
              </div>
              <AppButton v-if="sessionStore.sessions.length" size="small" variant="ghost" @click="examPicker = true">切换考试或学期</AppButton>
            </div>
            <img :src="brandMark" width="112" height="112" alt="" />
          </section>
          <WorkbenchRecentExams v-else :items="workbenchStore.overview?.recent_sessions ?? []" :session-id="sessionStore.selectedSessionId"
            :state="workbenchStore.overviewState" @select="selectExam" @retry="loadOverview" />
        </div>
        <aside class="workbench-sidebar">
          <WorkbenchCurrentExam v-if="!emptyExamScope" :overview="workbenchStore.overview" :state="workbenchStore.overviewState"
            :session-id="sessionStore.selectedSessionId" :steps="steps" :current="currentStep" :suggestions="cardSuggestions"
            :reports="reports" :reports-stale="reportsStale" :reports-current="reportsCurrent" :readiness-failed="readinessState === 'error'"
            @open="openPath" @choose="examPicker = true" @select="selectStep" @retry="loadOverview" @retry-readiness="retry('readiness')" />
          <WorkbenchSemesterInsight :overview="mastery.overview" :state="mastery.loadState" :volume-id="curriculumScope.selectedVolumeId" :term-label="currentTermLabel" :scope="mastery.scopeSelection" :publication-pending="mastery.publicationPending" @open="openPath" @choose-term="examPicker = true" @retry="mastery.load(curriculumScope.selectedVolumeId, true, false, 'summary')" />
        </aside>
      </div>
    </div>
  </section>
</template>
