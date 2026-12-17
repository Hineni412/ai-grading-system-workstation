<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { useIntersectionObserver } from '@vueuse/core'
import { ChevronRight, Undo2 } from '@lucide/vue'
import { formatClassName } from '../../utils/class-label'
import { useReviewEditUndo } from './useReviewEditUndo'

import {
  cropUrlWithoutOutline,
  fetchCropLayout,
  resolveReviewItem,
  type CropLayoutSegment,
  type ReviewItemLike,
  type ReviewRubricSection,
} from '../../api/review'
import { reviewDraftKey, reviewDraftIssue, stepNumber, stepNeedsReview, aiStepFor, useReviewDraftStore } from '../../stores/review-drafts'
import { displayErrorCategory, isRubricOnlyDeduction, translateGradingReason } from '../../utils/grading-reasons'
import { formatPercent, formatScore } from '../../lib/format'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import ReviewBatchStepInput from './ReviewBatchStepInput.vue'
import ReviewBatchComparison from './ReviewBatchComparison.vue'
import { batchStepNotes, stepRange, type BatchStepNote } from './batch-step-notes'
import StepMarksLayer from '../results-center/StepMarksLayer.vue'
import StepMarkRail from '../results-center/StepMarkRail.vue'
import { provideStepFocus } from '../results-center/step-focus'
import { answerMarksFor, blankCaption, buildStepMarks, extraExplanation, hasAnswerLocation, pageBoxToCropRect, reviewAnswerText, teacherStepsFor } from '../results-center/step-marks'
import ReviewImageDialog from './ReviewImageDialog.vue'
import ReviewStepRecord from './ReviewStepRecord.vue'
import { reviewStatus } from './review-status'

const props = defineProps<{
  item: ReviewItemLike
  position: number
  submitting: boolean
  knownAspect?: number
  showMarks?: boolean
  rubric?: ReviewRubricSection | null
}>()

const emit = defineEmits<{
  openItem: [reviewItemId: string]
  scoreKeydown: [event: KeyboardEvent, reviewItemId: string]
  imageAspect: [cropUrl: string, aspect: number]
}>()

const draftStore = useReviewDraftStore()
const imageFailed = ref(false)
const imageKey = ref(0)
const imageExpanded = ref(false)
const imageAspect = ref(0)
const imageFrame = ref<HTMLElement | null>(null)
const cropRequested = ref(props.position === 0 || typeof IntersectionObserver === 'undefined')
if (!cropRequested.value) {
  const { stop } = useIntersectionObserver(imageFrame, (entries) => {
    if (entries.some(entry => entry.isIntersecting)) {
      cropRequested.value = true
      stop()
    }
  }, { rootMargin: '120px' })
}
const reviewItem = computed(() => resolveReviewItem(props.item))
const draft = computed(() => draftStore.drafts[reviewDraftKey(props.item)]!)
const { previous, undo } = useReviewEditUndo(draft)
const cropUrl = computed(() => cropRequested.value || props.position === 0
  ? cropUrlWithoutOutline(reviewItem.value.media.crop_url)
  : null)
const { active, hover, pinned, select, reset } = provideStepFocus(() => reviewItem.value.review_item_id)
const showDetails = ref(false)
const editingStep = ref<number | null>(null)
const detailsButton = ref<InstanceType<typeof AppButton>>()
const card = ref<HTMLElement>()
const steps = computed(() => {
  const item = reviewItem.value
  return buildStepMarks(item, props.rubric, teacherStepsFor(item))
})
const stepsToCheck = computed(() => steps.value.filter(mark => mark.tone !== 'success'))
const notes = computed(() => batchStepNotes(stepsToCheck.value))
const disabled = computed(() => reviewItem.value.teacher_locked || props.submitting)
const cells = computed(() => draft.value.stepScores?.map((step, index) => {
  const point = props.rubric?.points.find(p => p.part_id === step.partId && p.step_id === step.stepId)
  const goal = point?.core_goal || step.stepId
  const ai = aiStepFor(props.item, step)?.score_awarded
  return {
    key: `${step.partId}::${step.stepId}`, index, step, goal,
    title: `${goal} · ${typeof ai === 'number' ? `AI ${ai}/${step.maxScore}` : '无 AI 步骤分'}`,
    processRequired: point?.process_required === true,
  }
}) ?? [])
const commonMax = computed(() => {
  const first = cells.value[0]?.step.maxScore
  return cells.value.every(cell => cell.step.maxScore === first) ? first : undefined
})
const rechecks = computed(() => cells.value.filter(cell => cell.step.recheck))

function openDetails(index: number | null = null) {
  reset()
  editingStep.value = index
  showDetails.value = true
}

function closeDetails(restore: boolean) {
  showDetails.value = false
  hover(null)
  if (restore) detailsButton.value?.focus()
}

function focusMark(key: string) {
  if (disabled.value) return
  const cell = cells.value.find(entry => entry.key === key)
  if (cells.value.length && !cell) return
  const id = `batch-score-${props.position}${cell ? '-' + cell.index : ''}`
  card.value?.querySelector<HTMLInputElement>(`#${id}`)?.focus()
}

function selectNote(note: BatchStepNote) {
  const mark = note.marks[0]
  if (!mark) return
  if (note.marks.length > 1) return openDetails()
  if (mark.box && props.showMarks !== false) {
    select(mark.key)
    if (!pinned.value) return
  } else if (disabled.value) return openDetails()
  focusMark(mark.key)
}

watch(() => props.showMarks, reset)
const cropLayout = shallowRef<CropLayoutSegment[] | null>(null)
const cropLayoutUrl = computed(() => cropUrl.value
  && (steps.value.some(mark => mark.box) || hasAnswerLocation(reviewItem.value))
  ? reviewItem.value.media.crop_layout_url : null)
watch(cropLayoutUrl, async (url, _, onCleanup) => {
  cropLayout.value = null
  if (!url) return
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  const layout = await fetchCropLayout(url, controller.signal).catch(() => null)
  if (!controller.signal.aborted) cropLayout.value = layout
}, { immediate: true })
const cropMarks = computed(() => {
  const layout = cropLayout.value
  if (!layout?.length) return []
  return steps.value.flatMap((mark) => {
    const box = mark.box && pageBoxToCropRect(mark.box, layout)
    return box ? [{ ...mark, box }] : []
  })
})
const cropAnswers = computed(() => answerMarksFor(reviewItem.value, props.rubric, cropLayout.value, 'crop'))
const blank = computed(() => blankCaption(reviewItem.value))
const issue = computed(() => reviewDraftIssue(draft.value, reviewItem.value.max_score))
const riskReason = computed(() => {
  const item = reviewItem.value
  if (item.score_status === 'ungraded') return '等待教师评分'
  if (item.score_status === 'failed') return '自动处理失败，请教师直接评分'
  if (item.score_status === 'teacher_final') {
    const reason = item.deduction_reason?.trim()
    return reason ? translateGradingReason(reason) : '教师已确认'
  }
  const reason = item.error_summary?.trim()
    || displayErrorCategory(item.error_category)
    || item.deduction_reason?.trim()
  if (item.score_status === 'ai_ready') {
    return reason ? translateGradingReason(reason, '高置信 AI 结果') : '高置信 AI 结果'
  }
  if (reason) return translateGradingReason(reason)
  if (item.score_status === 'ai_review') return 'AI 结果需要教师复核'
  return '教师已确认'
})
const deductionReason = computed(() => {
  const item = reviewItem.value
  if (
    blank.value || item.score_awarded === null
    || item.max_score <= 0
    || item.score_awarded >= item.max_score - 0.001
  ) return null
  const fallback = stepsToCheck.value.some(step => step.brief || step.fullText) ? ''
    : item.score_status === 'ai_ready' ? 'AI 未提供明确扣分依据' : 'AI 未提供明确扣分依据，建议教师复核'
  return translateGradingReason(
    item.deduction_reason
      || item.error_summary
      || displayErrorCategory(item.error_category),
    fallback,
  )
})

const statusLabel = computed(() => reviewStatus[reviewItem.value.score_status].label)
const statusTone = computed(() => reviewStatus[reviewItem.value.score_status].tone)
const aiScore = computed(() => typeof reviewItem.value.metadata.ai_score_awarded === 'number'
  ? reviewItem.value.metadata.ai_score_awarded : reviewItem.value.score_source === 'ai' ? reviewItem.value.score_awarded : null)
const aiReason = computed(() => {
  const item = reviewItem.value
  const reasons = [deductionReason.value, riskReason.value]
    .map(reason => extraExplanation(reason, stepsToCheck.value))
    .filter(Boolean)
  if (!item.teacher_locked && draft.value.stepScores?.length && props.rubric?.points.length) {
    const specific = reasons.filter(reason => !isRubricOnlyDeduction(reason))
    if (specific.length !== reasons.length) {
      const answer = reviewAnswerText(item)
      return [...new Set(specific)].join('；') || (answer ? `作答 ${answer}` : '')
    }
  }
  return [...new Set(reasons)].join('；')
})

function formatConfidence(value: number | null): string {
  if (value === null) return 'AI 置信度未提供'
  return `置信度 ${formatPercent(value)}`
}

function updateScore(event: Event): void {
  draftStore.updateScore(draft.value.key, (event.currentTarget as HTMLInputElement).value)
}

function selectScore(event: FocusEvent): void {
  ;(event.currentTarget as HTMLInputElement).select()
}

function onScoreKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape' && !event.isComposing) {
    event.preventDefault()
    ;(event.currentTarget as HTMLInputElement).blur()
    reset()
    if (showDetails.value) closeDetails(false)
    return
  }
  const isForwardEnter =
    event.key === 'Enter'
    && !event.shiftKey
    && !event.altKey
    && !event.ctrlKey
    && !event.metaKey
  const isScoreTab =
    event.key === 'Tab'
    && !event.altKey
    && !event.ctrlKey
    && !event.metaKey
  if ((!isForwardEnter && !isScoreTab) || event.isComposing) return
  emit('scoreKeydown', event, reviewItem.value.review_item_id)
}

function retryImage(): void {
  imageFailed.value = false
  imageKey.value += 1
}

function onImageLoad(event: Event): void {
  if (!(event.currentTarget instanceof HTMLImageElement)) return
  const image = event.currentTarget
  imageAspect.value = image.naturalWidth / Math.max(1, image.naturalHeight)
  if (reviewItem.value.media.crop_url) emit('imageAspect', reviewItem.value.media.crop_url, imageAspect.value)
}

function onImageError(): void {
  if (cropRequested.value || props.position === 0) imageFailed.value = true
}

watch(
  () => props.item,
  (item) => {
    draftStore.ensureDraft(item)
    imageFailed.value = false
    imageAspect.value = 0
    imageKey.value += 1
  },
  { immediate: true },
)
</script>

<template>
  <article
    ref="card"
    class="review-answer-sheet"
    data-testid="review-answer-sheet"
    :data-review-item-id="reviewItem.review_item_id"
    :data-detail-id="reviewItem.detail_id ?? undefined"
    :data-score-status="reviewItem.score_status"
    :data-image-layout="imageAspect >= 3 ? 'wide' : 'standard'"
    :style="{ '--review-status-color': reviewStatus[reviewItem.score_status].color }"
    :aria-labelledby="`review-answer-name-${position}`"
  >
    <header class="review-answer-sheet__identity">
      <div>
        <h2 :id="`review-answer-name-${position}`">{{ reviewItem.student_name }}</h2>
        <p>{{ [reviewItem.student_code, formatClassName(reviewItem.class_name)].filter(Boolean).join(' · ') }}</p>
      </div>
      <AppIconButton v-if="previous && !reviewItem.teacher_locked" class="review-answer-sheet__undo"
        :icon="Undo2" label="撤销上次修改" size="small" :disabled="submitting" @click="undo" />
      <StatusBadge
        v-if="draft.dirty || reviewItem.score_status !== 'ai_ready'"
        class="review-answer-sheet__status"
        :tone="draft.dirty && !reviewItem.teacher_locked ? 'warning' : statusTone"
        :label="draft.dirty && !reviewItem.teacher_locked ? '草稿未确认' : statusLabel"
      />
      <div v-if="aiScore !== null" class="review-answer-sheet__ai">
        <span>AI <b>{{ formatScore(aiScore) }} / {{ formatScore(reviewItem.max_score) }}</b></span>
        <span>{{ formatConfidence(reviewItem.confidence_score) }}</span>
      </div>
    </header>

    <div ref="imageFrame" class="review-answer-sheet__image-frame">
      <p v-if="reviewItem.media.originals_available === false" class="review-answer-sheet__image-error">原卷已清理，分数和作答记录仍保留。</p>
      <p v-else-if="!reviewItem.media.crop_url" class="review-answer-sheet__image-error">
        {{ reviewItem.media.original_front_url || reviewItem.media.original_back_url ? '没有裁剪图，可深查原卷。' : '这份答卷未提供图片。' }}
      </p>
      <template v-else-if="!imageFailed">
        <img
          :key="`${reviewItem.review_item_id}:${imageKey}`"
          :class="{ 'review-answer-sheet__crop--pending': !knownAspect && position > 0 && imageAspect === 0 }"
          :style="knownAspect ? { aspectRatio: String(knownAspect) } : undefined"
          :src="cropUrl ?? undefined"
          :fetchpriority="position === 0 ? 'high' : 'auto'"
          :alt="`${reviewItem.student_name} 的 ${reviewItem.question_id} 答卷裁剪`"
          :data-testid="`answer-crop-${position}`"
          role="button"
          tabindex="0"
          title="点击放大查看答卷"
          @click="imageExpanded = true"
          @keydown.enter.prevent="imageExpanded = true"
          @keydown.space.prevent="imageExpanded = true"
          @load="onImageLoad"
          @error="onImageError"
        >
        <div
          v-if="showMarks !== false && imageAspect > 0 && (cropMarks.length || cropAnswers.length)"
          class="review-answer-sheet__crop-marks"
          :style="{ '--review-crop-aspect': imageAspect }"
        >
          <StepMarksLayer :marks="cropMarks" :answers="cropAnswers" @activate="focusMark" />
        </div>
      </template>
      <div v-else class="review-answer-sheet__image-error" role="status">
        <span>答卷图片暂时无法显示</span>
        <AppButton type="button" variant="secondary" size="small" @click="retryImage">重新加载答卷图片</AppButton>
      </div>
    </div>

    <ReviewImageDialog v-if="imageExpanded" :item="item" @close="imageExpanded = false" />

    <StepMarkRail :blanks="blank ? [blank] : []" />
    <div class="batch-feedback">
      <div class="batch-feedback__lines">
        <button v-for="note in notes.slice(0, 2)" :key="note.marks[0]!.key"
          class="batch-note" type="button" :data-tone="note.tone" :title="note.text"
          :class="{ 'is-linked': note.marks.some(mark => mark.key === active) }"
          :aria-pressed="note.marks.length === 1 && !note.unlocated && showMarks !== false ? pinned && active === note.marks[0]!.key : undefined"
          @mouseenter="hover(note.marks[0]!.key)" @mouseleave="hover(null)"
          @focus="hover(note.marks[0]!.key)" @blur="hover(null)" @keydown.esc.stop="reset" @click="selectNote(note)">
          <strong>{{ stepRange(note.marks) }}{{ note.tone === 'warning' ? ' 待核' : '' }}</strong>
          <span><QuestionHtmlBlock :text="note.text" inline typeset-text /></span>
          <small v-if="note.teacher">教师给分</small>
          <small v-if="note.unlocated">未定位笔迹</small>
          <small v-else-if="note.marks.some(mark => !mark.box)">
            {{ stepRange(note.marks.filter(mark => !mark.box)) }} 未定位
          </small>
        </button>
        <p v-if="aiReason && (!draft.stepScores || notes.length < 2)" :title="aiReason" class="batch-feedback__extra">
          <QuestionHtmlBlock :text="aiReason" inline wrap typeset-text />
        </p>
        <span v-if="reviewItem.metadata.answer_location_pending === true">作答位置待核对</span>
      </div>
      <AppButton v-if="draft.stepScores || notes.length || aiReason" ref="detailsButton" variant="ghost"
        size="small" aria-haspopup="dialog" :aria-expanded="showDetails"
        @click="showDetails ? closeDetails(false) : openDetails()">
        <template v-if="notes.length > 2">另 {{ notes.length - 2 }} 条 · </template>明细
        <ChevronRight :size="14" aria-hidden="true" />
      </AppButton>
    </div>
    <p v-if="draft.stepNotice" class="review-field-error">{{ draft.stepNotice }}</p>
    <div class="review-answer-sheet__decision" :class="{ 'review-answer-sheet__decision--steps': draft.stepScores }">
      <div v-if="!draft.stepScores" class="review-answer-sheet__total-input">
        <label :for="`batch-score-${position}`">教师给分</label>
        <div class="review-answer-sheet__score">
          <input :id="`batch-score-${position}`" :value="draft.scoreText" inputmode="decimal"
            :disabled="disabled" :aria-invalid="issue !== null"
            :aria-describedby="issue && !reviewItem.teacher_locked ? `batch-score-error-${position}` : undefined"
            :data-testid="`teacher-score-${position}`" :data-score-position="position" :data-review-red="stepNeedsReview(item).red"
            :class="{ 'review-score-red': stepNeedsReview(item).red }"
            @input="updateScore" @focus="selectScore" @keydown="onScoreKeydown">
          <span>/ {{ formatScore(reviewItem.max_score) }}</span>
        </div>
      </div>
      <div class="review-answer-sheet__decision-side">
        <template v-if="draft.stepScores">
          <b>分步给分</b>
          <span v-if="commonMax">每步 {{ commonMax }} 分</span>
          <strong :class="{ 'is-edited': draft.dirty }">合计 {{ draft.scoreText || '—' }} / {{ reviewItem.max_score }}</strong>
        </template>
        <AppButton variant="ghost" size="small" class="review-answer-sheet__deep" aria-label="深查答卷"
          :disabled="submitting" @click="emit('openItem', reviewItem.review_item_id)">深查<ChevronRight :size="14" aria-hidden="true" /></AppButton>
      </div>
      <div v-if="draft.stepScores" class="review-step-cells">
        <div v-for="cell in cells" :key="cell.key" class="review-step-cell" :class="{ 'is-linked': active === cell.key }"
          @mouseenter="hover(cell.key)" @mouseleave="hover(null)">
          <label :for="`batch-score-${position}-${cell.index}`" :title="cell.title">
            <b>{{ stepNumber(cell.index) }}</b>
            <span><QuestionHtmlBlock :text="cell.goal" inline typeset-text /></span>
            <small v-if="!commonMax">/{{ cell.step.maxScore }}</small>
          </label>
          <ReviewBatchStepInput :item="item" :draft="draft" :index="cell.index" :step="cell.step"
            :position="position" :disabled="disabled" :issue="issue" @keydown="onScoreKeydown" />
        </div>
      </div>
      <ReviewStepRecord v-if="cells.length === 1" :item="item" :draft="draft" :index="0"
        :disabled="disabled" :process-required="cells[0]!.processRequired" compact />
      <button v-if="rechecks.length" type="button" class="review-field-error batch-recheck" @click="openDetails(rechecks[0]!.index)">
        {{ rechecks.map(cell => stepNumber(cell.index)).join('、') }} 需重核 · 查看判定
      </button>
    </div>
    <ReviewBatchComparison v-if="showDetails" v-model:editing="editingStep" :item="reviewItem" :draft="draft" :rubric="rubric" :marks="steps"
      :notes="notes" :explanation="aiReason" :blank="blank" :position="position" :disabled="disabled" :issue="issue"
      @close="closeDetails" @score-keydown="onScoreKeydown" />
    <p v-if="issue && !reviewItem.teacher_locked" :id="`batch-score-error-${position}`" class="review-field-error">{{ issue }}</p>
  </article>
</template>
