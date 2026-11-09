<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  fetchCropLayout,
  type CropLayoutSegment,
  type ResolvedReviewItem,
} from '../../api/review'
import { formatScore } from '../../lib/format'
import StepMarksLayer from './StepMarksLayer.vue'
import {
  circledStep,
  hasStepMarks,
  pageBoxToCropRect,
  type StepMark,
} from './step-marks'

// 成绩抽屉「本题」视图：该题裁剪图 + 仅本题的步骤标注 + 失分步骤列表。
// stepMarks 由父组件按 reviewContext 提供（页面比例框），此处映射到裁剪图坐标。
const props = defineProps<{
  item: ResolvedReviewItem
  stepMarks: StepMark[]
  scale: number
}>()

const layout = ref<CropLayoutSegment[] | null>(null)
let layoutRequest = 0
watch(
  () => props.item.media.crop_layout_url,
  (url) => {
    const request = ++layoutRequest
    layout.value = null
    if (!url) return
    void fetchCropLayout(url)
      .then((loaded) => {
        if (request === layoutRequest) layout.value = loaded
      })
      .catch(() => {
        if (request === layoutRequest) layout.value = null
      })
  },
  { immediate: true },
)

const cropMarks = computed<StepMark[]>(() => {
  const segments = layout.value
  if (!segments?.length) return []
  return props.stepMarks
    .map((mark) => (mark.box
      ? { ...mark, box: pageBoxToCropRect(mark.box, segments) }
      : mark))
    .filter((mark): mark is StepMark => mark.box !== null)
})

const cropUrl = computed(() => {
  const base = props.item.media.crop_url
  if (!base) return null
  return hasStepMarks(props.item) && props.item.media.crop_layout_url
    ? `${base}${base.includes('?') ? '&' : '?'}outline=0`
    : base
})

const lostSteps = computed(() => props.stepMarks
  .filter((mark) => mark.tone !== 'success')
  .map((mark) => ({
    key: mark.key,
    index: mark.index,
    scoreText: `${formatScore(mark.displayScore)}/${formatScore(mark.maxScore)}`,
    text: mark.brief || mark.fullText || mark.goal,
    tone: mark.tone,
  })))
</script>

<template>
  <div class="paper-question">
    <div
      v-if="cropUrl"
      class="paper-question__canvas"
      :style="{ width: `${scale * 100}%` }"
    >
      <img
        :src="cropUrl"
        :alt="`${item.student_name} ${item.question_id} 的作答`"
        draggable="false"
      >
      <StepMarksLayer :marks="cropMarks" :interactive="false" />
    </div>
    <ul v-if="lostSteps.length" class="paper-question__lost">
      <li v-for="step in lostSteps" :key="step.key" :data-tone="step.tone">
        <b>{{ circledStep(step.index) }}</b>
        <span class="paper-question__lost-score">{{ step.scoreText }}</span>
        <span>{{ step.text }}</span>
      </li>
    </ul>
  </div>
</template>

<style scoped>
.paper-question {
  min-width: 0;
  padding: var(--space-2);
}

.paper-question__canvas {
  position: relative;
}

.paper-question__canvas > img {
  display: block;
  width: 100%;
  height: auto;
}

.paper-question__lost {
  list-style: none;
  margin: var(--space-3) 0 0;
  padding: 0;
  display: grid;
  gap: 4px;
  font-size: var(--font-size-dense);
}

.paper-question__lost li {
  display: flex;
  align-items: baseline;
  gap: 8px;
  min-width: 0;
}

.paper-question__lost li > b {
  flex: none;
  font-weight: 600;
}

.paper-question__lost li > .paper-question__lost-score {
  flex: none;
  color: var(--muted-foreground);
  font-variant-numeric: tabular-nums;
}

.paper-question__lost li > span:last-child {
  min-width: 0;
}

.paper-question__lost [data-tone='danger'] > b {
  color: var(--color-danger);
}

.paper-question__lost [data-tone='warning'] > b {
  color: var(--color-warning);
}
</style>
