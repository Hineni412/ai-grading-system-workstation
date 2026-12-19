<script setup lang="ts">
import { ArrowLeft, Check, ChevronDown, ChevronLeft, ChevronRight, Keyboard } from '@lucide/vue'
import { DialogClose, PopoverClose, PopoverContent, PopoverRoot, PopoverTrigger } from 'reka-ui'
import { computed, nextTick, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import type { CauseTheme } from '../../api/cause-overview'
import type { ResultsCenterStudent } from '../../api/results-center'
import { fetchCropLayout, fetchReviewItems, resolveReviewItem, type CropLayoutSegment, type ResolvedReviewItem } from '../../api/review'
import type { EvidenceSource } from '../../composables/use-evidence-viewer'
import { formatScore } from '../../lib/format'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import ReviewAnswerPanel from '../review/ReviewAnswerPanel.vue'
import ReviewEvidenceViewer from '../review/ReviewEvidenceViewer.vue'
import { loadReviewRubric } from '../review/review-rubric-cache'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import { subQuestionOf } from './results-overview'
import { buildStepMarks, teacherStepsFor, type StepMark } from './step-marks'

export type RosterStudent = Pick<ResultsCenterStudent, 'student_id' | 'student_name' | 'class_name'> & {
  student_code?: string | null
  examples?: Record<string, string[]>
  papers?: { sessionId: number; sessionName: string; questionIds: string[] }[]
}
export type AnswerRoster = {
  title: string
  questionId?: string
  reason: string
  students: RosterStudent[]
  initialId: number
  samples?: { studentId: number; questionId: string }[]
}
export type CauseDetailTarget =
  | { kind: 'question'; questionId: string }
  | { kind: 'student'; studentId: number; themeKey?: string; questionId?: string }
  | ({ kind: 'roster' } & AnswerRoster)

type EvidencePaper = NonNullable<RosterStudent['papers']>[number]
type EvidenceQuestion = EvidencePaper & { parentId: string; label: string; sampleStudent?: RosterStudent }
type EvidenceSelection = {
  question: EvidenceQuestion
  choices: EvidenceQuestion[]
  studentId: number
  studentName: string
  themeKey?: string
}
type EvidenceRow = { item: ResolvedReviewItem; steps: StepMark[]; cropLayout: CropLayoutSegment[] | null }

const sources = [
  { value: 'crop', media: 'crop_url', label: '裁剪证据', key: '1' },
  { value: 'original_front', media: 'original_front_url', label: '原卷正面', key: '2' },
  { value: 'original_back', media: 'original_back_url', label: '原卷反面', key: '3' },
] as const

function groupQuestions(paper: EvidencePaper): EvidenceQuestion[] {
  const groups = new Map<string, string[]>()
  for (const qid of new Set(paper.questionIds)) {
    const parentId = subQuestionOf(qid)?.parentId ?? qid
    const group = groups.get(parentId) ?? []
    group.push(qid)
    groups.set(parentId, group)
  }
  return [...groups].map(([parentId, questionIds]) => ({
    ...paper, parentId, questionIds, label: questionIds.length > 1 ? parentId : questionIds[0]!,
  }))
}

function individualQuestion(paper: EvidencePaper, qid: string): EvidenceQuestion {
  return { ...paper, parentId: subQuestionOf(qid)?.parentId ?? qid, label: qid, questionIds: [qid] }
}

function rosterQuestions(paper: EvidencePaper): EvidenceQuestion[] {
  const grouped = groupQuestions(paper).filter(question => question.questionIds.length > 1)
  const groupByFirst = new Map(grouped.map(question => [question.questionIds[0]!, question]))
  return [...new Set(paper.questionIds)].flatMap(qid => {
    const question = individualQuestion(paper, qid)
    const group = groupByFirst.get(qid)
    if (!group) return [question]
    // 合看按小问号读卷，单独的小问仍沿用传入的浏览顺序。
    group.questionIds.sort((a, b) => (subQuestionOf(a)?.index ?? 0) - (subQuestionOf(b)?.index ?? 0))
    return [group, question]
  })
}

function partLabel(qid: string): string {
  const part = subQuestionOf(qid)
  return part ? `第 ${part.index} 问` : qid
}

const props = defineProps<{
  sessionId: number
  sessionName: string
  themes: CauseTheme[]
  target: CauseDetailTarget | null
  className: string
}>()
const emit = defineEmits<{ close: []; restoreFocus: [] }>()
const repeated = (entry: { question_ids: string[]; earlier: unknown[] }) => entry.question_ids.length >= 2 || entry.earlier.length > 0
const classLabel = (name: string) => /^\d+$/.test(name) ? `${name} 班` : name || '未填写班级'
const manifestation = computed(() => props.target?.kind === 'roster' ? props.target : null)
const questionId = computed(() => props.target?.kind === 'question' ? props.target.questionId : null)
const questionThemes = computed(() => props.themes.filter(t => t.questions.some(q => q.question_id === questionId.value)))
const questionStudents = computed(() => {
  const students = new Map<number, { id: number; name: string; className: string; themes: string[] }>()
  for (const theme of questionThemes.value) {
    for (const student of theme.students.filter(s => s.question_ids.includes(questionId.value!))) {
      const entry = students.get(student.student_id) ?? { id: student.student_id, name: student.student_name, className: student.class_name, themes: [] }
      entry.themes.push(theme.theme)
      students.set(entry.id, entry)
    }
  }
  return [...students.values()]
})
const studentThemes = computed(() => {
  const target = props.target
  if (target?.kind !== 'student') return []
  return props.themes.flatMap(theme => {
    const entry = theme.students.find(s => s.student_id === target.studentId)
    if (!entry) return []
    const papers = [
      { sessionId: props.sessionId, sessionName: props.sessionName, questionIds: entry.question_ids },
      ...entry.earlier.map(p => ({ sessionId: p.session_id, sessionName: p.session_name, questionIds: p.question_ids })),
    ].filter(paper => paper.questionIds.length)
      .map(paper => ({
        ...paper,
        choices: target.questionId && theme.key === target.themeKey && paper.sessionId === props.sessionId
          ? rosterQuestions(paper) : groupQuestions(paper),
      }))
    return [{ theme, entry, papers, choices: papers.flatMap(paper => paper.choices) }]
  }).sort((a, b) => Number(repeated(b.entry)) - Number(repeated(a.entry)))
})
const student = computed(() => studentThemes.value[0]?.entry ?? null)
const repeatedStudentThemes = computed(() => studentThemes.value.filter(topic => repeated(topic.entry)).length)

const showAllStudents = ref(false)
const evidence = shallowRef<EvidenceSelection | null>(null)
const identity = ref<HTMLElement | null>(null)
const body = ref<HTMLElement | null>(null)
const roster = ref<HTMLUListElement | null>(null)
const archiveTopics = ref<HTMLElement | null>(null)
const activeStudentIndex = computed(() => (
  manifestation.value?.students.findIndex(s => s.student_id === evidence.value?.studentId) ?? -1
))
const activeQuestion = computed(() => evidence.value?.question ?? null)
const viewingOtherQuestion = computed(() => {
  const finding = manifestation.value
  return Boolean(finding?.reason && finding.questionId && activeQuestion.value?.label !== finding.questionId)
})
const currentExamples = computed(() => {
  const examples = manifestation.value?.students[activeStudentIndex.value]?.examples
  return [...new Set(activeQuestion.value?.questionIds.flatMap(id => examples?.[id] ?? []))]
})
const title = computed(() => {
  if (manifestation.value) return viewingOtherQuestion.value && activeQuestion.value
    ? `${activeQuestion.value.label} · 学生作答` : manifestation.value.title
  if (questionId.value) return `${questionId.value} · 错因与作答`
  return `${student.value?.student_name ?? '学生'} · 错因档案`
})
const grouped = computed(() => (activeQuestion.value?.questionIds.length ?? 0) > 1)
const questionIndex = computed(() => evidence.value?.choices.indexOf(evidence.value.question) ?? -1)
const paperLabel = (paper: EvidencePaper) => paper.sessionId === props.sessionId ? '本场考试' : paper.sessionName
const questionOptions = computed(() => evidence.value?.choices.map((q, value) => {
  const paper = q.sessionId === props.sessionId ? '本场' : q.sessionName
  const label = q.questionIds.length > 1 && manifestation.value ? `${q.label}（合看小问）` : q.label
  return { value, label: `${paper} · ${label}${q.sampleStudent ? ` · ${q.sampleStudent.student_name}` : ''}` }
}) ?? [])
const sampleQuestions = computed(() => {
  const finding = manifestation.value
  const paper = { sessionId: props.sessionId, sessionName: props.sessionName, questionIds: [] }
  return finding?.samples?.flatMap(({ studentId, questionId: qid }) => {
    const sampleStudent = finding.students.find(s => s.student_id === studentId)
    return sampleStudent ? [{ ...individualQuestion(paper, qid), sampleStudent }] : []
  }) ?? []
})
function adjacentQuestion(offset: -1 | 1): number {
  const choices = evidence.value?.choices ?? []
  for (let index = questionIndex.value + offset; index >= 0 && index < choices.length; index += offset) {
    // 名单里的合看项仍可从下拉打开，逐题切换时直接到各道题或小问。
    if (!manifestation.value || choices[index]!.questionIds.length === 1) return index
  }
  return -1
}
const previousQuestion = computed(() => adjacentQuestion(-1))
const nextQuestion = computed(() => adjacentQuestion(1))
const evidenceRows = shallowRef<EvidenceRow[]>([])
const evidenceLoading = ref(false)
const evidenceError = ref('')
const missingQuestions = ref<string[]>([])
const failedQuestions = ref<string[]>([])
const evidenceSource = ref<EvidenceSource>('crop')
const marksVisible = ref(true)
const previewOpen = ref(false)

const availableSources = computed(() =>
  sources.filter(({ media }) => evidenceRows.value.some(({ item }) => item.media[media])),
)

const evidenceFrames = computed(() => {
  const media = sources.find(option => option.value === evidenceSource.value)!.media
  const rows = evidenceRows.value.filter(({ item }) => item.media[media])
  if (!rows.length) return []
  if (!grouped.value) return [{ item: rows[0]!.item, annotations: undefined, label: '' }]

  const frames = new Map<string, EvidenceRow[]>()
  for (const row of rows) {
    const links = row.item.media
    // 小问可能共用裁剪区域，但每条结果都有自己的图片链接。
    const frameKey = media === 'crop_url' && row.cropLayout?.length
      ? JSON.stringify([links.original_front_url, links.original_back_url, row.cropLayout])
      : links[media]!
    const frame = frames.get(frameKey) ?? []
    frame.push(row)
    frames.set(frameKey, frame)
  }
  return [...frames.values()].map((frame) => ({
    item: frame[0]!.item,
    annotations: { steps: frame.flatMap(({ steps }) => steps), cropLayout: frame[0]!.cropLayout, items: frame.map(row => row.item) },
    label: frames.size > 1 ? frame.map(({ item }) => partLabel(item.question_id)).join('、') : '',
  }))
})

function evidenceComment(item: ResolvedReviewItem): string {
  const text = item.deduction_reason || item.error_summary || ''
  const answer = /^objective_answer\s*=\s*(.+)$/s.exec(text)
  return answer ? `识别作答：${answer[1]}` : text || '未保存批语。'
}

let evidenceController: AbortController | null = null
function keepDrawerFocus(): void {
  const dialog = identity.value?.closest('[role="dialog"]')
  if (!dialog?.contains(document.activeElement)) return
  // 切换后，旧画布可能卸载，上一位／下一位按钮也可能禁用。
  void nextTick(() => {
    const focused = document.activeElement
    if (props.target && (!dialog.contains(focused) || focused?.matches(':disabled'))) {
      identity.value?.focus({ preventScroll: true })
    }
  })
}
function selectEvidence(selection: EvidenceSelection): void {
  if (!evidence.value) previewOpen.value = false
  const studentChanged = selection.studentId !== evidence.value?.studentId
  evidence.value = selection
  if (body.value) body.value.scrollTop = 0
  if (studentChanged && manifestation.value) {
    void nextTick(() => roster.value?.querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' }))
  }
  keepDrawerFocus()
}
function selectStudentEvidence(topic: (typeof studentThemes.value)[number], question: EvidenceQuestion): void {
  selectEvidence({
    question, choices: topic.choices, themeKey: topic.theme.key,
    studentId: topic.entry.student_id, studentName: topic.entry.student_name,
  })
}
function isSelectedStudentEvidence(themeKey: string, question: EvidenceQuestion): boolean {
  const active = evidence.value
  return active?.themeKey === themeKey && active.question.sessionId === question.sessionId
    && active.question.label === question.label
}
let questionScroll = 0
async function returnToQuestion() {
  const studentId = evidence.value?.studentId
  evidence.value = null
  await nextTick()
  if (!body.value) return
  body.value.scrollTop = questionScroll
  const origin = body.value.querySelector<HTMLElement>(`[data-roster-id="${studentId}"]`)
  if (origin) {
    origin.focus({ preventScroll: true })
    origin.scrollIntoView({ block: 'nearest' })
  } else identity.value?.focus({ preventScroll: true })
}
function selectSingleQuestion(qid: string, studentId: number, studentName: string): void {
  questionScroll = body.value?.scrollTop ?? 0
  const question = individualQuestion({ sessionId: props.sessionId, sessionName: props.sessionName, questionIds: [qid] }, qid)
  selectEvidence({ question, choices: [question], studentId, studentName })
}
function selectQuestion(index: number): void {
  const selection = evidence.value
  if (!selection) return
  const question = selection.choices[index]
  if (question && question !== selection.question) {
    selectEvidence({
      ...selection, question,
      studentId: question.sampleStudent?.student_id ?? selection.studentId,
      studentName: question.sampleStudent?.student_name ?? selection.studentName,
    })
  }
}
function selectRosterStudent(entry: RosterStudent, initialQuestion?: string): void {
  const finding = manifestation.value
  if (!finding || evidence.value?.studentId === entry.student_id) return
  const fallback = initialQuestion ?? finding.questionId
  const papers = entry.papers?.filter(paper => paper.questionIds.length) ?? []
  const choices = finding.samples ? sampleQuestions.value
    : (papers.length ? papers : [{
      sessionId: props.sessionId, sessionName: props.sessionName, questionIds: fallback ? [fallback] : [],
    }]).flatMap(rosterQuestions)
  const forStudent = finding.samples ? choices.filter(q => q.sampleStudent?.student_id === entry.student_id) : choices
  const previous = activeQuestion.value
  const question = forStudent.find(q => initialQuestion && q.sessionId === props.sessionId && q.label === initialQuestion)
    ?? forStudent.find(q => q.sessionId === previous?.sessionId && q.label === previous.label)
    ?? forStudent.find(q => q.sessionId === previous?.sessionId && q.parentId === previous.parentId)
    ?? forStudent.find(q => q.sessionId === props.sessionId && q.label === finding.questionId)
    ?? forStudent.find(q => q.questionIds.length === 1)
  if (!question) return
  selectEvidence({ question, choices, studentId: entry.student_id, studentName: entry.student_name })
}
function stepStudent(offset: number): void {
  const next = manifestation.value?.students[activeStudentIndex.value + offset]
  if (next) selectRosterStudent(next)
}
async function loadEvidenceRow(item: ResolvedReviewItem, withMarks: boolean, signal: AbortSignal): Promise<EvidenceRow> {
  const layoutUrl = item.media.crop_layout_url
  if (!withMarks) return { item, steps: [], cropLayout: null }
  const [rubric, cropLayout] = await Promise.all([
    loadReviewRubric(item.session_id, item.question_id).catch(() => null),
    layoutUrl ? fetchCropLayout(layoutUrl, signal).catch(() => null) : Promise.resolve(null),
  ])
  const part = subQuestionOf(item.question_id)
  const steps = buildStepMarks(item, rubric, teacherStepsFor(item)).map(mark => ({
    ...mark, key: `${item.review_item_id}:${mark.key}`, labelPrefix: part ? `（${part.index}）` : item.question_id,
  }))
  return { item, steps, cropLayout }
}
async function loadEvidence(): Promise<void> {
  evidenceController?.abort()
  evidenceRows.value = []
  evidenceError.value = ''
  missingQuestions.value = []
  failedQuestions.value = []
  const selection = evidence.value
  evidenceLoading.value = selection !== null
  if (!selection) return
  const current = new AbortController()
  evidenceController = current
  const { question, studentId } = selection
  try {
    const results = await Promise.allSettled(question.questionIds.map(qid =>
      fetchReviewItems(question.sessionId, qid, { scope: 'all', studentId, signal: current.signal }),
    ))
    if (current.signal.aborted) return
    const items = new Map<string, ResolvedReviewItem>()
    const missing: string[] = []
    const failed: string[] = []
    for (const [index, result] of results.entries()) {
      const qid = question.questionIds[index]!
      if (result.status === 'rejected') {
        failed.push(qid)
        continue
      }
      const item = result.value.find(row => row.student_id === studentId)
      if (item) {
        const resolved = resolveReviewItem(item)
        items.set(resolved.review_item_id, resolved)
      } else missing.push(qid)
    }
    if (!items.size) {
      const failure = results.find(result => result.status === 'rejected')
      if (failure) throw failure.reason
    }
    const rows = await Promise.all([...items.values()].map(item =>
      loadEvidenceRow(item, question.questionIds.length > 1, current.signal),
    ))
    if (current.signal.aborted) return
    evidenceRows.value = rows
    missingQuestions.value = missing
    failedQuestions.value = failed
    if (!availableSources.value.some(({ value }) => value === evidenceSource.value)) {
      evidenceSource.value = availableSources.value[0]?.value ?? 'crop'
    }
  } catch (error) {
    if (!current.signal.aborted) evidenceError.value = error instanceof Error ? error.message : '读取作答失败'
  } finally {
    if (!current.signal.aborted) evidenceLoading.value = false
  }
}
watch(() => {
  const selection = evidence.value
  return selection ? JSON.stringify([selection.question.sessionId, selection.studentId, selection.question.questionIds]) : null
}, loadEvidence)
watch(() => props.target, (target) => {
  evidence.value = null
  evidenceSource.value = 'crop'
  marksVisible.value = true
  showAllStudents.value = false
  if (target?.kind === 'roster') {
    const first = target.students.find(s => s.student_id === target.initialId) ?? target.students[0]
    if (first) selectRosterStudent(first, target.questionId)
  } else if (target?.kind === 'student') {
    const topic = studentThemes.value.find(row => row.theme.key === target.themeKey && row.choices.length)
      ?? studentThemes.value.find(row => row.choices.length)
    const question = topic?.choices.find(q => q.sessionId === props.sessionId && q.label === target.questionId)
      ?? topic?.choices[0]
    if (topic && question) selectStudentEvidence(topic, question)
  }
}, { immediate: true })
onBeforeUnmount(() => evidenceController?.abort())

function focusOnOpen(event: Event): void {
  if (!identity.value) return
  event.preventDefault()
  identity.value.focus({ preventScroll: true })
  archiveTopics.value?.querySelector('[aria-pressed="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
}

function restoreFocus(event: Event): void {
  event.preventDefault()
  emit('restoreFocus')
}

function onKeydown(event: KeyboardEvent): void {
  if (!evidence.value || event.defaultPrevented || event.isComposing || event.altKey
    || event.ctrlKey || event.metaKey || event.shiftKey) return
  if (event.target instanceof HTMLElement
    && (event.target.isContentEditable || event.target.closest('input, textarea, select, .cause-drawer__question-menu, .cause-drawer__shortcuts'))) return

  const key = event.key.toLowerCase()
  if ((key === 'w' || key === 's') && (manifestation.value?.students.length ?? 0) > 1) {
    stepStudent(key === 'w' ? -1 : 1)
  } else if ((key === 'a' || key === 'd') && questionOptions.value.length > 1) {
    selectQuestion(key === 'a' ? previousQuestion.value : nextQuestion.value)
  } else if (key === 'm' && evidenceFrames.value.length && !event.repeat) {
    marksVisible.value = !marksVisible.value
    keepDrawerFocus()
  } else {
    const source = availableSources.value.find(option => option.key === key)
    if (!source) return
    evidenceSource.value = source.value
    keepDrawerFocus()
  }
  event.preventDefault()
}

function togglePreview(event: Event): void {
  previewOpen.value = (event.currentTarget as HTMLDetailsElement).open
}
</script>

<template>
  <Sheet :open="target !== null" @update:open="value => { if (!value) emit('close') }">
    <SheetContent class="cause-drawer" :class="{ 'cause-drawer--manifestation': manifestation, 'cause-drawer--reading': evidence, 'cause-drawer--archive': target?.kind === 'student' }" :show-close="false"
      :aria-describedby="undefined" @open-auto-focus="focusOnOpen" @close-auto-focus="restoreFocus"
      @keydown="onKeydown">
      <SheetHeader class="cause-drawer__header">
        <div ref="identity" class="cause-drawer__identity" tabindex="-1">
          <SheetTitle as="h2">{{ title }}</SheetTitle>
          <p>{{ sessionName }} · {{ target?.kind === 'student' ? classLabel(student?.class_name ?? '') : className ? classLabel(className) : '全部班级' }}</p>
          <div v-if="manifestation?.reason" class="cause-drawer__finding">
            <span v-if="viewingOtherQuestion">名单来自 {{ manifestation.questionId }} · </span>
            <QuestionHtmlBlock :text="manifestation.reason" inline typeset-text />
            <div v-for="example in currentExamples" :key="example" class="cause-drawer__example">
              <QuestionHtmlBlock :text="example" inline wrap typeset-text />
            </div>
          </div>
        </div>
        <div v-if="evidence && activeQuestion" class="cause-drawer__header-evidence">
          <div class="cause-drawer__tools">
            <div v-if="target?.kind !== 'student' && questionOptions.length > 1" class="cause-drawer__question-picker" role="group" aria-label="切换答卷题目或小问">
              <AppIconButton label="上一题" title="上一题或小问（A）" aria-keyshortcuts="A" size="small"
                :disabled="previousQuestion < 0" @click="selectQuestion(previousQuestion)"><ChevronLeft :size="16" aria-hidden="true" /></AppIconButton>
              <PopoverRoot>
                <PopoverTrigger as-child>
                  <AppButton class="cause-drawer__question-trigger" variant="secondary" size="small"
                    :aria-label="`当前答卷题目，${questionOptions[questionIndex]?.label}`" :title="questionOptions[questionIndex]?.label">
                    <span>{{ questionOptions[questionIndex]?.label }}</span><ChevronDown :size="14" aria-hidden="true" />
                  </AppButton>
                </PopoverTrigger>
                <PopoverContent class="cause-drawer__question-menu fx-popover" aria-label="答卷题目" align="start" :side-offset="6">
                  <PopoverClose v-for="option in questionOptions" :key="option.value" as-child>
                    <AppButton class="cause-drawer__question-option" variant="ghost" size="small"
                      :aria-pressed="option.value === questionIndex" @click="selectQuestion(option.value)">
                      <span>{{ option.label }}</span>
                      <Check v-if="option.value === questionIndex" :size="14" aria-hidden="true" />
                    </AppButton>
                  </PopoverClose>
                </PopoverContent>
              </PopoverRoot>
              <AppIconButton label="下一题" title="下一题或小问（D）" aria-keyshortcuts="D" size="small"
                :disabled="nextQuestion < 0" @click="selectQuestion(nextQuestion)"><ChevronRight :size="16" aria-hidden="true" /></AppIconButton>
            </div>
            <div class="cause-drawer__sources" role="group" aria-label="作答图片来源">
              <AppButton v-for="source in sources" :key="source.value" class="is-evidence-source" variant="secondary" size="small"
                :aria-pressed="evidenceSource === source.value && availableSources.includes(source)" :aria-keyshortcuts="source.key"
                :title="`${source.label}（${source.key}）`" :disabled="!availableSources.includes(source)"
                @click="evidenceSource = source.value">{{ source.label }}</AppButton>
            </div>
            <PopoverRoot>
              <PopoverTrigger as-child>
                <AppButton variant="ghost" size="small"><template #leading><Keyboard :size="16" aria-hidden="true" /></template>快捷键</AppButton>
              </PopoverTrigger>
              <PopoverContent class="cause-drawer__shortcuts fx-popover" aria-label="答卷快捷键" align="end" :side-offset="8">
                <dl>
                  <div v-if="(manifestation?.students.length ?? 0) > 1"><dt><kbd>W</kbd> / <kbd>S</kbd></dt><dd>上一位 / 下一位学生</dd></div>
                  <div v-if="questionOptions.length > 1"><dt><kbd>A</kbd> / <kbd>D</kbd></dt><dd>上一题 / 下一题（含小问）</dd></div>
                  <div><dt><kbd>1</kbd> / <kbd>2</kbd> / <kbd>3</kbd></dt><dd>裁剪证据 / 原卷正面 / 原卷反面</dd></div>
                  <div><dt><kbd>M</kbd></dt><dd>显示或隐藏批改标记</dd></div>
                  <div><dt><kbd>Shift</kbd> + <kbd>WASD</kbd></dt><dd>图片获得焦点后平移</dd></div>
                  <div><dt><kbd>Esc</kbd></dt><dd>关闭弹层或抽屉</dd></div>
                </dl>
              </PopoverContent>
            </PopoverRoot>
          </div>
          <div class="cause-drawer__selection" aria-live="polite">
            <strong v-if="target?.kind === 'student'">{{ paperLabel(activeQuestion) }} · {{ activeQuestion.label }}</strong>
            <template v-else>
              <strong>{{ evidence.studentName }}<span :class="{ 'sr-only': questionOptions.length > 1 }"> · {{ activeQuestion.label }}</span></strong>
              <span v-if="questionOptions.length <= 1 && activeQuestion.sessionId !== sessionId">{{ activeQuestion.sessionName }}</span>
            </template>
            <span v-for="{ item } in evidenceRows" :key="item.review_item_id" class="cause-drawer__score">
              <span>{{ grouped ? partLabel(item.question_id) : item.teacher_locked ? '教师最终分' : '当前得分' }}</span>
              <strong>{{ item.score_awarded === null ? '未记分' : formatScore(item.score_awarded) }}</strong>
              <template v-if="item.score_awarded !== null"> / {{ formatScore(item.max_score) }} 分</template>
              <template v-if="grouped && item.teacher_locked"> · 教师最终分</template>
            </span>
          </div>
        </div>
        <DialogClose as-child>
          <AppIconButton class="cause-drawer__close" label="关闭" icon="close" aria-keyshortcuts="Escape" />
        </DialogClose>
      </SheetHeader>
      <aside v-if="manifestation" class="cause-drawer__roster" aria-label="符合条件的学生">
        <div class="cause-drawer__roster-head">
          <h3>学生名单 <span>{{ manifestation.students.length }} 人</span></h3>
          <div v-if="manifestation.students.length > 1" class="cause-drawer__pager" role="group" aria-label="切换学生">
            <AppButton variant="secondary" size="small" title="上一位（W）" aria-keyshortcuts="W" :disabled="activeStudentIndex <= 0" @click="stepStudent(-1)">上一位</AppButton>
            <span aria-live="polite" aria-atomic="true">{{ activeStudentIndex + 1 }} / {{ manifestation.students.length }}</span>
            <AppButton variant="secondary" size="small" title="下一位（S）" aria-keyshortcuts="S" :disabled="activeStudentIndex >= manifestation.students.length - 1" @click="stepStudent(1)">下一位</AppButton>
          </div>
        </div>
        <ul ref="roster" class="cause-drawer__roster-list">
          <li v-for="entry in manifestation.students" :key="entry.student_id">
            <button type="button" class="cause-drawer__roster-student app-choice-mark" :aria-current="evidence?.studentId === entry.student_id ? 'true' : undefined" @click="selectRosterStudent(entry)">
              <span>{{ entry.student_name }}</span>
              <small>{{ classLabel(entry.class_name ?? '') }}<template v-if="entry.student_code"> · {{ entry.student_code }}</template></small>
            </button>
          </li>
        </ul>
      </aside>
      <aside v-else-if="target?.kind === 'student'" class="cause-drawer__archive" aria-labelledby="cause-archive-topics-title">
        <header class="cause-drawer__archive-head">
          <h3 id="cause-archive-topics-title">失误机制</h3>
          <span>{{ studentThemes.length }} 个<template v-if="repeatedStudentThemes"> · {{ repeatedStudentThemes }} 个反复</template></span>
        </header>
        <div ref="archiveTopics" class="cause-drawer__archive-topics">
          <section v-for="topic in studentThemes" :key="topic.theme.key" class="cause-drawer__archive-topic"
            :class="{ 'is-current': evidence?.themeKey === topic.theme.key }">
            <header class="cause-drawer__archive-topic-head">
              <h4>{{ topic.theme.theme }}</h4>
              <div class="cause-drawer__archive-meta">
                <span>{{ topic.theme.category }}</span>
                <span v-if="topic.entry.question_ids.length >= 2">本场 {{ topic.entry.question_ids.length }} 题</span>
                <span v-if="topic.entry.earlier.length" class="cause-drawer__archive-history">以前也错</span>
              </div>
            </header>
            <div v-for="paper in topic.papers" :key="paper.sessionId" class="cause-drawer__archive-paper">
              <span>{{ paperLabel(paper) }}</span>
              <div class="cause-drawer__archive-questions">
                <AppButton v-for="question in paper.choices" :key="question.label" variant="secondary" size="small"
                  :class="{ 'is-selected': isSelectedStudentEvidence(topic.theme.key, question) }"
                  :aria-label="`查看${paperLabel(paper)} ${question.label} 作答`"
                  :aria-pressed="isSelectedStudentEvidence(topic.theme.key, question)"
                  @click="selectStudentEvidence(topic, question)">{{ question.label }}</AppButton>
              </div>
            </div>
          </section>
        </div>
      </aside>
      <div ref="body" class="cause-drawer__body">
        <template v-if="evidence && activeQuestion">
          <AppButton v-if="questionId" class="cause-drawer__back" variant="ghost" size="small" @click="returnToQuestion"><template #leading><ArrowLeft :size="15" aria-hidden="true" /></template>返回本题错因</AppButton>
          <section aria-label="学生作答证据">
            <StatePanel v-if="evidenceLoading" compact kind="loading" title="正在读取作答" />
            <StatePanel v-else-if="evidenceError" compact kind="error" title="作答暂时无法读取" :description="evidenceError" retry-label="重新加载" @retry="loadEvidence" />
            <template v-else-if="evidenceRows.length">
              <div v-if="failedQuestions.length" class="cause-drawer__notice" role="status">
                {{ failedQuestions.join('、') }} 的作答暂时无法读取
                <AppButton variant="ghost" size="small" @click="loadEvidence">重新加载</AppButton>
              </div>
              <p v-if="missingQuestions.length" class="cause-drawer__notice" role="status">{{ missingQuestions.join('、') }} 没有找到该生的作答记录。</p>
              <div v-if="evidenceFrames.length" class="cause-drawer__frames">
                <ReviewEvidenceViewer v-for="frame in evidenceFrames" :key="frame.item.review_item_id"
                  v-model:marks-visible="marksVisible" class="cause-drawer__evidence"
                  :item="frame.item" :previous-item="null" :next-item="null" :source="evidenceSource"
                  :annotations="frame.annotations" :expandable="false" wasd-shortcuts>
                  <template v-if="frame.label" #leading><span class="cause-drawer__frame-label">{{ frame.label }}</span></template>
                </ReviewEvidenceViewer>
              </div>
              <p v-else class="cause-drawer__muted">未保存作答图片，下方保留已有批语。</p>
              <div class="cause-drawer__reason">
                <h3>已有记录</h3>
                <div v-for="{ item } in evidenceRows" :key="item.review_item_id" class="cause-drawer__comment">
                  <strong v-if="grouped">{{ partLabel(item.question_id) }}</strong>
                  <QuestionHtmlBlock :text="evidenceComment(item)" typeset-text />
                </div>
              </div>
            </template>
            <StatePanel v-else compact kind="empty" title="没有找到该生本题的作答记录"
              :description="manifestation?.questionId ? undefined : '该机制的历史关联仍保留，当前无法展示对应作答。'" />
          </section>
          <details class="cause-drawer__preview" @toggle="togglePreview">
            <summary>查看这道题的题面与评分依据</summary>
            <Transition name="fx-disclosure-retain">
              <ReviewAnswerPanel v-if="previewOpen" :key="`${activeQuestion.sessionId}:${activeQuestion.label}`" :session-id="activeQuestion.sessionId" :question-id="activeQuestion.label" embedded />
            </Transition>
          </details>
        </template>
        <template v-else-if="questionId">
          <p class="cause-drawer__summary">{{ questionStudents.length }} 名学生涉及本题失误机制 · {{ questionThemes.length }} 项机制</p>
          <details class="cause-drawer__preview" open>
            <summary>原题与评分依据</summary>
            <ReviewAnswerPanel :key="`${sessionId}:${questionId}`" :session-id="sessionId" :question-id="questionId" embedded />
          </details>
          <section class="cause-drawer__section">
            <h3>具体错法</h3>
            <div v-for="theme in questionThemes" :key="theme.key" class="cause-drawer__theme">
              <h4>{{ theme.theme }} <span>{{ theme.category }}</span></h4>
              <p v-for="m in theme.manifestations.filter(m => m.questions.some(q => q.question_id === questionId))" :key="m.reason" class="cause-drawer__manifestation"><QuestionHtmlBlock :text="m.reason" inline typeset-text /><span>{{ m.questions.find(q => q.question_id === questionId)?.count }} 人</span></p>
            </div>
          </section>
          <section class="cause-drawer__section">
            <h3>涉及学生 <span>{{ questionStudents.length }} 人</span></h3>
            <p v-if="!questionStudents.length" class="cause-drawer__muted">本题暂无可查看的学生作答。</p>
            <TransitionGroup name="fx-disclosure">
              <button v-for="s in showAllStudents ? questionStudents : questionStudents.slice(0, 8)" :key="s.id" :data-roster-id="s.id"
                type="button" class="cause-drawer__student" @click="selectSingleQuestion(questionId, s.id, s.name)">
                <span>{{ s.name }}<small>{{ classLabel(s.className) }} · {{ s.themes.join('、') }}</small></span>
                <span class="cause-drawer__action app-action-label">查看作答</span>
              </button>
            </TransitionGroup>
            <AppButton v-if="questionStudents.length > 8" variant="disclosure" size="small" :aria-expanded="showAllStudents" @click="showAllStudents = !showAllStudents">{{ showAllStudents ? '收起名单' : `查看其余 ${questionStudents.length - 8} 人` }}</AppButton>
          </section>
        </template>
        <StatePanel v-else-if="target?.kind === 'student'" compact kind="empty" title="该生本场没有可查看的错因作答" />
      </div>
    </SheetContent>
  </Sheet>
</template>

<style src="../../styles/review-evidence.css"></style>
<style src="../../styles/cause-detail-drawer.css"></style>
