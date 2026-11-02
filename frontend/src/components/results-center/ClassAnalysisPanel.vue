<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import TSelect from '../design-system/AppSelect.vue'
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
import { ApiError } from '../../api/errors'
import { jobApi, TERMINAL_JOB_STATUSES } from '../../api/jobs'
import { formatPercent, formatScore } from '../../lib/format'
import { useJobStore } from '../../stores/jobs'
import { useResultsCenterStore } from '../../stores/results-center'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import ReviewAnswerPanel from '../review/ReviewAnswerPanel.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import {
  combinedGroupMembers,
  groupStructureFor,
  scoreStructureFor,
  subQuestionLabelFor,
} from './results-overview'
import {
  cachedClassAnalysis,
  invalidateClassAnalysis,
  rememberClassAnalysis,
} from './class-analysis-cache'

const props = defineProps<{
  sessionId: number | null
  focusQuestion?: string | null
  initialClass?: string | null
  importSession?: boolean
}>()

const emit = defineEmits<{
  openStudent: [studentId: number, itemKey: string, event: MouseEvent]
}>()

const IMPORT_CHOICE_TYPES = new Set(['choice', 'single_choice'])

type QuestionRecord = ClassAnalysisQuestion['records'][number]

const route = useRoute()
const router = useRouter()
const ReviewLessonWorkspace = defineAsyncComponent(() => import('./ReviewLessonWorkspace.vue'))
const lessonOpen = computed(() => route.query.lesson === '1')
function openLesson(): void {
  void router.push({ query: { ...route.query, tab: 'analysis', lesson: '1', class: selectedClass.value,
    ...(props.sessionId === null ? {} : { session: String(props.sessionId) }),
    ...(selectedQuestionId.value ? { question: selectedQuestionId.value } : {}) } })
}
function closeLesson(): void {
  const query = { ...route.query }
  delete query.lesson
  void router.replace({ query })
}
function changeLessonClass(className: string): void {
  void router.push({ query: { ...route.query, class: className } })
}
const jobStore = useJobStore()
const resultsStore = useResultsCenterStore()
const analysis = ref<ClassAnalysisResponse | null>(null)
const selectedClass = ref(props.initialClass ?? '')
const listRoot = ref<HTMLElement | null>(null)
const sortMode = ref<'rate' | 'type' | 'step'>('rate')
const selectedStepKey = ref<string | null>(null)
const loadState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const errorMessage = ref('')
const questionDetail = ref<ClassAnalysisQuestion | null>(null)
const questionDetailState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
let questionController: AbortController | null = null
let loadGeneration = 0
let loadController: AbortController | null = null
const expandedBands = ref(new Set<string>())
const expandedCauses = ref(new Set<string>())
// 打开的 <details> 键；证据内容只在打开时渲染，减少长卷面的常驻 DOM。
const openDetails = ref(new Set<string>())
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
  activeJobId.value === null ? null : jobStore.jobs[activeJobId.value] ?? null
))

const generating = computed(() => {
  if (analysis.value?.status === 'generating') return true
  return activeJob.value !== null
    && !TERMINAL_JOB_STATUSES.has(activeJob.value.status)
})

const data = computed(() => analysis.value?.data ?? null)
const causeAnalysis = computed(() => analysis.value?.cause_analysis ?? null)
const causeStatusText = computed(() => {
  const state = causeAnalysis.value
  if (generating.value) return 'AI 整理中…'
  const organizeTip = analysis.value?.auto_generate === false
    ? '点页面顶部「AI 整理」。'
    : '复核完成后自动整理，或点页面顶部「AI 整理」。'
  const questionStates = state?.question_states
  if (questionStates?.stale) return `${questionStates.stale} 题作答或批语已变化，显示上次整理结果；${organizeTip}`
  if (!state || state.status === 'not_generated') return state?.failed_questions
    ? `错因整理未完成，保留原始理由；${organizeTip}`
    : state?.stale ? `作答、批语或题目依据已变化；${organizeTip}` : `当前按原始表述合并；${organizeTip}整理后可结合真实作答。`
  if (state.status === 'partial') return `部分题目已整理，${state.pending_questions} 题仍显示原始理由；${organizeTip}`
  return '已结合现有作答整理；展开可核对本题表现、作答与批语。同一学生同类只计一次，不同类可重复出现。'
})
const diagnosticQuestions = computed(() => {
  const questions = (data.value?.questions ?? []).map((question) => (
    question.question_id === questionDetail.value?.question_id ? questionDetail.value : question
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
        return { kind, label, key: `${question.question_id}:${kind}`, causes, count, categoryText }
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
  void router.push({
    name: 'student-evidence',
    params: { studentId },
    query: { keyStep: stepKey },
  })
}
const selectedHotspot = computed(() => hotspots.value.find((entry) => entry.key === selectedStepKey.value) ?? hotspots.value[0] ?? null)
const hotspotQuestions = computed(() => {
  const key = selectedHotspot.value?.key
  const rows: { questionId: string; step: KeyStepStats }[] = []
  for (const question of diagnosticQuestions.value) {
    for (const step of question.key_steps ?? []) {
      if (step.key_steps.some((target) => target.key === key)) rows.push({ questionId: question.question_id, step })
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

function selectQuestion(questionId: string): void {
  if (sortMode.value === 'step') sortMode.value = 'rate'
  if (questionId === selectedQuestionId.value && route.query.question === questionId) return
  void router.replace({ query: { ...route.query, question: questionId } })
}

function listRowFor(questionId: string): HTMLElement | null {
  return [...(listRoot.value?.querySelectorAll<HTMLElement>('[data-question-id]') ?? [])]
    .find((element) => element.dataset.questionId === questionId) ?? null
}

watch(selectedQuestionId, async (questionId) => {
  if (questionId === null) return
  await nextTick()
  listRowFor(questionId)?.scrollIntoView?.({ block: 'nearest' })
})

watch(
  [selectedQuestionId, selectedClass, () => props.sessionId, analysis, lessonOpen],
  async ([questionId, className, sessionId]) => {
    questionController?.abort()
    questionDetail.value = null
    questionDetailState.value = 'idle'
    if (questionId === null || sessionId === null || analysis.value === null || lessonOpen.value) return
    const controller = new AbortController()
    questionController = controller
    questionDetailState.value = 'loading'
    try {
      const response = await classAnalysisApi.getClassAnalysis(
        sessionId, controller.signal, className, 'summary', questionId,
      )
      if (controller.signal.aborted) return
      questionDetail.value = response.data?.questions.find((question) => question.question_id === questionId) ?? null
      questionDetailState.value = questionDetail.value ? 'ready' : 'error'
    } catch {
      if (!controller.signal.aborted) questionDetailState.value = 'error'
    }
  },
)

function onListKeydown(event: KeyboardEvent): void {
  if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
  if (sortMode.value === 'step') {
    const list = hotspots.value
    if (!list.length) return
    event.preventDefault()
    const index = list.findIndex((entry) => entry.key === selectedHotspot.value?.key)
    const target = list[event.key === 'ArrowDown' ? Math.min(index + 1, list.length - 1) : Math.max(index - 1, 0)]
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
  const nextIndex = event.key === 'ArrowDown'
    ? Math.min(index + 1, list.length - 1)
    : Math.max(index - 1, 0)
  const target = list[nextIndex]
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

// 复核抽屉保存后，父页面先使摘要过期，再按当前题和班级重取诊断。
watch(() => resultsStore.results, (value, previous) => {
  if (value !== null && previous !== null && value.session_id === props.sessionId) void load()
}, { flush: 'post' })

watch(
  () => props.sessionId,
  () => {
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

watch(
  () => activeJob.value?.status,
  (status) => {
    if (status !== undefined && TERMINAL_JOB_STATUSES.has(status)) {
      if (props.sessionId !== null) invalidateClassAnalysis(props.sessionId)
      void load()
    }
  },
)

async function load(): Promise<void> {
  if (lessonOpen.value) return
  const sessionId = props.sessionId
  const generation = ++loadGeneration
  loadController?.abort()
  const controller = new AbortController()
  loadController = controller
  if (sessionId === null) {
    analysis.value = null
    loadState.value = 'idle'
    return
  }
  const requestedClass = selectedClass.value
  const cached = cachedClassAnalysis(sessionId, requestedClass)
  if (cached) {
    // 总览和题目导航共用摘要；详情按所选题单独读取。
    analysis.value = cached
    loadState.value = 'ready'
    void ensureTracked(cached.active_job_id)
    return
  } else {
    loadState.value = 'loading'
    expandedBands.value = new Set()
    expandedCauses.value = new Set()
    openDetails.value = new Set()
  }
  errorMessage.value = ''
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
    if (cached) return
    loadState.value = 'error'
    errorMessage.value = '班级分析暂时无法读取，请稍后重试。'
  }
}

watch(lessonOpen, (open) => { if (!open) void load() })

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


function causeStudents(question: ClassAnalysisQuestion, ids: number[]): string {
  return question.records.filter((record) => record.student_id !== undefined && ids.includes(record.student_id))
    .map((record) => `${record.student_name}（${!selectedClass.value && record.class_name ? `${record.class_name}，` : ''}${formatScore(record.score)} 分）`).join('、')
}

function evidenceStudentCount(items: ClassCauseEvidence[]): number {
  return new Set(items.flatMap((item) => item.student_ids)).size
}

function previousAnswersFor(
  cause: ClassCause,
  sourceQuestionId: string | null,
  item: ClassCauseEvidence,
): NonNullable<ClassCauseEvidence['previous_answers']> {
  if (cause.kind !== 'carry_forward' || sourceQuestionId === null) return []
  return (item.previous_answers ?? []).filter((previous) => previous.question_id === sourceQuestionId)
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
    if (props.sessionId !== sessionId) return
    patternEdit.value = null
    invalidateClassAnalysis(sessionId)
    await load()
  } catch (error) {
    if (props.sessionId !== sessionId) return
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
  <ReviewLessonWorkspace v-if="lessonOpen && props.sessionId !== null" :session-id="props.sessionId"
    :class-name="selectedClass" :class-names="analysis?.class_names" :focus-question="selectedQuestionId"
    @close="closeLesson" @change-class="changeLessonClass" />
  <section v-show="!lessonOpen" class="class-analysis" aria-label="试题诊断">
      <StatePanel
        v-if="props.sessionId === null"
        kind="empty"
        title="请先选择考试"
        description="在左侧栏“当前考试”中选择。"
      />
      <template v-else>
        <div v-if="analysis" class="class-analysis__toolbar">
          <div class="class-analysis__scope-row">
          <label class="class-analysis__toggle">
            <span>查看范围</span>
            <TSelect v-select-input class="app-select" v-model="selectedClass" aria-label="查看班级" :options="[{ value: '', label: '全部班级（合并）' }, ...(analysis.class_names ?? []).map(name => ({ value: name, label: name }))]" @change="load" />
          </label>
          <p v-if="data" class="class-analysis__exam-meta">
            满分 {{ formatScore(data.exam.full_score) }} 分 · 参考 {{ data.present }} 人<template
              v-if="data.roster_absent.length"
            > · 名册另有 {{ data.roster_absent.length }} 人{{ importSession ? '在成绩表中没有成绩' : '未检测到答卷' }}</template><template
              v-if="data.exam.graded_at"
            > · {{ importSession ? '导入完成' : '批改完成' }} {{ formatShortDate(data.exam.graded_at) }}</template>
          </p>
          <span class="class-analysis__privacy">含学生姓名，请勿直接外发</span>
          <AppButton v-if="data" size="small" data-testid="open-review-lesson" @click="openLesson">编排讲评</AppButton>
          </div>
          <p v-if="data?.step_diagnosis" class="class-analysis__step-scope" data-testid="step-diagnosis-scope">
            有逐步记录 {{ data.step_diagnosis.students }} 人 · 教师确认总分沿用 AI 步骤 {{ data.step_diagnosis.confirmed_ai_rows }} 条 ·
            教师最终分无可用步骤未计入 {{ data.step_diagnosis.excluded_teacher_total_only }} 条。记录按学生与题计数。
          </p>
          <p class="class-analysis__cause-status" data-testid="cause-analysis-status">{{ causeStatusText }}</p>
        </div>
        <p v-if="analysis?.small_sample" class="class-analysis__note" data-testid="small-sample-note">
          当前范围参考人数较少，比率指标解读需谨慎。
        </p>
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
          @retry="load"
        />
        <StatePanel
          v-else-if="analysis?.status === 'no_data'"
          kind="empty"
          :title="importSession ? '当前范围尚无已导入成绩' : '当前范围尚无已批改成绩'"
          data-testid="class-analysis-empty"
        />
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
                  @click="sortMode = 'rate'"
                >按得分率</button>
                <button
                  type="button"
                  :aria-pressed="sortMode === 'type'"
                  data-testid="sort-type"
                  @click="sortMode = 'type'"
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
                    @click="selectKeyStep(hotspot.key)">
                    <span class="class-analysis__list-head"><strong>{{ hotspot.name }}</strong><span>{{ hotspotRate(hotspot.independent, hotspot.observed) }}</span></span>
                    <span class="class-analysis__ratebar class-analysis__ratebar--low" aria-hidden="true"><i :style="{ width: hotspotRate(hotspot.independent, hotspot.observed) }"></i></span>
                    <span class="class-analysis__list-meta">独立失分 {{ hotspot.independent }}/{{ hotspot.observed }} 人 · {{ hotspot.questions.length }} 题</span>
                  </button>
                  <div class="key-step-repeats" data-testid="key-step-repeats">
                    <button
                      type="button"
                      class="key-step-repeats__count"
                      :class="{ 'is-empty': !hotspot.repeated_students.length }"
                      :disabled="!hotspot.repeated_students.length"
                      :title="hotspot.repeated_students.length ? '展开反复卡住的学生名单' : '本关键步骤没有反复卡住的学生'"
                      @click.stop="toggleRepeatedStudents(hotspot.key)"
                    >其中反复卡住 {{ hotspot.repeated_students.length }} 人</button>
                    <ul v-if="expandedRepeatedStep === hotspot.key" class="key-step-repeats__list">
                      <li v-for="student in hotspot.repeated_students" :key="student.student_id">
                        <button type="button" class="key-step-repeats__student" @click.stop="openRepeatedStudent(student.student_id, hotspot.key)">
                          {{ student.student_name }}
                        </button>
                        <span>{{ student.fails }} 道小问</span>
                      </li>
                    </ul>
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

            <div v-if="sortMode === 'step' && selectedHotspot" class="class-analysis__detail key-step__detail" data-testid="key-step-detail">
              <header class="class-analysis__detail-header">
                <strong>{{ selectedHotspot.name }}</strong><span>独立失分 {{ selectedHotspot.independent }} / {{ selectedHotspot.observed }} 人</span>
                <span v-if="selectedHotspot.confirmed_ai">其中 {{ selectedHotspot.confirmed_ai }} 人为教师确认总分，步骤为 AI 判断</span>
              </header>
              <StatePanel v-if="questionDetailState === 'loading'" kind="loading" compact title="正在读取本题诊断…" />
              <StatePanel v-else-if="questionDetailState === 'error'" kind="error" compact title="本题诊断暂时无法读取，请重新选择题目。" />
              <div v-else-if="questionDetailState === 'ready'" class="class-analysis__detail-columns">
                <section class="class-analysis__outcome-section key-step__questions" aria-label="涉及的步骤">
                  <h3>涉及的步骤</h3>
                  <button v-for="row in hotspotQuestions" :key="`${row.questionId}:${row.step.step_id}`" type="button"
                    class="key-step__question" @click="selectQuestion(row.questionId)">
                    <span><b>{{ row.questionId }}</b> · {{ row.step.step_id }} <QuestionHtmlBlock :text="row.step.goal" inline typeset-text /></span>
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
            <div v-else-if="selectedQuestion" class="class-analysis__detail" :data-question-id="selectedQuestion.question_id">
              <header class="class-analysis__detail-header">
                <strong>{{ selectedQuestion.question_id }}</strong>
                <span>满分 {{ formatScore(selectedQuestion.max_score) }} 分</span>
                <span>得分率 {{ formatPercent(selectedQuestion.class_rate) }}</span>
                <span v-if="selectedStructure" class="class-analysis__structure">
                  <span
                    class="overview__structure"
                    role="img"
                    :aria-label="`满分 ${selectedStructure.full} 人，部分得分 ${selectedStructure.partial} 人，0 分 ${selectedStructure.zero} 人`"
                  >
                    <i class="is-full" :style="{ width: structureWidth(selectedStructure.full, selectedStructure.resolved) }" :title="`满分 ${selectedStructure.full} 人`"></i>
                    <i class="is-partial" :style="{ width: structureWidth(selectedStructure.partial, selectedStructure.resolved) }" :title="`部分得分 ${selectedStructure.partial} 人`"></i>
                    <i class="is-zero" :style="{ width: structureWidth(selectedStructure.zero, selectedStructure.resolved) }" :title="`0 分 ${selectedStructure.zero} 人`"></i>
                  </span>
                  <span class="class-analysis__structure-counts">
                    满分 {{ selectedStructure.full }} · 部分 {{ selectedStructure.partial }} · 0 分 {{ selectedStructure.zero }}
                  </span>
                </span>
              </header>
              <div class="class-analysis__detail-columns">
                <ReviewAnswerPanel
                  v-if="props.sessionId !== null"
                  :key="selectedQuestion.question_id"
                  :session-id="props.sessionId"
                  :question-id="selectedQuestion.question_id"
                  embedded
                  :import-session="importSession"
                  :step-stats="selectedQuestion.key_steps"
                  :available-step-keys="hotspots.map(hotspot => hotspot.key)"
                  @select-key-step="selectKeyStep"
                  class="class-analysis__embedded-panel"
                />
                <div class="class-analysis__outcome">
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
                          class="class-analysis__score-band-toggle"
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
                      </div>
                      <span class="class-analysis__note">{{ answerDistributionNote(selectedQuestion) }}</span>
                    </div>
                    <div v-else-if="selectedQuestion.records.length" class="class-analysis__score-bands">
                      <div v-for="band in selectedQuestion.scoreBands" :key="band.key" class="class-analysis__score-band">
                        <button type="button" class="class-analysis__score-band-toggle" :aria-expanded="expandedBands.has(band.key)" :disabled="!band.records.length" :title="`${band.description}；占本题失分人数 ${band.share}%`" @click="toggleBand(band.key)">
                          <span class="class-analysis__score-band-arrow" :class="{ 'is-expanded': expandedBands.has(band.key) }" aria-hidden="true">▶</span>
                          <strong>{{ band.label }}</strong>
                          <span class="class-analysis__score-band-count">{{ band.records.length }} 人 · {{ band.share }}%</span>
                          <span class="class-analysis__score-band-track" aria-hidden="true"><i :style="{ width: `${band.share}%` }"></i></span>
                        </button>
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
                      </div>
                      <span class="class-analysis__note">共 {{ selectedQuestion.records.length }} 人失分，档内按得分从高到低排列</span>
                    </div>
                    <span v-if="!selectedQuestion.records.length" class="class-analysis__note">无人失分</span>
                  </section>
                  <section class="class-analysis__outcome-section" aria-label="错因">
                    <h3>错因</h3>
                    <details v-for="section in selectedQuestion.causeSections" :key="section.kind" class="class-analysis__cause-category" :data-kind="section.kind" :open="section.kind === 'error' || section.kind === 'legacy'">
                      <summary>{{ section.label }}<span v-if="section.count !== null"> · {{ section.count }} 人</span><span v-if="section.categoryText" class="class-analysis__cause-categories">（{{ section.categoryText }}）</span></summary>
                      <ol class="class-analysis__causes">
                        <li v-for="(cause, causeIndex) in (expandedCauses.has(section.key) ? section.causes : section.causes.slice(0, 5))" :key="cause.reason">
                          <details
                            v-if="cause.evidence?.length"
                            class="class-analysis__cause-detail"
                            @toggle="syncDetailOpen($event, `${section.key}#${causeIndex}`)"
                          >
                            <summary>
                              <span v-if="cause.category" class="class-analysis__cause-tag" data-testid="cause-category">{{ cause.category }}</span>
                              <span v-if="cause.pattern_status === 'candidate'" class="class-analysis__cause-tag class-analysis__cause-tag--new">新错法</span>
                              <span v-if="cause.teacher_edited" class="class-analysis__cause-tag class-analysis__cause-tag--edited" data-testid="cause-teacher-edited">老师改过</span>
                              <QuestionHtmlBlock :text="cause.reason" inline typeset-text /><b>{{ cause.count }} 人</b>
                              <AppButton
                                v-if="canEditPattern(cause)"
                                type="button"
                                class="class-analysis__cause-confirm"
                                data-testid="cause-edit"
                                variant="ghost" size="small" @click.stop.prevent="openPatternEdit(selectedQuestion, cause)"
                              >修改</AppButton>
                            </summary>
                            <template v-if="openDetails.has(`${section.key}#${causeIndex}`)">
                            <div v-for="(variant, variantIndex) in (cause.manifestations ?? [{ description: '', source_question_id: null, evidence: cause.evidence }])" :key="variantIndex" class="class-analysis__cause-manifestation">
                              <p v-if="variant.description" class="class-analysis__cause-observation">本题表现：<QuestionHtmlBlock :text="variant.description" inline typeset-text /></p>
                              <p v-if="variant.source_question_id" class="class-analysis__note">延续自 {{ variant.source_question_id }}</p>
                              <div v-for="(item, index) in variant.evidence" :key="index" class="class-analysis__cause-evidence">
                                <p v-if="item.student_answer"><strong>作答记录：</strong><QuestionHtmlBlock :text="item.student_answer" inline typeset-text /></p>
                                <p v-else-if="cause.kind" class="class-analysis__note">未保存作答文字，具体原因以已有证据为限。</p>
                                <p v-if="item.evidence_steps?.length"><strong>已有步骤记录：</strong><QuestionHtmlBlock :text="item.evidence_steps.join('；')" inline typeset-text /></p>
                                <p><strong v-if="cause.kind">原始批语：</strong><QuestionHtmlBlock :text="item.text" inline typeset-text /></p>
                                <p v-for="previous in previousAnswersFor(cause, variant.source_question_id, item)" :key="previous.question_id"><strong>{{ previous.question_id }} 作答：</strong><QuestionHtmlBlock :text="previous.student_answer || '未记录作答文字'" inline typeset-text /></p>
                                <small>{{ causeStudents(selectedQuestion, item.student_ids) }}</small>
                              </div>
                            </div>
                            </template>
                          </details>
                          <template v-else>
                            <span v-if="cause.category" class="class-analysis__cause-tag">{{ cause.category }}</span>
                            <span v-if="cause.teacher_edited" class="class-analysis__cause-tag class-analysis__cause-tag--edited" data-testid="cause-teacher-edited">老师改过</span>
                            <QuestionHtmlBlock :text="cause.reason" inline typeset-text /><b>{{ cause.count }} 人</b>
                            <AppButton
                              v-if="canEditPattern(cause)"
                              type="button"
                              class="class-analysis__cause-confirm"
                              data-testid="cause-edit"
                              variant="ghost" size="small" @click="openPatternEdit(selectedQuestion, cause)"
                            >修改</AppButton>
                          </template>
                        </li>
                      </ol>
                      <AppButton v-if="section.causes.length > 5" type="button" class="class-analysis__causes-toggle" :aria-expanded="expandedCauses.has(section.key)" variant="ghost" size="small" @click="toggleCauses(section.key)">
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
                      <template v-if="openDetails.has(`${selectedQuestion.question_id}:uncertain`)">
                        <div v-for="(item, index) in selectedQuestion.cause_review.uncertain" :key="index" class="class-analysis__cause-evidence">
                          <p v-if="item.student_answer">作答记录：<QuestionHtmlBlock :text="item.student_answer" inline typeset-text /></p>
                          <p><QuestionHtmlBlock :text="item.text" inline typeset-text /></p><small>{{ causeStudents(selectedQuestion, item.student_ids) }}</small>
                        </div>
                      </template>
                    </details>
                    <details
                      v-if="selectedQuestion.cause_review?.positive.length"
                      class="class-analysis__cause-review"
                      @toggle="syncDetailOpen($event, `${selectedQuestion.question_id}:positive`)"
                    >
                      <summary>未归为错因的批语 · {{ evidenceStudentCount(selectedQuestion.cause_review.positive) }} 人</summary>
                      <template v-if="openDetails.has(`${selectedQuestion.question_id}:positive`)">
                        <div v-for="(item, index) in selectedQuestion.cause_review.positive" :key="index" class="class-analysis__cause-evidence">
                          <p v-if="item.student_answer">作答记录：<QuestionHtmlBlock :text="item.student_answer" inline typeset-text /></p>
                          <p><QuestionHtmlBlock :text="item.text" inline typeset-text /></p><small>{{ causeStudents(selectedQuestion, item.student_ids) }}</small>
                        </div>
                      </template>
                    </details>
                  </section>
                </div>
              </div>
            </div>
          </div>
        </template>
      </template>
    </section>

  <AppDialog :open="patternEdit !== null" :title="patternEdit ? `${patternEdit.questionId} · 修改错法` : '修改错法'" class="class-analysis__preview" data-testid="cause-edit-dialog" @update:open="(value: boolean) => { if (!value) patternEdit = null }">
        <template v-if="patternEdit">
          <p class="class-analysis__note">修改名称后，同题考试会沿用新名称。</p>
          <label class="class-analysis__field">
            <span>错法名称</span>
            <input v-model="patternEdit.newReason" class="class-analysis__input app-input" data-testid="cause-edit-reason" maxlength="40" />
          </label>
          <label class="class-analysis__field">
            <span>错误大类</span>
            <TSelect v-select-input class="app-select" v-model="patternEdit.category" aria-label="错误大类" data-testid="cause-edit-category" :options="(KIND_CATEGORIES[patternEdit.kind] ?? []).map(category => ({ value: category, label: category }))" />
          </label>
          <p v-if="patternEditError" class="class-analysis__error" role="alert">{{ patternEditError }}</p>
          <div class="class-analysis__dialog-actions">
            <AppButton type="button" :disabled="patternEditLoading" variant="ghost" size="small" @click="patternEdit = null">取消</AppButton>
            <AppButton variant="primary" :loading="patternEditLoading" loading-label="正在保存" :disabled="!patternEdit.newReason.trim()" data-testid="cause-edit-submit" @click="savePatternEdit">
              保存修改
            </AppButton>
          </div>
        </template>
  </AppDialog>
</template>
