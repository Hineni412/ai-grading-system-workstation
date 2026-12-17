<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import type { ClassAnalysisRecord, ClassCause } from '../../api/class-analysis'
import type { Finding } from '../../api/overview-findings'
import { fetchReviewItems, resolveReviewItem, type ResolvedReviewItem, type ReviewRubricSection } from '../../api/review'
import { formatScore } from '../../lib/format'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { loadReviewRubric } from '../review/review-rubric-cache'
import FindingComparison from './FindingComparison.vue'
import PaperQuestionFocus from './PaperQuestionFocus.vue'
import { buildStepMarks, teacherStepsFor, type StepMark } from './step-marks'

const props = defineProps<{
  sessionId: number
  questionId: string
  cause: ClassCause
  student?: ClassAnalysisRecord
  example?: Finding
  position: number
  total: number
  paired: boolean
  side: string
}>()
defineEmits<{ move: [delta: number] }>()

const causePaperRetry = ref(0)
const causePaper = ref<{
  state: 'idle' | 'loading' | 'ready' | 'error'
  item: ResolvedReviewItem | null
  rubric: ReviewRubricSection | null
}>({ state: 'idle', item: null, rubric: null })

const causeObservations = computed(() => {
  const cause = props.cause
  if (!cause) return []
  const variants = cause.manifestations?.length ? cause.manifestations
    : [{ description: '', source_question_id: null, evidence: cause.evidence ?? [] }]
  return variants.map(variant => ({
    description: variant.description,
    sourceQuestionId: variant.source_question_id,
    rows: causeEvidenceRows(cause, variant, props.student?.student_id),
  })).filter(observation => observation.rows.length > 0)
})

const extraCauseComment = computed(() => causeObservations.value.some(observation => observation.rows.some(row => row.comment))
  ? ''
  : props.student?.deduction_reason || props.student?.error_summary
    || causePaper.value.item?.deduction_reason || causePaper.value.item?.error_summary || '')

const causeMarks = computed<StepMark[]>(() => {
  const { item, rubric } = causePaper.value
  const studentId = props.student?.student_id
  if (!item || item.student_id !== studentId || item.question_id !== props.questionId) return []
  const teacherSteps = teacherStepsFor(item)
  if (item.teacher_locked && !teacherSteps) return []
  const marks = buildStepMarks(item, rubric, teacherSteps)
  const selected = new Set<StepMark>()
  for (const evidence of props.cause?.evidence ?? []) {
    const step = evidence.matched_step
    if (!step || !evidence.student_ids.includes(studentId)) continue
    const matches = marks.filter(mark => mark.stepId === step.step_id
      && (!step.part_id || !mark.partId || mark.partId === step.part_id))
    const mark = matches[0]
    if (matches.length !== 1 || !mark) continue
    const lost = teacherSteps
      ? mark.displayScore < mark.maxScore
      : mark.carriedFrom === null && mark.achievement !== 'full' && mark.achievement !== 'equivalent'
    if (lost) selected.add(mark)
  }
  return marks.filter(mark => selected.has(mark) || mark.tone === 'success')
})


watch(
  [() => props.sessionId, () => props.questionId, () => props.student?.student_id, () => props.cause, causePaperRetry],
  async ([sessionId, questionId, studentId, detail], _, onCleanup) => {
    causePaper.value = { state: 'idle', item: null, rubric: null }
    if (sessionId === null || questionId === null || studentId === undefined || !detail) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    causePaper.value.state = 'loading'
    try {
      const items = await fetchReviewItems(sessionId, questionId, { studentId, scope: 'all', signal: controller.signal })
      if (controller.signal.aborted) return
      // 合并给分可能仅有一条组记录，沿用复核接口给出的唯一记录。
      const sameStudent = items.filter(item => item.student_id === studentId)
      const entry = sameStudent.find(item => item.question_id === questionId)
        ?? (sameStudent.length === 1 ? sameStudent[0] : undefined)
      const item = entry ? resolveReviewItem(entry) : null
      const rubric = item && Array.isArray(item.metadata.step_assessments)
        ? await loadReviewRubric(sessionId, item.question_id).catch(() => null)
        : null
      if (!controller.signal.aborted) causePaper.value = { state: 'ready', item, rubric }
    } catch {
      if (!controller.signal.aborted) causePaper.value.state = 'error'
    }
  }, { immediate: true },
)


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

</script>

<template>
  <article class="diagnosis-answer" :aria-label="side + '作答'">
    <header v-if="student" class="diagnosis-answer__header">
      <div>
        <b>{{ student.student_name }}</b>
        <span>{{ [student.class_name, student.student_code].filter(Boolean).join(' · ') }}</span>
        <b>{{ student.score === null ? '未记分' : formatScore(student.score) + ' 分' }}</b>
      </div>
      <div v-if="total > (paired ? 2 : 1)" class="diagnosis-answer__pager">
        <button :aria-label="side + '上一份作答'" @click="$emit('move', -1)"><ChevronLeft :size="16" /></button>
        <span>{{ position }} / {{ total }}</span>
        <button :aria-label="side + '下一份作答'" @click="$emit('move', 1)"><ChevronRight :size="16" /></button>
      </div>
    </header>
    <StatePanel v-if="causePaper.state === 'loading'" compact kind="loading" title="正在读取答卷…" />
    <StatePanel v-else-if="causePaper.state === 'error'" compact kind="error" title="答卷暂时无法读取"
      retry-label="重试" @retry="causePaperRetry += 1" />
    <PaperQuestionFocus v-else-if="causePaper.item" :key="causePaper.item.review_item_id"
      :item="causePaper.item" :rubric="causePaper.rubric" :step-marks="causeMarks" :scale="1" cause />
    <p v-else class="class-analysis__cause-paper-meta">{{ student ? '没有可查看的答卷图片' : '这条错因没有关联到具体学生' }}</p>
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
    <FindingComparison v-if="example" :fact="example" />
  </article>
</template>

<style scoped>
.diagnosis-answer { min-width: 0; border: 1px solid var(--color-border-default); border-radius: var(--radius-panel); overflow-wrap: anywhere; }
.diagnosis-answer > :not(header) { margin: var(--space-2); }
.diagnosis-answer__header, .diagnosis-answer__header > div {
  display: flex; gap: var(--space-2); align-items: center; flex-wrap: wrap;
}
.diagnosis-answer__header {
  justify-content: space-between; padding: var(--space-2) var(--space-3);
  border-bottom: 1px solid var(--color-border-subtle); background: var(--color-bg-subtle);
}
.diagnosis-answer__header span { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.diagnosis-answer__pager button {
  display: inline-grid; place-items: center; width: 32px; height: 32px; cursor: pointer;
  color: var(--color-accent); border: 0; border-radius: var(--radius-control); background: var(--card);
}
.diagnosis-answer__pager button:hover:enabled { background: var(--color-bg-selected); }
</style>
