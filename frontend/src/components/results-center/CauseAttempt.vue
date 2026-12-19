<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { Check, Plus } from '@lucide/vue'
import type { Attempt, Exam, Selection } from '../../api/cause-analysis'
import { fetchReviewItems, resolveReviewItem, fetchCropLayout, cropUrlWithoutOutline } from '../../api/review'
import AppButton from '../design-system/AppButton.vue'
import { loadReviewRubric } from '../review/review-rubric-cache'
import StepMarksLayer from './StepMarksLayer.vue'
import { provideStepFocus } from './step-focus'
import { answerMarksFor, buildStepMarks, pageBoxToCropRect, teacherStepsFor, type AnswerMark } from './step-marks'
import { causeNote, readable, useCauseRead } from './cause-workspace'
import { addCauseToLesson } from './cause-lesson'

const props = defineProps<{ item: Attempt; exam?: Exam; current?: boolean; selection?: Selection }>()
defineEmits<{ paper: [row: Attempt]; question: [qid: string] }>()
const broken = ref(false)
const saving = ref(false)
const notice = ref('')
const saveError = ref('')
const note = computed(() => causeNote(props.item))
const imported = computed(() => props.item.image?.startsWith(`/api/sessions/${props.item.exam}/score-import/`)
  ? props.item.image : '')
const { value: evidence, busy } = useCauseRead(() => {
  const attempt = props.item
  if (imported.value) return
  return async signal => {
    const rows = await fetchReviewItems(attempt.exam, attempt.q, { scope: 'all', studentId: attempt.uid, signal })
    const row = rows.find(r => r.session_id === attempt.exam && r.student_id === attempt.uid && r.question_id === attempt.q)
    if (!row || signal.aborted) return
    const item = resolveReviewItem(row)
    const url = cropUrlWithoutOutline(item.media.crop_url)
    const sample = item.result_id && item.detail_id ? `${item.result_id}:${item.detail_id}` : undefined
    if (!url || attempt.state !== 'independent') return { url, sample, marks: [] }
    const layoutUrl = item.media.crop_layout_url
    const [rubric, layout] = await Promise.all([
      loadReviewRubric(attempt.exam, attempt.q).catch(() => null),
      layoutUrl ? fetchCropLayout(layoutUrl, signal).catch(() => null) : null,
    ])
    const candidates = buildStepMarks(item, rubric, teacherStepsFor(item))
      .filter(m => m.tone !== 'success' && m.box && (m.stepId === attempt.step || attempt.origins.includes(m.stepId)))
    const exact = candidates.find(m => m.stepId === attempt.step) ?? candidates[0]
    const missing = /漏写|未写|省略|未作答|没有写|未给出|缺少.*(?:过程|步骤)/.test(causeNote(attempt) + attempt.kind)
    const box = !missing && exact?.box && layout && pageBoxToCropRect(exact.box, layout)
    const marks: AnswerMark[] = []
    if (box) marks.push({ kind: 'ink', box, label: '失分位置', tone: 'danger' })
    else {
      const regions = answerMarksFor(item, rubric, layout, 'crop')
      const slots = regions.filter(m => m.kind === 'area')
      const areas = !missing && !slots.length ? regions.filter(m => m.kind === 'ink') : slots
      for (const area of areas) marks.push({ ...area, tone: 'danger', label: '作答区', detail: '' })
    }
    return { url, sample, marks }
  }
})
const image = computed(() => !broken.value && (imported.value || evidence.value?.url))
provideStepFocus(() => image.value || null)
watch(() => props.item, () => {
  broken.value = false
  notice.value = saveError.value = ''
})
async function add() {
  const { item, selection } = props
  if (saving.value || !selection || busy.value) return
  saving.value = true
  saveError.value = ''
  try {
    const message = await addCauseToLesson(selection, item, image.value ? evidence.value?.sample : undefined)
    if (props.item === item) notice.value = message
  } catch (error) {
    if (props.item === item) saveError.value = error instanceof Error ? readable(error.message) || '加入失败，请重试。' : '加入失败，请重试。'
  } finally { saving.value = false }
}
</script>

<template>
  <div class="c4-example">
    <div class="c4-line">
      <b class="c4-key">{{ current ? '本场' : exam?.name }} · {{ item.q }}</b>
      <span v-if="item.kind">{{ item.kind }}</span>
      <button v-if="image" class="c4-link push" @click="$emit('paper', item)">看原卷</button>
      <button v-if="current" class="c4-link" @click="$emit('question', item.q)">看本题</button>
    </div>
    <div v-if="image" class="c4-crop">
      <div class="c4-sheet">
        <img :key="image" :src="image" :alt="item.q + ' 作答区'" @error="broken = true">
        <StepMarksLayer v-if="evidence?.marks.length" :marks="[]" :answers="evidence.marks" />
      </div>
    </div>
    <p v-else-if="busy" role="status">正在读取作答…</p>
    <p v-else-if="readable(item.ink)" class="c4-ink">{{ readable(item.ink) }}</p>
    <div class="c4-line c4-wrap">
      <span v-if="note" class="c4-cause">{{ note }}</span>
      <AppButton v-if="selection && current && item.state === 'independent'" class="push" size="small"
        :variant="notice ? 'secondary' : 'primary'" :loading="saving" :disabled="busy || !!notice" @click="add">
        <Check v-if="notice" :size="15" /><Plus v-else :size="15" />{{ notice || '加入讲评' }}
      </AppButton>
    </div>
    <p v-if="saveError" role="alert" class="c4-warning">{{ saveError }}</p>
  </div>
</template>
