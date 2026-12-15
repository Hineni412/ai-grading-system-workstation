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
import { reviewDraftKey, reviewDraftIssue, scoreIssue, stepNumber, stepNeedsReview, aiStepFor, useReviewDraftStore } from '../../stores/review-drafts'
import { displayErrorCategory, displayStepEvidence, isRubricOnlyDeduction, translateGradingReason } from '../../utils/grading-reasons'
import { formatPercent, formatScore } from '../../lib/format'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import StepNotes from '../results-center/StepNotes.vue'
import StepMarksLayer from '../results-center/StepMarksLayer.vue'
import { answerMarksFor, buildStepMarks, extraExplanation, hasAnswerLocation, pageBoxToCropRect, reviewAnswerText, teacherStepsFor } from '../results-center/step-marks'
import ReviewImageDialog from './ReviewImageDialog.vue'
import ReviewStepRecord from './ReviewStepRecord.vue'
import { reviewStatus } from './review-status'

const props = defineProps<{
  item: ReviewItemLike
  position: number
  submitting: boolean
  knownAspect?: number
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
const stepsToCheck = computed(() => {
  const item = reviewItem.value
  return buildStepMarks(item, props.rubric, teacherStepsFor(item))
    .filter(mark => mark.tone !== 'success')
})
const cropLayout = shallowRef<CropLayoutSegment[] | null>(null)
const cropLayoutUrl = computed(() => cropUrl.value
  && (stepsToCheck.value.some(mark => mark.box) || hasAnswerLocation(reviewItem.value, props.rubric))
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
  return stepsToCheck.value.flatMap((mark) => {
    const box = mark.box && pageBoxToCropRect(mark.box, layout)
    return box ? [{ ...mark, box }] : []
  })
})
const cropAnswers = computed(() => answerMarksFor(reviewItem.value, props.rubric, cropLayout.value, 'crop'))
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
    item.score_awarded === null
    || item.max_score <= 0
    || item.score_awarded >= item.max_score - 0.001
  ) return null
  return translateGradingReason(
    item.deduction_reason
      || item.error_summary
      || displayErrorCategory(item.error_category),
    item.score_status === 'ai_ready'
      ? 'AI 未提供明确扣分依据'
      : 'AI 未提供明确扣分依据，建议教师复核',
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
          v-if="imageAspect > 0 && (cropMarks.length || cropAnswers.length)"
          class="review-answer-sheet__crop-marks"
          :style="{ '--review-crop-aspect': imageAspect }"
          inert
        >
          <StepMarksLayer :marks="cropMarks" :answers="cropAnswers" />
        </div>
      </template>
      <div v-else class="review-answer-sheet__image-error" role="status">
        <span>答卷图片暂时无法显示</span>
        <AppButton type="button" variant="secondary" size="small" @click="retryImage">重新加载答卷图片</AppButton>
      </div>
    </div>

    <ReviewImageDialog v-if="imageExpanded" :item="item" @close="imageExpanded = false" />

    <div class="review-answer-sheet__ai">
      <span v-if="aiScore !== null">AI <b>{{ formatScore(aiScore) }}/{{ formatScore(reviewItem.max_score) }}</b> · {{ formatConfidence(reviewItem.confidence_score) }}</span>
      <StepNotes :marks="stepsToCheck" />
      <p v-if="aiReason" :title="aiReason"><QuestionHtmlBlock :text="aiReason" inline wrap /></p>
      <span v-if="reviewItem.metadata.answer_location_pending === true">作答位置待核对</span>
    </div>
    <p v-if="draft.stepNotice" class="review-field-error">{{ draft.stepNotice }}</p>
    <div class="review-answer-sheet__decision" :class="{ 'review-answer-sheet__decision--steps': draft.stepScores }">
      <div v-if="draft.stepScores" class="review-step-cells">
        <div v-for="(step, index) in draft.stepScores" :key="`${step.partId}:${step.stepId}`" class="review-step-cell">
          <label :for="`batch-score-${position}-${index}`" :title="rubric?.points[index]?.core_goal">
            <b>{{ stepNumber(index) }} <QuestionHtmlBlock :text="rubric?.points[index]?.core_goal || step.stepId" inline wrap /></b> /{{ step.maxScore }}
            <i v-if="stepNeedsReview(item, step).red" class="review-red-tag">{{ stepNeedsReview(item, step).label }}</i>
          </label>
          <span class="review-step-cell__ai" :title="displayStepEvidence(aiStepFor(item, step)?.reason)">
            <template v-if="typeof aiStepFor(item, step)?.score_awarded === 'number'">AI {{ aiStepFor(item, step)?.score_awarded }}/{{ step.maxScore }} {{ aiStepFor(item, step)?.score_awarded === step.maxScore ? '✓' : '✗' }}</template>
            <template v-else>{{ aiScore === null ? 'AI 未评' : '无 AI 步骤分' }}</template>
          </span>
          <input :id="`batch-score-${position}-${index}`" :value="step.scoreText" inputmode="numeric"
            :disabled="reviewItem.teacher_locked || submitting" :aria-label="`第${stepNumber(index)}步给分，满分${step.maxScore}`"
            :aria-invalid="scoreIssue(step.scoreText, step.maxScore) !== null" :data-score-position="position"
            :aria-describedby="issue && !reviewItem.teacher_locked ? `batch-score-error-${position}` : undefined"
            :data-review-red="stepNeedsReview(item, step).red" :class="{ 'review-score-red': stepNeedsReview(item, step).red }"
            @input="draftStore.updateStep(draft.key, index, { scoreText: ($event.target as HTMLInputElement).value })" @focus="selectScore" @keydown="onScoreKeydown">
          <ReviewStepRecord :item="item" :draft="draft" :index="index" :disabled="reviewItem.teacher_locked || submitting" :process-required="rubric?.points[index]?.process_required === true" />
        </div>
      </div>
      <div v-else class="review-answer-sheet__total-input">
        <label :for="`batch-score-${position}`">教师给分</label>
        <div class="review-answer-sheet__score">
          <input :id="`batch-score-${position}`" :value="draft.scoreText" inputmode="decimal"
            :disabled="reviewItem.teacher_locked || submitting" :aria-invalid="issue !== null"
            :aria-describedby="issue && !reviewItem.teacher_locked ? `batch-score-error-${position}` : undefined"
            :data-testid="`teacher-score-${position}`" :data-score-position="position" :data-review-red="stepNeedsReview(item).red"
            :class="{ 'review-score-red': stepNeedsReview(item).red }"
            @input="updateScore" @focus="selectScore" @keydown="onScoreKeydown">
          <span>/ {{ formatScore(reviewItem.max_score) }}</span>
        </div>
      </div>
      <div class="review-answer-sheet__decision-side">
        <strong v-if="draft.stepScores">合计 {{ draft.scoreText || '—' }} / {{ reviewItem.max_score }}</strong>
        <AppButton variant="ghost" size="small" class="review-answer-sheet__deep" aria-label="深查答卷"
          :disabled="submitting" @click="emit('openItem', reviewItem.review_item_id)">深查<ChevronRight :size="14" aria-hidden="true" /></AppButton>
      </div>
    </div>
    <p v-if="issue && !reviewItem.teacher_locked" :id="`batch-score-error-${position}`" class="review-field-error">{{ issue }}</p>
  </article>
</template>
