<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import {
  cropUrlWithoutOutline,
  fetchCropLayout,
  type CropLayoutSegment,
  type ResolvedReviewItem,
  type ReviewRubricSection,
} from '../../api/review'
import StepNotes from './StepNotes.vue'
import StepMarksLayer from './StepMarksLayer.vue'
import StepMarkRail from './StepMarkRail.vue'
import { provideStepFocus } from './step-focus'
import { answerMarksFor, blankCaption, hasAnswerLocation, pageBoxToCropRect, type StepMark } from './step-marks'

// 父组件提供原卷坐标，此处按裁图分段映射步骤框。
const props = defineProps<{
  item: ResolvedReviewItem
  rubric?: ReviewRubricSection | null
  stepMarks: StepMark[]
  scale: number
  cause?: boolean
  marksVisible?: boolean
}>()
const emit = defineEmits<{ 'crop-error': [] }>()
if (props.cause) provideStepFocus(() => props.item.review_item_id)

const layout = ref<CropLayoutSegment[] | null>(null)
const loadingLayout = ref(false)
const failedImages = ref(new Set<string>())
const markedPage = computed(() => (props.stepMarks.find(mark => mark.box && mark.tone !== 'success')
  ?? props.stepMarks.find(mark => mark.box))?.box?.page)
const needsLayout = computed(() => Boolean(markedPage.value) || hasAnswerLocation(props.item))
watch(() => props.item.review_item_id, () => { failedImages.value = new Set() })
watch(
  [() => props.item.media.crop_layout_url, needsLayout],
  ([url, needed], _, onCleanup) => {
    layout.value = null
    loadingLayout.value = false
    if (!url || !needed) return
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

const cropUrl = computed(() => cropUrlWithoutOutline(props.item.media.crop_url))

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
const answerMarks = computed(() => image.value
  ? answerMarksFor(props.item, props.rubric, layout.value, image.value.source) : [])

const imageCaption = computed(() => {
  const hasLoss = imageMarks.value.some(mark => mark.tone !== 'success')
  if (image.value?.source === 'crop') return hasLoss ? '对应失分位置' : '作答区'
  const page = image.value?.source === 'back' ? '答卷反面' : '答卷正面'
  return hasLoss ? `${page} · 对应失分位置` : page
})

function onImageError(event: Event): void {
  if (!props.cause) {
    emit('crop-error')
  } else if (event.currentTarget instanceof HTMLImageElement) {
    const url = event.currentTarget.getAttribute('src')
    if (url) failedImages.value.add(url)
  }
}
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
      <StepMarksLayer v-if="(cause || marksVisible) && (imageMarks.length || answerMarks.length)"
        :marks="imageMarks" :answers="answerMarks" />
    </div>
    <StepMarkRail v-if="cause" :blanks="[blankCaption(item)].filter(Boolean)" />
    <StepNotes v-if="cause" :marks="stepMarks" />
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

</style>
