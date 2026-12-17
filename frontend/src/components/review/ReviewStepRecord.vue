<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Option as TOption, Checkbox as TCheckbox } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { computed } from 'vue'
import { resolveReviewItem, type ReviewItemLike } from '../../api/review'
import { aiStepFor, previousFailedSteps, stepNumber, useReviewDraftStore, type ReviewDraft } from '../../stores/review-drafts'
import { stepExplanation } from '../../utils/grading-reasons'

const props = defineProps<{ item: ReviewItemLike; draft: ReviewDraft; index: number; disabled: boolean; impactOnly?: boolean; compact?: boolean; processRequired: boolean }>()
const store = useReviewDraftStore()
const step = computed(() => props.draft.stepScores![props.index]!)
const ai = computed(() => aiStepFor(props.item, step.value))
const saved = computed(() => {
  const item = resolveReviewItem(props.item)
  const review = item.metadata.teacher_review as { revision?: number; steps?: Record<string, unknown>[] } | undefined
  return item.teacher_locked && review?.revision === item.revision
    ? review.steps?.find((entry) => entry.part_id === step.value.partId && entry.step_id === step.value.stepId) : undefined
})
const previous = computed(() => previousFailedSteps(props.draft.stepScores!, props.index))
const sourceIndex = computed(() => props.draft.stepScores!.findIndex((entry) => entry.partId === step.value.partId && entry.stepId === step.value.carriedFrom))
const independentLoss = computed(() => step.value.scoreText !== '' && Number(step.value.scoreText) < step.value.maxScore && !step.value.carriedFrom)
const aiFailed = computed(() => saved.value?.deduction_source
  ? saved.value.deduction_source === 'ai'
  : typeof ai.value?.score_awarded === 'number' && ai.value.score_awarded < step.value.maxScore)
const record = computed(() => {
  if (step.value.scoreText === '') return '等待逐步给分'
  if (step.value.carriedFrom) return `沿用${stepNumber(sourceIndex.value)}的错误 · 不单独记错 · 方法按正确计`
  if (Number(step.value.scoreText) === step.value.maxScore) return aiFailed.value ? '改为达成 · 不计错因' : '达成 · 不计错因'
  if (!aiFailed.value) return ''
  const reason = stepExplanation(saved.value?.missing_or_error, ai.value?.missing_or_error, saved.value?.reason, ai.value?.reason, ai.value?.brief)
  return reason ? `错因沿用 AI：${reason}` : ''
})
function toggleCarry(checked: boolean): void {
  store.updateStep(props.draft.key, props.index, { carryExplicit: true,
    carriedFrom: checked ? previous.value[previous.value.length - 1]?.stepId ?? null : null })
}
</script>

<template>
  <div class="review-step-record">
    <template v-if="!impactOnly">
    <p v-if="step.recheck" class="review-step-record__recheck app-notice">
      <QuestionHtmlBlock :text="step.recheck" inline wrap />
    </p>
    <p v-if="record && !compact" :title="record" class="review-step-record__text">
      {{ disabled && saved ? '已记录' : '保存后记录' }} · <QuestionHtmlBlock :text="record" inline wrap />
    </p>
    <label v-else-if="!record && !aiFailed" class="review-step-record__note">
      <span>扣分原因</span>
      <input :value="step.note" tabindex="-1" placeholder="人工复核扣分" aria-label="本步扣分原因"
        :disabled="disabled" @input="store.updateStep(draft.key, index, { note: ($event.target as HTMLInputElement).value })">
    </label>
    <div v-if="step.scoreText === '0' && previous.length" class="review-step-record__carry">
      <TCheckbox tabindex="-1" :checked="Boolean(step.carriedFrom)" :disabled="disabled" @change="checked => toggleCarry(checked)">
        沿用前步错误（方法对，不单独记错）</TCheckbox>
      <TSelect v-select-input class="app-select" v-if="step.carriedFrom" tabindex="-1" :value="step.carriedFrom" :disabled="disabled" aria-label="沿用的前序步骤"
        @change="store.updateStep(draft.key, index, { carryExplicit: true, carriedFrom: $event as string })">
        <TOption v-for="entry in previous" :key="entry.stepId" :value="entry.stepId" :label="(stepNumber(draft.stepScores!.indexOf(entry))) + ' ' + (entry.stepId)" />
      </TSelect>
    </div>
    </template>
    <label v-if="independentLoss && processRequired" class="review-step-record__note">
      <span>失分影响：</span>
      <TSelect class="app-select" :value="step.learningImpact" :disabled="disabled" placeholder="未分类" aria-label="本步失分影响"
        @change="store.updateStep(draft.key, index, { learningImpact: $event as 'local' | 'method' | 'unknown', impactExplicit: true })">
        <TOption value="local" label="局部失误（计算或漏写）" />
        <TOption value="method" label="概念或方法问题" />
        <TOption value="unknown" label="暂不能确定" />
      </TSelect>
    </label>
    <p v-if="independentLoss && processRequired && step.learningImpact === 'local'" class="review-step-record__text">
      保留本步扣分和卡点；不单凭这处失误判题型薄弱或安排整题重做。
    </p>
  </div>
</template>
