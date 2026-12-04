<script setup lang="ts">
import { preferredScrollBehavior, vTabIndicator } from '../lib/utils'
import { computed, defineAsyncComponent, inject, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { examPickerKey } from '../composables/useSessionSwitch'
import AppClassFilter from '../components/design-system/AppClassFilter.vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import { PopoverContent, PopoverPortal, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { ClipboardCheck, Download, Layers, LayoutDashboard, ListChecks, Presentation, Table2 } from '@lucide/vue'

import type {
  ResultsCenterItem,
  ResultsCenterStudent,
  ResultsScoreStatus,
  ResultsStudentStatus,
} from '../api/results-center'
import { personalReportStatusText } from '../api/personal-reports'
import { useJobStore } from '../stores/jobs'
import PersonalReportReader from '../components/results-center/PersonalReportReader.vue'
import ReportPipelineButton from '../components/results-center/ReportPipelineButton.vue'
import PaperAssignmentTools from '../components/results-center/PaperAssignmentTools.vue'
import ClassAnalysisPanel from '../components/results-center/ClassAnalysisPanel.vue'
import CauseAnalysisPanel from '../components/results-center/CauseAnalysisPanel.vue'
import ResultsOverviewPanel from '../components/results-center/ResultsOverviewPanel.vue'
import StudentPaperPanel from '../components/results-center/StudentPaperPanel.vue'
import { invalidateStudentPaperData, scoreStatusLabel } from '../components/results-center/student-paper'
import {
  classRanksOf,
  combinedGroupMembers,
  combinedMemberMap,
  formatScore,
  groupScoreOf,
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
let pendingRestoration: ResultsViewState | null = null
let returnLayoutObserver: MutationObserver | null = null
const selectedStudent = ref<ResultsCenterStudent | null>(null)
const studentPaperPanel = ref<InstanceType<typeof StudentPaperPanel> | null>(null)
const paperRefresh = ref<'idle' | 'loading' | 'failed'>('idle')
const paperSaved = ref(false)
let paperRefreshVersion = 0
const paperAssignmentTools = ref<InstanceType<typeof PaperAssignmentTools> | null>(null)
const drawerItemKey = ref<string | null>(null)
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
// 总览范围与诊断页共用 class 参数：从诊断返回时总览保持同一班级。
const overviewScope = computed(() => stringQuery(route.query.class))

const activeFilter = computed<DetailFilter>(() => {
  const candidate = stringQuery(route.query.filter)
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
const lessonStudentNames = computed(() => new Map(
  (results.value?.students ?? []).map(student => [student.student_id, student.student_name]),
))
const lessonStudentName = (id: number) => lessonStudentNames.value.get(id)
const classOptions = computed(() => [...new Set(
  (results.value?.students ?? []).map((student) => student.class_name ?? ''),
)].sort((left, right) => left.localeCompare(right, 'zh-CN', { numeric: true })))
const studentItemIndex = computed(() => new Map(
  (results.value?.students ?? []).map((student) => [
    student.student_id,
    new Map(student.items.map((item) => [item.question_id, item])),
  ]),
))

// 合并给分：组条目与成员题在单生记录里互斥（中间分只有组条目，
// 满分/零分学生只有成员明细），据此配对成员题，用于列头与空格的展示。
const combinedGroups = computed(() => combinedGroupMembers(
  results.value?.questions ?? [],
  results.value?.students ?? [],
))
const combinedMemberOf = computed(() => combinedMemberMap(combinedGroups.value))

const studentsInClass = computed(() => (results.value?.students ?? []).filter(
  (student) => selectedClass.value === null || (student.class_name ?? '') === selectedClass.value,
))

const searchableStudents = computed(() => studentsInClass.value.filter(student => matchesFilter(student, activeFilter.value)))
const visibleStudents = computed(() => searchableStudents.value.filter(student => matchesStudent(student, search.value)))

const classRanks = computed(() => classRanksOf(results.value?.students ?? []))

function studentRankText(student: ResultsCenterStudent): string | null {
  const entry = classRanks.value.get(student.student_id)
  return entry === null || entry === undefined
    ? null
    : `第 ${entry.rank} 名`
}

function studentRankTitle(student: ResultsCenterStudent): string | null {
  const entry = classRanks.value.get(student.student_id)
  return entry === null || entry === undefined
    ? null
    : `按当前完整成绩排名，班内共 ${entry.size} 人有名次`
}

const summary = computed(() => {
  const original = results.value?.summary
  if (!original || activeTab.value !== 'details') return original ?? null
  const students = visibleStudents.value
  const complete = students.filter((student) => matchesFilter(student, 'complete'))
  const scores = complete.map((student) => student.current_score)
  const items = students.flatMap((student) => student.items)
  return {
    ...original,
    student_count: students.length,
    complete_student_count: complete.length,
    average_sample_count: complete.length,
    average_score: scores.length ? scores.reduce((total, score) => total + score, 0) / scores.length : null,
    highest_score: scores.length ? Math.max(...scores) : null,
    lowest_score: scores.length ? Math.min(...scores) : null,
    ungraded_item_count: items.filter((item) => item.score_status === 'ungraded').length,
    failed_item_count: items.filter((item) => item.score_status === 'failed').length,
    needs_review_item_count: items.filter((item) => item.score_status === 'ai_review').length,
    ai_ready_item_count: items.filter((item) => item.score_status === 'ai_ready').length,
    teacher_final_item_count: items.filter((item) => item.score_status === 'teacher_final').length,
  }
})

const matrixStudents = computed(() => [...visibleStudents.value].sort(
  (left, right) => compareMatrixStudents(left, right),
))

const matrixViewport = reactive({ top: 0, height: 680, rowHeight: 58, headerHeight: 60 })
const matrixRange = computed<{ start: number; end: number }>((previous) => {
  const size = matrixStudents.value.length
  if (size <= 40) return { start: 0, end: size }
  const viewport = matrixViewport
  const start = Math.min(Math.max(0, Math.floor((viewport.top - viewport.headerHeight) / viewport.rowHeight) - 5), Math.max(0, size - 1))
  const end = Math.min(size, Math.ceil((viewport.top + viewport.height) / viewport.rowHeight) + 5)
  return previous?.start === start && previous?.end === end ? previous : { start, end }
})
const matrixWindowStudents = computed(() => matrixStudents.value.slice(matrixRange.value.start, matrixRange.value.end))
let matrixResizeObserver: ResizeObserver | null = null
function syncMatrixViewport(): void {
  const element = matrixScroller.value
  if (!element) return
  const rowHeight = element.querySelector('tbody tr[data-student-id]')?.getBoundingClientRect().height
  Object.assign(matrixViewport, {
    top: element.scrollTop,
    height: element.clientHeight || 680,
    rowHeight: rowHeight || matrixViewport.rowHeight,
    headerHeight: element.querySelector('thead')?.getBoundingClientRect().height || 60,
  })
}
watch(matrixScroller, (element) => {
  matrixResizeObserver?.disconnect()
  if (!element) return
  matrixResizeObserver = new ResizeObserver(syncMatrixViewport)
  matrixResizeObserver.observe(element)
  syncMatrixViewport()
})
watch(matrixStudents, () => { void nextTick(syncMatrixViewport) }, { flush: 'post' })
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
    .map((student) => itemFor(student, question.question_id))
    .filter((item) => item !== null && item.score_awarded !== null && !['ungraded', 'failed'].includes(item.score_status))
    .map((item) => item!.score_awarded!)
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
const readerStudentId = ref<number | null>(null)
const readerReportSessionId = ref<number | undefined>()
const readerStudents = ref<ResultsCenterStudent[]>([])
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
const isImportSession = computed(
  () => sessionStore.currentSession?.kind === 'zhixue_import',
)
const showingReportStates = computed(() => (
  (activeTab.value === 'details' && Boolean(results.value?.students.length)) || selectedStudent.value !== null
))

function refreshPersonalStates() {
  const sid = sessionStore.selectedSessionId
  if (sid !== null && !isImportSession.value && showingReportStates.value) void resultsStore.loadReportStates(sid)
}
watch(
  [() => sessionStore.selectedSessionId, showingReportStates, () => resultsStore.reportRevision, isImportSession],
  ([sessionId, visible, , imported], previous) => {
    if (sessionId !== previous?.[0]) readerStudentId.value = null
    if (sessionId !== null && visible && !imported) void resultsStore.ensureReportStates(sessionId)
  },
  { immediate: true },
)
function openPersonalReport(student: ResultsCenterStudent, reportSessionId?: number) {
  readerStudents.value = [...matrixStudents.value]
  if (!readerStudents.value.some(s => s.student_id === student.student_id)) readerStudents.value.push(student)
  readerReportSessionId.value = reportSessionId
  readerStudentId.value = student.student_id
  selectedStudent.value = null
}
function closePersonalReport(studentId: number) {
  readerStudentId.value = null
  highlightedStudentId.value = studentId
  const student = results.value?.students.find(s => s.student_id === studentId)
  if (student) {
    const reportButton = matrixScroller.value?.querySelector<HTMLElement>(
      `tr[data-student-id="${studentId}"] .personal-report-status`,
    )
    const returnTarget = reportButton ?? drawerTrigger ?? matrixScroller.value
    openStudentDrawer(student)
    drawerTrigger = returnTarget
  }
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
watch(results, () => {
  const pending = resultsStore.reportReturn
  if (!pending || pending.sessionId !== sessionStore.selectedSessionId) return
  const student = results.value?.students.find(s => s.student_id === pending.studentId)
  if (!student) return
  // 能进入复核说明此前已在读正文；未生成时恢复数据版，已有叙述由阅读器切回分析版。
  openPersonalReport(student, pending.reportSessionId)
  resultsStore.reportReturn = null
}, {flush: 'post', immediate: true})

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
    finishViewRestoration()
    const saved = resultsStore.viewState
    pendingRestoration = saved?.sessionId === sessionId && saved.fullPath === route.fullPath ? saved : null
    search.value = { text: pendingRestoration?.searchQuery ?? '', studentId: pendingRestoration?.searchStudentId ?? null }
    selectedClass.value = pendingRestoration?.selectedClass ?? null
    matrixSort.value = pendingRestoration
      ? { ...pendingRestoration.matrixSort }
      : { key: 'student', direction: 'ascending', questionId: null }
    if (sessionId === null) {
      resultsStore.reset()
      return
    }
    void resultsStore.ensure(sessionId)
  },
  { immediate: true },
)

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
  if (filter === 'complete') {
    return student.ungraded_count === 0 && student.failed_count === 0
  }
  if (filter === 'needs_review') return student.needs_review_count > 0
  if (filter === 'incomplete') return student.ungraded_count > 0
  return student.failed_count > 0
}

function selectTab(tab: ResultsTab): void {
  const query: Record<string, string> = {
    tab,
    ...selectedSessionQuery(),
  }
  if (
    (activeTab.value === 'analysis' || activeTab.value === 'lesson')
    && (tab === 'analysis' || tab === 'lesson')
  ) {
    const className = stringQuery(route.query.class)
    const question = stringQuery(route.query.question)
    if (className) query.class = className
    if (question) query.question = question
  }
  void router.replace({ path: '/results', query })
}

function changeLessonClass(className: string): void {
  void router.push({ query: { ...route.query, class: className || undefined } })
}

function selectDetailFilter(filter: DetailFilter): void {
  const next = filter !== 'all' && filter === activeFilter.value ? 'all' : filter
  void router.replace({
    path: '/results',
    query: {
      tab: 'details',
      ...selectedSessionQuery(),
      ...(next === 'all' ? {} : { filter: next }),
    },
  })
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
  matrixCollapsed.value = (event.target as HTMLElement).scrollTop > 8
  syncMatrixViewport()
}

function scrollToTop(): void {
  const behavior = preferredScrollBehavior()
  matrixScroller.value?.scrollTo({ top: 0, left: 0, behavior })
  resultsPage.value?.parentElement?.scrollTo({ top: 0, behavior })
}

const matrixHasAiScores = computed(() => (results.value?.students ?? []).some(
  (student) => student.items.some((item) => item.score_status === 'ai_ready' || item.score_status === 'ai_review'),
))

function shortScoreStatusLabel(status: ResultsScoreStatus): string {
  if (status === 'ai_ready') return ''
  if (status === 'teacher_final') return matrixHasAiScores.value ? '教师' : ''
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
    result = (left.student_code ?? '').localeCompare(
      right.student_code ?? '',
      'zh-CN',
      { numeric: true, sensitivity: 'base' },
    )
      || left.student_name.localeCompare(right.student_name, 'zh-CN')
      || left.student_id - right.student_id
  } else if (sort.key === 'total') {
    return compareOptionalRates(
      studentTotalRate(left),
      studentTotalRate(right),
      sort.direction,
    )
  } else {
    return compareOptionalRates(
      resolvedItemRate(itemFor(left, sort.questionId ?? '')),
      resolvedItemRate(itemFor(right, sort.questionId ?? '')),
      sort.direction,
    )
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

function studentTotalRate(student: ResultsCenterStudent): number | null {
  return student.max_score > 0 ? student.current_score / student.max_score : null
}

function resolvedItemRate(item: ResultsCenterItem | null): number | null {
  if (
    !item
    || !['ai_ready', 'teacher_final'].includes(item.score_status)
    || item.score_awarded === null
    || item.max_score <= 0
  ) return null
  return item.score_awarded / item.max_score
}

function heatStyle(rate: number | null): Record<string, string> | undefined {
  if (rate === null) return undefined
  const bounded = Math.max(0, Math.min(1, rate))
  const hue = Math.round(7 + bounded * 126)
  return {
    backgroundColor: `hsl(${hue} 52% 88%)`,
    color: 'var(--color-text-primary)',
  }
}

function totalHeatStyle(
  student: ResultsCenterStudent,
): Record<string, string> | undefined {
  if (student.ungraded_count > 0 || student.failed_count > 0) return undefined
  return heatStyle(studentTotalRate(student))
}

function questionHeatStyle(
  student: ResultsCenterStudent,
  questionId: string,
): Record<string, string> | undefined {
  return heatStyle(resolvedItemRate(itemFor(student, questionId)))
}

function itemFor(
  student: ResultsCenterStudent,
  questionId: string,
): ResultsCenterItem | null {
  return studentItemIndex.value.get(student.student_id)?.get(questionId) ?? null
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
): void {
  resetPaperRefresh()
  drawerTrigger = event?.currentTarget instanceof HTMLElement
    ? event.currentTarget
    : null
  drawerItemKey.value = itemKey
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
  className: string | null,
): void {
  const query: Record<string, string> = {
    tab: 'analysis',
    ...selectedSessionQuery(),
  }
  if (questionId) query.question = questionId
  if (className) query.class = className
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
  const trigger = drawerTrigger
  resetPaperRefresh()
  selectedStudent.value = null
  drawerItemKey.value = null
  drawerTrigger = null
  if (restoreFocus && trigger) void nextTick(() => trigger.focus())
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
        <span v-if="results">{{ results.session_name }}</span>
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
              align="end"
              :side-offset="8"
              :collision-padding="8"
              @interact-outside="guardExportPopoverClose"
              @escape-key-down="guardExportPopoverClose"
            >
              <FileCenterView ref="fileCenterRef" embedded variant="popover" />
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
    />

    <CauseAnalysisPanel
      v-else-if="activeTab === 'causes'"
      :session-id="sessionStore.selectedSessionId"
      :revision="resultsStore.analysisRevision"
    />

    <template v-else-if="activeTab === 'lesson'">
      <ReviewLessonWorkspace
        :session-id="sessionStore.selectedSessionId"
        :class-name="lessonClassName"
        :class-names="lessonClassNames"
        :focus-question="lessonFocusQuestion"
        :student-name="lessonStudentName"
        @change-class="changeLessonClass"
      />
    </template>

    <PaperReviewPanel
      v-else-if="activeTab === 'paper'"
      :session-id="sessionStore.selectedSessionId"
      :revision="resultsStore.analysisRevision"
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

        <StatePanel v-if="results.students.length === 0" kind="empty" title="当前考试还没有可展示的成绩" />

        <ResultsOverviewPanel
          v-else-if="activeTab === 'overview'"
          :results="results"
          :session-id="results.session_id"
          :revision="resultsStore.analysisRevision"
          :scope="overviewScope"
          @open-student="openStudentById"
          @open-question="openQuestionInAnalysis"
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
                <div class="results-conclusion__line" aria-label="成绩概况">
                <button
                  type="button"
                  class="results-chip"
                  :aria-pressed="activeFilter === 'complete'"
                  @click="selectDetailFilter('complete')"
                >
                  成绩完整 {{ summary?.complete_student_count }}/{{ summary?.student_count }} 人
                </button>
                <span class="results-conclusion__stats">
                  平均 {{ formatScore(summary?.average_score ?? null) }} ·
                  最高 {{ formatScore(summary?.highest_score ?? null) }} ·
                  最低 {{ formatScore(summary?.lowest_score ?? null) }}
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
                <span v-else class="results-conclusion__done">阅卷已全部完成</span>
                </div>
              </div>
            </Transition>

            <div class="results-filter-bar" aria-label="学生成绩筛选">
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
                只看待处理学生
              </button>
              <button type="button" class="results-filter-chip" :aria-pressed="activeFilter === 'reports'"
                :class="{'is-active': activeFilter === 'reports'}" @click="selectDetailFilter('reports')">
                报告未生成或可更新（{{ reportsNeedGeneration }}）
              </button>
              <button
                v-if="activeFilter !== 'all'"
                type="button"
                class="results-filter-chip"
                :aria-label="`清除筛选：${DETAIL_FILTER_LABELS[activeFilter]}`"
                @click="selectDetailFilter('all')"
              >
                {{ activeFilter === 'reports' ? '清除筛选' : DETAIL_FILTER_LABELS[activeFilter] }} ×
              </button>
              <span>显示 {{ visibleStudents.length }}/{{ studentsInClass.length }} 人</span>
            </div>
          </div>

          <p v-if="personalStateError" class="personal-report-help">{{ personalStateError }} <AppButton variant="secondary" size="small" @click="refreshPersonalStates">重试</AppButton></p>
          <div
            ref="matrixScroller"
            class="results-matrix-wrap app-heat-table-wrap"
            tabindex="0"
            aria-label="逐题成绩表，可横向滚动"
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
                      学生 <span aria-hidden="true">{{ matrixSortArrow('student') }}</span>
                    </button>
                  </th>
                  <th
                    scope="col"
                    class="results-matrix__total"
                    :aria-sort="matrixAriaSort('total')"
                  >
                    <button type="button" class="results-matrix__sort" @click="setMatrixSort('total')">
                      当前总分 <span aria-hidden="true">{{ matrixSortArrow('total') }}</span>
                    </button>
                  </th>
                  <th
                    v-for="question in matrixQuestions"
                    :key="question.question_id"
                    scope="col"
                    :aria-sort="matrixAriaSort('question', question.question_id)"
                  >
                    <button
                      type="button"
                      class="results-matrix__sort"
                      :title="question.combined_group ? '这几题合起来给一个总分' : question.combined_member ? '本题并入合并给分组' : undefined"
                      @click="setMatrixSort('question', question.question_id)"
                    >
                      <strong>{{ question.question_id }}</strong>
                      <i aria-hidden="true">{{ matrixSortArrow('question', question.question_id) }}</i>
                    </button>
                    <span v-if="question.combined_member" class="results-matrix__combined-note">
                      并入合并给分
                    </span>
                    <span v-else>
                      {{ question.combined_group ? '合并给分 · ' : '' }}均分 {{ formatScore(question.average_score) }}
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
                  :aria-rowindex="matrixRange.start + index + 2" :class="{'personal-report-highlight': highlightedStudentId === student.student_id}">
                  <th scope="row" class="results-matrix__identity">
                    <button type="button" @click="openStudentDrawer(student, $event)">
                      <span class="results-matrix__name"><strong class="app-action-label">{{ student.student_name }}</strong><em v-if="studentRankText(student)" class="results-matrix__rank" :title="studentRankTitle(student) ?? undefined">{{ studentRankText(student) }}</em></span>
                      <span>{{ student.student_code || '无学号' }}<template v-if="student.class_name"> · {{ student.class_name }}</template></span>
                    </button>
                    <span v-if="isImportSession" class="personal-report-unavailable"
                      title="导入的考试不生成个人报告">导入无报告</span>
                    <button v-else-if="reportState(student) && reportState(student)?.status !== 'unavailable'"
                      type="button" :class="['personal-report-status', `personal-report-status--${reportState(student)?.status}`]"
                      :aria-label="reportLabel(student)" :title="reportLabel(student)" @click="openPersonalReport(student)">
                      {{ reportState(student)?.status === 'current' || reportState(student)?.status === 'old_prompt' ? '✓' : reportState(student)?.status === 'stale' ? '↻' : '○' }}
                    </button>
                    <span v-else-if="reportState(student)?.status === 'unavailable'" class="personal-report-unavailable" :title="reportState(student)?.reason ?? ''">{{ reportState(student)?.reason === '缺考' ? '缺考' : '不可生成' }}</span>
                  </th>
                  <td
                    class="results-matrix__total"
                    :style="totalHeatStyle(student)"
                  >
                    <strong>
                      {{ currentTotalPrefix(student) }}{{ formatScore(student.current_score) }}
                      <small>/ {{ formatScore(student.max_score) }}</small>
                    </strong>
                    <span v-if="studentIssueText(student)">{{ studentIssueText(student) }}</span>
                  </td>
                  <td
                    v-for="question in matrixQuestions"
                    :key="question.question_id"
                    class="results-matrix__score"
                    :style="questionHeatStyle(student, question.question_id)"
                  >
                    <button
                      v-if="itemFor(student, question.question_id)"
                      type="button"
                      :data-status="itemFor(student, question.question_id)!.score_status"
                      :title="scoreStatusLabel(itemFor(student, question.question_id)!.score_status)"
                      :aria-label="`${student.student_name}，${question.question_id}，${scoreStatusLabel(itemFor(student, question.question_id)!.score_status)}，得分 ${formatScore(itemFor(student, question.question_id)!.score_awarded)}，查看作答`"
                      @click="openStudentDrawer(student, $event, itemFor(student, question.question_id)!.review_item_id)"
                    >
                      <strong>{{ formatScore(itemFor(student, question.question_id)!.score_awarded) }}</strong>
                      <span v-if="shortScoreStatusLabel(itemFor(student, question.question_id)!.score_status)">{{ shortScoreStatusLabel(itemFor(student, question.question_id)!.score_status) }}</span>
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
          <StatePanel v-if="visibleStudents.length === 0" kind="empty" compact title="没有符合当前筛选条件的学生。" />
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
        :show-close="false"
        :aria-describedby="undefined"
        @open-auto-focus="focusDrawerClose"
      >
        <template v-if="selectedStudent">
          <SheetHeader class="results-drawer__header">
            <div class="results-drawer__headline">
              <SheetTitle as="h2">{{ selectedStudent.student_name }}</SheetTitle>
              <p>
                {{ selectedStudent.student_code || '未填写学号' }}
                <template v-if="selectedStudent.class_name"> · {{ selectedStudent.class_name }}</template>
              </p>
            </div>
            <div class="results-drawer__total">
              <span>{{ currentTotalPrefix(selectedStudent) }}总分</span>
              <strong>
                {{ formatScore(selectedStudent.current_score) }}
                <small>/ {{ formatScore(selectedStudent.max_score) }}</small>
              </strong>
              <em v-if="studentRankText(selectedStudent)">{{ studentRankText(selectedStudent) }}</em>
              <em v-if="studentIssueText(selectedStudent)">{{ studentIssueText(selectedStudent) }}</em>
            </div>
            <div class="results-drawer__actions">
              <AppButton v-if="!isImportSession && drawerReportAction" size="small" @click="openPersonalReport(selectedStudent)">
                {{ drawerReportAction }}
              </AppButton>
              <AppButton v-if="!isImportSession && selectedStudent.items.some(item => item.result_id !== null)"
                size="small" @click="paperAssignmentTools?.openUnlink(selectedStudent)">解除错误关联</AppButton>
              <SheetClose as-child>
                <AppIconButton size="small" label="关闭" icon="close" />
              </SheetClose>
            </div>
            <p v-if="!isImportSession && (drawerReport?.read_error || drawerReportNote)" class="results-drawer__report-note">
              {{ drawerReport?.read_error }} {{ drawerReportNote }}
            </p>
          </SheetHeader>
          <FeedbackBanner v-if="paperRefresh === 'failed'" tone="warning"
            :title="paperSaved ? '此份评分已保存。页面暂时无法刷新。' : '答卷评分暂时无法读取。'"
            action-label="重新读取" @action="retryStudentPaperRead" />
          <FeedbackBanner v-else-if="paperSaved" tone="success"
            :description="paperRefresh === 'loading' ? '此份评分已保存，正在刷新。' : '此份评分已保存。'" />
          <StudentPaperPanel
            v-if="results"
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
        </template>
      </SheetContent>
    </Sheet>
    <PersonalReportReader v-if="readerStudentId !== null && sessionStore.selectedSessionId !== null"
      :students="readerStudents" :report-states="personalStates" :student-id="readerStudentId" :session-id="sessionStore.selectedSessionId"
      :report-session-id="readerReportSessionId" :volume-id="sessionStore.currentSession?.curriculum_volume_id"
      :import-session="isImportSession"
      :revision="resultsStore.reportRevision"
      @close="closePersonalReport" @review="reviewFromPersonalReport" />
  </section>
</template>

<style scoped>
.results-matrix .results-matrix__spacer > td{padding:0;border:0;background:transparent}
.personal-report-status{display:inline-flex!important;width:26px!important;min-width:26px;height:26px;align-items:center;justify-content:center;vertical-align:top;margin-left:6px;border-radius:5px!important;font-size:var(--font-size-body)!important;padding:0!important}
.results-matrix tbody .results-matrix__identity > button:not(.personal-report-status){display:inline-grid;width:calc(100% - 32px);vertical-align:top}
.personal-report-status--current,.personal-report-status--old_prompt{color:var(--color-success)!important;background:var(--color-success-subtle)!important}.personal-report-status--stale{color:var(--color-warning)!important;background:var(--color-warning-subtle)!important}.personal-report-status--missing{color:var(--color-text-muted)!important;background:var(--color-bg-subtle)!important}
.personal-report-unavailable{font-size:var(--font-size-caption);color:var(--color-text-muted);margin-left:4px}.personal-report-help{color:var(--color-text-muted);font-size:var(--font-size-caption);margin:5px 20px 12px}.personal-report-highlight{outline:2px solid var(--color-accent);outline-offset:-2px}
</style>
