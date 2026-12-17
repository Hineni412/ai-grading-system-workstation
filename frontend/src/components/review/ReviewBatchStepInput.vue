<script setup lang="ts">
import { computed } from 'vue'
import type { ReviewItemLike } from '../../api/review'
import { scoreIssue, stepNeedsReview, stepNumber, useReviewDraftStore, type ReviewDraft, type ReviewStepDraft } from '../../stores/review-drafts'
import { useStepFocus } from '../results-center/step-focus'

const props = defineProps<{
  item: ReviewItemLike
  draft: ReviewDraft
  step: ReviewStepDraft
  index: number
  position: number
  disabled: boolean
  mirror?: boolean
  issue: string | null
}>()
const store = useReviewDraftStore()
const { active, hover, reset } = useStepFocus()
const status = computed(() => stepNeedsReview(props.item, props.step))
const inputId = computed(() => `batch-score-${props.position}-${props.index}`)

function focus(event: FocusEvent) {
  const key = `${props.step.partId}::${props.step.stepId}`
  if (active.value !== key) reset()
  hover(key)
  ;(event.target as HTMLInputElement).select()
}
</script>

<template>
  <input class="batch-step-score" :id="mirror ? undefined : inputId"
    :data-score-mirror="mirror ? inputId : undefined" :data-score-position="mirror ? undefined : position"
    :value="step.scoreText" inputmode="numeric" :disabled="disabled"
    :aria-label="`第${stepNumber(index)}步给分，满分${step.maxScore}`"
    :aria-invalid="scoreIssue(step.scoreText, step.maxScore) !== null"
    :aria-describedby="issue && !disabled ? `batch-score-error-${position}` : undefined"
    :data-review-red="status.red" :title="status.red ? status.label : undefined"
    :class="{ 'review-score-red': status.red, 'is-edited': draft.dirty && step.initialScoreText !== step.scoreText }"
    @input="store.updateStep(draft.key, index, { scoreText: ($event.target as HTMLInputElement).value })"
    @focus="focus" @blur="hover(null)">
</template>
