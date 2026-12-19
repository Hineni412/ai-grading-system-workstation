<script setup lang="ts">
import { diagnosisRead, questionRead, rateCompare } from './entry-reads'
import { ArrowLeft, ChevronLeft, ChevronRight, Columns2, FileSearch, GitCompareArrows, Maximize2, Rows3 } from '@lucide/vue'
import '../../styles/diagnosis.css'
import { vContentChange } from '../../lib/utils'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import { useRoute, useRouter } from 'vue-router'

import {
  classAnalysisApi,
  type ClassAnalysisQuestion,
  type ClassAnalysisResponse,
  type ClassCauseEvidence,
  type ClassCause,
} from '../../api/class-analysis'
import type { ResultsCenterStudent } from '../../api/results-center'
import { useEventListener } from '@vueuse/core'
import AppDialog from '../design-system/AppDialog.vue'
import { jobApi, TERMINAL_JOB_STATUSES, type JobResponse } from '../../api/jobs'
import { formatPercent, formatScore } from '../../lib/format'
import { useJobStore } from '../../stores/jobs'
import { useResultsCenterStore } from '../../stores/results-center'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import StatePanel from '../design-system/StatePanel.vue'
import ReviewAnswerPanel from '../review/ReviewAnswerPanel.vue'
import DiagnosisAnswer from './DiagnosisAnswer.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { answerCause, causeKey, causeSnippet, leadingIssue, studentsForCause } from './diagnosis-issues'
import {
  combinedGroupMembers,
  groupStructureFor,
  scoreStructureFor,
  subQuestionOf,
  subQuestionLabelFor,
} from './results-overview'
import {
  cachedClassAnalysis,
  rememberClassAnalysis,
} from './class-analysis-cache'
import { suggestedQuestions } from './results-guide'
import { isAnswerState } from './mechanisms'
import type { CauseLink } from './results-navigation'
import { useFindings, useScoredFindings } from './useFindings'
import FindingExamples from './FindingExamples.vue'
import QuestionEvidence from './QuestionEvidence.vue'

const props = defineProps<{
  sessionId: number | null
  focusQuestion?: string | null
  initialClass?: string | null
  importSession?: boolean
  revision?: number
  pipelineJob?: JobResponse | null
}>()

const emit = defineEmits<{
  openCause: [link: CauseLink]
  openStudent: [studentId: number, itemKey: string, event: MouseEvent]
}>()

const IMPORT_CHOICE_TYPES = new Set(['choice', 'single_choice'])

type QuestionRecord = ClassAnalysisQuestion['records'][number]

const route = useRoute()
const router = useRouter()
const jobStore = useJobStore()
const resultsStore = useResultsCenterStore()
const analysis = ref<ClassAnalysisResponse | null>(null)
const selectedClass = ref(props.initialClass ?? '')
const listRoot = ref<HTMLElement | null>(null)
type SortMode = 'rate' | 'type' | 'number'
const sortMode = ref<SortMode>('rate')
const wholePaper = ref(false)
const paperFilter = { all: true, sort: 'rate' as SortMode }
const questionFilter = { all: false, sort: 'rate' as SortMode }
const showOriginal = ref(false)
const detailBody = ref<HTMLElement | null>(null)
const paperList = ref<HTMLElement | null>(null)
const outcome = ref<HTMLElement | null>(null)
let savedQuestionScroll = 0
let savedOutcomeScroll = 0
const allQuestions = ref(false)
const loadState = ref<'idle' | 'loading' | 'refreshing' | 'ready' | 'error'>('idle')
const errorMessage = ref('')
const questionDetail = ref<ClassAnalysisQuestion | null>(null)
const questionDetailState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
let questionController: AbortController | null = null
let questionReadKey: string | null = null
let loadGeneration = 0
let loadController: AbortController | null = null
const expandedBands = ref(new Set<string>())
const expandedCauses = ref(new Set<string>())
// 打开的 <details> 键；证据内容只在打开时渲染，减少长卷面的常驻 DOM。
const openDetails = ref(new Set<string>())
const causeSelection = ref<{
  questionId: string; key: string; studentId?: number; partnerId?: number; paired: boolean
} | null>(null)
let causeTrigger: HTMLElement | null = null
const referenceTarget = ref<HTMLElement | null>(null)
const firstLossTarget = ref<HTMLElement | null>(null)
const activeJobId = computed(() => analysis.value?.active_job_id ?? null)

const activeJob = computed(() => (
  props.pipelineJob ?? (activeJobId.value === null ? null : jobStore.jobs[activeJobId.value] ?? null)
))

const generating = computed(() => {
  if (activeJob.value) return !TERMINAL_JOB_STATUSES.has(activeJob.value.status)
  return analysis.value?.status === 'generating'
})

const data = computed(() => analysis.value?.data ?? null)
const causeAnalysis = computed(() => analysis.value?.cause_analysis ?? null)
const causeStatus = computed(() => {
  const state = causeAnalysis.value
  if (generating.value) return { label: 'AI 整理中…', description: '整理完成后会自动更新。' }
  const organizeTip = analysis.value?.auto_generate === false
    ? '点页面顶部「AI 整理」。'
    : '复核完成后自动整理，或点页面顶部「AI 整理」。'
  if (!state || state.status === 'not_generated') {
    return { label: '单题讲评待生成', description: `当前按步骤和失误机制展示。${organizeTip}` }
  }
  const notes: string[] = []
  if (state.failed_update_question_ids.length) {
    notes.push(`${state.failed_update_question_ids.join('、')} 更新失败，仍显示已保存的错因。需要再更新时，请勾选「更新本场已保存结果」。`)
  }
  const failedWithoutResult = state.failed_question_ids.filter(id => !state.failed_update_question_ids.includes(id))
  if (failedWithoutResult.length) {
    notes.push(`${failedWithoutResult.join('、')} 整理未完成，按步骤和失误机制展示。点「AI 整理」可重新处理。`)
  }
  if (state.question_states.stale) {
    notes.push(`${state.question_states.stale} 道题需要更新，仍显示已保存的错因。`)
  }
  if (notes.length === 0 && state.status === 'partial') {
    notes.push(`${state.pending_questions} 道题按步骤和失误机制展示。${organizeTip}`)
  }
  if (notes.length === 0) return null
  const label = state.failed_question_ids.length || state.failed_update_question_ids.length
    ? '错因整理未完成'
    : state.question_states.stale ? '有错因待更新' : '部分单题讲评待生成'
  return { label, description: notes.join(' ') }
})
const diagnosticQuestions = computed(() => {
  const questions = (data.value?.questions ?? []).map((question) => (
    question.question_id === questionDetail.value?.question_id
      ? { ...questionDetail.value, key_steps: questionDetail.value.key_steps ?? question.key_steps }
      : question
  ))
  return questions.map((question) => {
      const sub = subQuestionLabelFor(question.question_id, question.stem_summary, questions)
      const limits = [0, Number((question.max_score / 3).toFixed(2)), Number((question.max_score * 2 / 3).toFixed(2)), question.max_score]
      const records = [...question.records].sort((a, b) => (b.score ?? -1) - (a.score ?? -1))
      const bands = [2, 1, 0].map((index) => ({
        key: `${question.question_id}:${index}`,
        label: `${formatScore(limits[index]!)}–${formatScore(limits[index + 1]!)} 分`,
        description: `${formatScore(limits[index]!)} 分及以上、不足 ${formatScore(limits[index + 1]!)} 分`,
        records: records.filter((record) => record.score !== null && record.score >= limits[index]! && record.score < limits[index + 1]!),
      }))
      const unscored = records.filter((record) => record.score === null)
      if (unscored.length) bands.push({ key: `${question.question_id}:unscored`, label: '未记分', description: '尚未记录本题得分', records: unscored })
      const structuredCauses = question.causes_legacy === false || question.causes?.some((cause) => cause.kind !== undefined)
      const groupedCauses = (question.causes ?? []).filter(cause => !isAnswerState(cause.reason))
      if (structuredCauses && question.cause_review?.uncertain.length) groupedCauses.push({
        kind: 'review', reason: '错因待明确', count: evidenceStudentCount(question.cause_review.uncertain),
        evidence: question.cause_review.uncertain,
      })
      const kinds = [
        ['legacy', question.causes_legacy ? '历史讲评' : '逐生表现'],
        ['error', '数学与单位错误'], ['process', '过程与表达缺项'],
        ['carry_forward', '前问错误延续'], ['review', '需要核对'],
      ] as const
      const causeSections = kinds.map(([kind, label]) => {
        const causes = groupedCauses.filter((cause) => (cause.kind ?? 'legacy') === kind).sort((a, b) => b.count - a.count)
        const count = causes.every((cause) => cause.evidence?.length)
          ? evidenceStudentCount(causes.flatMap((cause) => cause.evidence ?? [])) : null
        const byCategory = new Map<string, ClassCause[]>()
        for (const cause of causes) {
          if (!cause.category) continue
          byCategory.set(cause.category, [...(byCategory.get(cause.category) ?? []), cause])
        }
        const categoryText = byCategory.size ? [...byCategory.entries()]
          .map(([category, entries]) => `${category} ${
            entries.every((cause) => cause.evidence?.length)
              ? evidenceStudentCount(entries.flatMap((cause) => cause.evidence ?? []))
              : entries.reduce((total, cause) => total + cause.count, 0)
          }`).join(' · ') : null
        const firstCategory = causes[0]?.category
        const sharedCategory = causes.every((cause) => cause.category === firstCategory) ? firstCategory : undefined
        return { kind, label, key: `${question.question_id}:${kind}`, causes, count, categoryText, sharedCategory }
      }).filter((section) => section.causes.length)
      return {
        ...question,
        // 本题满分减人均得分，仅用于题型分组排序。
        avgLoss: typeof question.class_avg === 'number'
          ? question.max_score - question.class_avg
          : null,
        subIndex: sub?.index ?? null,
        subParentStem: sub?.parentStem ?? null,
        causeSections,
        structuredCauses,
        importNoCauses: Boolean(props.importSession)
          && !IMPORT_CHOICE_TYPES.has(String(question.question_type ?? '')),
        scoreBands: bands.map((band) => ({ ...band, share: records.length ? Number((band.records.length / records.length * 100).toFixed(1)) : 0 })),
        causes: [...(question.causes ?? [])].sort((a, b) => b.count - a.count),
      }
    })
})

const naturalQuestionCompare = (
  a: { question_id: string }, b: { question_id: string },
) => a.question_id.localeCompare(b.question_id, 'zh-CN', { numeric: true })

const suggested = computed(() => suggestedQuestions(diagnosticQuestions.value))
const showingAll = computed(() => allQuestions.value || !suggested.value.length)
const inRange = computed(() => showingAll.value ? diagnosticQuestions.value : suggested.value)
function showSuggested() {
  causeSelection.value = null
  allQuestions.value = false
  const current = selectedQuestionId.value
  if (current && requestedQuestionId.value !== current) selectQuestion(current)
}

// 组按组内人均丢分之和降序，组内按卷面题序，未关联题型在最后。
const typeGroups = computed(() => {
  const questions = inRange.value
  if (!questions.some((question) => question.primary_type)) return null
  const groups = new Map<string, { name: string; questions: typeof questions; lossSum: number }>()
  for (const question of questions) {
    const name = question.primary_type || '未关联题型'
    const group = groups.get(name) ?? { name, questions: [] as typeof questions, lossSum: 0 }
    group.questions.push(question)
    group.lossSum += question.avgLoss ?? 0
    groups.set(name, group)
  }
  const list = [...groups.values()].sort(
    (a, b) => b.lossSum - a.lossSum || a.name.localeCompare(b.name, 'zh-CN'),
  )
  const untyped = list.findIndex((group) => group.name === '未关联题型')
  if (untyped >= 0) list.push(list.splice(untyped, 1)[0]!)
  for (const group of list) group.questions.sort(naturalQuestionCompare)
  return list
})

const sortedQuestions = computed(() => {
  const questions = inRange.value
  if (sortMode.value === 'type') {
    if (typeGroups.value !== null) {
      return typeGroups.value.flatMap((group) => group.questions)
    }
    return [...questions].sort(naturalQuestionCompare)
  }
  return [...questions].sort(sortMode.value === 'number' ? naturalQuestionCompare : rateCompare)
})

// 列表按分组渲染；未关联题型或普通排序时只有一组、无组头。
const listGroups = computed(() => {
  if (sortMode.value === 'type' && typeGroups.value !== null) {
    return typeGroups.value.map((group) => ({
      key: `type:${group.name}`,
      header: `${group.name} · ${group.questions.length} 题`,
      questions: group.questions,
    }))
  }
  return [{ key: 'all', header: null, questions: sortedQuestions.value }]
})

const hotspots = computed(() => data.value?.step_diagnosis?.hotspots ?? [])
const requestedQuestionId = computed(() => {
  const query = route.query.question
  return (typeof query === 'string' && query.length > 0 ? query : null) ?? props.focusQuestion ?? null
})

// 只用导航目标和整卷题目判断跨范围定位。切题时清空旧题详情不能覆盖用户刚选的范围。
watch([requestedQuestionId, () => data.value?.questions], ([requested, questions]) => {
  if (requested && questions?.some(q => q.question_id === requested && q.class_rate >= .6)) allQuestions.value = true
}, { immediate: true })
watch(() => props.sessionId, () => {
  wholePaper.value = false
  questionFilter.all = false
  paperFilter.all = true
  sortMode.value = questionFilter.sort = paperFilter.sort = 'rate'
}, { flush: 'sync' })
watch([() => props.sessionId, selectedClass], () => { allQuestions.value = wholePaper.value }, { flush: 'sync' })

const selectedQuestionId = computed(() => {
  const list = sortedQuestions.value
  const requested = requestedQuestionId.value
  if (requested !== null && list.some((question) => question.question_id === requested)) return requested
  return list[0]?.question_id ?? null
})

const selectedQuestion = computed(() => (
  sortedQuestions.value.find((question) => question.question_id === selectedQuestionId.value) ?? null
))
const questionIndex = computed(() => sortedQuestions.value.findIndex(item => item.question_id === selectedQuestionId.value))

function moveQuestion(delta: number) {
  const target = sortedQuestions.value[questionIndex.value + delta]
  if (target) selectQuestion(target.question_id)
}
const selectedSubQuestion = computed(() => subQuestionOf(selectedQuestionId.value ?? ''))

const activeCause = computed(() => {
  const request = causeSelection.value
  const question = selectedQuestion.value
  if (!request || !question || question.question_id !== request.questionId
      || questionDetail.value?.question_id !== request.questionId) return null
  return question.causeSections.flatMap(section => section.causes)
    .find(cause => causeKey(cause) === request.key)
    ?? question.answer_distribution?.groups.map(answerCause).find(cause => causeKey(cause) === request.key)
    ?? null
})

const activeCauseStudents = computed(() => activeCause.value && selectedQuestion.value
  ? studentsForCause(selectedQuestion.value, activeCause.value)
  : [])

const causeStudent = computed(() => activeCauseStudents.value.find(
  student => student.student_id === causeSelection.value?.studentId,
) ?? activeCauseStudents.value[0])
const comparing = computed(() => !!causeSelection.value?.paired && activeCauseStudents.value.length > 1)
const visibleStudents = computed(() => {
  const left = causeStudent.value
  if (!comparing.value) return [left]
  const others = activeCauseStudents.value.filter(student => student !== left)
  return [left, others.find(student => student.student_id === causeSelection.value?.partnerId) ?? others[0]]
})

function selectCause(cause: ClassCause, event: MouseEvent, paired = comparing.value) {
  const questionId = selectedQuestionId.value
  if (!questionId || !cause.evidence?.length) return
  const key = causeKey(cause)
  if (causeSelection.value?.key === key) {
    if (paired && !comparing.value) causeSelection.value.paired = true
    else returnToQuestion()
    return
  }
  if (!causeSelection.value) {
    savedQuestionScroll = detailBody.value?.scrollTop ?? 0
    savedOutcomeScroll = outcome.value?.scrollTop ?? 0
  }
  causeTrigger = event.currentTarget as HTMLElement
  causeSelection.value = { questionId, key, paired }
  selectQuestion(questionId)
  if (detailBody.value) detailBody.value.scrollTop = 0
}

function selectCauseStudent(studentId: number, side = comparing.value ? 1 : 0) {
  const selection = causeSelection.value
  if (!selection || (comparing.value && visibleStudents.value[1 - side]?.student_id === studentId)) return
  if (side === 0) {
    if (comparing.value) selection.partnerId = visibleStudents.value[1]?.student_id
    selection.studentId = studentId
  } else selection.partnerId = studentId
  if (detailBody.value) detailBody.value.scrollTop = 0
}

function moveStudent(side: number, delta: number) {
  const list = activeCauseStudents.value
  const current = visibleStudents.value[side]
  if (!current || list.length <= visibleStudents.value.length) return
  let index = list.indexOf(current)
  do { index = (index + delta + list.length) % list.length }
  while (list[index] === visibleStudents.value[1 - side])
  selectCauseStudent(list[index]!.student_id, side)
}

function nextPair() {
  const list = activeCauseStudents.value
  if (!causeSelection.value || list.length <= 2 || !causeStudent.value) return
  // 先选当前两份之外的学生。只有三人时轮流保留一份。
  const offset = list.indexOf(visibleStudents.value[1]!) + 1
  const rotated = [...list.slice(offset), ...list.slice(0, offset)]
  const next = rotated.filter(student => !visibleStudents.value.includes(student))
  causeSelection.value.studentId = next[0]!.student_id
  causeSelection.value.partnerId = (next[1] ?? causeStudent.value).student_id
  if (detailBody.value) detailBody.value.scrollTop = 0
}

function returnToQuestion() {
  causeSelection.value = null
  const trigger = causeTrigger
  causeTrigger = null
  void nextTick(() => {
    if (detailBody.value) detailBody.value.scrollTop = savedQuestionScroll
    if (outcome.value) outcome.value.scrollTop = savedOutcomeScroll
    trigger?.focus({ preventScroll: true })
  })
}

watch(selectedQuestionId, id => {
  if (causeSelection.value?.questionId !== id) {
    causeSelection.value = null
    causeTrigger = null
  }
  if (outcome.value) outcome.value.scrollTop = 0
  showOriginal.value = false
  if (detailBody.value) detailBody.value.scrollTop = 0
})

watch([() => props.sessionId, selectedClass, () => props.revision], () => {
  causeSelection.value = null
  causeTrigger = null
  showOriginal.value = false
})

function selectQuestion(questionId: string): void {
  if (questionId === selectedQuestionId.value && route.query.question === questionId) return
  void router.replace({ query: { ...route.query, question: questionId } })
}

function changeView(paper: boolean, questionId = selectedQuestionId.value) {
  if (causeSelection.value) returnToQuestion()
  if (wholePaper.value !== paper) {
    const current = wholePaper.value ? paperFilter : questionFilter
    const target = paper ? paperFilter : questionFilter
    current.all = allQuestions.value
    current.sort = sortMode.value
    wholePaper.value = paper
    allQuestions.value = target.all || !suggested.value.some(item => item.question_id === questionId)
    sortMode.value = target.sort
  }
  if (questionId) selectQuestion(questionId)
  void nextTick(() => { if (questionId) revealQuestion(questionId) })
}

function sortQuestions(mode: SortMode) {
  const current = selectedQuestionId.value
  sortMode.value = mode
  if (current && selectedQuestionId.value !== current) selectQuestion(current)
}

function listRowFor(questionId: string): HTMLElement | null {
  const root = wholePaper.value ? paperList.value : listRoot.value
  return [...(root?.querySelectorAll<HTMLElement>('[data-question-id]') ?? [])]
    .find((element) => element.dataset.questionId === questionId) ?? null
}

function revealQuestion(questionId: string) {
  const row = listRowFor(questionId)
  const list = row?.closest<HTMLElement>('.class-analysis__list-items, .diagnosis-table__scroll')
  if (!row || !list) return
  const bounds = list.getBoundingClientRect()
  const top = bounds.top + (list.querySelector('thead')?.getBoundingClientRect().height ?? 0)
  const rect = row.getBoundingClientRect()
  if (rect.top < top) list.scrollTop += rect.top - top
  else if (rect.bottom > bounds.bottom) list.scrollTop += rect.bottom - bounds.bottom
}

watch([selectedQuestionId, sortMode, showingAll], async ([questionId]) => {
  await nextTick()
  if (questionId) revealQuestion(questionId)
})

watch(
  [selectedQuestionId, selectedClass, () => props.sessionId, analysis],
  ([questionId, className, sessionId]) => {
    if (analysis.value === null || loadState.value === 'loading') return
    if (questionId === null || sessionId === null) clearQuestionDetail()
    else void loadQuestionDetail(sessionId, className, questionId)
  },
)

function clearQuestionDetail(): void {
  questionController?.abort()
  questionController = null
  questionReadKey = null
  questionDetail.value = null
  questionDetailState.value = 'idle'
}

async function loadQuestionDetail(sessionId: number, className: string, questionId: string): Promise<void> {
  const key = JSON.stringify([loadGeneration, sessionId, className, questionId])
  if (key === questionReadKey) return
  clearQuestionDetail()
  questionReadKey = key
  const controller = new AbortController()
  questionController = controller
  questionDetailState.value = 'loading'
  try {
    const response = await questionRead.read(controller.signal, sessionId, className, questionId, Boolean(props.importSession))
    if (controller.signal.aborted) return
    questionDetail.value = response.data?.questions.find((question) => question.question_id === questionId) ?? null
    questionDetailState.value = questionDetail.value ? 'ready' : 'error'
  } catch {
    if (!controller.signal.aborted) questionDetailState.value = 'error'
  }
}

function retryQuestionDetail() {
  if (props.sessionId === null || selectedQuestionId.value === null) return
  questionReadKey = null
  void loadQuestionDetail(props.sessionId, selectedClass.value, selectedQuestionId.value)
}

function onListKeydown(event: KeyboardEvent): void {
  if (event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || event.isComposing || event.defaultPrevented) return
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)
    || !(event.target instanceof Element) || !event.target.closest('[role="option"], tr[data-question-id]')) return
  const nextIndex = (index: number, count: number) => {
    if (event.key === 'Home') return 0
    if (event.key === 'End') return count - 1
    return event.key === 'ArrowDown' ? Math.min(index + 1, count - 1) : Math.max(index - 1, 0)
  }
  const list = sortedQuestions.value
  if (!list.length) return
  event.preventDefault()
  const index = list.findIndex((question) => question.question_id === selectedQuestionId.value)
  const target = list[nextIndex(index, list.length)]
  if (!target) return
  selectQuestion(target.question_id)
  void nextTick(() => listRowFor(target.question_id)?.focus())
}

useEventListener('keydown', (event: KeyboardEvent) => {
  if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.shiftKey || event.metaKey) return
  const key = event.key.toLowerCase()
  if (!['a', 'd', 'escape'].includes(key) || document.querySelector('[role="dialog"], [role="alertdialog"], dialog[open]')) return
  if (event.target instanceof Element && event.target.closest('input,textarea,select,[contenteditable],[role="textbox"],[role="combobox"]')) return
  if (key === 'escape') {
    if (causeSelection.value) returnToQuestion()
    else if (wholePaper.value) changeView(false)
    else return
    event.preventDefault()
    return
  }
  const index = sortedQuestions.value.findIndex(q => q.question_id === selectedQuestionId.value)
  const next = sortedQuestions.value[index + (key === 'a' ? -1 : 1)]
  if (!next) return
  event.preventDefault()
  selectQuestion(next.question_id)
})

const sessionResults = computed(() => resultsStore.sessionId === props.sessionId ? resultsStore.results : null)
const { response, failed: findingsFailed, retry: retryFindings } = useFindings(() => props.sessionId,
  () => selectedClass.value || null, () => props.revision, () => !props.importSession)
const { data: findings, students: scopeStudents } = useScoredFindings(() => sessionResults.value,
  () => selectedClass.value, () => response.value)
const examples = computed(() => {
  const cause = activeCause.value
  const question = selectedQuestion.value
  if (!cause || !question) return []
  const members = new Set(activeCauseStudents.value.map(s => s.student_id))
  return (findings.value.byItem.get(question.question_id) ?? []).filter(f => {
    if (!members.has(f.student_id)) return false
    if (f.title) return f.title === cause.reason
    if (f.kind === cause.reason || f.note === cause.reason) return true
    const step = f.step === null ? undefined : question.key_steps?.[f.step]
    return !!step && !!cause.evidence?.some(e => e.student_ids.includes(f.student_id)
      && e.matched_step?.step_id === step.step_id && (!step.part_id || e.matched_step.part_id === step.part_id))
  })
})

// 合并给分：组条目替代成员题；成员明细只在满分/零分学生身上，
// 用成员明细算结构会偏差，结构按组口径（组条目或成员明细之和）统计。
const panelCombinedGroups = computed(() => combinedGroupMembers(
  resultsStore.results?.questions ?? [],
  resultsStore.results?.students ?? [],
))

const structures = computed(() => {
  const scores = scoreStructureFor(scopeStudents.value, diagnosticQuestions.value.map(item => item.question_id))
  for (const [id, members] of panelCombinedGroups.value) {
    scores.set(id, groupStructureFor(scopeStudents.value, id, members))
  }
  return scores
})
const selectedStructure = computed(() => {
  const structure = structures.value.get(selectedQuestionId.value ?? '')
  return structure?.resolved ? structure : null
})

// 对照时示例翻页只替换右侧，跳过左侧正在看的学生。
const pageableExamples = computed(() => comparing.value
  ? examples.value.filter(row => row.student_id !== causeStudent.value?.student_id)
  : examples.value)

const paperRows = computed(() => listGroups.value.map(group => ({
  ...group,
  rows: group.questions.map(question => {
    const id = question.question_id
    const structure = structures.value.get(id)
    const distribution = question.answer_distribution
    const statuses = findings.value.statuses.get(id)
    const blank = distribution
      ? distribution.groups.find(item => item.blank)?.student_ids.length ?? 0
      : question.answer_overview?.blank ?? (response.value && !panelCombinedGroups.value.has(id) && structure?.resolved
        ? statuses?.get('blank')?.length ?? 0 : null)
    return { question, issue: leadingIssue(question), zero: structure?.resolved ? structure.zero : null, blank }
  }),
})))

function openIssue(id: string, cause: ClassCause, event: MouseEvent, paired = false) {
  savedQuestionScroll = 0
  savedOutcomeScroll = selectedQuestionId.value === id ? outcome.value?.scrollTop ?? 0 : 0
  causeTrigger = event.currentTarget as HTMLElement
  causeSelection.value = { questionId: id, key: causeKey(cause), paired }
  selectQuestion(id)
}

function structureWidth(count: number, resolved: number): string {
  return resolved > 0 ? `${(count / resolved) * 100}%` : '0%'
}

function reviewTargetFor(questionId: string, record: QuestionRecord): {
  student: ResultsCenterStudent
  reviewItemId: string
} | null {
  if (record.student_id === undefined) return null
  const student = resultsStore.results?.students
    .find((entry) => entry.student_id === record.student_id)
  const members = panelCombinedGroups.value.get(questionId)
  const item = student?.items.find((entry) => entry.question_id === questionId)
    ?? student?.items.find(
      (entry) => members !== undefined && members.has(entry.question_id),
    )
  return student !== undefined && item !== undefined
    ? { student, reviewItemId: item.review_item_id }
    : null
}

function openStudentReview(questionId: string, record: QuestionRecord, event: MouseEvent): void {
  const target = reviewTargetFor(questionId, record)
  if (props.sessionId === null || target === null) return
  selectQuestion(questionId)
  emit('openStudent', target.student.student_id, target.reviewItemId, event)
}

watch(
  [() => props.sessionId, () => props.revision],
  ([sessionId], [previousSession]) => {
    if (sessionId === previousSession) {
      void load(true)
      return
    }
    selectedClass.value = props.initialClass ?? ''
    analysis.value = null
    void load()
  },
  { immediate: true },
)

watch(
  () => props.initialClass,
  (value) => {
    const next = value ?? ''
    if (next === selectedClass.value) return
    selectedClass.value = next
    void load()
  },
)

async function load(fresh = false): Promise<void> {
  const sessionId = props.sessionId
  const generation = ++loadGeneration
  loadController?.abort()
  const controller = new AbortController()
  loadController = controller
  errorMessage.value = ''
  if (sessionId === null) {
    clearQuestionDetail()
    analysis.value = null
    loadState.value = 'idle'
    return
  }
  const requestedClass = selectedClass.value
  const cached = fresh ? null : cachedClassAnalysis(sessionId, requestedClass)
  if (cached) {
    // 总览和题目导航共用摘要；详情按所选题单独读取。
    analysis.value = cached
    loadState.value = 'ready'
    if (selectedQuestionId.value !== null) void loadQuestionDetail(sessionId, requestedClass, selectedQuestionId.value)
    void ensureTracked(cached.active_job_id)
    return
  }
  const keepSummary = fresh && analysis.value !== null
    && (analysis.value.selected_class ?? '') === requestedClass
  loadState.value = keepSummary ? 'refreshing' : 'loading'
  if (!keepSummary) {
    clearQuestionDetail()
    expandedBands.value = new Set()
    expandedCauses.value = new Set()
    openDetails.value = new Set()
  }
  if (!fresh && analysis.value === null && !props.importSession && sortMode.value === 'rate') {
    // 成绩总览已有同范围的题序和得分率。正式诊断返回后仍以其选题为准。
    const known = cachedClassAnalysis(sessionId, requestedClass, 'results_overview')
    if (known && (known.selected_class ?? '') === requestedClass) {
      const questions = known.data?.questions ?? []
      const requested = questions.find((question) => question.question_id === requestedQuestionId.value)
      const first = requested ?? [...questions].sort(rateCompare)[0]
      if (first) void loadQuestionDetail(sessionId, requestedClass, first.question_id)
    }
  }
  try {
    const next = fresh
      ? await classAnalysisApi.getClassAnalysis(sessionId, controller.signal, requestedClass, 'overview')
      : await diagnosisRead.read(controller.signal, sessionId, requestedClass)
    if (generation !== loadGeneration || props.sessionId !== sessionId) return
    rememberClassAnalysis(sessionId, requestedClass, next)
    analysis.value = next
    selectedClass.value = next.selected_class ?? ''
    loadState.value = 'ready'
    void ensureTracked(next.active_job_id)
  } catch {
    if (generation !== loadGeneration || props.sessionId !== sessionId) return
    if (!keepSummary) clearQuestionDetail()
    loadState.value = keepSummary ? 'ready' : 'error'
    errorMessage.value = keepSummary
      ? '仍显示上次读取的内容。'
      : '班级分析暂时无法读取，请稍后重试。'
  }
}

onBeforeUnmount(() => {
  loadGeneration += 1
  loadController?.abort()
  questionController?.abort()
})

async function ensureTracked(id: number | null): Promise<void> {
  if (id === null) return
  const existing = jobStore.jobs[id]
  if (existing !== undefined && !TERMINAL_JOB_STATUSES.has(existing.status)) return
  try {
    const job = await jobApi.getJob(id)
    // await 期间页面可能已通过其他链路拿到更新状态，不覆盖。
    if (jobStore.jobs[id] !== undefined) return
    if (!TERMINAL_JOB_STATUSES.has(job.status)) jobStore.track(job)
  } catch {
    // 任务可能已结束或被清理；下次刷新时按最新状态展示。
  }
}


function onClassScopeChange(className: string | null): void {
  selectedClass.value = className ?? ''
  void router.replace({ query: { ...route.query, class: selectedClass.value || undefined } })
}

function causeStudents(question: ClassAnalysisQuestion, ids: number[]): string {
  return question.records.filter((record) => record.student_id !== undefined && ids.includes(record.student_id))
    .map((record) => `${record.student_name}（${!selectedClass.value && record.class_name ? `${record.class_name}，` : ''}${formatScore(record.score)} 分）`).join('、')
}

function evidenceStudentCount(items: ClassCauseEvidence[]): number {
  return new Set(items.flatMap((item) => item.student_ids)).size
}


const FILL_QUESTION_TYPES = new Set(['fill_blank', 'fill_in_blank'])

// 作答分布：组内人数占本题失分人数的比例；失分＝有成绩记录人数减答对人数。
function answerGroupShare(
  question: ClassAnalysisQuestion, group: { student_ids: number[] },
): number {
  const dist = question.answer_distribution
  const lost = dist ? dist.total - dist.correct : 0
  return lost > 0 ? Number((group.student_ids.length / lost * 100).toFixed(1)) : 0
}

function answerGroupRecords(
  question: ClassAnalysisQuestion, group: { student_ids: number[] },
): QuestionRecord[] {
  const byId = new Map(
    question.records
      .filter((record) => record.student_id !== undefined)
      .map((record) => [record.student_id!, record]),
  )
  return group.student_ids
    .map((id) => byId.get(id))
    .filter((record): record is QuestionRecord => record !== undefined)
    .sort((a, b) => (b.score ?? -1) - (a.score ?? -1))
}

function answerDistributionNote(question: ClassAnalysisQuestion): string {
  const fill = FILL_QUESTION_TYPES.has(String(question.question_type ?? ''))
  return fill
    ? '按识别出的错答统计，等价数字和记号合并。参考提示来自题库，不计入个人错因。'
    : '按识别出的选项统计。参考诱因来自题库，不计入个人错因。'
}

function toggleBand(key: string): void {
  const next = new Set(expandedBands.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  expandedBands.value = next
}

function toggleCauses(questionId: string): void {
  const next = new Set(expandedCauses.value)
  if (next.has(questionId)) next.delete(questionId)
  else next.add(questionId)
  expandedCauses.value = next
}

function syncDetailOpen(event: Event, key: string): void {
  const next = new Set(openDetails.value)
  if ((event.target as HTMLDetailsElement).open) next.add(key)
  else next.delete(key)
  openDetails.value = next
}



function formatShortDate(value: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  if (!match) return value
  return match[1] === String(new Date().getFullYear())
    ? `${match[2]}-${match[3]}`
    : `${match[1]}-${match[2]}-${match[3]}`
}

function rateTone(rate: number): 'low' | 'mid' | 'high' {
  const normalized = rate <= 1 ? rate : rate / 100
  if (normalized < 0.4) return 'low'
  if (normalized < 0.7) return 'mid'
  return 'high'
}
</script>


<template>
  <section class="class-analysis" aria-label="试题诊断">
      <StatePanel
        v-if="props.sessionId === null"
        kind="empty"
        title="请先选择考试"
        description="在左侧栏“当前考试”中选择。"
      />
      <template v-else>
        <div v-if="analysis" class="class-analysis__toolbar">
          <div class="class-analysis__scope-row">
            <div v-if="data" class="app-segmented diagnosis-view" role="group" aria-label="诊断视图">
              <button type="button" :aria-pressed="!wholePaper" @click="changeView(false)"><FileSearch :size="16" />逐题诊断</button>
              <button type="button" :aria-pressed="wholePaper" @click="changeView(true)"><Rows3 :size="16" />整卷浏览</button>
            </div>
            <AppClassFilter :model-value="selectedClass" :classes="analysis.class_names ?? []" all-value=""
              aria-label="查看班级" @update:model-value="onClassScopeChange" @change="load()" />
            <div class="class-analysis__exam-meta">
              <template v-if="data">
                <span>参考 <b>{{ data.present }} 人</b></span>
                <span v-if="data.roster_absent.length">{{ importSession ? '名册无成绩' : '未检测到答卷' }} <b>{{ data.roster_absent.length }} 人</b></span>
                <span v-if="data.step_diagnosis?.excluded_teacher_total_only" class="class-analysis__scope-note" data-testid="step-diagnosis-excluded">
                  未计入关键步骤统计 <b>{{ data.step_diagnosis.excluded_teacher_total_only }} 条</b>
                </span>
              </template>
              <span v-if="analysis.small_sample" class="class-analysis__scope-note" data-testid="small-sample-note">参考人数较少</span>
              <span v-if="loadState === 'refreshing'" role="status">正在刷新诊断…</span>
              <span v-else-if="data && loadState === 'ready' && causeStatus" class="class-analysis__scope-note" data-testid="cause-analysis-status">
                {{ causeStatus.label }}
              </span>
              <AppHelpTooltip v-if="data" label="统计口径">
                <p><b>本场考试</b>　满分 {{ formatScore(data.exam.full_score) }} 分<template v-if="data.exam.graded_at"> · {{ importSession ? '导入完成' : '批改完成' }} {{ formatShortDate(data.exam.graded_at) }}</template></p>
                <p v-if="data.step_diagnosis" data-testid="step-diagnosis-scope"><b>步骤记录</b>　共 {{ data.step_diagnosis.students }} 人有逐步记录，每人每题计一条。<template v-if="data.step_diagnosis.confirmed_ai_rows">其中 {{ data.step_diagnosis.confirmed_ai_rows }} 条由教师确认总分，步骤沿用 AI 判断。</template><template v-if="data.step_diagnosis.excluded_teacher_total_only">另有 {{ data.step_diagnosis.excluded_teacher_total_only }} 条只有教师最终分，未计入关键步骤统计。</template></p>
                <p><b>错因人数</b>　当前班级内，每名学生在同一类错因中只计一次，可计入多个类别。</p>
                <p v-if="causeStatus">{{ causeStatus.description }}</p>
              </AppHelpTooltip>
            </div>
            <small class="diagnosis-keys"><kbd>A</kbd> <kbd>D</kbd> 切题</small>
            <span class="class-analysis__privacy">含学生姓名，请勿直接外发</span>
          </div>
          <StatePanel
            v-if="loadState === 'ready' && errorMessage"
            kind="error"
            title="试题诊断刷新失败"
            :description="errorMessage"
            retry-label="重新加载"
            @retry="load(true)"
          />
        </div>
        <StatePanel
          v-if="loadState === 'loading'"
          kind="loading"
          title="正在读取班级分析"
          description="正在统计当前范围的成绩与试题。"
        />
        <StatePanel
          v-else-if="loadState === 'error'"
          kind="error"
          title="班级分析暂时无法读取"
          :description="errorMessage"
          retry-label="重新加载"
          @retry="load()"
        />
        <StatePanel
          v-else-if="analysis?.status === 'no_data'"
          kind="empty"
          :title="importSession ? '当前范围尚无已导入成绩' : '当前范围尚无已批改成绩'"
          data-testid="class-analysis-empty"
        >
          <template v-if="selectedClass" #actions>
            <AppButton size="small" @click="onClassScopeChange(''); load()">查看全部班级</AppButton>
          </template>
        </StatePanel>
        <StatePanel
          v-else-if="generating && !data"
          kind="loading"
          title="班级分析生成中…"
          description="完成后页面会自动更新，无需手动刷新。"
          data-testid="class-analysis-generating"
        />
        <template v-else-if="analysis && data">
          <div class="class-analysis__body" :class="{ 'is-table': wholePaper && !causeSelection }">
            <aside
              v-show="!comparing && !(wholePaper && causeSelection)"
              ref="listRoot"
              class="class-analysis__list"
              aria-label="题目列表"
              @keydown="onListKeydown"
            >
              <div class="diagnosis-filters">
                <div class="class-analysis__sort" role="group" aria-label="试题范围">
                  <button :aria-pressed="!showingAll" :disabled="!suggested.length" @click="showSuggested" title="得分率低于 60% 的试题">建议关注 {{ suggested.length }}</button>
                  <button :aria-pressed="showingAll" @click="allQuestions = true">全部试题 {{ diagnosticQuestions.length }}</button>
                </div>
                <div class="class-analysis__sort" role="group" aria-label="题目排序">
                  <button
                    type="button"
                    :aria-pressed="sortMode === 'rate'"
                    title="得分率从低到高，相同得分率按题号排列"
                    @click="sortQuestions('rate')"
                  >按得分率</button>
                  <button
                    type="button"
                    :aria-pressed="sortMode === 'type' || (!typeGroups && sortMode === 'number')"
                    data-testid="sort-type"
                    @click="sortQuestions(typeGroups ? 'type' : 'number')"
                  >{{ typeGroups ? '按题型' : '按题号' }}</button>
                  <button v-if="typeGroups" type="button" :aria-pressed="sortMode === 'number'" @click="sortQuestions('number')">按题号</button>
                </div>
                <small v-if="!wholePaper && !showingAll" class="class-analysis__note">得分率 &lt; 60%</small>
                <AppButton v-if="wholePaper" size="small" @click="changeView(false)">查看本题</AppButton>
              </div>
              <div v-show="!wholePaper" class="class-analysis__list-items" role="listbox" aria-label="题目">
                <template v-for="group in listGroups" :key="group.key">
                  <div
                    v-if="group.header"
                    class="class-analysis__group-head"
                    aria-hidden="true"
                  >{{ group.header }}</div>
                  <button
                    v-for="question in group.questions"
                    :key="question.question_id"
                    type="button"
                    role="option"
                    class="class-analysis__list-row app-choice-mark"
                    :class="{ 'is-selected': question.question_id === selectedQuestionId }"
                    :aria-selected="question.question_id === selectedQuestionId"
                    :tabindex="question.question_id === selectedQuestionId ? 0 : -1"
                    :data-question-id="question.question_id"
                    @click="selectQuestion(question.question_id)"
                  >
                    <span class="class-analysis__list-head">
                      <strong>
                        {{ question.question_id }}
                        <i
                          v-if="panelCombinedGroups.has(question.question_id)"
                          class="overview__combined"
                          title="这几题合起来给一个总分"
                        >合并</i>
                      </strong>
                      <span class="class-analysis__list-meta">{{ formatScore(question.max_score) }} 分</span>
                      <span class="class-analysis__list-rate" :title="'得分率 ' + formatPercent(question.class_rate)">
                        <span class="class-analysis__ratebar" :class="`class-analysis__ratebar--${rateTone(question.class_rate)}`" aria-hidden="true">
                          <i :style="{ width: formatPercent(question.class_rate) }"></i>
                        </span>{{ formatPercent(question.class_rate) }}
                      </span>
                    </span>
                    <span
                      v-if="sortMode !== 'type' || !typeGroups || question.subIndex !== null"
                      class="class-analysis__list-topic"
                    >
                      <template v-if="question.subIndex !== null">第 {{ question.subIndex }} 小问<template v-if="sortMode !== 'type' || !typeGroups"> · </template></template>
                      <template v-if="sortMode !== 'type' || !typeGroups">{{ question.primary_type || '未关联题型' }}</template>
                    </span>
                  </button>
                </template>
              </div>
              <div v-if="wholePaper" ref="paperList" class="diagnosis-table__scroll">
                <table class="diagnosis-table" aria-label="整卷浏览">
                  <thead><tr><th class="app-choice-heading">题号</th><th>题型</th><th>得分率</th><th>0 分</th><th>未答</th><th>最常见错法或错答</th><th>作答</th></tr></thead>
                  <tbody v-for="group in paperRows" :key="group.key">
                    <tr v-if="group.header"><th colspan="7" scope="rowgroup">{{ group.header }}</th></tr>
                    <tr class="app-choice-mark" v-for="{ question, issue, zero, blank } in group.rows" :key="question.question_id"
                      :data-question-id="question.question_id" :aria-current="question.question_id === selectedQuestionId"
                      :tabindex="question.question_id === selectedQuestionId ? 0 : -1"
                      @click="selectQuestion(question.question_id)" @keydown.enter.self="changeView(false, question.question_id)">
                      <td>
                        <button class="diagnosis-question" @click.stop="changeView(false, question.question_id)">
                          {{ question.question_id }}<ChevronRight :size="14" />
                        </button>
                        <small>{{ formatScore(question.max_score) }} 分</small>
                      </td>
                      <td>{{ panelCombinedGroups.has(question.question_id) ? '合并给分' : question.primary_type || '未关联题型' }}</td>
                      <td><span class="diagnosis-percent">
                        <span class="class-analysis__ratebar" :class="`class-analysis__ratebar--${rateTone(question.class_rate)}`" aria-hidden="true">
                          <i :style="{ width: formatPercent(question.class_rate) }"></i>
                        </span>{{ formatPercent(question.class_rate) }}
                      </span></td>
                      <td>{{ zero ?? '—' }}</td><td>{{ blank ?? '—' }}</td>
                      <td>
                        <button v-if="issue" class="diagnosis-issue" @click.stop="openIssue(question.question_id, issue, $event)">
                          <QuestionHtmlBlock :text="issue.reason" typeset-text inline wrap />
                          <b>{{ issue.count }} 人</b>
                        </button>
                        <span v-else>—</span>
                        <small v-if="issue && question.state === 'stale'">上次整理结果</small>
                      </td>
                      <td><button v-if="issue && issue.count > 1" class="diagnosis-pair-action"
                        @click.stop="openIssue(question.question_id, issue, $event, true)"><Columns2 :size="15" />对照</button></td>
                    </tr>
                  </tbody>
                </table>
              </div>
              <footer class="diagnosis-list-footer">
                <small v-if="wholePaper">未答包括全部作废，缺少统计时显示 —</small>
                <small>第 {{ questionIndex + 1 }} / {{ sortedQuestions.length }} 题</small>
                <button aria-label="上一题 A" :disabled="questionIndex <= 0" @click="moveQuestion(-1)"><ChevronLeft :size="16" /></button>
                <button aria-label="下一题 D" :disabled="questionIndex + 1 >= sortedQuestions.length" @click="moveQuestion(1)"><ChevronRight :size="16" /></button>
              </footer>
            </aside>

            <div v-if="selectedQuestion" v-content-change="selectedQuestion.question_id" class="class-analysis__detail" :data-question-id="selectedQuestion.question_id">
              <div class="class-analysis__detail-columns">
                <div v-show="!wholePaper || causeSelection" class="class-analysis__question-main">
                  <header class="class-analysis__detail-header class-analysis__question-header">
                    <button v-if="causeSelection" class="diagnosis-return" @click="returnToQuestion">
                      <ArrowLeft :size="16" />{{ wholePaper ? '返回整卷' : '回到题目' }}
                    </button>
                    <h2 :title="selectedQuestion.question_id">
                      {{ selectedSubQuestion?.parentId ?? selectedQuestion.question_id }}
                      <span v-if="selectedSubQuestion">第 {{ selectedSubQuestion.index }} 小问</span>
                    </h2>
                    <span>满分 {{ formatScore(selectedQuestion.max_score) }} 分</span>
                    <span>得分率 <b>{{ formatPercent(selectedQuestion.class_rate) }}</b></span>
                    <div v-show="!causeSelection" ref="referenceTarget" class="class-analysis__reference" />
                    <button class="diagnosis-expand" :class="{ 'is-reading': causeSelection }" title="放大查看原题与评分依据" @click="showOriginal = true">
                      <Maximize2 :size="15" />{{ causeSelection ? '原题与解答' : '放大' }}
                    </button>
                  </header>
                  <div ref="detailBody" class="diagnosis-content">
                    <ReviewAnswerPanel
                      v-if="props.sessionId !== null && !wholePaper"
                      v-show="!causeSelection"
                      :key="selectedQuestion.question_id"
                      :session-id="props.sessionId"
                      :question-id="selectedQuestion.question_id"
                      embedded
                      diagnosis
                      :reference-target="referenceTarget"
                      :import-session="importSession"
                      :step-stats="selectedQuestion.key_steps"
                      :available-step-keys="hotspots.map(hotspot => hotspot.key)"
                      @select-key-step="step => emit('openCause', { causeView: 'steps', step })"
                    />
                    <div v-show="!causeSelection" ref="firstLossTarget" class="diagnosis-first-loss" />
                    <section v-if="causeSelection" class="class-analysis__cause-paper" aria-label="学生本题作答">
                      <StatePanel v-if="questionDetailState === 'loading' || causeSelection.questionId !== selectedQuestion.question_id"
                        kind="loading" compact title="正在读取本题作答…" />
                      <StatePanel v-else-if="questionDetailState === 'error'" kind="error" compact title="本题作答暂时无法读取"
                        retry-label="重新读取" @retry="retryQuestionDetail" />
                      <StatePanel v-else-if="!activeCause" kind="empty" compact title="当前错法没有可查看的记录" />
                      <template v-else>
                        <div v-if="selectedQuestion.stem_summary && selectedQuestion.stem_summary !== selectedQuestion.question_id"
                          class="diagnosis-brief">
                          <QuestionHtmlBlock :text="selectedQuestion.stem_summary" typeset-text wrap />
                        </div>
                        <header class="class-analysis__cause-paper-head">
                          <h3><QuestionHtmlBlock :text="activeCause.reason" typeset-text inline />
                            <small>{{ activeCause.count }} 人</small>
                          </h3>
                          <div v-if="activeCauseStudents.length > 1" class="app-segmented">
                            <button :aria-pressed="!comparing" @click="causeSelection.paired = false">单份查看</button>
                            <button :aria-pressed="comparing" @click="causeSelection.paired = true"><Columns2 :size="15" />同错对照</button>
                          </div>
                          <button v-if="comparing && activeCauseStudents.length > 2" class="diagnosis-pair-action" @click="nextPair">
                            <GitCompareArrows :size="16" />再换两份
                          </button>
                        </header>
                        <p v-if="selectedQuestion.state === 'stale'" class="class-analysis__note">作答或批语已变化 · 显示上次整理结果</p>
                        <div v-if="sessionId !== null" class="diagnosis-answers" :class="{ 'is-paired': comparing }">
                          <DiagnosisAnswer v-for="(student, index) in visibleStudents" :key="index"
                            :session-id="sessionId" :question-id="selectedQuestion.question_id" :student="student" :cause="activeCause"
                            :example="comparing ? examples.find(row => row.student_id === student?.student_id) : undefined"
                            :paired="comparing" :side="comparing ? (index ? '右侧' : '左侧') : ''"
                            :position="student ? activeCauseStudents.indexOf(student) + 1 : 0"
                            :total="activeCauseStudents.length" @move="moveStudent(index, $event)" />
                        </div>
                        <div v-if="activeCauseStudents.length" class="diagnosis-roster">
                          <b>学生名单</b><small v-if="comparing && activeCauseStudents.length > 2">选择学生替换右侧作答</small>
                          <div class="class-analysis__score-list class-analysis__cause-roster" role="group" aria-label="该错因的学生">
                            <button v-for="student in activeCauseStudents" :key="student.student_id" type="button"
                              class="class-analysis__score-chip" :aria-pressed="visibleStudents.includes(student)"
                              :disabled="comparing && student === causeStudent" @click="selectCauseStudent(student.student_id)">
                              <span>{{ student.student_name }}<small v-if="activeCauseStudents.some(other => other.student_id !== student.student_id && other.student_name === student.student_name)">（{{ student.class_name }} {{ student.student_code }}）</small></span>
                              <b v-if="student.score !== null">{{ formatScore(student.score) }} 分</b>
                            </button>
                          </div>
                        </div>
                      </template>
                    </section>
                  </div>
                  <AppDialog v-model:open="showOriginal" :title="selectedQuestion.question_id + ' · 原题与评分依据'" width="wide">
                    <ReviewAnswerPanel v-if="showOriginal && sessionId !== null" :session-id="sessionId"
                      :question-id="selectedQuestion.question_id" embedded diagnosis :import-session="importSession"
                      :step-stats="selectedQuestion.key_steps" :available-step-keys="hotspots.map(hotspot => hotspot.key)"
                      @select-key-step="step => { showOriginal = false; emit('openCause', { causeView: 'steps', step }) }" />
                  </AppDialog>
                </div>
                <div ref="outcome" class="class-analysis__outcome">
                  <div v-if="wholePaper && !causeSelection" class="diagnosis-selected">
                    <b>{{ selectedQuestion.question_id }}　{{ formatScore(selectedQuestion.max_score) }} 分</b>
                    <button class="diagnosis-return" @click="changeView(false)">查看本题<ChevronRight :size="15" /></button>
                  </div>
                  <section v-if="selectedStructure" class="class-analysis__structure" aria-label="得分分布">
                    <h3>得分分布</h3>
                    <span class="diagnosis-lost">失分 {{ selectedStructure.zero + selectedStructure.partial }} 人</span>
                    <div class="diagnosis-mean">
                      <strong>{{ formatPercent(selectedQuestion.class_rate) }}</strong> 得分率
                      <span v-if="selectedQuestion.class_avg != null">平均分 <b>{{ formatScore(selectedQuestion.class_avg) }}</b> / {{ formatScore(selectedQuestion.max_score) }} 分</span>
                    </div>
                    <span class="class-analysis__structure-counts">
                      满分 {{ selectedStructure.full }} 人 · 部分得分 {{ selectedStructure.partial }} 人 · 0 分 {{ selectedStructure.zero }} 人
                    </span>
                    <span class="overview__structure" aria-hidden="true">
                      <i class="is-full" :style="{ width: structureWidth(selectedStructure.full, selectedStructure.resolved) }" :title="`满分 ${selectedStructure.full} 人`"></i>
                      <i class="is-partial" :style="{ width: structureWidth(selectedStructure.partial, selectedStructure.resolved) }" :title="`部分得分 ${selectedStructure.partial} 人`"></i>
                      <i class="is-zero" :style="{ width: structureWidth(selectedStructure.zero, selectedStructure.resolved) }" :title="`0 分 ${selectedStructure.zero} 人`"></i>
                    </span>
                  </section>
                  <QuestionEvidence
                    v-if="sessionId !== null && sessionResults && !importSession && !panelCombinedGroups.has(selectedQuestion.question_id)"
                    :session-id="sessionId" :session-name="sessionResults.session_name" :revision="revision"
                    :class-name="selectedClass" :question-id="selectedQuestion.question_id"
                    :first-loss-target="wholePaper || causeSelection ? null : firstLossTarget"
                    :question-type="selectedQuestion.question_type" :partial="selectedStructure?.partial ?? 0"
                    :students="scopeStudents" :findings="response ? findings : null" :failed="findingsFailed"
                    @retry="retryFindings++"
                  />
                  <StatePanel v-if="questionDetailState === 'loading'" kind="loading" compact title="正在读取失分情况和错因" />
                  <StatePanel v-else-if="questionDetailState === 'error'" kind="error" compact title="本题失分情况和错因暂时无法读取"
                    retry-label="重新读取" @retry="retryQuestionDetail" />
                  <template v-else>
                  <section :class="['class-analysis__outcome-section', { 'is-answers': selectedQuestion.answer_distribution?.groups.length }]" aria-label="失分情况">
                    <h3>{{ selectedQuestion.answer_distribution?.groups.length ? '作答分布' : '失分情况' }}</h3>
                    <div
                      v-if="selectedQuestion.answer_distribution?.groups.length"
                      class="class-analysis__score-bands"
                      data-testid="answer-distribution"
                    >
                      <p class="class-analysis__dist-head">
                        正确答案：<QuestionHtmlBlock :text="selectedQuestion.canonical_answer || '—'" inline typeset-text />
                        · 答对 {{ selectedQuestion.answer_distribution.correct }}/{{ selectedQuestion.answer_distribution.total }} 人
                        · 失分 {{ selectedQuestion.answer_distribution.total - selectedQuestion.answer_distribution.correct }} 人
                      </p>
                      <div
                        v-for="(group, groupIndex) in selectedQuestion.answer_distribution.groups"
                        :key="groupIndex"
                        class="class-analysis__score-band"
                      >
                        <button
                          type="button"
                          class="class-analysis__score-band-toggle app-disclosure app-disclosure--row"
                          :aria-expanded="expandedBands.has(`ad:${selectedQuestion.question_id}:${groupIndex}`)"
                          @click="toggleBand(`ad:${selectedQuestion.question_id}:${groupIndex}`)"
                        >
                          <span class="class-analysis__score-band-arrow" :class="{ 'is-expanded': expandedBands.has(`ad:${selectedQuestion.question_id}:${groupIndex}`) }" aria-hidden="true">▶</span>
                          <strong v-if="group.blank">未作答或全部作废</strong>
                          <strong v-else><QuestionHtmlBlock :text="group.answer" inline typeset-text /></strong>
                          <span class="class-analysis__score-band-count">{{ group.student_ids.length }} 人 · {{ answerGroupShare(selectedQuestion, group) }}%</span>
                          <span class="class-analysis__score-band-track" aria-hidden="true"><i :style="{ width: `${answerGroupShare(selectedQuestion, group)}%` }"></i></span>
                          <span
                            v-if="group.reference_hint || group.matches_answer || group.merged_by_ai || group.variants?.length"
                            class="class-analysis__dist-tags"
                          >
                            <span v-if="group.reference_hint" class="class-analysis__dist-variants">
                              {{ FILL_QUESTION_TYPES.has(selectedQuestion.question_type ?? '') ? '参考提示' : '参考诱因' }} · {{ group.reference_hint }}
                            </span>
                            <span v-if="group.matches_answer" class="class-analysis__dist-tag">与参考答案写法相同</span>
                            <span v-if="group.merged_by_ai" class="class-analysis__dist-tag" data-testid="dist-merged">历史同义写法</span>
                            <span v-if="group.variants?.length" class="class-analysis__dist-variants">含 {{ group.variants.map(variant => `${variant.answer}（${variant.count}）`).join('、') }}</span>
                          </span>
                        </button>
                        <button v-if="!group.blank && group.answer && group.answer !== '未能识别' && answerGroupRecords(selectedQuestion, group).length > 1"
                          class="diagnosis-pair-action" @click="selectCause(answerCause(group), $event, true)">
                          <Columns2 :size="15" />对照
                        </button>
                        <Transition name="fx-disclosure">
                          <div v-if="expandedBands.has(`ad:${selectedQuestion.question_id}:${groupIndex}`)" class="class-analysis__score-list">
                            <component
                              :is="reviewTargetFor(selectedQuestion.question_id, record) !== null ? 'button' : 'span'"
                              v-for="(record, index) in answerGroupRecords(selectedQuestion, group)"
                              :key="record.student_id ?? index"
                              :type="reviewTargetFor(selectedQuestion.question_id, record) !== null ? 'button' : undefined"
                              class="class-analysis__score-chip"
                              :class="{ 'class-analysis__score-chip--link': reviewTargetFor(selectedQuestion.question_id, record) !== null }"
                              :title="reviewTargetFor(selectedQuestion.question_id, record) !== null
                                ? '查看该生本题作答'
                                : [record.class_name, record.student_code].filter(Boolean).join(' · ')"
                              @click="openStudentReview(selectedQuestion.question_id, record, $event)"
                            >
                              <span>{{ record.student_name }}<small v-if="!selectedClass && selectedQuestion.records.some(other => other.student_name === record.student_name && other.student_id !== record.student_id)">（{{ record.class_name }} {{ record.student_code }}）</small></span>
                              <b v-if="record.score !== null && record.score > 0">{{ formatScore(record.score) }} 分</b>
                            </component>
                          </div>
                        </Transition>
                      </div>
                      <span class="class-analysis__note">{{ answerDistributionNote(selectedQuestion) }}</span>
                    </div>
                    <div v-else-if="selectedQuestion.records.length" class="class-analysis__score-bands">
                      <div v-for="band in selectedQuestion.scoreBands" :key="band.key" class="class-analysis__score-band">
                        <button type="button" class="class-analysis__score-band-toggle app-disclosure app-disclosure--row" :aria-expanded="expandedBands.has(band.key)" :disabled="!band.records.length" :title="`${band.description}；占本题失分人数 ${band.share}%`" @click="toggleBand(band.key)">
                          <span class="class-analysis__score-band-arrow" :class="{ 'is-expanded': expandedBands.has(band.key) }" aria-hidden="true">▶</span>
                          <strong>{{ band.label }}</strong>
                          <span class="class-analysis__score-band-count">{{ band.records.length }} 人 · {{ band.share }}%</span>
                          <span class="class-analysis__score-band-track" aria-hidden="true"><i :style="{ width: `${band.share}%` }"></i></span>
                        </button>
                        <Transition name="fx-disclosure">
                          <div v-if="expandedBands.has(band.key)" class="class-analysis__score-list">
                            <component
                              :is="reviewTargetFor(selectedQuestion.question_id, record) !== null ? 'button' : 'span'"
                              v-for="(record, index) in band.records"
                              :key="record.student_id ?? index"
                              :type="reviewTargetFor(selectedQuestion.question_id, record) !== null ? 'button' : undefined"
                              class="class-analysis__score-chip"
                              :class="{ 'class-analysis__score-chip--link': reviewTargetFor(selectedQuestion.question_id, record) !== null }"
                              :title="reviewTargetFor(selectedQuestion.question_id, record) !== null
                                ? '查看该生本题作答'
                                : [record.class_name, record.student_code].filter(Boolean).join(' · ')"
                              @click="openStudentReview(selectedQuestion.question_id, record, $event)"
                            >
                              <span>{{ record.student_name }}<small v-if="!selectedClass && selectedQuestion.records.some(other => other.student_name === record.student_name && other.student_id !== record.student_id)">（{{ record.class_name }} {{ record.student_code }}）</small></span>
                              <b>{{ formatScore(record.score) }} 分</b>
                            </component>
                          </div>
                        </Transition>
                      </div>
                      <span class="class-analysis__note">共 {{ selectedQuestion.records.length }} 人失分，档内按得分从高到低排列</span>
                    </div>
                    <span v-if="!selectedQuestion.records.length" class="class-analysis__note">无人失分</span>
                  </section>
                  <section v-if="selectedQuestion.causeSections.length || !selectedQuestion.answer_distribution"
                    class="class-analysis__outcome-section diagnosis-causes" aria-label="错因">
                    <h3>{{ selectedQuestion.summary_local ? '步骤与失误机制' : '主要错法' }}<small v-if="!selectedQuestion.summary_local">单题讲评</small></h3>
                    <details v-for="section in selectedQuestion.causeSections" :key="section.kind" class="class-analysis__cause-category" :data-kind="section.kind" :open="section.kind !== 'review' || selectedQuestion.causeSections.length === 1">
                      <summary>{{ section.label }}<span v-if="section.count !== null"> · {{ section.count }} 人</span><span v-if="section.categoryText" class="class-analysis__cause-categories">（{{ section.count !== null && section.sharedCategory ? section.sharedCategory : section.categoryText }}）</span></summary>
                      <TransitionGroup name="fx-disclosure" tag="ol" class="class-analysis__causes class-analysis__cause-list">
                        <li v-for="cause in (expandedCauses.has(section.key) ? section.causes : section.causes.slice(0, 5))" :key="causeKey(cause)" class="class-analysis__cause-row">
                          <div class="diagnosis-cause-line">
                            <component
                              :is="cause.evidence?.length ? 'button' : 'div'"
                              :type="cause.evidence?.length ? 'button' : undefined"
                              class="class-analysis__cause-summary"
                              :class="{ 'is-selected': activeCause === cause }"
                              :aria-expanded="cause.evidence?.length ? activeCause === cause : undefined"
                              @click="selectCause(cause, $event)"
                            >
                              <ChevronRight v-if="cause.evidence?.length" :size="14" class="class-analysis__cause-chevron" aria-hidden="true" />
                              <span class="class-analysis__cause-copy">
                                <span v-if="cause.step_ids?.length || cause.step_id" class="diagnosis-step">
                                  {{ cause.step_ids?.join('、') || cause.step_id }}
                                </span>
                                <QuestionHtmlBlock :text="cause.reason" inline typeset-text />
                                <span v-if="causeSnippet(cause)" class="diagnosis-snippet">
                                  <QuestionHtmlBlock :text="causeSnippet(cause) || ''" inline typeset-text wrap />
                                </span>
                                <span class="class-analysis__cause-meta">
                                  <span v-if="cause.category && cause.category !== section.sharedCategory" data-testid="cause-category">{{ cause.category }}</span>
                                  <span v-if="cause.evidence?.length && cause.pattern_status === 'candidate'" class="class-analysis__cause-meta--new">新错法</span>
                                  <span v-if="cause.teacher_edited" class="class-analysis__cause-meta--edited" data-testid="cause-teacher-edited">老师改过</span>
                                </span>
                              </span>
                              <b>{{ cause.count }} 人</b>
                            </component>
                            <button v-if="studentsForCause(selectedQuestion, cause).length > 1"
                              class="diagnosis-pair-action" :aria-pressed="comparing && activeCause === cause"
                              @click="selectCause(cause, $event, true)"><Columns2 :size="15" />对照</button>
                          </div>
                          <FindingExamples v-if="activeCause === cause && pageableExamples.length" :rows="pageableExamples"
                            :selected="comparing ? visibleStudents[1]?.student_id : causeStudent?.student_id"
                            @select="selectCauseStudent" />
                        </li>
                      </TransitionGroup>
                      <AppButton v-if="section.causes.length > 5" type="button" class="class-analysis__causes-toggle" :aria-expanded="expandedCauses.has(section.key)" variant="disclosure" size="small" @click="toggleCauses(section.key)">
                        {{ expandedCauses.has(section.key) ? '收起错因' : `展开其余 ${section.causes.length - 5} 条错因` }} · 共 {{ section.causes.length }} 条
                      </AppButton>
                    </details>
                    <span v-if="selectedQuestion.state === 'stale'" class="class-analysis__note" data-testid="cause-state">作答或批语已变化 · 显示上次整理结果</span>
                    <span v-if="!selectedQuestion.causeSections.length" class="class-analysis__note">{{ selectedQuestion.importNoCauses ? '导入的成绩没有学生作答内容，本题不整理错因' : (selectedQuestion.records.length ? (selectedQuestion.causes_grouped ? '暂无可确认的共同错因' : '未记录具体错因') : '—') }}</span>
                    <details
                      v-if="!selectedQuestion.structuredCauses && selectedQuestion.cause_review?.uncertain.length"
                      class="class-analysis__cause-review"
                      @toggle="syncDetailOpen($event, `${selectedQuestion.question_id}:uncertain`)"
                    >
                      <summary>错因待明确 · {{ evidenceStudentCount(selectedQuestion.cause_review.uncertain) }} 人</summary>
                      <Transition name="fx-disclosure-retain">
                        <div v-if="openDetails.has(`${selectedQuestion.question_id}:uncertain`)">
                          <div v-for="(item, index) in selectedQuestion.cause_review.uncertain" :key="index" class="class-analysis__cause-evidence">
                            <p v-if="item.student_answer">作答记录：<QuestionHtmlBlock :text="item.student_answer" inline typeset-text /></p>
                            <p><QuestionHtmlBlock :text="item.text" inline typeset-text /></p><small>{{ causeStudents(selectedQuestion, item.student_ids) }}</small>
                          </div>
                        </div>
                      </Transition>
                    </details>
                    <details
                      v-if="selectedQuestion.cause_review?.positive.length"
                      class="class-analysis__cause-review"
                      @toggle="syncDetailOpen($event, `${selectedQuestion.question_id}:positive`)"
                    >
                      <summary>未归为错因的批语 · {{ evidenceStudentCount(selectedQuestion.cause_review.positive) }} 人</summary>
                      <Transition name="fx-disclosure-retain">
                        <div v-if="openDetails.has(`${selectedQuestion.question_id}:positive`)">
                          <div v-for="(item, index) in selectedQuestion.cause_review.positive" :key="index" class="class-analysis__cause-evidence">
                            <p v-if="item.student_answer">作答记录：<QuestionHtmlBlock :text="item.student_answer" inline typeset-text /></p>
                            <p><QuestionHtmlBlock :text="item.text" inline typeset-text /></p><small>{{ causeStudents(selectedQuestion, item.student_ids) }}</small>
                          </div>
                        </div>
                      </Transition>
                    </details>
                  </section>
                  </template>
                </div>
              </div>
            </div>
          </div>
        </template>
      </template>
    </section>

</template>
