<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import type {
  ReportHistoryJob,
  ReportType,
  ScoreExcelOptions,
} from '../api/exports'
import {
  TERMINAL_JOB_STATUSES,
  type JobResponse,
} from '../api/jobs'
import { personalReportsApi, type PersonalReportState } from '../api/personal-reports'
import PersonalReportExportDialog from '../components/results-center/PersonalReportExportDialog.vue'
import FileReportLedger from '../components/file-center/FileReportLedger.vue'
import ScoreExcelSettingsDialog from '../components/file-center/ScoreExcelSettingsDialog.vue'
import { emptyStudentSearch, type StudentSearchFilter } from '../utils/student-search'
import {
  reportFilename,
  reportTypeLabel,
} from '../components/file-center/report-format'
import { useConfirm } from '../composables/useConfirm'
import { formatBytes } from '../lib/format'
import { useFileCenterStore } from '../stores/file-center'
import { useJobStore } from '../stores/jobs'
import { useResultsCenterStore } from '../stores/results-center'
import { useSessionStore } from '../stores/session'
import { useCurriculumScopeStore } from '../stores/curriculum-scope'
import AppButton from '../components/design-system/AppButton.vue'
import StatePanel from '../components/design-system/StatePanel.vue'

const props = withDefaults(defineProps<{
  embedded?: boolean
  variant?: 'page' | 'popover'
}>(), {
  embedded: false,
  variant: 'page',
})

const emit = defineEmits<{ navigate: [] }>()
const isPopover = computed(() => props.variant === 'popover')
const chromeless = computed(() => props.embedded || isPopover.value)

const router = useRouter()
const sessionStore = useSessionStore()
const { confirm } = useConfirm()
const curriculumScope = useCurriculumScopeStore()
const personalVolumeLabel = computed(() => curriculumScope.volumes.find(v => v.id === sessionStore.currentSession?.curriculum_volume_id)?.label)
const fileCenter = useFileCenterStore()
const jobStore = useJobStore()
const resultsStore = useResultsCenterStore()
const actionMessage = ref('')
const actionError = ref('')
const excelError = ref('')
const personalError = ref('')
const excelSubmitting = ref(false)
const openingPersonal = ref(false)
const importing = computed(() => sessionStore.currentSession?.kind === 'zhixue_import')
const downloading = ref(new Set<number>())
const confirmingReportDeletion = ref(false)
const originalsAvailable = computed(() => fileCenter.reportContext?.originals_available ?? true)
const excelSettingsOpen = ref(false)
const excelForceRegenerate = ref(false)
const hideBottomEnabled = ref(true)
const hideBottomN = ref(8)
const manualHideEnabled = ref(false)
const manualHiddenStudentIds = ref<number[]>([])
const manualStudentSearch = ref<StudentSearchFilter>(emptyStudentSearch)
const personalExportOpen = ref(false)
const personalStates = ref<PersonalReportState[]>([])
const personalStatesReady = ref(false)
let personalController: AbortController | null = null
const personalSummary = computed(() => {
  if (importing.value) return '导入的考试不生成个人报告。'
  if (!personalStatesReady.value) return personalError.value ? '' : '正在读取个人报告状态…'
  const reports = personalStates.value
  const saved = reports.filter(s => ['current', 'stale', 'old_prompt'].includes(s.status)).length
  const stale = reports.filter(s => s.status === 'stale').length
  const missing = reports.filter(s => s.status === 'missing' && !s.read_error).length
  const unavailable = reports.filter(s => s.status === 'unavailable').length
  const failed = reports.filter(s => s.status === 'missing' && s.read_error).length
  return [
    saved && `已生成 ${saved} 人${stale ? `（其中 ${stale} 人可更新）` : ''}`,
    missing && `未生成 ${missing} 人`, unavailable && `不可生成 ${unavailable} 人`,
    failed && `暂无法读取 ${failed} 人`,
  ].filter(Boolean).join(' · ')
})
const personalExamOptions = computed(() => sessionStore.sessions.filter(s => !s.is_deleted &&
  (sessionStore.currentSession?.curriculum_volume_id ? s.curriculum_volume_id === sessionStore.currentSession.curriculum_volume_id : s.id === sessionStore.selectedSessionId)))
async function refreshPersonal() {
  personalController?.abort()
  personalError.value = ''
  const sid = sessionStore.selectedSessionId
  if (sid === null || importing.value) return
  const next = new AbortController()
  personalController = next
  try {
    const value = await personalReportsApi.states(sid, next.signal)
    if (!next.signal.aborted) { personalStates.value = value; personalStatesReady.value = true }
  } catch { if (!next.signal.aborted) personalError.value = '个人报告状态暂时无法读取。' }
}
watch([() => sessionStore.selectedSessionId, importing], () => {
  personalStatesReady.value = false; personalStates.value = []; personalExportOpen.value = false; void refreshPersonal()
}, {immediate: true})
watch(() => resultsStore.updatedAt, () => { void refreshPersonal() })
const personalObservedJobs = new Set<number>()
watch(() => Object.values(jobStore.jobs).map(j => `${j.id}:${j.status}`).join('|'), () => {
  for (const job of Object.values(jobStore.jobs)) {
    const personalExport = job.job_type === 'report_export' && job.payload.report_type === 'personal_analysis_html'
    const pipeline = job.job_type === 'class_analysis_generate' && job.payload.session_id === sessionStore.selectedSessionId
    if (!personalExport && !pipeline) continue
    if (!TERMINAL_JOB_STATUSES.has(job.status)) personalObservedJobs.add(job.id)
    else if (personalObservedJobs.delete(job.id)) { void refreshPersonal(); void fileCenter.load(sessionStore.selectedSessionId!) }
  }
}, {immediate: true})
let unmounting = false
onBeforeUnmount(() => {
  unmounting = true
  personalController?.abort()
})
function exportedPersonal() {
  personalExportOpen.value = false
  actionMessage.value = '已加入任务中心，完成后可在历史记录中下载。'
}
async function openPersonalExport() {
  const sid = sessionStore.selectedSessionId
  if (sid === null || openingPersonal.value) return
  actionError.value = ''
  actionMessage.value = ''
  openingPersonal.value = true
  try { await resultsStore.ensure(sid) }
  finally { openingPersonal.value = false }
  if (unmounting || sessionStore.selectedSessionId !== sid) return
  if (!resultsStore.results || resultsStore.sessionId !== sid || resultsStore.state === 'error' || resultsStore.state === 'stale-error') {
    actionError.value = resultsStore.errorMessage || '学生名单暂时无法读取，请重新加载。'
    return
  }
  personalExportOpen.value = true
}

const eligibleExcelStudents = computed(() => (
  resultsStore.results?.students ?? []
).filter((student) => (
  student.ungraded_count === 0
  && student.failed_count === 0
)))

const automaticHiddenStudentIds = computed(() => {
  if (!hideBottomEnabled.value) return new Set<number>()
  const safeN = Math.max(0, Math.min(100, Math.trunc(hideBottomN.value || 0)))
  if (safeN === 0) return new Set<number>()
  const byClass = new Map<string, typeof eligibleExcelStudents.value>()
  for (const student of eligibleExcelStudents.value) {
    const className = student.class_name?.trim() || '未分班'
    const group = byClass.get(className) ?? []
    group.push(student)
    byClass.set(className, group)
  }
  const hidden = new Set<number>()
  for (const group of byClass.values()) {
    if (group.length <= safeN) continue
    const ordered = [...group].sort((left, right) => (
      left.current_score - right.current_score
      || (left.student_code ?? '').localeCompare(right.student_code ?? '', 'zh-CN')
      || left.student_name.localeCompare(right.student_name, 'zh-CN')
      || left.student_id - right.student_id
    ))
    for (const student of ordered.slice(0, safeN)) hidden.add(student.student_id)
  }
  return hidden
})

const previewHiddenStudentIds = computed(() => {
  const hidden = new Set(automaticHiddenStudentIds.value)
  if (manualHideEnabled.value) {
    const eligible = new Set(eligibleExcelStudents.value.map(s => s.student_id))
    for (const studentId of manualHiddenStudentIds.value) if (eligible.has(studentId)) hidden.add(studentId)
  }
  return hidden
})

const previewVisibleStudentCount = computed(() => Math.max(
  0,
  eligibleExcelStudents.value.length - previewHiddenStudentIds.value.size,
))

const reportDefinitions: Array<{
  type: ReportType
  kind: string
  title: string
  description: string
}> = [
  {
    type: 'score_excel',
    kind: 'Excel',
    title: '成绩表',
    description: '用于汇总、复核和后续统计的 Excel 成绩文件。',
  },
  {
    type: 'annotated_original_pdf',
    kind: 'PDF',
    title: '批注原卷',
    description: '保留原始试卷版面和批改标记的 PDF 文件。',
  },
  {
    type: 'personal_analysis_html',
    kind: 'HTML / ZIP',
    title: '学生个人分析报告',
    description: '在线查看个人报告；AI 部分由成绩中心「AI 整理」生成。导出复用已生成内容，不调用模型。',
  },
  {
    type: 'review_lesson_html', kind: '离线 HTML', title: '课堂讲评课件',
    description: '在成绩中心“课堂讲评”页签中编排，内嵌题面、公式与所选错答原卷。导出不调用模型。',
  },
]

const historyOpen = ref(new Set<ReportType>())

function toggleHistory(type: ReportType): void {
  const next = new Set(historyOpen.value)
  if (next.has(type)) next.delete(type)
  else next.add(type)
  historyOpen.value = next
}

const liveJobs = computed(() => Object.values(jobStore.jobs)
  .filter((job) => ['report_export', 'review_lesson_export'].includes(job.job_type) && job.payload.session_id === sessionStore.selectedSessionId)
  .sort((left, right) => right.id - left.id))

function liveJobFor(type: ReportType): JobResponse | null {
  return liveJobs.value.find(
    (job) => job.payload.report_type === type
      && !TERMINAL_JOB_STATUSES.has(job.status),
  ) ?? null
}

const reportRows = computed(() => reportDefinitions.map((definition) => {
  const jobs = [...reportJobs(definition.type)]
    .sort((left, right) => right.created_at.localeCompare(left.created_at))
  const latest = jobs[0] ?? null
  return {
    ...definition,
    jobs,
    latest,
    history: latest === null ? jobs : jobs.filter((job) => job.id !== latest.id),
    liveJob: liveJobFor(definition.type),
  }
}))

const pendingReportStatusSignal = computed(() => (
  fileCenter.reportContext?.jobs ?? []
)
  .filter((job) => !TERMINAL_JOB_STATUSES.has(job.status))
  .map((job) => {
    const live = jobStore.jobs[job.id]
    return `${job.id}:${live?.status ?? job.status}:${live?.updated_at ?? job.updated_at}`
  })
  .join('|'))
const refreshedTerminalReportIds = new Set<number>()

watch(
  () => sessionStore.selectedSessionId,
  (sessionId) => {
    actionMessage.value = ''
    actionError.value = ''
    excelError.value = ''
    excelSubmitting.value = false
    excelSettingsOpen.value = false
    manualHiddenStudentIds.value = []
    manualStudentSearch.value = emptyStudentSearch
    historyOpen.value = new Set()
    refreshedTerminalReportIds.clear()
    if (sessionId === null) {
      fileCenter.reset()
      return
    }
    void fileCenter.load(sessionId)
  },
  { immediate: true },
)

watch(pendingReportStatusSignal, () => {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId === null) return
  const newlyCompleted = (fileCenter.reportContext?.jobs ?? [])
    .filter((snapshot) => {
      if (TERMINAL_JOB_STATUSES.has(snapshot.status)
        || refreshedTerminalReportIds.has(snapshot.id)) return false
      const live = jobStore.jobs[snapshot.id]
      return live !== undefined && TERMINAL_JOB_STATUSES.has(live.status)
    })
  if (newlyCompleted.length === 0 || fileCenter.sessionId !== sessionId) return
  for (const job of newlyCompleted) refreshedTerminalReportIds.add(job.id)
  void fileCenter.load(sessionId)
})

function reportJobs(type: ReportType): ReportHistoryJob[] {
  return (fileCenter.reportContext?.jobs ?? [])
    .filter((job) => job.payload.report_type === type)
}

async function generateReport(type: ReportType, forceRegenerate = false): Promise<void> {
  if (type === 'review_lesson_html') {
    if (router.currentRoute.value.path !== '/results' || router.currentRoute.value.query.tab !== 'lesson') {
      await router.push({ path: '/results', query: { tab: 'lesson', class: '',
        ...(sessionStore.selectedSessionId === null ? {} : { session: String(sessionStore.selectedSessionId) }) } })
    }
    if (router.currentRoute.value.query.tab === 'lesson') emit('navigate')
    return
  }
  if (type === 'score_excel') {
    openExcelSettings(forceRegenerate)
    return
  }
  const sessionId = sessionStore.selectedSessionId
  if (sessionId === null) return
  actionError.value = ''
  actionMessage.value = ''
  try {
    const job = await fileCenter.submitReport(
      sessionId,
      type,
      forceRegenerate,
    )
    if (sessionStore.selectedSessionId !== sessionId) return
    await fileCenter.load(sessionId)
    if (sessionStore.selectedSessionId !== sessionId) return
    if (job.status === 'failed' || job.status === 'cancelled') {
      actionError.value = job.status === 'failed' ? '文件生成失败，请核对任务中心的失败原因。' : '文件生成已取消。'
      return
    }
    actionMessage.value = job.status === 'succeeded'
      ? '已有可下载文件。'
      : `${reportTypeLabel(type)}已加入生成队列。`
  } catch {
    if (sessionStore.selectedSessionId !== sessionId) return
    actionError.value = '未能确认生成结果。请先核对任务中心，再决定是否重试。'
  }
}

function openExcelSettings(forceRegenerate = false): void {
  excelError.value = ''
  actionMessage.value = ''
  excelForceRegenerate.value = forceRegenerate
  excelSettingsOpen.value = true
  actionError.value = ''
}

function closeExcelSettings(): void {
  if (fileCenter.submittingKey === 'report:score_excel') return
  excelSettingsOpen.value = false
  manualStudentSearch.value = emptyStudentSearch
}

async function submitConfiguredScoreExcel(): Promise<void> {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId === null || excelSubmitting.value) return
  excelError.value = ''
  excelSubmitting.value = true
  const safeBottomN = Math.max(
    0,
    Math.min(100, Math.trunc(hideBottomN.value || 0)),
  )
  hideBottomN.value = safeBottomN
  const eligibleIds = new Set(
    eligibleExcelStudents.value.map((student) => student.student_id),
  )
  const options: ScoreExcelOptions = {
    hide_bottom_enabled: hideBottomEnabled.value,
    hide_bottom_n: hideBottomEnabled.value ? safeBottomN : 0,
    manual_hidden_student_ids: manualHideEnabled.value
      ? [...new Set(manualHiddenStudentIds.value)]
        .filter((studentId) => eligibleIds.has(studentId))
        .sort((left, right) => left - right)
      : [],
  }
  actionError.value = ''
  actionMessage.value = ''
  try {
    const job = await fileCenter.submitReport(
      sessionId,
      'score_excel',
      excelForceRegenerate.value,
      options,
    )
    if (sessionStore.selectedSessionId !== sessionId) return
    await fileCenter.load(sessionId)
    if (sessionStore.selectedSessionId !== sessionId) return
    if (job.status === 'failed' || job.status === 'cancelled') {
      excelError.value = job.status === 'failed' ? '成绩表生成失败，已保留当前设置。' : '成绩表生成已取消，已保留当前设置。'
      return
    }
    closeExcelSettings()
    actionMessage.value = job.status === 'succeeded'
      ? '已有相同设置的成绩表。'
      : '成绩表已按当前设置加入生成队列。'
  } catch {
    if (sessionStore.selectedSessionId !== sessionId) return
    excelError.value = '未能确认生成结果。当前设置已保留，请先核对任务中心再重试。'
  } finally {
    if (sessionStore.selectedSessionId === sessionId) excelSubmitting.value = false
  }
}

function isRetainedReport(job: JobResponse): boolean {
  return job.payload.report_type === 'personal_analysis_html'
}

async function download(job: JobResponse): Promise<void> {
  if (downloading.value.has(job.id)) return
  downloading.value.add(job.id)
  const scope = sessionStore.selectedSessionId
  actionError.value = ''
  actionMessage.value = ''
  try {
    const downloaded = await fileCenter.download(job.id)
    const url = URL.createObjectURL(downloaded.blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = downloaded.filename
    document.body.append(anchor)
    anchor.click()
    anchor.remove()
    URL.revokeObjectURL(url)
    if (scope !== sessionStore.selectedSessionId) return
    actionMessage.value = isRetainedReport(job)
      ? `已开始下载：${downloaded.filename}。这份报告已留存在本机，之后可随时再次下载，不会重新产生费用。`
      : `已开始下载：${downloaded.filename}。本机副本随后删除，需要时请重新生成。`
    const sessionId = sessionStore.selectedSessionId
    if (sessionId !== null) {
      try {
        await fileCenter.load(sessionId)
      } catch {
        // 浏览器已拿到文件；登记簿刷新失败不改下载结果。
      }
    }
  } catch {
    if (scope === sessionStore.selectedSessionId) actionError.value = '文件已失效或暂时无法下载，可以重新生成后再试。'
  } finally {
    downloading.value.delete(job.id)
  }
}

async function deleteReport(job: ReportHistoryJob): Promise<void> {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId === null || fileCenter.sessionId !== sessionId) return
  const inSameScope = fileCenter.captureScope()
  const isCurrent = () => !unmounting && inSameScope() && sessionStore.selectedSessionId === sessionId
  confirmingReportDeletion.value = true
  const confirmed = await confirm({
    title: `删除「${reportFilename(job)}」？`,
    message: '删除后，本机不再保留这份报告；之后如需这份报告，要重新生成并再次产生模型调用费用。',
    confirmLabel: '删除',
    danger: true,
  }).finally(() => { confirmingReportDeletion.value = false })
  if (!confirmed || !isCurrent()) return
  actionError.value = ''
  actionMessage.value = ''
  try {
    const result = await fileCenter.deleteReport(job.id, undefined, isCurrent)
    if (!isCurrent()) return
    actionMessage.value = result.deleted
      ? `已删除：${reportFilename(job)}，释放约 ${formatBytes(result.freed_bytes)}。`
      : '这份报告此前已删除。'
  } catch {
    if (isCurrent()) {
      actionError.value = '这份报告暂时无法删除，请刷新登记簿后再试。'
    }
  }
}

async function cancelJob(jobId: number): Promise<void> {
  actionError.value = ''
  actionMessage.value = ''
  try {
    await fileCenter.cancelTrackedJob(jobId)
    actionMessage.value = '已提交取消请求，任务停止后状态会自动更新。'
  } catch {
    actionError.value = '当前任务暂时无法取消，请刷新状态后再试。'
  }
}

function refresh(): void {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId !== null) void fileCenter.load(sessionId)
}

const dialogOpen = computed(() => excelSettingsOpen.value || personalExportOpen.value || confirmingReportDeletion.value)

defineExpose({ dialogOpen })

</script>

<template>
  <section
    class="file-center"
    :class="{
      'file-center--embedded': props.embedded,
      'file-center--popover': isPopover,
    }"
    :aria-label="'导出文件'"
  >
    <StatePanel
      v-if="sessionStore.selectedSessionId === null"
      kind="empty"
      title="请先选择考试"
      description="在左侧栏“当前考试”中选择。"
    />

    <section
      v-else
      class="file-section"
      :aria-labelledby="chromeless ? undefined : 'report-files-title'"
      :aria-label="chromeless ? '考试文件' : undefined"
    >
      <div class="file-section__heading app-notice-group">
        <h2 v-if="!chromeless" id="report-files-title">考试文件</h2>
        <p v-if="actionMessage" class="file-center__notice app-notice" role="status">{{ actionMessage }}</p>
        <p v-if="actionError" class="file-center__error app-notice" role="alert">{{ actionError }}</p>
        <div v-if="fileCenter.state === 'stale-error'" class="file-center__warning app-notice" role="alert">
          <span>当前显示上次成功读取的记录，最新状态暂时无法取得。</span>
          <AppButton variant="secondary" @click="refresh">重新加载</AppButton>
        </div>
        <StatePanel
          v-else-if="fileCenter.state === 'error'"
          kind="error"
          :title="fileCenter.errorMessage || '文件记录暂时无法读取'"
          retry-label="重新加载"
          @retry="refresh"
        />
        <p v-if="fileCenter.state !== 'error' && fileCenter.reportContext?.has_results === false"
          class="file-center__warning app-notice" role="status">保存成绩后可生成考试文件。</p>
      </div>
      <template v-if="fileCenter.state !== 'error'">

        <StatePanel
          v-if="!fileCenter.reportContext"
          kind="loading"
          title="正在读取文件记录…"
        />
        <FileReportLedger :originals-available="originalsAvailable" :personal-summary="personalSummary"
          v-else
          :personal-error="personalError"
          :opening-personal="openingPersonal"
          :downloading="downloading"
          @refresh-personal="refreshPersonal"
          :rows="reportRows"
          :history-open="historyOpen"
          :is-popover="isPopover"
          @generate="generateReport"
          @export-personal="openPersonalExport"
          @cancel-job="cancelJob"
          @download="download"
          @delete-report="deleteReport"
          @open-excel-settings="openExcelSettings(false)"
          @toggle-history="toggleHistory"
        />

        <PersonalReportExportDialog v-if="personalExportOpen && sessionStore.selectedSessionId !== null"
          :students="resultsStore.results?.students ?? []" :sessions="personalExamOptions" :session-id="sessionStore.selectedSessionId" :volume-label="personalVolumeLabel"
          @close="personalExportOpen = false" @submitted="exportedPersonal" />
        <ScoreExcelSettingsDialog
          v-if="excelSettingsOpen"
          v-model:hide-bottom-enabled="hideBottomEnabled"
          v-model:hide-bottom-n="hideBottomN"
          v-model:manual-hide-enabled="manualHideEnabled"
          v-model:manual-hidden-student-ids="manualHiddenStudentIds"
          v-model:manual-student-search="manualStudentSearch"
          :eligible-students="eligibleExcelStudents"
          :hidden-count="previewHiddenStudentIds.size"
          :visible-count="previewVisibleStudentCount"
          :submitting="excelSubmitting || fileCenter.submittingKey === 'report:score_excel'"
          :error="excelError"
          @close="closeExcelSettings"
          @submit="submitConfiguredScoreExcel"
        />
      </template>
    </section>
  </section>
</template>
