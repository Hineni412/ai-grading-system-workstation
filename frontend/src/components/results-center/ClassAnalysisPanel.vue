<script setup lang="ts">
import { ArrowLeft, ChevronRight, Pencil } from '@lucide/vue'
import { vContentChange, vSelectInput } from '../../lib/utils'
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import TSelect from '../design-system/AppSelect.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import { useRoute, useRouter } from 'vue-router'
import AppDialog from '../design-system/AppDialog.vue'

import {
  classAnalysisApi,
  type CauseCategory,
  type ClassAnalysisQuestion,
  type ClassAnalysisResponse,
  type ClassCauseEvidence,
  type ClassCause,
} from '../../api/class-analysis'
import type { ResultsCenterStudent } from '../../api/results-center'
import type { KeyStepStats } from '../../api/step-diagnosis'
import { fetchReviewItems, resolveReviewItem, type ResolvedReviewItem, type ReviewRubricSection } from '../../api/review'
import { ApiError } from '../../api/errors'
import { jobApi, TERMINAL_JOB_STATUSES, type JobResponse } from '../../api/jobs'
import { formatPercent, formatScore } from '../../lib/format'
import { useJobStore } from '../../stores/jobs'
import { useResultsCenterStore } from '../../stores/results-center'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import ReviewAnswerPanel from '../review/ReviewAnswerPanel.vue'
import { loadReviewRubric } from '../review/review-rubric-cache'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import PaperQuestionFocus from './PaperQuestionFocus.vue'
import { buildStepMarks, hasStepMarks, teacherStepsFor, type StepMark } from './step-marks'
import {
  combinedGroupMembers,
  groupStructureFor,
  scoreStructureFor,
  subQuestionOf,
  subQuestionLabelFor,
} from './results-overview'
import {
  cachedClassAnalysis,
  invalidateClassAnalysis,
  rememberClassAnalysis,
} from './class-analysis-cache'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'

const props = defineProps<{
  sessionId: number | null
  focusQuestion?: string | null
  initialClass?: string | null
  importSession?: boolean
  revision?: number
  pipelineJob?: JobResponse | null
}>()

const emit = defineEmits<{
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
const sortMode = ref<'rate' | 'type' | 'step'>('rate')
const selectedStepKey = ref<string | null>(null)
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
const causeSelection = ref<{ key: string; studentId: number | null } | null>(null)
const causePreviewHeader = ref<HTMLElement | null>(null)
const questionHeader = ref<HTMLElement | null>(null)
const referenceTarget = ref<HTMLElement | null>(null)
let causeTrigger: HTMLElement | null = null
const causePaperRetry = ref(0)
const causePaper = ref<{
  state: 'idle' | 'loading' | 'ready' | 'error'
  item: ResolvedReviewItem | null
  rubric: ReviewRubricSection | null
}>({ state: 'idle', item: null, rubric: null })
const patternEdit = ref<{
  questionId: string
  kind: string
  category: CauseCategory | ''
  reason: string
  newReason: string
} | null>(null)
const patternEditLoading = ref(false)
const patternEditError = ref('')
const EDITABLE_KINDS = new Set(['error', 'process'])
const KIND_CATEGORIES: Record<string, readonly CauseCategory[]> = {
  error: ['概念理解', '计算与化简', '审题与条件', '方法与思路'],
  process: ['过程与依据', '书写与规范'],
}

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
    return { label: '错因待整理', description: `当前按原始表述合并。${organizeTip}` }
  }
  const notes: string[] = []
  if (state.failed_update_question_ids.length) {
    notes.push(`${state.failed_update_question_ids.join('、')} 更新失败，仍显示已保存的错因。需要再更新时，请勾选「更新本场已保存结果」。`)
  }
  const failedWithoutResult = state.failed_question_ids.filter(id => !state.failed_update_question_ids.includes(id))
  if (failedWithoutResult.length) {
    notes.push(`${failedWithoutResult.join('、')} 整理未完成，仍显示原始理由。点「AI 整理」可重新处理。`)
  }
  if (state.question_states.stale) {
    notes.push(`${state.question_states.stale} 道题需要更新，仍显示已保存的错因。`)
  }
  if (notes.length === 0 && state.status === 'partial') {
    notes.push(`${state.pending_questions} 道题仍显示原始理由。${organizeTip}`)
  }
  if (notes.length === 0) return null
  const label = state.failed_question_ids.length || state.failed_update_question_ids.length
    ? '错因整理未完成'
    : state.question_states.stale ? '有错因待更新' : '部分错因待整理'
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
      const groupedCauses: ClassCause[] = [...(question.causes ?? [])]
      if (structuredCauses && question.cause_review?.uncertain.length) groupedCauses.push({
        kind: 'review', reason: '错因待明确', count: evidenceStudentCount(question.cause_review.uncertain),
        evidence: question.cause_review.uncertain,
      })
      const kinds = [
        ['legacy', question.causes_legacy ? '既有归并 · 待升级' : '原始归并'],
        ['error', '数学与单位错误'], ['process', '过程与表达缺项'],
        ['response_state', '作答状态'], ['carry_forward', '前问错误延续'], ['review', '需要核对'],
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

const rateCompare = (
  a: { class_rate: number; question_id: string },
  b: { class_rate: number; question_id: string },
) => a.class_rate - b.class_rate
  || naturalQuestionCompare(a, b)

// 按题型分组：组按组内人均丢分之和降序，组内按卷面题序，未关联题型在最后。
const typeGroups = computed(() => {
  const questions = diagnosticQuestions.value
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
  const questions = diagnosticQuestions.value
  if (sortMode.value === 'type') {
    if (typeGroups.value !== null) {
      return typeGroups.value.flatMap((group) => group.questions)
    }
    return [...questions].sort(naturalQuestionCompare)
  }
  return [...questions].sort(rateCompare)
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
const expandedRepeatedStep = ref<string | null>(null)
function toggleRepeatedStudents(stepKey: string): void {
  expandedRepeatedStep.value = expandedRepeatedStep.value === stepKey ? null : stepKey
}
function openRepeatedStudent(studentId: string, stepKey: string): void {
  openStudentStuckChain(studentId, stepKey)
}
const selectedHotspot = computed(() => hotspots.value.find((entry) => entry.key === selectedStepKey.value) ?? hotspots.value[0] ?? null)
const hotspotQuestions = computed(() => {
  const key = selectedHotspot.value?.key
  const rows: { questionId: string; step: KeyStepStats }[] = []
  for (const question of diagnosticQuestions.value) {
    for (const step of question.key_steps ?? []) {
      if (Object.values(step.counts).some(Boolean) && step.key_steps.some((target) => target.key === key)) {
        rows.push({ questionId: question.question_id, step })
      }
    }
  }
  return rows.sort((a, b) => (b.step.counts.independent ?? 0) - (a.step.counts.independent ?? 0)
    || a.questionId.localeCompare(b.questionId, 'zh-CN', { numeric: true })
    || a.step.step_id.localeCompare(b.step.step_id, 'en', { numeric: true }))
})
function selectKeyStep(key: string): void {
  selectedStepKey.value = key
  sortMode.value = 'step'
}
function hotspotRate(independent: number, observed: number): string {
  return formatPercent(observed ? independent / observed : 0)
}

const requestedQuestionId = computed(() => {
  const query = route.query.question
  return (typeof query === 'string' && query.length > 0 ? query : null) ?? props.focusQuestion ?? null
})

const selectedQuestionId = computed(() => {
  const list = sortedQuestions.value
  const requested = requestedQuestionId.value
  if (requested !== null && list.some((question) => question.question_id === requested)) return requested
  return list[0]?.question_id ?? null
})

const selectedQuestion = computed(() => (
  sortedQuestions.value.find((question) => question.question_id === selectedQuestionId.value) ?? null
))
const selectedSubQuestion = computed(() => subQuestionOf(selectedQuestionId.value ?? ''))

function causeKey(cause: ClassCause): string {
  return `${cause.kind ?? 'legacy'}:${cause.reason}`
}

function studentsForCause(question: ClassAnalysisQuestion, cause: ClassCause) {
  const remaining = new Set(cause.evidence?.flatMap(evidence => evidence.student_ids))
  return question.records.filter((record): record is QuestionRecord & { student_id: number } => (
    record.student_id !== undefined && remaining.delete(record.student_id)
  ))
}

const activeCause = computed(() => {
  const key = causeSelection.value?.key
  if (!key || !questionDetail.value) return null
  return selectedQuestion.value?.causeSections.flatMap(section => section.causes)
    .find(cause => causeKey(cause) === key) ?? null
})

const activeCauseStudents = computed(() => activeCause.value && selectedQuestion.value
  ? studentsForCause(selectedQuestion.value, activeCause.value)
  : [])

const causeStudent = computed(() => activeCauseStudents.value.find(
  student => student.student_id === causeSelection.value?.studentId,
) ?? activeCauseStudents.value[0] ?? null)

const causeObservations = computed(() => {
  const cause = activeCause.value
  if (!cause) return []
  const variants = cause.manifestations?.length ? cause.manifestations
    : [{ description: '', source_question_id: null, evidence: cause.evidence ?? [] }]
  return variants.map(variant => ({
    description: variant.description,
    sourceQuestionId: variant.source_question_id,
    rows: causeEvidenceRows(cause, variant, causeStudent.value?.student_id),
  })).filter(observation => observation.rows.length > 0)
})

const extraCauseComment = computed(() => causeObservations.value.some(observation => observation.rows.some(row => row.comment))
  ? ''
  : causeStudent.value?.deduction_reason || causeStudent.value?.error_summary || '')

const causeMarks = computed<StepMark[]>(() => {
  const { item, rubric } = causePaper.value
  const studentId = causeStudent.value?.student_id
  if (!item || item.student_id !== studentId || item.question_id !== selectedQuestionId.value) return []
  const teacherSteps = teacherStepsFor(item)
  if (item.teacher_locked && !teacherSteps) return []
  const marks = buildStepMarks(item, rubric, teacherSteps)
  const selected = new Set<StepMark>()
  for (const evidence of activeCause.value?.evidence ?? []) {
    const step = evidence.matched_step
    if (!step || !evidence.student_ids.includes(studentId)) continue
    const matches = marks.filter(mark => mark.stepId === step.step_id
      && (!step.part_id || !mark.partId || mark.partId === step.part_id))
    const mark = matches[0]
    if (matches.length !== 1 || !mark?.box) continue
    const lost = teacherSteps
      ? mark.displayScore < mark.maxScore
      : mark.carriedFrom === null && mark.achievement !== 'full' && mark.achievement !== 'equivalent'
    if (lost) selected.add(mark)
  }
  return [...selected].map(mark => ({ ...mark, tone: mark.tone === 'warning' ? 'warning' : 'danger' }))
})

async function selectCause(cause: ClassCause, event: MouseEvent): Promise<void> {
  if (!cause.evidence?.length) return
  if (activeCause.value === cause) {
    causeSelection.value = null
    return
  }
  causeTrigger = event.currentTarget as HTMLElement
  causeSelection.value = { key: causeKey(cause), studentId: null }
  await nextTick()
  causePreviewHeader.value?.scrollIntoView?.({ block: 'nearest' })
}

async function selectCauseStudent(studentId: number): Promise<void> {
  if (!causeSelection.value || causeStudent.value?.student_id === studentId) return
  causeSelection.value = { ...causeSelection.value, studentId }
  await nextTick()
  causePreviewHeader.value?.scrollIntoView?.({ block: 'nearest' })
}

async function returnToQuestion(): Promise<void> {
  causeSelection.value = null
  await nextTick()
  questionHeader.value?.scrollIntoView?.({ block: 'nearest' })
  causeTrigger?.focus({ preventScroll: true })
}

watch([() => props.sessionId, selectedClass, selectedQuestionId, () => sortMode.value === 'step'], () => {
  causeSelection.value = null
  causeTrigger = null
})

watch(
  [() => props.sessionId, selectedQuestionId, () => causeStudent.value?.student_id, questionDetail, causePaperRetry],
  async ([sessionId, questionId, studentId, detail], _, onCleanup) => {
    causePaper.value = { state: 'idle', item: null, rubric: null }
    if (sessionId === null || questionId === null || studentId === undefined || !detail) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    causePaper.value.state = 'loading'
    try {
      const items = await fetchReviewItems(sessionId, questionId, { studentId, scope: 'all', signal: controller.signal })
      if (controller.signal.aborted) return
      const sameStudent = items.filter(item => item.student_id === studentId)
      const entry = sameStudent.find(item => item.question_id === questionId)
        ?? (sameStudent.length === 1 ? sameStudent[0] ?? null : null)
      const item = entry ? resolveReviewItem(entry) : null
      const rubric = item && hasStepMarks(item) && item.media.originals_available !== false
        ? await loadReviewRubric(sessionId, item.question_id).catch(() => null)
        : null
      if (!controller.signal.aborted) causePaper.value = { state: 'ready', item, rubric }
    } catch {
      if (!controller.signal.aborted) causePaper.value.state = 'error'
    }
  },
)

function selectQuestion(questionId: string): void {
  if (sortMode.value === 'step') sortMode.value = 'rate'
  if (questionId === selectedQuestionId.value && route.query.question === questionId) return
  void router.replace({ query: { ...route.query, question: questionId } })
}

function sortQuestions(mode: 'type' | 'rate') {
  const current = selectedQuestionId.value
  sortMode.value = mode
  if (current && selectedQuestionId.value !== current) selectQuestion(current)
}

function listRowFor(questionId: string): HTMLElement | null {
  return [...(listRoot.value?.querySelectorAll<HTMLElement>('[data-question-id]') ?? [])]
    .find((element) => element.dataset.questionId === questionId) ?? null
}

watch([selectedQuestionId, sortMode, () => selectedHotspot.value?.key], async ([questionId, mode]) => {
  await nextTick()
  const row = mode === 'step'
    ? listRoot.value?.querySelector<HTMLElement>('[data-step-key][aria-selected=true]')
    : questionId && listRowFor(questionId)
  if (!row) return
  const list = row.closest<HTMLElement>('.class-analysis__list-items')
  if (!list) return
  const bounds = list.getBoundingClientRect()
  const rect = row.getBoundingClientRect()
  if (rect.top < bounds.top) list.scrollTop += rect.top - bounds.top
  else if (rect.bottom > bounds.bottom) list.scrollTop += rect.bottom - bounds.bottom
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
    const response = await classAnalysisApi.getClassAnalysis(
      sessionId, controller.signal, className, 'summary', questionId, Boolean(props.importSession),
    )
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
    || !(event.target instanceof Element) || !event.target.closest('[role="option"]')) return
  const nextIndex = (index: number, count: number) => {
    if (event.key === 'Home') return 0
    if (event.key === 'End') return count - 1
    return event.key === 'ArrowDown' ? Math.min(index + 1, count - 1) : Math.max(index - 1, 0)
  }
  if (sortMode.value === 'step') {
    const list = hotspots.value
    if (!list.length) return
    event.preventDefault()
    const index = list.findIndex((entry) => entry.key === selectedHotspot.value?.key)
    const target = list[nextIndex(index, list.length)]
    if (target) {
      selectKeyStep(target.key)
      void nextTick(() => [...(listRoot.value?.querySelectorAll<HTMLElement>('[data-step-key]') ?? [])]
        .find((element) => element.dataset.stepKey === target.key)?.focus())
    }
    return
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

// 明细成绩（结果中心 store）提供满分/部分/0分结构和逐题深评入口。
const scopeStudents = computed(() => (resultsStore.results?.students ?? [])
  .filter((student) => !selectedClass.value || (student.class_name ?? '') === selectedClass.value))

// 合并给分：组条目替代成员题；成员明细只在满分/零分学生身上，
// 用成员明细算结构会偏差，结构按组口径（组条目或成员明细之和）统计。
const panelCombinedGroups = computed(() => combinedGroupMembers(
  resultsStore.results?.questions ?? [],
  resultsStore.results?.students ?? [],
))

const selectedStructure = computed(() => {
  const question = selectedQuestion.value
  if (question === null) return null
  const members = panelCombinedGroups.value.get(question.question_id)
  const structure = members !== undefined
    ? groupStructureFor(scopeStudents.value, question.question_id, members)
    : scoreStructureFor(scopeStudents.value, [question.question_id])
      .get(question.question_id)
  return structure !== undefined && structure.resolved > 0 ? structure : null
})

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
    patternEdit.value = null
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
    const next = await classAnalysisApi.getClassAnalysis(sessionId, controller.signal, requestedClass, 'overview')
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

function causeEvidenceRows(cause: ClassCause, variant: NonNullable<ClassCause['manifestations']>[number], studentId?: number) {
  const evidence = studentId === undefined ? variant.evidence : variant.evidence.filter(item => item.student_ids.includes(studentId))
  const rows = evidence.map((item) => {
    const answer = item.student_answer?.trim() ?? ''
    const steps = item.evidence_steps?.join('；').trim() ?? ''
    const stepText = steps === answer ? '' : steps
    const previousAnswers = cause.kind === 'carry_forward' && variant.source_question_id !== null
      ? (item.previous_answers ?? []).filter((previous) => previous.question_id === variant.source_question_id)
      : []
    // 不同失分步骤可引用同一份作答。当前学生的相同文字只显示一次。
    const key = JSON.stringify([
      answer, stepText, item.text,
      previousAnswers.map((previous) => [previous.question_id, previous.student_answer]),
    ])
    return [key, { key, answer, stepText, comment: item.text, previousAnswers }] as const
  })
  return [...new Map(rows).values()].filter(row => row.answer || row.stepText || row.comment || row.previousAnswers.length)
}

function canEditPattern(cause: ClassCause): boolean {
  return !!cause.kind && EDITABLE_KINDS.has(cause.kind)
}

function openPatternEdit(question: ClassAnalysisQuestion, cause: ClassCause): void {
  if (!cause.kind) return
  const allowed = KIND_CATEGORIES[cause.kind] ?? []
  patternEdit.value = {
    questionId: question.question_id,
    kind: cause.kind,
    category: cause.category && allowed.includes(cause.category)
      ? cause.category
      : (allowed[0] ?? ''),
    reason: cause.reason,
    newReason: cause.reason,
  }
  patternEditError.value = ''
}

async function savePatternEdit(): Promise<void> {
  const sessionId = props.sessionId
  const draft = patternEdit.value
  if (sessionId === null || !draft || patternEditLoading.value) return
  patternEditLoading.value = true
  patternEditError.value = ''
  try {
    await classAnalysisApi.editCausePattern(sessionId, {
      question_id: draft.questionId,
      kind: draft.kind,
      reason: draft.reason,
      new_reason: draft.newReason.trim(),
      category: draft.category || null,
      operation_token: `${sessionId}:${draft.questionId}:${Date.now()}`,
    })
    if (props.sessionId !== sessionId || patternEdit.value !== draft) return
    patternEdit.value = null
    invalidateClassAnalysis(sessionId)
    await load()
  } catch (error) {
    if (props.sessionId !== sessionId || patternEdit.value !== draft) return
    patternEditError.value = error instanceof ApiError
      ? (error.code === 'cause_pattern_not_ready' || error.code === 'cause_pattern_group_missing'
        ? '错因整理结果已变化，请刷新页面后重试。'
        : error.code === 'cause_pattern_category_invalid' || error.code === 'cause_pattern_name_blank'
          ? '错法名称或错误大类无效，请检查后重试。'
          : '修改失败，请稍后重试。')
      : '修改失败，请稍后重试。'
  } finally {
    patternEditLoading.value = false
  }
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
  const merged = question.answer_distribution?.groups.some((group) => group.merged_by_ai) ?? false
  return fill && !merged
    ? '按识别出的作答文字归组，写法相同才合并；运行 AI 整理后可合并同义写法。'
    : '按识别出的作答文字归组。'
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
          <div class="class-analysis__body">
            <aside
              ref="listRoot"
              class="class-analysis__list"
              aria-label="题目列表"
              @keydown="onListKeydown"
            >
              <div class="class-analysis__sort" role="group" aria-label="题目排序">
                <button
                  type="button"
                  :aria-pressed="sortMode === 'rate'"
                  title="得分率从低到高，相同得分率按题号排列"
                  @click="sortQuestions('rate')"
                >按得分率</button>
                <button
                  type="button"
                  :aria-pressed="sortMode === 'type'"
                  data-testid="sort-type"
                  @click="sortQuestions('type')"
                >{{ typeGroups ? '按题型' : '按题号' }}</button>
                <button
                  v-if="data.step_diagnosis"
                  type="button"
                  :aria-pressed="sortMode === 'step'"
                  :disabled="!hotspots.length"
                  data-testid="sort-step"
                  :title="hotspots.length ? '按独立失分比例查看关键步骤' : '本场没有可汇总的关键步骤记录'"
                  @click="sortMode = 'step'"
                >按关键步骤</button>
              </div>
              <div v-if="sortMode === 'step'" class="class-analysis__list-items" role="listbox" aria-label="关键步骤">
                <div v-for="hotspot in hotspots" :key="hotspot.key" class="class-analysis__hotspot-row">
                  <button type="button" role="option"
                    class="class-analysis__list-row" :class="{ 'is-selected': hotspot.key === selectedHotspot?.key }"
                    :aria-selected="hotspot.key === selectedHotspot?.key" :data-step-key="hotspot.key"
                    :tabindex="hotspot.key === selectedHotspot?.key ? 0 : -1"
                    @click="selectKeyStep(hotspot.key)">
                    <span class="class-analysis__list-head"><strong>{{ hotspot.name }}</strong><span class="class-analysis__list-rate">{{ hotspotRate(hotspot.independent, hotspot.observed) }}</span></span>
                    <span class="class-analysis__ratebar class-analysis__ratebar--low" aria-hidden="true"><i :style="{ width: hotspotRate(hotspot.independent, hotspot.observed) }"></i></span>
                    <span class="class-analysis__list-meta">独立失分 {{ hotspot.independent }}/{{ hotspot.observed }} 人 · {{ hotspot.questions.length }} 题</span>
                  </button>
                  <div class="key-step-repeats" data-testid="key-step-repeats">
                    <button :aria-expanded="expandedRepeatedStep === hotspot.key"
                      type="button"
                      class="key-step-repeats__count app-disclosure app-disclosure--caret"
                      :class="{ 'is-empty': !hotspot.repeated_students.length }"
                      :disabled="!hotspot.repeated_students.length"
                      :title="hotspot.repeated_students.length ? '展开反复卡住的学生名单' : '本关键步骤没有反复卡住的学生'"
                      @click.stop="toggleRepeatedStudents(hotspot.key)"
                    >其中反复卡住 {{ hotspot.repeated_students.length }} 人</button>
                    <Transition name="fx-disclosure">
                      <ul v-if="expandedRepeatedStep === hotspot.key" class="key-step-repeats__list">
                        <li v-for="student in hotspot.repeated_students" :key="student.student_id">
                          <button type="button" class="key-step-repeats__student app-text-action" @click.stop="openRepeatedStudent(student.student_id, hotspot.key)">
                            {{ student.student_name }}
                          </button>
                          <span>{{ student.fails }} 道小问</span>
                        </li>
                      </ul>
                    </Transition>
                  </div>
                </div>
              </div>
              <div v-else class="class-analysis__list-items" role="listbox" aria-label="题目">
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
                    class="class-analysis__list-row"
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
                      <span class="class-analysis__list-rate">得分率 {{ formatPercent(question.class_rate) }}</span>
                    </span>
                    <span
                      v-if="sortMode !== 'type' || question.subIndex !== null"
                      class="class-analysis__list-topic"
                    >
                      <template v-if="question.subIndex !== null">第 {{ question.subIndex }} 小问<template v-if="sortMode !== 'type'"> · </template></template>
                      <template v-if="sortMode !== 'type'">{{ question.primary_type || '未关联题型' }}</template>
                    </span>
                    <span class="class-analysis__list-meta">
                      <span>满分 {{ formatScore(question.max_score) }} 分</span>
                    </span>
                    <span
                      class="class-analysis__ratebar"
                      :class="`class-analysis__ratebar--${rateTone(question.class_rate)}`"
                      aria-hidden="true"
                    ><i :style="{ width: formatPercent(question.class_rate) }"></i></span>
                  </button>
                </template>
              </div>
            </aside>

            <div v-if="sortMode === 'step' && selectedHotspot" v-content-change="selectedHotspot.key" class="class-analysis__detail key-step__detail" data-testid="key-step-detail">
              <header class="class-analysis__detail-header">
                <strong>{{ selectedHotspot.name }}</strong><span>独立失分 {{ selectedHotspot.independent }} / {{ selectedHotspot.observed }} 人</span>
                <span v-if="selectedHotspot.confirmed_ai">其中 {{ selectedHotspot.confirmed_ai }} 人为教师确认总分，步骤为 AI 判断</span>
              </header>
              <StatePanel v-if="questionDetailState === 'loading'" kind="loading" compact title="正在读取本题诊断…" />
              <StatePanel v-else-if="questionDetailState === 'error'" kind="error" compact title="本题诊断暂时无法读取"
                retry-label="重新读取" @retry="retryQuestionDetail" />
              <div v-else-if="questionDetailState === 'ready'" class="class-analysis__detail-columns">
                <section class="class-analysis__outcome-section key-step__questions" aria-label="涉及的步骤">
                  <h3>涉及的步骤</h3>
                  <button v-for="row in hotspotQuestions" :key="`${row.questionId}:${row.step.step_id}`" type="button"
                    class="key-step__question" @click="selectQuestion(row.questionId)">
                    <span><b class="app-action-label">{{ row.questionId }}</b> · {{ row.step.step_id }} <QuestionHtmlBlock :text="row.step.goal" inline typeset-text /></span>
                    <small>独立失分 {{ row.step.counts.independent ?? 0 }} 人 · 受前一步影响 {{ row.step.counts.carried ?? 0 }} 人 · 整题未作答 {{ row.step.counts.blank ?? 0 }} 人</small>
                  </button>
                </section>
                <div class="class-analysis__outcome">
                  <section class="class-analysis__outcome-section" aria-label="步骤失分情况">
                    <h3>失分情况</h3>
                    <dl class="key-step__counts">
                      <dt>独立失分</dt><dd>{{ selectedHotspot.independent }} 人</dd>
                      <dt>受前一步影响</dt><dd>{{ selectedHotspot.carried }} 人</dd>
                      <dt>整题未作答</dt><dd>{{ selectedHotspot.blank }} 人</dd>
                      <dt>完成且未独立失分</dt><dd>{{ selectedHotspot.observed - selectedHotspot.independent }} 人</dd>
                      <dt>AI 判不准</dt><dd>{{ selectedHotspot.uncertain }} 人</dd>
                    </dl>
                    <p class="class-analysis__note">按学生计，同一学生在本关键步骤多次独立失分只算 1 人。分母只计独立失分或完成的学生。不同题的状态可能重叠，上述人数不相加。</p>
                  </section>
                  <section class="class-analysis__outcome-section" aria-label="关键步骤错因">
                    <h3>错因</h3>
                    <p v-if="selectedHotspot.causes_status === 'unclassified'" class="class-analysis__note">本场错因未按步骤归类。</p>
                    <p v-else-if="selectedHotspot.causes_status === 'partial'" class="class-analysis__note">部分错因未按步骤归类；下列只统计已有步骤归类的错因。</p>
                    <p v-if="selectedHotspot.causes.length" class="class-analysis__note">按已保存错因与当前独立失分学生合并，同一学生同一错法只计 1 人。</p>
                    <p v-else-if="selectedHotspot.causes_status !== 'unclassified'" class="class-analysis__note">暂无可关联的已保存错因。</p>
                    <ol class="class-analysis__causes">
                      <li v-for="cause in selectedHotspot.causes" :key="cause.reason">
                        <details class="class-analysis__cause-detail">
                          <summary><span v-if="cause.category" class="class-analysis__cause-tag">{{ cause.category }}</span><QuestionHtmlBlock :text="cause.reason" inline typeset-text /><b>{{ cause.count }} 人</b></summary>
                          <p class="class-analysis__note">涉及 {{ cause.questions.join('、') }}</p>
                          <p v-for="example in cause.examples" :key="example"><strong>阅卷说明：</strong><QuestionHtmlBlock :text="example" inline typeset-text /></p>
                        </details>
                      </li>
                    </ol>
                    <details class="class-analysis__cause-category">
                      <summary>题库里这一步的已确认典型错法 · {{ selectedHotspot.patterns.length }} 条</summary>
                      <ol class="class-analysis__causes"><li v-for="(pattern, index) in selectedHotspot.patterns" :key="index"><QuestionHtmlBlock :text="pattern.pattern" inline typeset-text /><b>{{ pattern.actual ? `实际出现 ${pattern.actual} 次` : '仅预测' }}</b></li></ol>
                      <p v-if="!selectedHotspot.patterns.length" class="class-analysis__note">暂无。</p>
                    </details>
                  </section>
                </div>
              </div>
            </div>
            <div v-else-if="selectedQuestion" v-content-change="selectedQuestion.question_id" class="class-analysis__detail" :data-question-id="selectedQuestion.question_id">
              <div class="class-analysis__detail-columns">
                <div class="class-analysis__question-main">
                  <header ref="questionHeader" class="class-analysis__detail-header class-analysis__question-header">
                    <h2 :title="selectedQuestion.question_id">
                      {{ selectedSubQuestion?.parentId ?? selectedQuestion.question_id }}
                      <span v-if="selectedSubQuestion">第 {{ selectedSubQuestion.index }} 小问</span>
                    </h2>
                    <span>满分 {{ formatScore(selectedQuestion.max_score) }} 分</span>
                    <span>得分率 <b>{{ formatPercent(selectedQuestion.class_rate) }}</b></span>
                    <div v-show="!activeCause" ref="referenceTarget" class="class-analysis__reference" />
                  </header>
                  <Transition name="fx-disclosure">
                    <ReviewAnswerPanel
                      v-if="props.sessionId !== null"
                      v-show="!activeCause"
                      :key="selectedQuestion.question_id"
                      :session-id="props.sessionId"
                      :question-id="selectedQuestion.question_id"
                      embedded
                      diagnosis
                      :reference-target="referenceTarget"
                      :import-session="importSession"
                      :step-stats="selectedQuestion.key_steps"
                      :available-step-keys="hotspots.map(hotspot => hotspot.key)"
                      @select-key-step="selectKeyStep"
                    />
                  </Transition>
                  <section v-if="activeCause" class="class-analysis__cause-paper" aria-label="学生本题作答">
                    <header ref="causePreviewHeader" class="class-analysis__cause-paper-head">
                      <div>
                        <h3>{{ causeStudent ? `${causeStudent.student_name} · ${selectedQuestion.question_id}` : '作答记录' }}</h3>
                        <p v-if="causeStudent" class="class-analysis__cause-paper-meta">
                          <template v-if="causeStudent.class_name">{{ causeStudent.class_name }} · </template>
                          {{ causeStudent.score === null ? '未记分' : `得分 ${formatScore(causeStudent.score)} / ${formatScore(selectedQuestion.max_score)} 分` }}
                        </p>
                      </div>
                      <AppButton variant="ghost" size="small" @click="returnToQuestion">
                        <template #leading><ArrowLeft :size="14" aria-hidden="true" /></template>
                        回到题目
                      </AppButton>
                    </header>
                    <StatePanel v-if="causePaper.state === 'loading'" compact kind="loading" title="正在读取答卷…" />
                    <StatePanel v-else-if="causePaper.state === 'error'" compact kind="error" title="答卷暂时无法读取"
                      retry-label="重试" @retry="causePaperRetry += 1" />
                    <PaperQuestionFocus v-else-if="causePaper.item" :key="causePaper.item.review_item_id"
                      :item="causePaper.item" :step-marks="causeMarks" :scale="1" cause />
                    <p v-else class="class-analysis__cause-paper-meta">{{ causeStudent ? '没有可查看的答卷图片' : '这条错因没有关联到具体学生' }}</p>
                    <div v-for="(observation, index) in causeObservations" :key="index" class="class-analysis__cause-manifestation">
                      <p v-if="observation.description" class="class-analysis__cause-observation"><strong>本题表现</strong><QuestionHtmlBlock :text="observation.description" inline typeset-text /></p>
                      <p v-if="observation.sourceQuestionId" class="class-analysis__cause-paper-meta">延续自 {{ observation.sourceQuestionId }}</p>
                      <div v-for="row in observation.rows" :key="row.key" class="class-analysis__cause-evidence">
                        <p v-if="row.answer"><strong>作答记录</strong><QuestionHtmlBlock :text="row.answer" inline typeset-text /></p>
                        <p v-if="row.stepText"><strong>步骤记录</strong><QuestionHtmlBlock :text="row.stepText" inline typeset-text /></p>
                        <p v-if="row.comment"><strong>原始批语</strong><QuestionHtmlBlock :text="row.comment" inline typeset-text /></p>
                        <p v-for="previous in row.previousAnswers" :key="previous.question_id"><strong>{{ previous.question_id }} 作答</strong><QuestionHtmlBlock :text="previous.student_answer || '未记录作答文字'" inline typeset-text /></p>
                      </div>
                    </div>
                    <p v-if="extraCauseComment" class="class-analysis__cause-observation"><strong>原始批语</strong><QuestionHtmlBlock :text="extraCauseComment" inline typeset-text /></p>
                  </section>
                </div>
                <div class="class-analysis__outcome">
                  <section v-if="selectedStructure" class="class-analysis__structure" aria-label="得分分布">
                    <h3>得分分布</h3>
                    <span class="class-analysis__structure-counts">
                      满分 {{ selectedStructure.full }} 人 · 部分得分 {{ selectedStructure.partial }} 人 · 0 分 {{ selectedStructure.zero }} 人
                    </span>
                    <span class="overview__structure" aria-hidden="true">
                      <i class="is-full" :style="{ width: structureWidth(selectedStructure.full, selectedStructure.resolved) }" :title="`满分 ${selectedStructure.full} 人`"></i>
                      <i class="is-partial" :style="{ width: structureWidth(selectedStructure.partial, selectedStructure.resolved) }" :title="`部分得分 ${selectedStructure.partial} 人`"></i>
                      <i class="is-zero" :style="{ width: structureWidth(selectedStructure.zero, selectedStructure.resolved) }" :title="`0 分 ${selectedStructure.zero} 人`"></i>
                    </span>
                  </section>
                  <StatePanel v-if="questionDetailState === 'loading'" kind="loading" compact title="正在读取失分情况和错因" />
                  <StatePanel v-else-if="questionDetailState === 'error'" kind="error" compact title="本题失分情况和错因暂时无法读取"
                    retry-label="重新读取" @retry="retryQuestionDetail" />
                  <template v-else>
                  <section class="class-analysis__outcome-section" aria-label="失分情况">
                    <h3>失分情况</h3>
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
                          <strong v-if="group.blank">未作答或无法辨认</strong>
                          <strong v-else><QuestionHtmlBlock :text="group.answer" inline typeset-text /></strong>
                          <span class="class-analysis__score-band-count">{{ group.student_ids.length }} 人 · {{ answerGroupShare(selectedQuestion, group) }}%</span>
                          <span class="class-analysis__score-band-track" aria-hidden="true"><i :style="{ width: `${answerGroupShare(selectedQuestion, group)}%` }"></i></span>
                          <span
                            v-if="group.matches_answer || group.merged_by_ai || group.variants?.length"
                            class="class-analysis__dist-tags"
                          >
                            <span v-if="group.matches_answer" class="class-analysis__dist-tag">与参考答案写法相同</span>
                            <span v-if="group.merged_by_ai" class="class-analysis__dist-tag" data-testid="dist-merged">AI 合并同义写法</span>
                            <span v-if="group.variants?.length" class="class-analysis__dist-variants">含 {{ group.variants.map(variant => `${variant.answer}（${variant.count}）`).join('、') }}</span>
                          </span>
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
                  <section class="class-analysis__outcome-section" aria-label="错因">
                    <h3>错因</h3>
                    <details v-for="section in selectedQuestion.causeSections" :key="section.kind" class="class-analysis__cause-category" :data-kind="section.kind" :open="section.kind === 'error' || section.kind === 'legacy'">
                      <summary>{{ section.label }}<span v-if="section.count !== null"> · {{ section.count }} 人</span><span v-if="section.categoryText" class="class-analysis__cause-categories">（{{ section.count !== null && section.sharedCategory ? section.sharedCategory : section.categoryText }}）</span></summary>
                      <TransitionGroup name="fx-disclosure" tag="ol" class="class-analysis__causes class-analysis__cause-list">
                        <li v-for="cause in (expandedCauses.has(section.key) ? section.causes : section.causes.slice(0, 5))" :key="cause.reason" class="class-analysis__cause-row">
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
                              <QuestionHtmlBlock :text="cause.reason" inline typeset-text />
                              <span class="class-analysis__cause-meta">
                                <span v-if="cause.category && cause.category !== section.sharedCategory" data-testid="cause-category">{{ cause.category }}</span>
                                <span v-if="cause.evidence?.length && cause.pattern_status === 'candidate'" class="class-analysis__cause-meta--new">新错法</span>
                                <span v-if="cause.teacher_edited" class="class-analysis__cause-meta--edited" data-testid="cause-teacher-edited">老师改过</span>
                              </span>
                            </span>
                            <b>{{ cause.count }} 人</b>
                          </component>
                          <AppIconButton
                            v-if="canEditPattern(cause)"
                            class="class-analysis__cause-confirm"
                            data-testid="cause-edit"
                            label="修改错因"
                            size="compact"
                            @click="openPatternEdit(selectedQuestion, cause)"
                          ><Pencil :size="14" aria-hidden="true" /></AppIconButton>
                          <div v-if="activeCause === cause && activeCauseStudents.length" class="class-analysis__score-list class-analysis__cause-roster" role="group" aria-label="该错因的学生">
                            <button v-for="student in activeCauseStudents" :key="student.student_id" type="button" class="class-analysis__score-chip"
                              :aria-pressed="student.student_id === causeStudent?.student_id" @click="selectCauseStudent(student.student_id)">
                              <span>{{ student.student_name }}<small v-if="activeCauseStudents.some(other => other.student_id !== student.student_id && other.student_name === student.student_name)">（{{ student.class_name }} {{ student.student_code }}）</small></span>
                              <b v-if="student.score !== null">{{ formatScore(student.score) }} 分</b>
                            </button>
                          </div>
                        </li>
                      </TransitionGroup>
                      <AppButton v-if="section.causes.length > 5" type="button" class="class-analysis__causes-toggle" :aria-expanded="expandedCauses.has(section.key)" variant="disclosure" size="small" @click="toggleCauses(section.key)">
                        {{ expandedCauses.has(section.key) ? '收起错因' : `展开其余 ${section.causes.length - 5} 条错因` }} · 共 {{ section.causes.length }} 条
                      </AppButton>
                    </details>
                    <span v-if="selectedQuestion.state === 'stale'" class="class-analysis__note" data-testid="cause-state">作答或批语已变化 · 显示上次整理结果</span>
                    <span v-if="!selectedQuestion.causeSections.length" class="class-analysis__note">{{ selectedQuestion.importNoCauses ? '导入的成绩没有学生作答内容，本题不整理错因' : (selectedQuestion.records.length ? (selectedQuestion.causes_grouped ? '没有可确认的共同错因，见下方原始证据' : '未记录具体错因') : '—') }}</span>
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

  <AppDialog :open="patternEdit !== null" :dismissible="!patternEditLoading" :title="patternEdit ? `${patternEdit.questionId} · 修改错法` : '修改错法'" class="class-analysis__preview" data-testid="cause-edit-dialog" @update:open="(value: boolean) => { if (!value) patternEdit = null }">
        <template v-if="patternEdit">
          <p class="class-analysis__note">修改名称后，同题考试会沿用新名称。</p>
          <label class="class-analysis__field">
            <span>错法名称</span>
            <input v-model="patternEdit.newReason" class="class-analysis__input app-input" data-testid="cause-edit-reason" maxlength="40" :disabled="patternEditLoading" />
          </label>
          <label class="class-analysis__field">
            <span>错误大类</span>
            <TSelect v-select-input class="app-select" v-model="patternEdit.category" aria-label="错误大类" data-testid="cause-edit-category" :disabled="patternEditLoading" :options="(KIND_CATEGORIES[patternEdit.kind] ?? []).map(category => ({ value: category, label: category }))" />
          </label>
          <p v-if="patternEditError" class="class-analysis__error app-notice" role="alert">{{ patternEditError }}</p>
        </template>
        <template v-if="patternEdit" #footer>
            <AppButton type="button" :disabled="patternEditLoading" variant="ghost" size="small" @click="patternEdit = null">取消</AppButton>
            <AppButton variant="primary" :loading="patternEditLoading" loading-label="正在保存" :disabled="!patternEdit.newReason.trim()" data-testid="cause-edit-submit" @click="savePatternEdit">
              保存修改
            </AppButton>
        </template>
  </AppDialog>
</template>
