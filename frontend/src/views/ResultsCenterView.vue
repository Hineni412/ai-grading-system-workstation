<script setup lang="ts">
import { preferredScrollBehavior, vTabIndicator } from '../lib/utils'
import { overviewStats } from '../components/results-center/overview-stats'
import { computed, defineAsyncComponent, inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { examPickerKey } from '../composables/useSessionSwitch'
import AppClassFilter from '../components/design-system/AppClassFilter.vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { Check, ChevronLeft, ChevronRight, ClipboardCheck, Maximize2, Minimize2, PanelRight, Download, FileCheck, FileClock, FileText, Layers, LayoutDashboard, ListChecks, Presentation, Table2 } from '@lucide/vue'
import { formatClassName } from '../utils/class-label'

import type {
  ResultsCenterItem,
  ResultsCenterStudent,
  ResultsScoreStatus,
  ResultsStudentStatus,
} from '../api/results-center'
import { personalReportStatusText } from '../api/personal-reports'
import { useJobStore } from '../stores/jobs'
import PersonalReportReader from '../components/results-center/PersonalReportReader.vue'
import QuestionInspection from '../components/results-center/QuestionInspection.vue'
import { initialInspection, questionSummary, scoreBands, itemHeatStyle, resolvedItemRate, shortQuestionId, type ScoreBand } from '../components/results-center/matrix-inspection'
import ReportPipelineButton from '../components/results-center/ReportPipelineButton.vue'
import PaperAssignmentTools from '../components/results-center/PaperAssignmentTools.vue'
import ClassAnalysisPanel from '../components/results-center/ClassAnalysisPanel.vue'
import CauseAnalysisPanel from '../components/results-center/CauseAnalysisPanel.vue'
import type { CauseWorkspace } from '../components/results-center/cause-workspace'
import ResultsOverviewPanel from '../components/results-center/ResultsOverviewPanel.vue'
import { causeLocation, sharesClass, type CauseLink } from '../components/results-center/results-navigation'
import StudentPaperPanel from '../components/results-center/StudentPaperPanel.vue'
import { invalidateStudentPaperData, scoreStatusLabel } from '../components/results-center/student-paper'
import {
  bandOfRate,
  OVERVIEW_BANDS,
  combinedMemberMap,
  formatScore,
  groupScoreOf,
  isCompleteStudent,
  resolvedItemScore,
  studentRate,
  summarizeStudents,
} from '../components/results-center/results-overview'
import AppButton from '../components/design-system/AppButton.vue'
import FeedbackBanner from '../components/design-system/FeedbackBanner.vue'
import StatePanel from '../components/design-system/StatePanel.vue'
import AppIconButton from '../components/design-system/AppIconButton.vue'
import PageHeader from '../components/design-system/PageHeader.vue'
import StudentSearchInput from '../components/students/StudentSearchInput.vue'
import { emptyStudentSearch, matchesStudent, type StudentSearchFilter } from '../utils/student-search'
import { Sheet, SheetClose, SheetContent, SheetHeader, SheetTitle } from '../components/ui/sheet'
import { useResultsCenterStore, type ResultsViewState } from '../stores/results-center'
import type { ReviewTarget } from '../stores/review-drafts'
import { useSessionStore } from '../stores/session'
import FileCenterView from './FileCenterView.vue'
import PaperReviewPanel from '../components/paper-review/PaperReviewPanel.vue'

const ReviewLessonWorkspace = defineAsyncComponent(
  () => import('../components/results-center/ReviewLessonWorkspace.vue'),
)

type ResultsTab = 'overview' | 'details' | 'analysis' | 'causes' | 'lesson' | 'paper'
type DetailFilter = 'all' | 'attention' | 'reports' | ResultsStudentStatus
type MatrixSortKey = 'student' | 'total' | 'question'
type SortDirection = 'ascending' | 'descending'

const route = useRoute()
const router = useRouter()
const sessionStore = useSessionStore()
const resultsStore = useResultsCenterStore()
const search = ref<StudentSearchFilter>(emptyStudentSearch)
const selectedClass = ref<string | null>(null)
const resultsPage = ref<HTMLElement | null>(null)
const matrixScroller = ref<HTMLElement | null>(null)
const matrixCollapsed = ref(false)
let lastFilter: DetailFilter = 'all'
let lastOverviewClass: string | null = null
let lastAnalysisQuestion: string | null = null
let matrixPosition = { top: 0, left: 0 }
let pendingRestoration: ResultsViewState | null = null
let returnLayoutObserver: MutationObserver | null = null
const selectedStudent = ref<ResultsCenterStudent | null>(null)
const studentPaperPanel = ref<InstanceType<typeof StudentPaperPanel> | null>(null)
const paperRefresh = ref<'idle' | 'loading' | 'failed'>('idle')
const paperSaved = ref(false)
let paperRefreshVersion = 0
const paperAssignmentTools = ref<InstanceType<typeof PaperAssignmentTools> | null>(null)
const drawerItemKey = ref<string | null>(null)
const drawerStartOnPage = ref(false)
const matrixSort = ref<{
  key: MatrixSortKey
  direction: SortDirection
  questionId: string | null
}>({
  key: 'student',
  direction: 'ascending',
  questionId: null,
})
let drawerTrigger: HTMLElement | null = null
let pendingDrawerFocus: HTMLElement | null = null
const drawerTab = ref<'paper' | 'report'>('paper')
const drawerFull = ref(false)
const paperMounted = ref(false)
const reportMounted = ref(false)
const drawerOrder = ref<number[]>([])
const drawerPosition = computed(() => drawerOrder.value.findIndex(id => id === selectedStudent.value?.student_id))

function resetPaperRefresh() {
  paperRefreshVersion += 1
  paperRefresh.value = 'idle'
  paperSaved.value = false
}

watch(() => sessionStore.selectedSessionId, resetPaperRefresh, { flush: 'sync' })

const tabs = [
  { id: 'overview', label: '成绩总览', icon: LayoutDashboard },
  { id: 'details', label: '成绩明细', icon: Table2 },
  { id: 'analysis', label: '试题诊断', icon: ListChecks },
  { id: 'causes', label: '错因分析', icon: Layers },
  { id: 'lesson', label: '课堂讲评', icon: Presentation },
  { id: 'paper', label: '试卷评价', icon: ClipboardCheck },
] satisfies Array<{ id: ResultsTab; label: string; icon: unknown }>

const DETAIL_FILTER_LABELS: Record<DetailFilter, string> = {
  all: '全部学生',
  attention: '待处理',
  reports: '报告未生成或可更新',
  complete: '成绩完整',
  needs_review: '待复核',
  incomplete: '未评分',
  failed: '处理失败',
}

function stringQuery(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null
}

function positiveIntegerQuery(value: unknown): number | null {
  if (typeof value !== 'string' || !/^\d+$/.test(value)) return null
  const parsed = Number(value)
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null
}

const exportOpen = ref(false)
const pipelineButton = ref<InstanceType<typeof ReportPipelineButton> | null>(null)
const examPicker = inject(examPickerKey, ref(false))
const fileCenterRef = ref<InstanceType<typeof FileCenterView> | null>(null)

const activeTab = computed<ResultsTab>(() => {
  const candidate = stringQuery(route.query.tab)
  return candidate === 'details' || candidate === 'analysis' || candidate === 'causes'
    || candidate === 'lesson' || candidate === 'paper'
    ? candidate
    : 'overview'
})

// 旧入口 tab=exports 落在总览上并自动打开导出弹层；弹层挂载后才置 open，
// 否则 PopoverRoot 初始化会把 v-model 回写成 false。
onMounted(async () => {
  await nextTick()
  if (sessionStore.selectedSessionId !== null && stringQuery(route.query.tab) === 'exports') exportOpen.value = true
})
watch(
  [() => route.query.tab, () => sessionStore.selectedSessionId],
  ([tab, id]) => {
    if (id === null) exportOpen.value = false
    else if (stringQuery(tab) === 'exports') exportOpen.value = true
  },
  { flush: 'post' },
)

// 将一次性的导出入口还原成当前页，下一次搜索或任务跳转仍能打开弹层。
watch(exportOpen, open => {
  if (open || route.name !== 'results' || route.query.tab !== 'exports' || sessionStore.selectedSessionId === null) return
  void router.replace({ query: { ...route.query, tab: 'overview' }, hash: route.hash })
})

function focusExportPopover(event: Event): void {
  // 首次读取时还没有可操作的按钮，先让弹层接收 Tab 和 Esc。
  const scope = event.target
  if (!(scope instanceof HTMLElement) || scope.querySelector('button:not(:disabled)')) return
  const panel = scope.querySelector<HTMLElement>('.results-export-popover') ?? scope
  event.preventDefault()
  panel.focus({ preventScroll: true })
}

function guardExportPopoverClose(event: Event): void {
  if (fileCenterRef.value?.dialogOpen) event.preventDefault()
}

const analysisFocusQuestion = computed(() => (
  activeTab.value === 'analysis' ? stringQuery(route.query.question) : null
))
const analysisInitialClass = computed(() => (
  activeTab.value === 'analysis' ? stringQuery(route.query.class) : null
))
const lessonClassName = computed(() => stringQuery(route.query.class) ?? '')
const lessonClassNames = computed(() => classOptions.value.filter((name) => name !== ''))
const lessonFocusQuestion = computed(() => stringQuery(route.query.question))
const lessonPriorities = computed(() => {
  const ids = route.query.priority
  return (Array.isArray(ids) ? ids : [ids]).filter((id): id is string => typeof id === 'string' && !!id)
})
// 总览范围与诊断页共用 class 参数：从诊断返回时总览保持同一班级。
const overviewScope = computed(() => stringQuery(route.query.class))
const causeLink = computed(() => causeLocation(route.query))
const causeWorkspace = ref<CauseWorkspace>()
let lastCause: CauseLink | undefined
watch([() => sessionStore.selectedSessionId, () => resultsStore.analysisRevision], () => {
  causeWorkspace.value = undefined
  lastCause = undefined
})

const isImportSession = computed(() => sessionStore.currentSession?.kind === 'zhixue_import')
const activeFilter = computed<DetailFilter>(() => {
  const candidate = stringQuery(route.query.filter)
  if (candidate === 'reports' && isImportSession.value) return 'all'
  return candidate === 'reports'
    || candidate === 'attention'
    || candidate === 'complete'
    || candidate === 'needs_review'
    || candidate === 'incomplete'
    || candidate === 'failed'
    ? candidate
    : 'all'
})

const results = computed(() => resultsStore.sessionId === sessionStore.selectedSessionId ? resultsStore.results : null)
const currentStats = computed(() => results.value ? overviewStats(results.value) : null)
const classOptions = computed(() => currentStats.value?.classes ?? [])
const studentItemIndex = computed(() => currentStats.value?.items)

// 列头、总览与缺项提示都使用同一份成绩响应中的合并组。
const combinedGroups = computed(() => currentStats.value?.groups ?? new Map<string, Set<string>>())
const combinedMemberOf = computed(() => combinedMemberMap(combinedGroups.value))

const studentsInClass = computed(() => (results.value?.students ?? []).filter(
  (student) => selectedClass.value === null || (student.class_name ?? '') === selectedClass.value,
))

const totalBand = computed(() => activeTab.value === 'details'
  ? OVERVIEW_BANDS.find(band => band.id === route.query.band) : undefined)
const searchableStudents = computed(() => studentsInClass.value.filter(student => {
  if (!matchesFilter(student, activeFilter.value)) return false
  if (!totalBand.value) return true
  const rate = studentRate(student)
  return isCompleteStudent(student) && rate !== null && bandOfRate(rate) === totalBand.value.id
}))
const inspection = reactive(initialInspection())
const inspectionQuestions = computed(() => (results.value?.questions ?? []).filter(q => !combinedMemberOf.value.has(q.question_id)))
const inspectedQuestion = computed(() => inspectionQuestions.value.find(q => q.question_id === inspection.question)
  ?? inspectionQuestions.value[0])
const inspectionScope = computed(() => searchableStudents.value.filter(student => matchesStudent(student, search.value)))
const inspectedStats = computed(() => {
  const id = inspectedQuestion.value?.question_id
  return id && (inspection.open || inspection.band)
    ? questionSummary(inspectionScope.value, id, combinedGroups.value.get(id), itemFor)
    : null
})
const visibleStudents = computed(() => {
  const stats = inspectedStats.value
  return stats && inspection.band
    ? inspectionScope.value.filter(s => stats.entries.get(s.student_id)?.band === inspection.band)
    : inspectionScope.value
})
const hasSearch = computed(() => Boolean(search.value.text || search.value.studentId !== null))
const waitingForReports = ref(false)

const classRanks = computed(() => currentStats.value?.ranks)

function studentRankText(student: ResultsCenterStudent): string | null {
  const entry = classRanks.value?.get(student.student_id)
  return entry === null || entry === undefined
    ? null
    : `第 ${entry.rank} 名`
}

function studentRankTitle(student: ResultsCenterStudent): string | null {
  const entry = classRanks.value?.get(student.student_id)
  return entry === null || entry === undefined
    ? null
    : `按当前完整成绩排名，班内共 ${entry.size} 人有名次`
}

const summary = computed(() => {
  const original = results.value?.summary
  if (!original || activeTab.value !== 'details') return original ?? null
  const students = visibleStudents.value
  const stats = summarizeStudents(students, selectedClass.value)
  const items = students.flatMap((student) => student.items)
  return {
    ...original,
    student_count: stats.studentCount,
    complete_student_count: stats.completeCount,
    average_sample_count: stats.completeCount,
    average_score: stats.average,
    highest_score: stats.highest,
    lowest_score: stats.lowest,
    ungraded_item_count: items.filter((item) => item.score_status === 'ungraded').length,
    failed_item_count: items.filter((item) => item.score_status === 'failed').length,
    needs_review_item_count: items.filter((item) => item.score_status === 'ai_review').length,
    ai_ready_item_count: items.filter((item) => item.score_status === 'ai_ready').length,
    teacher_final_item_count: items.filter((item) => item.score_status === 'teacher_final').length,
  }
})

// 同一份名单排序共用比较器，避免每比较两名学生就重新构造一次。
const byStudentCode = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })
const matrixStudents = computed(() => [...visibleStudents.value].sort(
  (left, right) => compareMatrixStudents(left, right),
))

const matrixViewport = reactive({ top: 0, height: 680, rowHeight: 54, headerHeight: 60 })
const matrixRange = computed<{ start: number; end: number }>((previous) => {
  const size = matrixStudents.value.length
  if (size <= 40) return { start: 0, end: size }
  const viewport = matrixViewport
  const start = Math.min(Math.max(0, Math.floor((viewport.top - viewport.headerHeight) / viewport.rowHeight) - 5), Math.max(0, size - 1))
  const end = Math.min(size, Math.ceil((viewport.top + viewport.height) / viewport.rowHeight) + 5)
  return previous?.start === start && previous?.end === end ? previous : { start, end }
})
const matrixWindowStudents = computed(() => matrixStudents.value.slice(matrixRange.value.start, matrixRange.value.end))
const inspectedStudent = computed(() => matrixStudents.value.find(s => s.student_id === inspection.student)
  ?? matrixStudents.value[0])
const inspectedItem = computed(() => {
  const student = inspectedStudent.value
  const question = inspectedQuestion.value
  if (!student || !question) return undefined
  return inspectedStats.value?.entries.get(student.student_id)?.item ?? itemFor(student, question.question_id)
    ?? student.items.find(i => combinedGroups.value.get(question.question_id)?.has(i.question_id))
})
const inspectionLabel = computed(() => hasSearch.value || totalBand.value || activeFilter.value !== 'all'
  ? '筛选范围' : selectedClass.value === null ? '全部班级' : formatClassName(selectedClass.value))
const pointer = ref<{ student?: number; question?: string }>({})
const markedQuestion = computed(() => pointer.value.question ?? (inspection.open ? inspectedQuestion.value?.question_id : undefined))
const markedStudent = computed(() => pointer.value.student ?? (inspection.open ? inspectedStudent.value?.student_id : undefined))
const activeBand = computed(() => scoreBands.find(b => b.key === inspection.band))
const questionBreaks = computed(() => {
  const ids = matrixQuestions.value.map(q => q.question_id)
  const base = (id: string) => id.match(/^Q?\d+/i)?.[0] ?? id
  return new Set(ids.filter((id, i) => {
    const next = ids[i + 1]
    return next && base(id) !== base(next) && (id !== base(id) || next !== base(next))
  }))
})
const pointedQuestion = computed(() => matrixQuestions.value.find(q => q.question_id === markedQuestion.value))
const pointedStudent = computed(() => markedStudent.value !== undefined
  ? matrixWindowStudents.value.find(s => s.student_id === markedStudent.value) : undefined)
function pointCell(event: Event) {
  const cell = event.target instanceof Element ? event.target.closest<HTMLElement>('th,td') : null
  const question = cell?.dataset.question
  const row = cell?.closest('tr')?.dataset.studentId
  const student = row ? Number(row) : undefined
  if (pointer.value.student !== student || pointer.value.question !== question) pointer.value = { student, question }
}
function revealInspection(vertical = false) {
  void nextTick(() => {
    const el = matrixScroller.value
    if (!el || !inspection.open) return
    const head = Array.from(el.querySelectorAll<HTMLElement>('th[data-question]')).find(h => h.dataset.question === inspectedQuestion.value?.question_id)
    const left = el.querySelector('thead .results-matrix__total')?.getBoundingClientRect().right
    if (head && left) {
      const rect = head.getBoundingClientRect()
      const right = el.getBoundingClientRect().left + el.clientWidth
      el.scrollLeft += Math.min(0, rect.left - left - 4) + Math.max(0, rect.right - right + 4)
    }
    if (!vertical || !inspectedStudent.value) return
    const top = matrixStudents.value.indexOf(inspectedStudent.value) * matrixViewport.rowHeight
    const bottom = top + matrixViewport.rowHeight + matrixViewport.headerHeight + 6
    if (top < el.scrollTop) el.scrollTop = top
    else if (bottom > el.scrollTop + el.clientHeight) el.scrollTop = bottom - el.clientHeight
  })
}
function toggleInspection() {
  inspection.open = !inspection.open
  if (!inspection.open) return
  const start = Math.ceil((matrixScroller.value?.scrollTop ?? 0) / matrixViewport.rowHeight)
  const index = inspectedStudent.value ? matrixStudents.value.indexOf(inspectedStudent.value) : -1
  if (index < start || (index - start + 1) * matrixViewport.rowHeight > matrixViewport.height - matrixViewport.headerHeight) {
    inspection.student = matrixStudents.value[start]?.student_id ?? null
  }
  inspectQuestion(inspection.question ?? matrixSort.value.questionId ?? inspectedQuestion.value?.question_id ?? '')
}
function inspectQuestion(id: string) {
  const target = combinedMemberOf.value.get(id) ?? id
  if (target !== inspectedQuestion.value?.question_id) inspection.band = null
  inspection.question = target
  revealInspection(true)
}
function filterScores(band: ScoreBand | null) {
  inspection.band = band
  inspection.student = matrixStudents.value[0]?.student_id ?? null
  if (matrixScroller.value) matrixScroller.value.scrollTop = 0
}
function moveInspection(by: number) {
  const list = matrixStudents.value
  if (!inspectedStudent.value || !list.length) return
  const index = list.indexOf(inspectedStudent.value)
  inspection.student = list[(index + by + list.length) % list.length]!.student_id
  revealInspection(true)
}
function inspectPaper(event: MouseEvent) {
  if (inspectedStudent.value && inspectedItem.value) openStudentDrawer(inspectedStudent.value, event, inspectedItem.value.review_item_id)
}
function inspectReport(event: MouseEvent) {
  if (inspectedStudent.value) openStudentDrawer(inspectedStudent.value, event, inspectedItem.value?.review_item_id, 'report')
}
watch([selectedClass, search, activeFilter, totalBand], () => {
  if (pendingRestoration) return
  inspection.band = null
  inspection.student = null
  if (matrixScroller.value) matrixScroller.value.scrollTop = 0
})
let matrixResizeObserver: ResizeObserver | null = null
function syncMatrixViewport(): void {
  const element = matrixScroller.value
  if (!element) return
  // 使用相邻行起点的间距，避免表格的行间留白累积到虚拟滚动偏移。
  const first = element.querySelector('tbody tr[data-student-id]')
  const next = first?.nextElementSibling
  const rowHeight = first && next ? next.getBoundingClientRect().top - first.getBoundingClientRect().top : 0
  Object.assign(matrixViewport, {
    top: element.scrollTop,
    height: element.clientHeight || 680,
    rowHeight: rowHeight || matrixViewport.rowHeight,
    headerHeight: element.querySelector('thead')?.getBoundingClientRect().height || 60,
  })
}
watch(activeTab, (current, previous) => {
  const el = matrixScroller.value
  if (previous === 'details' && el) matrixPosition = { top: el.scrollTop, left: el.scrollLeft }
  if (current !== 'details') matrixCollapsed.value = false
})
watch(matrixScroller, (element) => {
  matrixResizeObserver?.disconnect()
  if (!element) return
  matrixResizeObserver = new ResizeObserver(syncMatrixViewport)
  matrixResizeObserver.observe(element)
  if (!pendingRestoration && (matrixPosition.top || matrixPosition.left)) {
    element.scrollTop = matrixPosition.top
    element.scrollLeft = matrixPosition.left
    matrixCollapsed.value = element.scrollTop > 8
  }
  // 首次尺寸由 ResizeObserver 在绘制前报告，不在挂载过程中强制计算整页布局。
})
// 未显示成绩明细时不为尺寸测量排序整份名单。首次挂载仍交给 ResizeObserver。
watch(() => matrixScroller.value ? matrixStudents.value : null, (current, previous) => {
  if (current && previous) void nextTick(syncMatrixViewport)
}, { flush: 'post' })
onBeforeUnmount(() => { matrixResizeObserver?.disconnect() })

const matrixQuestions = computed(() => (results.value?.questions ?? []).map((question) => {
  const members = combinedGroups.value.get(question.question_id)
  if (members !== undefined) {
    const entries = visibleStudents.value
      .map((student) => groupScoreOf(student, question.question_id, members))
      .filter((entry) => entry !== null)
    return {
      ...question,
      combined_group: true,
      combined_member: false,
      average_score: entries.length
        ? entries.reduce((total, entry) => total + entry.score, 0) / entries.length
        : null,
    }
  }
  const scores = visibleStudents.value
    .map((student) => resolvedItemScore(itemFor(student, question.question_id)))
    .filter((score) => score !== null)
  return {
    ...question,
    combined_member: combinedMemberOf.value.has(question.question_id),
    // 成员题得分只来自满分/零分学生，成员均分会高估，不展示。
    average_score: combinedMemberOf.value.has(question.question_id)
      ? null
      : scores.length ? scores.reduce((total, score) => total + score, 0) / scores.length : null,
  }
}))

const jobStore = useJobStore()
const personalStates = computed(() => resultsStore.reportSessionId === sessionStore.selectedSessionId ? resultsStore.reports : [])
const personalStateError = computed(() => resultsStore.reportSessionId === sessionStore.selectedSessionId ? resultsStore.reportError : '')
const readerReportSessionId = ref<number | undefined>()
const highlightedStudentId = ref<number | null>(null)
const personalStatesByStudent = computed(() => new Map(personalStates.value.map(state => [state.student_id, state])))
function reportState(student: ResultsCenterStudent) { return personalStatesByStudent.value.get(student.student_id) }
const drawerReport = computed(() => selectedStudent.value ? reportState(selectedStudent.value) : undefined)
const drawerReportAction = computed(() => {
  switch (drawerReport.value?.status) {
    case 'current':
    case 'old_prompt': return '查看个人报告'
    case 'stale': return '查看已保存的个人报告'
    case 'missing': return '查看报告（数据版）'
    default: return ''
  }
})
const drawerReportNote = computed(() => {
  const report = drawerReport.value
  if (!report) return personalStateError.value || '正在读取报告状态…'
  switch (report.status) {
    case 'stale': return '相关内容已修改，已保存报告仍可查看和导出。'
    case 'missing': return report.read_error ? '' : '本场个人报告未生成'
    case 'unavailable': return report.reason ? `个人报告：${report.reason}` : '本场个人报告不可用'
    default: return ''
  }
})
function reportLabel(student: ResultsCenterStudent) {
  const state = reportState(student)
  return `查看${student.student_name}的个人报告（${state ? personalReportStatusText(state) : '状态读取中'}）`
}
const reportsNeedGeneration = computed(() => studentsInClass.value.filter(s => !reportState(s)?.read_error && ['missing', 'stale'].includes(reportState(s)?.status ?? '')).length)
const showingReportStates = computed(() => (
  (activeTab.value === 'details' && Boolean(results.value?.students.length)) || selectedStudent.value !== null
))

async function refreshPersonalStates(force = true) {
  const sid = sessionStore.selectedSessionId
  if (sid === null || isImportSession.value || !showingReportStates.value) return
  waitingForReports.value = true
  try {
    if (force) await resultsStore.loadReportStates(sid)
    else await resultsStore.ensureReportStates(sid)
  } finally {
    if (sid === sessionStore.selectedSessionId) waitingForReports.value = false
  }
}
watch(
  [() => sessionStore.selectedSessionId, showingReportStates, () => resultsStore.reportRevision, isImportSession],
  ([sessionId, visible, , imported]) => {
    if (sessionId !== null && visible && !imported) void refreshPersonalStates(false)
  },
  { immediate: true },
)
function openPersonalReport(student: ResultsCenterStudent, reportSessionId?: number, event?: MouseEvent) {
  openStudentDrawer(student, event, null, 'report')
  readerReportSessionId.value = reportSessionId
}

function showDrawerTab(tab: 'paper' | 'report') {
  drawerTab.value = tab
  if (tab === 'report') reportMounted.value = true
  else paperMounted.value = true
}

function moveDrawerStudent(delta: number) {
  const nextId = drawerOrder.value[drawerPosition.value + delta]
  const next = results.value?.students.find(s => s.student_id === nextId)
  if (!next || !selectedStudent.value || studentPaperPanel.value?.submitting) return
  const key = studentPaperPanel.value?.selectedItemKey ?? drawerItemKey.value
  const question = selectedStudent.value.items.find(i => i.review_item_id === key)?.question_id
  drawerItemKey.value = next.items.find(i => i.question_id === question)?.review_item_id ?? null
  resetPaperRefresh()
  selectedStudent.value = next
  if (studentPaperPanel.value) drawerStartOnPage.value = studentPaperPanel.value.view === 'page'
  paperMounted.value = drawerTab.value === 'paper'
  reportMounted.value = drawerTab.value === 'report'
  if (activeTab.value === 'details') inspection.student = next.student_id
}

function drawerKeydown(event: KeyboardEvent) {
  if (event.defaultPrevented || event.isComposing || event.ctrlKey || event.altKey || event.shiftKey || event.metaKey) return
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
  if (!(event.target instanceof HTMLElement) || event.target.closest('input, textarea, select, [contenteditable], [role=combobox], [role=slider], .paper-viewer')) return
  event.preventDefault()
  moveDrawerStudent(event.key === 'ArrowLeft' ? -1 : 1)
}

function escapeDrawer(event?: Event) {
  if (drawerFull.value) {
    event?.preventDefault()
    drawerFull.value = false
  } else if (!event) closeStudentDrawer()
}
function reviewFromPersonalReport(studentId: number, questionId: string, reportSessionId: number) {
  const student = results.value?.students.find(s => s.student_id === studentId)
  const sid = sessionStore.selectedSessionId
  if (!student || sid === null || reportSessionId !== sid) return
  const parent = questionId.match(/^Q?([0-9]+)/i)?.[1]
  const item = student.items.find(i => i.question_id === questionId) ??
    student.items.find(i => parent && i.question_id.match(/^Q?([0-9]+)/i)?.[1] === parent)
  if (!item) return
  resultsStore.reportReturn = {sessionId: sid, studentId, reportSessionId}
  navigateToReview(item, student)
}
// 即使命中成绩缓存，也要等场次初始化和筛选恢复后再打开抽屉。
function restorePersonalReport() {
  const pending = resultsStore.reportReturn
  if (!pending || pending.sessionId !== sessionStore.selectedSessionId) return
  const student = results.value?.students.find(s => s.student_id === pending.studentId)
  if (!student) return
  // 能进入复核说明此前已在读正文；未生成时恢复数据版，已有叙述由阅读器切回分析版。
  openPersonalReport(student, pending.reportSessionId)
  resultsStore.reportReturn = null
}
onMounted(restorePersonalReport)
watch(results, restorePersonalReport, { flush: 'post' })

const orderedDrawerItems = computed(() => {
  if (!selectedStudent.value || !results.value) return []
  const positions = new Map(
    results.value.questions.map((question, index) => [question.question_id, index]),
  )
  return [...selectedStudent.value.items].sort(
    (left, right) => (
      (positions.get(left.question_id) ?? Number.MAX_SAFE_INTEGER)
      - (positions.get(right.question_id) ?? Number.MAX_SAFE_INTEGER)
    ),
  )
})

watch(
  [
    () => route.query.session,
    () => sessionStore.loadState,
    () => sessionStore.sessions.map((session) => session.id).join(','),
  ],
  ([querySession, loadState]) => {
    if (loadState !== 'ready') return
    const requestedSessionId = positiveIntegerQuery(querySession)
    if (
      requestedSessionId === null
      || requestedSessionId === sessionStore.selectedSessionId
      || !sessionStore.sessions.some((session) => session.id === requestedSessionId)
    ) return
    sessionStore.selectSession(requestedSessionId)
  },
  { immediate: true },
)

watch(
  () => sessionStore.selectedSessionId,
  (sessionId) => {
    closeStudentDrawer(false)
    lastFilter = 'all'
    lastOverviewClass = null
    lastAnalysisQuestion = null
    highlightedStudentId.value = null
    matrixPosition = { top: 0, left: 0 }
    matrixCollapsed.value = false
    if (matrixScroller.value) {
      matrixScroller.value.scrollLeft = 0
      matrixScroller.value.scrollTop = 0
    }
    finishViewRestoration()
    const saved = resultsStore.viewState
    pendingRestoration = saved?.sessionId === sessionId && saved.fullPath === route.fullPath
      && (router.options.history.state.back !== '/workbench' || router.options.history.state.forward) ? saved : null
    Object.assign(inspection, pendingRestoration?.inspection ?? initialInspection())
    search.value = { text: pendingRestoration?.searchQuery ?? '', studentId: pendingRestoration?.searchStudentId ?? null }
    selectedClass.value = pendingRestoration?.selectedClass ?? null
    matrixSort.value = pendingRestoration
      ? { ...pendingRestoration.matrixSort }
      : totalBand.value ? { key: 'total', direction: 'descending', questionId: null }
      : { key: 'student', direction: 'ascending', questionId: null }
    if (sessionId === null) {
      resultsStore.reset()
      return
    }
    void resultsStore.ensure(sessionId)
    void resultsStore.verifyScores(sessionId)
  },
  { immediate: true },
)

function verifyOnFocus() {
  const id = sessionStore.selectedSessionId
  if (id !== null && !document.hidden) void resultsStore.verifyScores(id)
}
onMounted(() => window.addEventListener('focus', verifyOnFocus))
onBeforeUnmount(() => window.removeEventListener('focus', verifyOnFocus))

function rememberView(): void {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId === null) return
  const scroller = resultsPage.value?.parentElement
  resultsStore.viewState = {
    sessionId,
    fullPath: route.fullPath,
    tabLabel: tabs.find(tab => tab.id === activeTab.value)?.label ?? '成绩中心',
    searchQuery: search.value.text,
    searchStudentId: search.value.studentId,
    selectedClass: selectedClass.value,
    matrixSort: { ...matrixSort.value },
    scrollTop: scroller?.scrollTop ?? 0,
    scrollLeft: scroller?.scrollLeft ?? 0,
    matrixScrollTop: matrixScroller.value?.scrollTop ?? 0,
    matrixScrollLeft: matrixScroller.value?.scrollLeft ?? 0,
    inspection: { ...inspection },
  }
}

function finishViewRestoration(): void {
  pendingRestoration = null
  returnLayoutObserver?.disconnect()
  returnLayoutObserver = null
}

async function restoreViewPosition(): Promise<void> {
  const saved = pendingRestoration
  if (!saved || !results.value) return
  await nextTick()
  // 页面标题的路由聚焦完成后，再恢复外层页面和表格的滚动位置。
  requestAnimationFrame(() => {
    if (!resultsPage.value || pendingRestoration !== saved) return
    const scroller = resultsPage.value.parentElement
    if (scroller) {
      const restoringOverview = activeTab.value === 'overview'
      const leavingViewMounted = restoringOverview && scroller.childElementCount > 1
      if (!leavingViewMounted) {
        scroller.scrollTop = saved.scrollTop
        scroller.scrollLeft = saved.scrollLeft
      }
      // 旧页退出和总览内容陆续绘制都会改变可滚动的范围。
      if (restoringOverview && (leavingViewMounted || scroller.scrollTop + 1 < saved.scrollTop)) {
        if (!returnLayoutObserver) {
          returnLayoutObserver = new MutationObserver(() => { void restoreViewPosition() })
          returnLayoutObserver.observe(scroller, { childList: true, subtree: true })
        }
        return
      }
    }
    if (matrixScroller.value) {
      matrixScroller.value.scrollTop = saved.matrixScrollTop
      matrixScroller.value.scrollLeft = saved.matrixScrollLeft
    }
    finishViewRestoration()
  })
}

onBeforeRouteLeave((to) => {
  if (activeTab.value === 'details' || to.query.entry === 'results') rememberView()
})
onMounted(() => { void restoreViewPosition() })
onBeforeUnmount(finishViewRestoration)
watch(results, () => { void restoreViewPosition() }, { flush: 'post' })

// 合并给分没有独立的小问诊断，打开明细里对应的合并列。
watch([matrixScroller, () => route.query.question], ([el, question]) => {
  if (!el || pendingRestoration || typeof question !== 'string' || !combinedGroups.value.has(question)) return
  inspection.open = true
  inspectQuestion(question)
}, { flush: 'post' })

// 总览「看名单」直达：按总分升序排，覆盖默认排序但不覆盖视图恢复。
watch(
  () => route.query.sort,
  (sort) => {
    if (
      sort === 'total-asc'
      && activeTab.value === 'details'
      && !pendingRestoration
    ) {
      matrixSort.value = { key: 'total', direction: 'ascending', questionId: null }
    }
  },
  { immediate: true },
)

watch(() => resultsStore.scoreRevision, () => {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId !== null && route.path === '/results') void resultsStore.ensure(sessionId)
})

watch(results, (snapshot) => {
  if (!snapshot || !selectedStudent.value) return
  const fresh = snapshot.students.find(student => student.student_id === selectedStudent.value?.student_id)
  if (fresh) selectedStudent.value = fresh
  else closeStudentDrawer()
})

// 同场最新「AI 整理」任务供页面显示进度及结果。
const pipelineJob = computed(() => {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId === null) return null
  return (
    Object.values(jobStore.jobs)
      .filter((job) => (
        job.job_type === 'class_analysis_generate'
        && job.payload.session_id === sessionId
      ))
      .sort((left, right) => right.id - left.id)[0] ?? null
  )
})

function matchesFilter(
  student: ResultsCenterStudent,
  filter: DetailFilter,
): boolean {
  if (filter === 'all') return true
  if (filter === 'reports') return !reportState(student)?.read_error && ['missing', 'stale'].includes(reportState(student)?.status ?? '')
  if (filter === 'attention') {
    return student.ungraded_count > 0
      || student.failed_count > 0
      || student.needs_review_count > 0
  }
  if (filter === 'complete') return isCompleteStudent(student)
  if (filter === 'needs_review') return student.needs_review_count > 0
  if (filter === 'incomplete') return student.ungraded_count > 0
  return student.failed_count > 0
}

function selectTab(tab: ResultsTab): void {
  if (tab === activeTab.value) return
  const query: Record<string, string> = {
    tab,
    ...selectedSessionQuery(),
  }
  if (activeTab.value === 'details') lastFilter = activeFilter.value
  if (sharesClass(activeTab.value)) lastOverviewClass = overviewScope.value
  if (activeTab.value === 'analysis') lastAnalysisQuestion = analysisFocusQuestion.value
  if (tab === 'details' && lastFilter !== 'all') query.filter = lastFilter
  if (tab === 'causes' && lastCause) Object.assign(query, lastCause)
  if (sharesClass(tab) && lastOverviewClass) query.class = lastOverviewClass
  if (tab === 'analysis' && activeTab.value !== 'lesson') {
    if (lastAnalysisQuestion) query.question = lastAnalysisQuestion
  }
  if (
    (activeTab.value === 'analysis' || activeTab.value === 'lesson')
    && (tab === 'analysis' || tab === 'lesson')
  ) {
    const question = stringQuery(route.query.question)
    if (question) query.question = question
  }
  void router.replace({ path: '/results', query })
}

function changeSharedClass(className: string): void {
  void router.push({ query: { ...route.query, class: className || undefined } })
}

function selectDetailFilter(filter: DetailFilter): void {
  const next = filter !== 'all' && filter === activeFilter.value ? 'all' : filter
  void router.replace({
    path: '/results',
    query: {
      tab: 'details',
      ...selectedSessionQuery(),
      band: totalBand.value?.id,
      ...(next === 'all' ? {} : { filter: next }),
    },
  })
}

function resetDetailFilters() {
  inspection.band = null
  search.value = emptyStudentSearch
  if (activeFilter.value !== 'all' || totalBand.value) {
    void router.replace({ query: { ...route.query, filter: undefined, band: undefined } })
  }
  void nextTick(() => resultsPage.value?.querySelector<HTMLInputElement>('.results-filter-bar__search input')?.focus())
}

// 同一行按题号移动，同一列逐生查看。跳过没有成绩入口的格子。
function moveMatrixFocus(event: KeyboardEvent) {
  if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || event.isComposing) return
  if (!(event.target instanceof Element)) return
  const cell = event.target.closest<HTMLTableCellElement>('tbody td.results-matrix__score, tbody th.results-matrix__identity')
  const row = cell?.closest('tr')
  if (!row || !cell) return
  const vertical = event.key === 'ArrowUp' || event.key === 'ArrowDown'
  if (!vertical && !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
  event.preventDefault()
  const step = event.key === 'ArrowUp' || event.key === 'ArrowLeft' || event.key === 'End' ? -1 : 1
  const start = event.key === 'Home' ? 0 : event.key === 'End' ? row.cells.length - 1 : cell.cellIndex + step
  const column = event.target.closest('.personal-report-status') ? '.personal-report-status' : 'button:first-child'
  const rows = row.closest('tbody')!.rows
  for (
    let i = vertical ? row.sectionRowIndex + step : start;
    i >= 0 && i < (vertical ? rows.length : row.cells.length);
    i += step
  ) {
    const next = vertical ? rows[i]?.cells[cell.cellIndex] : row.cells[i]
    const button = next?.querySelector<HTMLButtonElement>(vertical ? column : 'button:first-child')
    if (!button) continue
    button.focus({ preventScroll: true })
    button.scrollIntoView({ block: 'nearest', inline: 'nearest' })
    return
  }
}

function selectedSessionQuery(): Record<string, string> {
  return sessionStore.selectedSessionId === null
    ? {}
    : { session: String(sessionStore.selectedSessionId) }
}

function refresh(): void {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId !== null) void resultsStore.load(sessionId)
}



function onMatrixScroll(event: Event): void {
  pointer.value = {}
  matrixCollapsed.value = (event.target as HTMLElement).scrollTop > 8
  syncMatrixViewport()
}

function scrollToTop(): void {
  const behavior = preferredScrollBehavior()
  matrixScroller.value?.focus({ preventScroll: true })
  matrixScroller.value?.scrollTo({ top: 0, behavior })
  resultsPage.value?.parentElement?.scrollTo({ top: 0, behavior })
}

const matrixHasAiScores = computed(() => (results.value?.students ?? []).some(
  (student) => student.items.some((item) => item.score_status === 'ai_ready' || item.score_status === 'ai_review'),
))

function shortScoreStatusLabel(status: ResultsScoreStatus): string {
  if (status === 'ai_ready') return ''
  if (status === 'teacher_final') return ''
  return {
    ungraded: '未评',
    failed: '失败',
    ai_review: '待复核',
  }[status]
}

function studentIssueText(student: ResultsCenterStudent): string {
  const issues: string[] = []
  if (student.failed_count > 0) issues.push(`失败 ${student.failed_count} 题`)
  if (student.ungraded_count > 0) issues.push(`未评分 ${student.ungraded_count} 题`)
  if (student.needs_review_count > 0) issues.push(`待复核 ${student.needs_review_count} 题`)
  return issues.join(' · ')
}

function currentTotalPrefix(student: ResultsCenterStudent): string {
  return student.ungraded_count > 0 || student.failed_count > 0 ? '当前 ' : ''
}

function setMatrixSort(key: MatrixSortKey, questionId: string | null = null): void {
  const sameColumn = matrixSort.value.key === key
    && matrixSort.value.questionId === questionId
  matrixSort.value = {
    key,
    questionId,
    direction: sameColumn && matrixSort.value.direction === 'ascending'
      ? 'descending'
      : 'ascending',
  }
  if (inspection.open && questionId) inspectQuestion(questionId)
  if (inspection.open) filterScores(inspection.band)
}

function matrixAriaSort(
  key: MatrixSortKey,
  questionId: string | null = null,
): SortDirection | 'none' {
  return matrixSort.value.key === key && matrixSort.value.questionId === questionId
    ? matrixSort.value.direction
    : 'none'
}

function matrixSortArrow(
  key: MatrixSortKey,
  questionId: string | null = null,
): string {
  const state = matrixAriaSort(key, questionId)
  return state === 'ascending' ? '↑' : state === 'descending' ? '↓' : '↕'
}

function compareMatrixStudents(
  left: ResultsCenterStudent,
  right: ResultsCenterStudent,
): number {
  const sort = matrixSort.value
  let result = 0
  if (sort.key === 'student') {
    result = byStudentCode.compare(left.student_code ?? '', right.student_code ?? '')
      || left.student_name.localeCompare(right.student_name, 'zh-CN')
      || left.student_id - right.student_id
  } else if (sort.key === 'total') {
    return compareOptionalRates(
      studentRate(left),
      studentRate(right),
      sort.direction,
    )
  } else {
    const id = sort.questionId ?? ''
    const members = combinedGroups.value.get(id)
    const rate = (student: ResultsCenterStudent) => {
      if (!members) return resolvedItemRate(itemFor(student, id))
      const group = groupScoreOf(student, id, members)
      return group ? group.score / group.max : null
    }
    return compareOptionalRates(rate(left), rate(right), sort.direction)
  }
  return sort.direction === 'ascending' ? result : -result
}

function compareOptionalRates(
  left: number | null,
  right: number | null,
  direction: SortDirection,
): number {
  if (left === null && right === null) return 0
  if (left === null) return 1
  if (right === null) return -1
  return direction === 'ascending' ? left - right : right - left
}

// 每个可见单元格只定位一次明细，标题、分值、状态和点击共用它。
function matrixCells(student: ResultsCenterStudent) {
  const row = studentItemIndex.value?.get(student.student_id)
  return matrixQuestions.value.map(question => ({ question, cell: row?.get(question.question_id) ?? null }))
}

function itemFor(
  student: ResultsCenterStudent,
  questionId: string,
): ResultsCenterItem | null {
  return studentItemIndex.value?.get(student.student_id)?.get(questionId) ?? null
}

function navigateToReview(item: ResultsCenterItem, student: ResultsCenterStudent): void {
  const sessionId = sessionStore.selectedSessionId
  if (sessionId === null) return
  resultsStore.setReviewNavigation({
    sessionId,
    studentIds: matrixStudents.value.map((entry) => entry.student_id),
  })
  void router.push({
    path: '/grading',
    query: {
      session: String(sessionId),
      scope: 'all',
      question: item.question_id,
      item: item.review_item_id,
      student: String(student.student_id),
      entry: 'results',
    },
  })
}

function reviewFromPaperPanel(item: ResultsCenterItem): void {
  const student = selectedStudent.value
  if (!student) return
  navigateToReview(item, student)
}

function onPaperPanelSaved(target: ReviewTarget, isCurrent: () => boolean): void {
  if (!isCurrent() || sessionStore.selectedSessionId !== target.sessionId
    || selectedStudent.value?.student_id !== target.studentId) return
  paperSaved.value = true
  void refreshStudentPaper()
}

function onPaperPanelReload(target: ReviewTarget, isCurrent: () => boolean): void {
  if (!isCurrent() || sessionStore.selectedSessionId !== target.sessionId
    || selectedStudent.value?.student_id !== target.studentId) return
  paperSaved.value = false
  void retryStudentPaperRead()
}

function retryStudentPaperRead(): void {
  void refreshStudentPaper(true)
}

async function refreshStudentPaper(retry = false): Promise<void> {
  const sessionId = sessionStore.selectedSessionId
  const studentId = selectedStudent.value?.student_id
  if (sessionId === null || studentId === undefined || paperRefresh.value === 'loading') return
  const version = ++paperRefreshVersion
  const inSameDrawer = () => version === paperRefreshVersion
    && sessionStore.selectedSessionId === sessionId && selectedStudent.value?.student_id === studentId
  paperRefresh.value = 'loading'
  if (retry && results.value) invalidateStudentPaperData(results.value)
  try {
    const outcome = retry ? await resultsStore.load(sessionId) : await resultsStore.ensure(sessionId)
    if (!inSameDrawer()) return
    const fresh = outcome === 'loaded' && results.value?.students.find(student => student.student_id === studentId)
    if (fresh) {
      selectedStudent.value = fresh
      await nextTick()
      if (!inSameDrawer()) return
      if (await studentPaperPanel.value?.readReviewSelection()) {
        if (inSameDrawer()) paperRefresh.value = 'idle'
        return
      }
    }
  } catch {
    // A read failure must not change the saved score result.
  }
  if (inSameDrawer()) paperRefresh.value = 'failed'
}

function openStudentDrawer(
  student: ResultsCenterStudent,
  event?: MouseEvent,
  itemKey: string | null = null,
  tab: 'paper' | 'report' = 'paper',
): void {
  resetPaperRefresh()
  drawerFull.value = false
  readerReportSessionId.value = undefined
  reportMounted.value = false
  paperMounted.value = false
  showDrawerTab(tab)
  drawerOrder.value = matrixStudents.value.map(s => s.student_id)
  if (!drawerOrder.value.includes(student.student_id)) drawerOrder.value = [student.student_id]
  drawerTrigger = event?.currentTarget instanceof HTMLElement
    ? event.currentTarget
    : document.activeElement instanceof HTMLElement ? document.activeElement : null
  drawerItemKey.value = itemKey
  drawerStartOnPage.value = itemKey === null
  if (activeTab.value === 'details') {
    inspection.student = student.student_id
    const question = itemKey && student.items.find(i => i.review_item_id === itemKey)?.question_id
    if (question && !inspection.band) inspection.question = combinedMemberOf.value.get(question) ?? question
  }
  selectedStudent.value = student
}

function focusDrawerClose(event: Event): void {
  event.preventDefault()
  void nextTick(() => document.querySelector<HTMLElement>('.results-drawer .app-icon-button[aria-label="关闭"]')?.focus())
}

function openStudentById(studentId: number, itemKey: string | null = null, event?: MouseEvent): void {
  const student = results.value?.students.find(
    (entry) => entry.student_id === studentId,
  )
  if (student) openStudentDrawer(student, event, itemKey)
}

function openQuestionInAnalysis(
  questionId: string,
  className: string | null = overviewScope.value,
): void {
  const query: Record<string, string> = {
    tab: 'analysis',
    ...selectedSessionQuery(),
  }
  if (questionId) query.question = questionId
  if (className) query.class = className
  void router.replace({ path: '/results', query })
}

function openCause(link: CauseLink): void {
  lastCause = link
  const query = {
    ...selectedSessionQuery(), tab: 'causes', class: overviewScope.value || undefined, ...link,
  }
  void router.replace({ path: '/results', query })
}

function openReview(scope: 'teacher_pending' | 'all'): void {
  void router.push({
    path: '/grading',
    query: { ...selectedSessionQuery(), scope, entry: 'results' },
  })
}

function setOverviewScope(className: string | null): void {
  const query: Record<string, string> = {
    tab: 'overview',
    ...selectedSessionQuery(),
    ...(className ? { class: className } : {}),
  }
  void router.replace({ path: '/results', query })
}

function closeStudentDrawer(restoreFocus = true): void {
  if (selectedStudent.value === null) return
  if (restoreFocus && reportMounted.value) highlightedStudentId.value = selectedStudent.value.student_id
  pendingDrawerFocus = restoreFocus ? drawerTrigger : null
  resetPaperRefresh()
  selectedStudent.value = null
  drawerItemKey.value = null
  drawerTrigger = null
}

function restoreDrawerFocus(event: Event) {
  if (selectedStudent.value !== null) {
    event.preventDefault()
    return
  }
  const target = pendingDrawerFocus
  pendingDrawerFocus = null
  if (!target?.isConnected) { matrixScroller.value?.focus({ preventScroll: true }); return }
  event.preventDefault()
  target.focus({ preventScroll: true })
}


</script>

<template>
  <section
    ref="resultsPage"
    class="results-center"
    :class="{ 'results-center--matrix': activeTab === 'details' }"
    aria-labelledby="results-center-title"
    @pointerdown.capture="finishViewRestoration"
    @wheel.passive="finishViewRestoration"
    @keydown.capture="finishViewRestoration"
  >
    <PageHeader title="成绩中心" title-id="results-center-title">
      <template #meta>
        <span v-if="results" class="page-header__text" :title="results.session_name">{{ results.session_name }}</span>
        <div id="results-paper-assignment-trigger" class="contents"></div>
      </template>
      <template #navigation>
        <nav v-tab-indicator="activeTab" class="results-rail" aria-label="成绩中心页面">
          <button
            v-for="tab in tabs"
            :key="tab.id"
            type="button"
            :aria-current="activeTab === tab.id ? 'page' : undefined"
            :class="{ 'is-active': activeTab === tab.id }"
            @click="selectTab(tab.id)"
          >
            <component :is="tab.icon" :size="15" :stroke-width="2" aria-hidden="true" />
            <span class="results-rail__label">{{ tab.label }}</span>
          </button>
        </nav>
      </template>
      <template #actions>
        <ReportPipelineButton
          v-if="sessionStore.selectedSessionId !== null"
          ref="pipelineButton"
          :session-id="sessionStore.selectedSessionId"
          :active-job="pipelineJob"
          :status-revision="resultsStore.pipelineRevision"
          :import-session="isImportSession"
        />
        <PopoverRoot v-if="sessionStore.selectedSessionId !== null" v-model:open="exportOpen">
          <PopoverTrigger as-child>
            <AppButton
              variant="secondary"
              size="small"
              class="results-export-toggle"
              aria-label="导出文件"
            >
              <template #leading>
                <Download :size="14" :stroke-width="2" aria-hidden="true" />
              </template>
              导出
            </AppButton>
          </PopoverTrigger>
          <PopoverPortal>
            <PopoverContent
              class="results-export-popover fx-popover"
              aria-label="导出文件"
              tabindex="-1"
              align="end"
              :side-offset="8"
              :collision-padding="8"
              @open-auto-focus="focusExportPopover"
              @interact-outside="guardExportPopoverClose"
              @escape-key-down="guardExportPopoverClose"
            >
              <FileCenterView ref="fileCenterRef" embedded variant="popover" @navigate="exportOpen = false" />
            </PopoverContent>
          </PopoverPortal>
        </PopoverRoot>
      </template>
    </PageHeader>

    <PaperAssignmentTools
      v-if="sessionStore.selectedSessionId !== null && !isImportSession"
      ref="paperAssignmentTools"
      :session-id="sessionStore.selectedSessionId"
      :revision="resultsStore.assignmentRevision"
      trigger-target="#results-paper-assignment-trigger"
      @changed="closeStudentDrawer()"
    />

    <StatePanel v-if="sessionStore.selectedSessionId === null && sessionStore.loadState === 'loading'" kind="loading" title="正在读取考试列表" />
    <StatePanel v-else-if="sessionStore.selectedSessionId === null && sessionStore.loadState === 'error'" kind="error"
      title="考试列表暂时无法读取" retry-label="重新加载" @retry="sessionStore.initialize()" />
    <StatePanel v-else-if="sessionStore.selectedSessionId === null" kind="empty" title="请先选择考试"
      description="选择后可查看这场考试的成绩、诊断和讲评。">
      <template #actions><AppButton @click="examPicker = true">选择考试</AppButton></template>
    </StatePanel>
    <ClassAnalysisPanel
      v-else-if="activeTab === 'analysis'"
      :session-id="sessionStore.selectedSessionId"
      :pipeline-job="pipelineJob"
      :revision="resultsStore.analysisRevision"
      :focus-question="analysisFocusQuestion"
      :initial-class="analysisInitialClass"
      :import-session="isImportSession"
      @open-student="openStudentById"
      @open-cause="openCause"
    />

    <CauseAnalysisPanel
      v-else-if="activeTab === 'causes'"
      v-model:workspace="causeWorkspace"
      :session-id="sessionStore.selectedSessionId"
      :revision="resultsStore.analysisRevision"
      :class-name="overviewScope ?? ''"
      :location="causeLink"
      :import-session="isImportSession"
      @update:class-name="changeSharedClass"
      @navigate="openCause"
      @open-question="openQuestionInAnalysis"
      @preview-pipeline="pipelineButton?.openDialog()"
    />

    <template v-else-if="activeTab === 'lesson'">
      <ReviewLessonWorkspace
        :session-id="sessionStore.selectedSessionId"
        :class-name="lessonClassName"
        :class-names="lessonClassNames"
        :focus-question="lessonFocusQuestion"
        :focus-questions="lessonPriorities"
        @change-class="changeSharedClass"
      />
    </template>

    <PaperReviewPanel
      v-else-if="activeTab === 'paper'"
      :session-id="sessionStore.selectedSessionId"
      :revision="resultsStore.analysisRevision"
      @details="selectTab('details')"
    />

    <template v-else>
      <StatePanel
        v-if="resultsStore.state === 'loading' && !results"

        kind="loading"
        title="正在整理当前考试成绩"
        description="学生较多时可能需要片刻。"
      />

      <StatePanel
        v-else-if="resultsStore.state === 'error'"

        kind="error"
        title="成绩暂时无法读取"
        :description="resultsStore.errorMessage"
        retry-label="重新加载"
        @retry="refresh"
      />

      <template v-else-if="results">
        <FeedbackBanner
          v-if="resultsStore.state === 'stale-error'"
          tone="warning"
          title="当前显示上次成功读取的成绩，最新数据暂时无法取得。"

          action-label="重新加载"
          @action="refresh"
        />

        <StatePanel v-if="results.students.length === 0" kind="empty" title="当前考试还没有可展示的成绩"
          :description="isImportSession ? '请核对导入的成绩表或选择其他考试。' : '在考试批改中保存成绩后，可在这里查看。'">
          <template #actions>
            <AppButton size="small" @click="examPicker = true">选择考试</AppButton>
            <AppButton size="small" @click="refresh">重新读取</AppButton>
          </template>
        </StatePanel>

        <ResultsOverviewPanel
          v-else-if="activeTab === 'overview'"
          :results="results"
          :session-id="results.session_id"
          :revision="resultsStore.analysisRevision"
          :scope="overviewScope"
          @open-student="openStudentById"
          @open-question="openQuestionInAnalysis"
          @open-cause="openCause"
          @open-review="openReview"
          @update:scope="setOverviewScope"
        />

        <template v-else>
        <section
          class="results-panel results-panel--matrix"
          :class="{ 'is-collapsed': matrixCollapsed }"
          aria-labelledby="score-matrix-title"
        >
          <div class="results-panel__head">
            <Transition name="fx-disclosure">
              <div v-show="!matrixCollapsed" class="results-matrix-collapsible">
                <h2 id="score-matrix-title" class="results-panel__title">学生 × 题号</h2>
                <div v-if="visibleStudents.length" class="results-conclusion__line" aria-label="当前筛选成绩概况">
                <button
                  type="button"
                  class="results-chip"
                  :aria-pressed="activeFilter === 'complete'"
                  @click="selectDetailFilter('complete')"
                >
                  <template v-if="summary?.student_count === summary?.complete_student_count">
                    <Check :size="14" aria-hidden="true" /> {{ summary?.student_count }} 人 · 成绩完整
                  </template>
                  <template v-else>成绩完整 {{ summary?.complete_student_count }}/{{ summary?.student_count }} 人</template>
                </button>
                <span class="results-conclusion__stats">
                  平均 <b>{{ formatScore(summary?.average_score ?? null) }}</b>
                  最高 <b>{{ formatScore(summary?.highest_score ?? null) }}</b>
                  最低 <b>{{ formatScore(summary?.lowest_score ?? null) }}</b>
                </span>
                <template
                  v-if="(summary?.needs_review_item_count ?? 0)
                    + (summary?.ungraded_item_count ?? 0)
                    + (summary?.failed_item_count ?? 0) > 0"
                >
                  <button
                    v-if="(summary?.needs_review_item_count ?? 0) > 0"
                    type="button"
                    class="results-chip results-chip--warning"
                    :aria-pressed="activeFilter === 'needs_review'"
                    @click="selectDetailFilter('needs_review')"
                  >
                    待复核 {{ summary?.needs_review_item_count }} 题
                  </button>
                  <button
                    v-if="(summary?.ungraded_item_count ?? 0) > 0"
                    type="button"
                    class="results-chip results-chip--info"
                    :aria-pressed="activeFilter === 'incomplete'"
                    @click="selectDetailFilter('incomplete')"
                  >
                    未评分 {{ summary?.ungraded_item_count }} 题
                  </button>
                  <button
                    v-if="(summary?.failed_item_count ?? 0) > 0"
                    type="button"
                    class="results-chip results-chip--danger"
                    :aria-pressed="activeFilter === 'failed'"
                    @click="selectDetailFilter('failed')"
                  >
                    处理失败 {{ summary?.failed_item_count }} 题
                  </button>
                </template>
                </div>
              </div>
            </Transition>

            <div class="results-filter-bar" aria-label="学生成绩筛选">
              <button v-if="totalBand" type="button" class="is-active"
                :aria-label="'取消分数段筛选：' + totalBand.label" @click="router.replace({ query: { ...route.query, band: undefined } })">
                {{ totalBand.label }} {{ totalBand.range }} ×
              </button>
              <AppClassFilter v-model="selectedClass" :classes="classOptions" aria-label="成绩明细班级" />
              <StudentSearchInput
                v-model="search"
                class="results-filter-bar__search"
                label="搜索学生"
                placeholder="姓名、学号或拼音"
                :students="searchableStudents"
              />
              <button
                type="button"
                :aria-pressed="activeFilter === 'attention'"
                :class="{ 'is-active': activeFilter === 'attention' }"
                @click="selectDetailFilter('attention')"
              >
                只看待处理
              </button>
              <span v-if="isImportSession">导入成绩不生成个人报告</span>
              <button v-else type="button" :aria-pressed="activeFilter === 'reports'"
                :disabled="!personalStates.length && (waitingForReports || !!personalStateError) && activeFilter !== 'reports'"
                :class="{'is-active': activeFilter === 'reports'}" @click="selectDetailFilter('reports')">
                报告未生成或可更新<template v-if="reportsNeedGeneration">（{{ reportsNeedGeneration }}）</template>
              </button>
              <AppButton
                v-if="activeFilter !== 'all' && (matrixCollapsed || !visibleStudents.length || !['attention', 'reports'].includes(activeFilter))"
                variant="ghost" size="small"
                :aria-label="`清除筛选：${DETAIL_FILTER_LABELS[activeFilter]}`"
                @click="selectDetailFilter('all')"
              >
                取消{{ ['reports', 'attention'].includes(activeFilter) ? '筛选' : '“' + DETAIL_FILTER_LABELS[activeFilter] + '”' }}
              </AppButton>
              <span v-if="matrixCollapsed || visibleStudents.length !== studentsInClass.length" aria-live="polite">显示 {{ visibleStudents.length }}/{{ studentsInClass.length }} 人</span>
              <AppButton v-if="inspectionQuestions.length" class="results-check-toggle" size="small"
                :variant="inspection.open ? 'primary' : 'secondary'" :aria-expanded="inspection.open" @click="toggleInspection">
                <PanelRight :size="15" aria-hidden="true" />逐题核对
              </AppButton>
            </div>
          </div>

          <FeedbackBanner v-if="!isImportSession && personalStateError" tone="warning" :title="personalStateError"
            action-label="重试" @action="refreshPersonalStates()" />
          <div class="results-board">
          <div
            v-show="visibleStudents.length"
            ref="matrixScroller"
            class="results-matrix-wrap app-heat-table-wrap"
            tabindex="0"
            aria-label="逐题成绩表，可横向滚动。聚焦姓名或分数后，用方向键移动，回车查看作答。"
            @keydown="moveMatrixFocus"
            @pointerover="pointCell"
            @focusin="pointCell"
            @pointerleave="pointer = {}"
            @focusout="pointer = {}"
            @scroll.passive="onMatrixScroll"
          >
            <table class="app-heat-table results-matrix" :aria-rowcount="matrixStudents.length + 1">
              <thead>
                <tr>
                  <th
                    scope="col"
                    class="results-matrix__identity"
                    :aria-sort="matrixAriaSort('student')"
                  >
                    <button type="button" class="results-matrix__sort" @click="setMatrixSort('student')">
                      学生 <i aria-hidden="true">{{ matrixSortArrow('student') }}</i>
                    </button>
                  </th>
                  <th
                    scope="col"
                    class="results-matrix__total"
                    :aria-sort="matrixAriaSort('total')"
                  >
                    <button type="button" class="results-matrix__sort" @click="setMatrixSort('total')">
                      当前总分 <i aria-hidden="true">{{ matrixSortArrow('total') }}</i>
                    </button>
                  </th>
                  <th
                    v-for="question in matrixQuestions"
                    :key="question.question_id"
                    scope="col"
                    :aria-sort="matrixAriaSort('question', question.question_id)"
                    :data-question="question.question_id"
                    :class="{ 'is-cross': markedQuestion === question.question_id, 'is-break': questionBreaks.has(question.question_id) }"
                  >
                    <button
                      type="button"
                      class="results-matrix__sort"
                      :title="question.combined_group ? '这几题合起来给一个总分' : question.combined_member ? '本题并入合并给分组' : undefined"
                      @click="setMatrixSort('question', question.question_id)"
                    >
                      <strong>{{ shortQuestionId(question.question_id) }}</strong>
                      <i aria-hidden="true">{{ matrixSortArrow('question', question.question_id) }}</i>
                    </button>
                    <span v-if="question.combined_member" class="results-matrix__combined-note">
                      并入合并给分
                    </span>
                    <span v-else>
                      {{ question.combined_group ? '合并给分 · ' : '' }}均 {{ formatScore(question.average_score) }}
                      / {{ formatScore(question.max_score) }}
                    </span>
                  </th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="matrixRange.start" aria-hidden="true" class="results-matrix__spacer">
                  <td :colspan="matrixQuestions.length + 2" :style="{ height: `${matrixRange.start * matrixViewport.rowHeight}px` }"></td>
                </tr>
                <tr v-for="(student, index) in matrixWindowStudents" :key="student.student_id" :data-student-id="student.student_id"
                  :aria-rowindex="matrixRange.start + index + 2" :class="{'personal-report-highlight': highlightedStudentId === student.student_id, 'is-cross': markedStudent === student.student_id}">
                  <th scope="row" class="results-matrix__identity">
                    <button type="button" class="results-matrix__student" :class="{ 'has-report': !isImportSession }"
                      :title="[student.student_name, student.student_code, formatClassName(student.class_name)].filter(Boolean).join(' · ')"
                      @click="openStudentDrawer(student, $event)">
                      <span class="results-matrix__name"><strong>{{ student.student_name }}</strong><em v-if="studentRankText(student)" class="results-matrix__rank" :title="studentRankTitle(student) ?? undefined">{{ studentRankText(student) }}</em></span>
                      <span>{{ student.student_code || '无学号' }} · {{ formatClassName(student.class_name) }}</span>
                    </button>
                    <AppIconButton v-if="!isImportSession && reportState(student) && reportState(student)?.status !== 'unavailable'"
                      size="compact" :class="['personal-report-status', `personal-report-status--${reportState(student)?.status}`]"
                      :label="reportLabel(student)" @click="openPersonalReport(student, undefined, $event)"
                      :icon="reportState(student)?.status === 'stale' ? FileClock : reportState(student)?.status === 'missing' ? FileText : FileCheck" />
                    <span v-else-if="!isImportSession && reportState(student)?.status === 'unavailable'" class="personal-report-unavailable" :title="reportState(student)?.reason ?? ''">{{ reportState(student)?.reason === '缺考' ? '缺考' : '不可生成' }}</span>
                  </th>
                  <td
                    class="results-matrix__total"
                  >
                    <strong>
                      {{ currentTotalPrefix(student) }}{{ formatScore(student.current_score) }}
                      <small>/ {{ formatScore(student.max_score) }}</small>
                    </strong>
                    <span v-if="studentIssueText(student)">{{ studentIssueText(student) }}</span>
                  </td>
                  <td
                    v-for="{ question, cell } in matrixCells(student)"
                    :key="question.question_id"
                    class="results-matrix__score"
                    :class="{ 'is-cross': markedQuestion === question.question_id, 'is-break': questionBreaks.has(question.question_id) }"
                    :data-question="question.question_id"
                    :style="itemHeatStyle(cell)"
                  >
                    <button
                      v-if="cell"
                      type="button"
                      :data-status="cell.score_status"
                      :title="scoreStatusLabel(cell.score_status)"
                      :aria-label="`${student.student_name}，${question.question_id}，${scoreStatusLabel(cell.score_status)}，得分 ${formatScore(cell.score_awarded)}，查看作答`"
                      @click="openStudentDrawer(student, $event, cell.review_item_id)"
                    >
                      <strong>{{ formatScore(cell.score_awarded) }}</strong>
                      <Check v-if="matrixHasAiScores && cell.score_status === 'teacher_final'"
                        class="teacher-check" :size="13" aria-hidden="true" />
                      <span v-else-if="shortScoreStatusLabel(cell.score_status)">{{ shortScoreStatusLabel(cell.score_status) }}</span>
                    </button>
                    <span
                      v-else-if="question.combined_member
                        && itemFor(student, combinedMemberOf.get(question.question_id) ?? '')"
                      class="results-matrix__missing"
                      title="该生的这几题按合并给分计入"
                    >—<small>并入组</small></span>
                    <span v-else class="results-matrix__missing">—<small>无记录</small></span>
                  </td>
                </tr>
                <tr v-if="matrixRange.end < matrixStudents.length" aria-hidden="true" class="results-matrix__spacer">
                  <td :colspan="matrixQuestions.length + 2" :style="{ height: `${(matrixStudents.length - matrixRange.end) * matrixViewport.rowHeight}px` }"></td>
                </tr>
              </tbody>
            </table>
          </div>
          <StatePanel v-if="activeFilter === 'reports' && waitingForReports && !personalStates.length" kind="loading" compact title="正在读取报告状态" />
          <StatePanel v-else-if="!visibleStudents.length" kind="empty" compact
            :title="activeFilter === 'reports' && personalStateError ? '暂时无法按报告状态筛选' : '没有符合当前筛选条件的学生'"
            :description="selectedClass !== null ? `当前范围为${formatClassName(selectedClass)}` : undefined">
            <template #actions>
              <AppButton v-if="hasSearch || totalBand || activeFilter !== 'all'" size="small" @click="resetDetailFilters">清除搜索和筛选</AppButton>
              <AppButton v-if="selectedClass !== null" size="small" @click="selectedClass = null">查看全部班级</AppButton>
            </template>
          </StatePanel>
          <QuestionInspection v-if="inspection.open && inspectedQuestion && inspectedStats"
            :questions="inspectionQuestions" :question="inspectedQuestion" :stats="inspectedStats"
            :scope="inspectionLabel" :band="inspection.band" :student="inspectedStudent"
            :rank="inspectedStudent && studentRankText(inspectedStudent)" :item="inspectedItem"
            :report="!isImportSession && inspectedStudent && reportState(inspectedStudent) && reportState(inspectedStudent)?.status !== 'unavailable' ? reportLabel(inspectedStudent) : ''"
            :student-count="matrixStudents.length" @collapse="toggleInspection" @select="inspectQuestion"
            @filter="filterScores" @move="moveInspection" @paper="inspectPaper" @report="inspectReport" />
          </div>
          <div class="results-board-foot">
            <span v-for="b in scoreBands" :key="b.key"><i :class="b.key" />{{ b.label }}</span>
            <span v-if="matrixHasAiScores"><Check :size="14" aria-hidden="true" />教师已确认</span>
            <button v-if="activeBand" type="button" class="results-chip" aria-pressed="true" @click="filterScores(null)">
              {{ inspectedQuestion && shortQuestionId(inspectedQuestion.question_id) }} · {{ activeBand.label }} ×
            </button>
            <span class="results-board-hint">
              <template v-if="pointedStudent && pointedQuestion">
                <b>{{ pointedStudent.student_name }}</b> {{ shortQuestionId(pointedQuestion.question_id) }}
                <strong>{{ formatScore(itemFor(pointedStudent, pointedQuestion.question_id)?.score_awarded ?? null) }} / {{ formatScore(pointedQuestion.max_score) }} 分</strong>
                <template v-if="itemFor(pointedStudent, pointedQuestion.question_id)?.score_status === 'teacher_final'">教师已确认</template>
                <template v-if="pointedQuestion.average_score !== null">均分 {{ formatScore(pointedQuestion.average_score) }}</template>
              </template>
              <template v-else-if="pointedStudent">{{ pointedStudent.student_name }} · {{ formatClassName(pointedStudent.class_name) }} · {{ pointedStudent.student_code || '无学号' }}</template>
              <template v-else-if="pointedQuestion">{{ shortQuestionId(pointedQuestion.question_id) }} · 满分 {{ formatScore(pointedQuestion.max_score) }} 分 · 点击按得分排序</template>
              <template v-else>点分数查看原卷<template v-if="!isImportSession">，点姓名旁的图标查看个人报告</template></template>
            </span>
          </div>
        </section>
        <AppIconButton
          v-if="matrixCollapsed"
          class="results-back-top"
          label="回到顶部"
          icon="arrow-up"
          variant="secondary"
          @click="scrollToTop"
        />
        </template>
      </template>
    </template>
    <Sheet :open="selectedStudent !== null" @update:open="(value: boolean) => { if (!value) closeStudentDrawer() }">
      <SheetContent
        class="results-drawer"
        :class="{ 'is-full': drawerFull, 'is-report': drawerTab === 'report' }"
        @escape-key-down="escapeDrawer"
        @keydown="drawerKeydown"
        :show-close="false"
        :aria-describedby="undefined"
        @open-auto-focus="focusDrawerClose"
        @close-auto-focus="restoreDrawerFocus"
      >
        <template v-if="selectedStudent">
          <SheetHeader class="results-drawer__header">
            <div class="results-drawer__headline">
              <SheetTitle as="h2">{{ selectedStudent.student_name }}</SheetTitle>
              <p>
                <template v-if="selectedStudent.class_name">{{ formatClassName(selectedStudent.class_name) }} · </template>
                {{ selectedStudent.student_code || '未填写学号' }}
              </p>
            </div>
            <div v-show="drawerTab === 'paper'" class="results-drawer__total">
              <span>{{ currentTotalPrefix(selectedStudent) }}总分</span>
              <strong>
                {{ formatScore(selectedStudent.current_score) }}
                <small>/ {{ formatScore(selectedStudent.max_score) }}</small>
              </strong>
              <em v-if="studentRankText(selectedStudent)">{{ studentRankText(selectedStudent) }}</em>
              <em v-if="studentIssueText(selectedStudent)">{{ studentIssueText(selectedStudent) }}</em>
            </div>
            <div v-if="drawerOrder.length > 1" class="results-drawer__pagination">
              <AppIconButton label="上一位" size="small" :icon="ChevronLeft" :disabled="drawerPosition <= 0 || studentPaperPanel?.submitting" @click="moveDrawerStudent(-1)" />
              <span title="按打开时的排序和筛选">{{ drawerPosition + 1 }} / {{ drawerOrder.length }} 人</span>
              <AppIconButton label="下一位" size="small" :icon="ChevronRight" :disabled="drawerPosition + 1 >= drawerOrder.length || studentPaperPanel?.submitting" @click="moveDrawerStudent(1)" />
            </div>
            <FeedbackBanner v-if="paperRefresh === 'failed'" tone="warning"
              :title="paperSaved ? '此份评分已保存。页面暂时无法刷新。' : '答卷评分暂时无法读取。'"
              action-label="重新读取" @action="retryStudentPaperRead" />
            <FeedbackBanner v-else-if="paperSaved" tone="success"
              :description="paperRefresh === 'loading' ? '此份评分已保存，正在刷新。' : '此份评分已保存。'" />
            <div class="results-drawer__actions">
              <AppIconButton size="small" :icon="drawerFull ? Minimize2 : Maximize2"
                :label="drawerFull ? '退出全屏' : '全屏查看'" @click="drawerFull = !drawerFull" />
              <AppButton v-if="drawerTab === 'paper' && !isImportSession && selectedStudent.items.some(item => item.result_id !== null)"
                size="small" @click="paperAssignmentTools?.openUnlink(selectedStudent)">解除错误关联</AppButton>
              <SheetClose as-child>
                <AppIconButton size="small" label="关闭" icon="close" />
              </SheetClose>
            </div>
          </SheetHeader>
          <div v-if="!isImportSession" class="results-drawer__bar">
            <div class="results-drawer__tabs" role="group" aria-label="学生资料">
              <button type="button" :aria-pressed="drawerTab === 'paper'" @click="showDrawerTab('paper')">
                <FileText :size="16" aria-hidden="true" />学生原卷
              </button>
              <button type="button" :aria-pressed="drawerTab === 'report'" :title="drawerReportAction || drawerReportNote"
                :disabled="!drawerReportAction && !reportMounted" @click="showDrawerTab('report')">
                <FileCheck :size="16" aria-hidden="true" />个人报告
              </button>
            </div>
            <p v-if="drawerTab === 'paper' && (drawerReport?.read_error || drawerReportNote)" class="results-drawer__report-note">
              {{ drawerReport?.read_error }} {{ drawerReportNote }}
              <AppButton v-if="personalStateError" variant="ghost" size="small" :loading="waitingForReports" @click="refreshPersonalStates()">重试</AppButton>
            </p>
            <div v-show="drawerTab === 'report'" id="results-report-tools"></div>
          </div>
          <StudentPaperPanel
            v-if="results && paperMounted"
            v-show="drawerTab === 'paper'"
            :key="selectedStudent.student_id"
            :start-on-page="drawerStartOnPage"
            class="results-drawer__paper"
            ref="studentPaperPanel"
            :session-id="results.session_id"
            :results="results"
            :assignment-revision="resultsStore.assignmentRevision"
            :student="selectedStudent"
            :items="orderedDrawerItems"
            :initial-item-key="drawerItemKey"
            :editable="!isImportSession"
            :imported="isImportSession"
            :refreshing-saved-score="paperRefresh !== 'idle'"
            @review="reviewFromPaperPanel"
            @saved="onPaperPanelSaved"
            @reload="onPaperPanelReload"
            @selection-change="resetPaperRefresh"
          />
          <PersonalReportReader v-if="reportMounted && sessionStore.selectedSessionId !== null && !isImportSession"
            :active="drawerTab === 'report'" :student="selectedStudent" :report-states="personalStates"
            :session-id="sessionStore.selectedSessionId" :report-session-id="readerReportSessionId"
            :volume-id="sessionStore.currentSession?.curriculum_volume_id" :revision="resultsStore.reportRevision"
            @close="escapeDrawer()" @move="moveDrawerStudent" @review="reviewFromPersonalReport" />
        </template>
      </SheetContent>
    </Sheet>
  </section>
</template>

<style scoped>
.results-matrix .results-matrix__spacer > td{padding:0;border:0;background:transparent}
.results-matrix .personal-report-status { vertical-align: middle; margin-left: var(--space-1); }
.results-matrix .personal-report-status--current,
.results-matrix .personal-report-status--old_prompt { color: var(--color-success); }
.results-matrix .personal-report-status--stale { color: var(--color-warning); }
.results-matrix .personal-report-status--missing { color: var(--color-text-secondary); }
.personal-report-unavailable { font-size: var(--font-size-caption); color: var(--color-text-muted); }
.personal-report-highlight { outline: var(--focus-ring); outline-offset: -2px; }
</style>
