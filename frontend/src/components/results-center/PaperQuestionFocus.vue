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
  cause?: boolean
}>()

const layout = ref<CropLayoutSegment[] | null>(null)
const loadingLayout = ref(false)
const failedImages = ref(new Set<string>())
const markedPage = computed(() => props.stepMarks.find(mark => mark.box)?.box?.page)
watch(() => props.item.review_item_id, () => { failedImages.value = new Set() })
watch(
  [() => props.item.media.crop_layout_url, () => !props.cause || Boolean(markedPage.value)],
  ([url, needsLayout], _, onCleanup) => {
    layout.value = null
    loadingLayout.value = false
    if (!url || !needsLayout) return
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    loadingLayout.value = true
    void fetchCropLayout(url, controller.signal)
      .then((loaded) => {
        if (!controller.signal.aborted) layout.value = loaded
      })
      .catch(() => {
        if (!controller.signal.aborted) layout.value = null
      })
      .finally(() => {
        if (!controller.signal.aborted) loadingLayout.value = false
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
  const showMarks = props.cause ? cropMarks.value.length > 0 : hasStepMarks(props.item) && props.item.media.crop_layout_url
  return showMarks
    ? `${base}${base.includes('?') ? '&' : '?'}outline=0`
    : base
})

const image = computed(() => {
  const crop = { source: 'crop' as const, url: cropUrl.value }
  if (!props.cause) return crop.url ? crop : null
  if (loadingLayout.value && crop.url) return null
  const front = { source: 'front' as const, url: props.item.media.original_front_url }
  const back = { source: 'back' as const, url: props.item.media.original_back_url }
  const [first, second] = markedPage.value === 'back' ? [back, front] : [front, back]
  const candidates = markedPage.value && cropMarks.value.length === 0 ? [first, crop, second] : [crop, first, second]
  return candidates.find(candidate => candidate.url && !failedImages.value.has(candidate.url)) ?? null
})

const imageMarks = computed(() => image.value?.source === 'crop'
  ? cropMarks.value
  : props.stepMarks.filter(mark => mark.box?.page === image.value?.source))

const imageCaption = computed(() => {
  if (image.value?.source === 'crop') return imageMarks.value.length ? '对应失分位置' : '作答区'
  const page = image.value?.source === 'back' ? '答卷反面' : '答卷正面'
  return imageMarks.value.length ? `${page} · 对应失分位置` : page
})

function onImageError(event: Event): void {
  const url = (event.currentTarget as HTMLImageElement).getAttribute('src')
  if (props.cause && url) failedImages.value.add(url)
}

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
  <div class="paper-question" :class="{ 'paper-question--cause': cause }">
    <p v-if="cause && image" class="paper-question__caption">{{ imageCaption }}</p>
    <p v-else-if="cause" class="paper-question__caption" role="status">
      {{ loadingLayout ? '正在定位作答…' : '答卷图片不可用' }}
    </p>
    <div
      v-if="image?.url"
      class="paper-question__canvas"
      :style="{ width: `${scale * 100}%` }"
    >
      <img
        :key="image.url"
        :src="image.url"
        :alt="`${item.student_name} ${item.question_id} 的作答`"
        draggable="false"
        @error="onImageError"
      >
      <StepMarksLayer :marks="imageMarks" :interactive="false" />
    </div>
    <ul v-if="!cause && lostSteps.length" class="paper-question__lost">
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

.paper-question--cause {
  padding: 0;
}

.paper-question__caption {
  margin: 0 0 var(--space-1);
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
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
