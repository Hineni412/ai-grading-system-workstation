<script setup lang="ts">
import { extraStemImages } from './question-images'
import { computed, ref, shallowRef, watch } from 'vue'
import { fetchGraphEvidence, type GraphEvidenceItem } from '../../api/graph'
import { questionBankApi, type QuestionBankDetail } from '../../api/question-bank'
import { STEP_SOURCE_LABELS } from '../../api/step-diagnosis'
import type { KeyStepRepeatItem } from '../../api/students'
import type { TrainingEvidenceReference } from '../../api/training'
import { semesterEvidenceQuery } from '../../features/evidence-scope/session'
import { formatScore } from '../../lib/format'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import EvidencePreviewDialog from '../students/EvidencePreviewDialog.vue'

const props = defineProps<{
  row: TrainingEvidenceReference; studentId: string; volumeId: string; targetKey: string
  steps: KeyStepRepeatItem[]; stepState: 'idle' | 'loading' | 'ready' | 'error'
}>()
defineEmits<{ 'retry-steps': [] }>()
const question = shallowRef<QuestionBankDetail | null>(null)
const record = shallowRef<GraphEvidenceItem | null>(null)
const questionState = ref<'loading' | 'ready' | 'error'>('loading')
const recordState = ref<'loading' | 'ready' | 'error'>('loading')
const retryQuestion = ref(0), retryRecord = ref(0)
const preview = ref<{ url: string; label: string } | null>(null)
const imageFailed = ref(false)

watch([() => props.row.bank_question_id, retryQuestion], async ([id], _, cleanup) => {
  const request = new AbortController()
  cleanup(() => request.abort())
  question.value = null
  questionState.value = 'loading'
  try {
    const result = await questionBankApi.getQuestion(id, request.signal)
    if (!request.signal.aborted) { question.value = result; questionState.value = 'ready' }
  } catch { if (!request.signal.aborted) questionState.value = 'error' }
}, { immediate: true })

watch([() => props.row, () => props.studentId, () => props.volumeId, () => props.targetKey, retryRecord], async ([row, student, volume, target], _, cleanup) => {
  const request = new AbortController()
  cleanup(() => request.abort())
  record.value = null
  imageFailed.value = false
  preview.value = null
  recordState.value = 'loading'
  try {
    const result = await fetchGraphEvidence(semesterEvidenceQuery({ mode: 'selected', student_ids: [student] }, volume),
      target, request.signal, 1, undefined, { session_id: row.session_id, question_id: row.question_id })
    if (request.signal.aborted) return
    record.value = result.items.find(item => item.bank_question_id === row.bank_question_id) ?? null
    recordState.value = 'ready'
  } catch { if (!request.signal.aborted) recordState.value = 'error' }
}, { immediate: true })

const steps = computed(() => props.steps.filter(step => !step.bank_question_id || step.bank_question_id === props.row.bank_question_id))
const image = computed(() => record.value?.evidence_url)
const reason = computed(() => record.value?.deduction_reason || props.row.deduction_reason || props.row.error_summary)
</script>

<template>
  <div class="student-exam-question question-reading">
    <StatePanel v-if="questionState === 'loading'" kind="loading" compact title="正在读取原题…" />
    <StatePanel v-else-if="questionState === 'error'" kind="error" compact title="原题暂时无法读取" retry-label="重试" @retry="retryQuestion++" />
    <template v-else-if="question">
      <QuestionContentRenderer :blocks="question.rich_content.question_blocks" :fallback="question.question_text" :supplemental-image-urls="extraStemImages(question)" />
      <QuestionAnswerPreview caption="答案" :question="question" :title="`${row.session_name} · ${row.question_id}`"
        :load-question="signal => questionBankApi.getAnswerPreview(row.bank_question_id, signal, question ?? undefined)" />
    </template>
    <section class="student-exam-question__work">
      <h4>该生作答</h4>
      <StatePanel v-if="recordState === 'loading'" kind="loading" compact title="正在读取作答记录…" />
      <StatePanel v-else-if="recordState === 'error'" kind="error" compact title="作答记录暂时无法读取" retry-label="重试" @retry="retryRecord++" />
      <template v-else>
        <p v-if="record?.exam_score != null && record.exam_full_score != null && record.exam_full_score > 0">考试得分 {{ formatScore(record.exam_score) }} / {{ formatScore(record.exam_full_score) }}</p>
        <p v-else-if="record?.exam_score === null && record.exam_full_score === null">本题未单独给分</p>
        <p v-if="record?.recorded_answer">学生作答　<QuestionHtmlBlock :text="record.recorded_answer" inline /></p>
        <p v-if="reason"><QuestionHtmlBlock :text="reason" inline /></p>
        <ul v-if="record?.loss_points?.length" aria-label="失分判定点">
          <li v-for="(point, index) in record.loss_points" :key="index"><b>{{ point.carried ? '受前一步影响' : '未达成' }}</b>　<QuestionHtmlBlock :text="point.goal" inline />
            <p v-if="point.reason"><QuestionHtmlBlock :text="point.reason" inline /></p></li>
        </ul>
        <ul v-else-if="steps.length" aria-label="失分步骤">
          <li v-for="step in steps" :key="step.step_id">
            <b>失分步骤</b>　<QuestionHtmlBlock :text="step.goal" inline />
            <p v-if="step.reason"><QuestionHtmlBlock :text="step.reason" inline /></p>
            <small v-if="step.source">{{ STEP_SOURCE_LABELS[step.source] }}</small>
          </li>
        </ul>
        <p v-else-if="stepState === 'error'">失分步骤暂时无法读取。<AppButton size="small" variant="ghost" @click="$emit('retry-steps')">重试</AppButton></p>
        <button v-if="image && !imageFailed" type="button" class="student-exam-question__crop" aria-label="放大该生作答图像"
          @click="preview = { url: image, label: `${row.session_name} · ${row.question_id} 作答` }">
          <img :src="image" alt="学生作答，点击放大" loading="lazy" @error="imageFailed = true" />
        </button>
        <StatePanel v-else-if="imageFailed" compact kind="error" title="作答图像暂时无法显示" retry-label="重试" @retry="imageFailed = false" />
        <small v-else>暂无可查看的作答图像</small>
      </template>
    </section>
    <EvidencePreviewDialog :preview="preview" @close="preview = null" />
  </div>
</template>

<style scoped>
.student-exam-question { display: grid; justify-items: start; gap: var(--space-3); padding: var(--space-3) 0 var(--space-4); min-width: 0; }
.student-exam-question > :first-child, .student-exam-question__work { width: 100%; min-width: 0; }
.student-exam-question__work { border-left: 3px solid var(--color-border-strong); background: var(--color-bg-subtle); padding: var(--space-3); overflow-wrap: anywhere; }
.student-exam-question__work h4, .student-exam-question__work p { margin: 0 0 var(--space-1); }
.student-exam-question__work ul { padding-left: var(--space-5); margin: var(--space-2) 0; }
.student-exam-question__work small { color: var(--color-text-secondary); }
.student-exam-question__crop { display: block; margin-top: var(--space-2); max-width: 100%; padding: 0; background: var(--color-bg-surface); border: 1px solid var(--color-border-default); cursor: zoom-in; }
.student-exam-question__crop img { display: block; max-width: 100%; max-height: 180px; object-fit: contain; }
</style>
