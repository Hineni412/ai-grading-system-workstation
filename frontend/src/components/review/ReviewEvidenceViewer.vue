<script setup lang="ts">
import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import { Maximize2, RotateCcw, RotateCw, ZoomIn, ZoomOut } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, shallowRef, watch } from 'vue'

import {
  cropUrlWithoutOutline,
  fetchCropLayout,
  resolveReviewItem,
  type CropLayoutSegment,
  type ReviewItemLike,
  type ReviewRubricSection,
} from '../../api/review'
import type { ResultsCenterResponse } from '../../api/results-center'
import type { PageRole, RegionWorkspace } from '../../api/template-regions'
import {
  useEvidenceViewer,
  type EvidenceSource,
  type ViewerPoint,
} from '../../composables/use-evidence-viewer'
import PaperMarksLayer from '../results-center/PaperMarksLayer.vue'
import ReviewStepNotes from './ReviewStepNotes.vue'
import StepMarksLayer from '../results-center/StepMarksLayer.vue'
import StepMarkRail from '../results-center/StepMarkRail.vue'
import { provideStepFocus, useStepFocus } from '../results-center/step-focus'
import {
  answerMarksFor,
  blankCaption,
  buildStepMarks,
  hasAnswerLocation,
  hasStepMarks,
  pageBoxToCropRect,
  teacherStepsFor,
  type StepMark,
} from '../results-center/step-marks'
import { loadSessionResults } from '../results-center/session-results-cache'
import { paperMarks, regionWorkspaceFor, type PaperMark } from '../results-center/student-paper'
import { loadReviewRubric } from './review-rubric-cache'

const props = withDefaults(defineProps<{
  item: ReviewItemLike
  previousItem: ReviewItemLike | null
  nextItem: ReviewItemLike | null
  source: EvidenceSource
  expandable?: boolean
  marksVersion?: number
  annotations?: { steps: StepMark[]; cropLayout: CropLayoutSegment[] | null; items: ReviewItemLike[] }
  wasdShortcuts?: boolean
}>(), { expandable: true, marksVersion: 0 })

const emit = defineEmits<{ expand: [] }>()
const marksVisible = defineModel<boolean>('marksVisible', { default: true })

const sourceLabels: Record<EvidenceSource, string> = {
  crop: '裁剪证据',
  original_front: '原卷正面',
  original_back: '原卷反面',
}
const scoreGutter = 132
const wasdPanKeys: Partial<Record<string, string>> = {
  w: 'arrowup', a: 'arrowleft', s: 'arrowdown', d: 'arrowright',
}

const viewer = useEvidenceViewer()
const canvasElement = ref<HTMLElement | null>(null)
const isDragging = ref(false)
const reviewItem = computed(() => resolveReviewItem(props.item))
const focus = props.expandable ? useStepFocus() : provideStepFocus(() => reviewItem.value.review_item_id)
const stepRubric = ref<ReviewRubricSection | null>(null)
const stepCropLayout = ref<CropLayoutSegment[] | null>(null)

watch(
  () => [
    reviewItem.value.review_item_id,
    reviewItem.value.session_id,
    reviewItem.value.question_id,
    props.annotations !== undefined,
  ] as const,
  async ([startedItemId, sessionId, questionId, suppliedAnnotations], _, onCleanup) => {
    if (suppliedAnnotations) return
    stepRubric.value = null
    stepCropLayout.value = null
    let active = true
    onCleanup(() => { active = false })
    const item = reviewItem.value
    const steps = item.metadata.step_assessments
    const layoutUrl = hasStepMarks(item) || hasAnswerLocation(item) ? item.media.crop_layout_url : null
    if ((!Array.isArray(steps) || !steps.length) && !layoutUrl) return
    const [loaded, layout] = await Promise.all([
      loadReviewRubric(sessionId, questionId).catch(() => null),
      layoutUrl
        ? fetchCropLayout(layoutUrl).catch(() => null)
        : Promise.resolve(null),
    ])
    if (!active || reviewItem.value.review_item_id !== startedItemId) return
    stepRubric.value = loaded ?? null
    stepCropLayout.value = layout
  },
  { immediate: true },
)

const stepMarks = computed<StepMark[]>(() => {
  if (props.annotations) return props.annotations.steps
  const item = reviewItem.value
  return buildStepMarks(item, stepRubric.value, teacherStepsFor(item))
})
const issues = computed(() => stepMarks.value.filter(mark => mark.tone !== 'success'))
const cropStepMarks = computed<StepMark[]>(() => {
  const layout = props.annotations ? props.annotations.cropLayout : stepCropLayout.value
  if (!layout?.length) return []
  return stepMarks.value
    .map((m) => (m.box ? { ...m, box: pageBoxToCropRect(m.box, layout) } : m))
    .filter((m) => m.box !== null)
})
const pageStepMarks = computed<StepMark[]>(() => {
  const page: PageRole = viewer.source.value === 'original_back' ? 'back' : 'front'
  return stepMarks.value.filter((m) => m.box?.page === page)
})
const grouped = computed(() => props.annotations?.items.map(resolveReviewItem))
const blanks = computed(() => grouped.value
  ? grouped.value.map(item => blankCaption(item, item.question_id + ' ')).filter(Boolean)
  : [blankCaption(reviewItem.value)].filter(Boolean))
const answerMarks = computed(() => {
  const source = viewer.source.value
  const view = source === 'crop' ? 'crop' : source === 'original_back' ? 'back' : 'front'
  if (grouped.value) return grouped.value.flatMap(item =>
    answerMarksFor(item, null, props.annotations?.cropLayout ?? null, view)
      .map(mark => ({ ...mark, prefix: item.question_id + ' ' })))
  return answerMarksFor(reviewItem.value, stepRubric.value, stepCropLayout.value, view)
})
watch(viewer.source, focus.reset)
watch(marksVisible, visible => { if (!visible) focus.reset() })
watch(focus.pinned, fixed => { if (fixed) marksVisible.value = true })

const mediaUrls = computed<Record<EvidenceSource, string | null>>(() => {
  const item = reviewItem.value
  const media = item.media
  return {
    crop: cropUrlWithoutOutline(media.crop_url),
    original_front: media.original_front_url,
    original_back: media.original_back_url,
  }
})
const effectiveSource = computed<EvidenceSource>(() =>
  mediaUrls.value[props.source] ? props.source
    : availableSources.value[0] ?? 'crop',
)
const availableSources = computed(() => (Object.keys(sourceLabels) as EvidenceSource[]).filter(source => mediaUrls.value[source]))
const sourceUrl = computed(() =>
  mediaUrls.value[viewer.source.value] ?? mediaUrls.value.crop,
)
const recordKey = computed(() => reviewItem.value.review_item_id)
const sourceLabel = computed(() => sourceLabels[viewer.source.value])
const imageRenderKey = computed(() =>
  `${recordKey.value}:${viewer.source.value}:${viewer.imageKey.value}`,
)
const scaleLabel = computed(() => `${Math.round(viewer.scale.value * 100)}%`)
const isOriginalSource = computed(() =>
  viewer.source.value === 'original_front' || viewer.source.value === 'original_back',
)
const errorMessage = computed(() => {
  if (viewer.source.value === 'crop') return '裁剪图暂时无法读取。'
  return '原卷页暂时无法读取。'
})

const naturalSize = ref({ width: 0, height: 0 })
const sessionResults = shallowRef<ResultsCenterResponse | null>(null)
const regionWorkspace = shallowRef<RegionWorkspace | null>(null)
let marksGeneration = 0

const pageMarks = computed<PaperMark[]>(() => {
  const results = sessionResults.value
  const workspace = regionWorkspace.value
  if (!results || !workspace) return []
  const student = results.students.find(
    (entry) => entry.student_id === reviewItem.value.student_id,
  )
  if (!student) return []
  const page: PageRole = viewer.source.value === 'original_back' ? 'back' : 'front'
  return paperMarks(
    workspace.formal_regions,
    workspace.template.pages,
    student.items,
  ).filter((mark) => mark.page === page)
})

watch(
  () => [
    reviewItem.value.session_id,
    reviewItem.value.student_id,
    props.marksVersion,
  ] as const,
  ([sessionId, studentId]) => {
    const generation = ++marksGeneration
    sessionResults.value = null
    regionWorkspace.value = null
    if (!sessionId || !studentId || reviewItem.value.result_id === null) return
    Promise.all([
      loadSessionResults(sessionId),
      regionWorkspaceFor(sessionId),
    ]).then(([results, workspace]) => {
      if (generation !== marksGeneration) return
      sessionResults.value = results
      regionWorkspace.value = workspace
    }).catch(() => undefined)
  },
  { immediate: true },
)

let resizeObserver: ResizeObserver | null = null
let activeLoad = { key: '', generation: 0 }
let activePointerId: number | null = null
let lastPointer: ViewerPoint = { x: 0, y: 0 }
let pointerTravel = 0
let preloadImages: HTMLImageElement[] = []

function clearPreloads(): void {
  for (const image of preloadImages) {
    image.onload = null
    image.onerror = null
    image.src = ''
  }
  preloadImages = []
}

function refreshPreloads(): void {
  clearPreloads()
  if (reviewItem.value.media.originals_available === false) return
  const urls = [
    props.previousItem?.media.crop_url,
    props.nextItem?.media.crop_url,
  ].filter((url): url is string => Boolean(url) && url !== props.item.media.crop_url)

  for (const url of [...new Set(urls)].slice(0, 2)) {
    const image = new Image()
    image.onerror = () => undefined
    image.src = url
    preloadImages.push(image)
  }
}

function onImageLoad(event: Event): void {
  const image = event.currentTarget as HTMLImageElement
  const key = image.dataset.loadKey ?? ''
  if (key !== activeLoad.key) return
  naturalSize.value = {
    width: image.naturalWidth,
    height: image.naturalHeight,
  }
  viewer.acceptImage(activeLoad.generation, {
    width: image.naturalWidth + (isOriginalSource.value ? scoreGutter : 0),
    height: image.naturalHeight,
  })
}

function onImageError(event: Event): void {
  const image = event.currentTarget as HTMLImageElement
  const key = image.dataset.loadKey ?? ''
  if (key !== activeLoad.key) return
  viewer.failImage(activeLoad.generation)
}

function retryImage(): void {
  viewer.retry()
}

function pointerPosition(event: PointerEvent): ViewerPoint {
  return { x: event.clientX, y: event.clientY }
}

function onPointerDown(event: PointerEvent): void {
  pointerTravel = 0
  if (
    event.button !== 0 ||
    (event.target instanceof Element && event.target.closest('button:not(.smp-box)'))
  ) return
  activePointerId = event.pointerId
  lastPointer = pointerPosition(event)
  isDragging.value = true
  const target = event.target as HTMLElement
  const capture = target.closest<HTMLElement>('.smp-box') ?? event.currentTarget as HTMLElement
  capture.setPointerCapture?.(event.pointerId)
}

function onPointerMove(event: PointerEvent): void {
  if (!isDragging.value || event.pointerId !== activePointerId) return
  const next = pointerPosition(event)
  pointerTravel += Math.abs(next.x - lastPointer.x) + Math.abs(next.y - lastPointer.y)
  viewer.panBy({ x: next.x - lastPointer.x, y: next.y - lastPointer.y })
  lastPointer = next
}

function stopDragging(event?: PointerEvent): void {
  if (event && activePointerId !== null && event.pointerId !== activePointerId) return
  releaseDragging()
}

function releaseDragging(): void {
  const canvas = canvasElement.value
  if (canvas && activePointerId !== null && canvas.hasPointerCapture?.(activePointerId)) {
    canvas.releasePointerCapture?.(activePointerId)
  }
  activePointerId = null
  isDragging.value = false
}

function onCanvasKeydown(event: KeyboardEvent): void {
  if (event.defaultPrevented || event.target !== event.currentTarget || event.ctrlKey || event.altKey || event.metaKey) return
  let key = event.key.toLowerCase()
  if (props.wasdShortcuts && key !== 'enter') {
    if (!event.shiftKey) return
    key = wasdPanKeys[key] ?? ''
  }
  let handled = true
  switch (key) {
    case 'enter':
      if (props.expandable === false) return
      emit('expand')
      break
    case 'arrowleft':
      viewer.panBy({ x: -32, y: 0 })
      break
    case 'arrowright':
      viewer.panBy({ x: 32, y: 0 })
      break
    case 'arrowup':
      viewer.panBy({ x: 0, y: -32 })
      break
    case 'arrowdown':
      viewer.panBy({ x: 0, y: 32 })
      break
    default:
      handled = false
  }
  if (handled) event.preventDefault()
}

watch(recordKey, (key) => {
  releaseDragging()
  viewer.resetForRecord(key)
  viewer.selectSource(effectiveSource.value)
}, { immediate: true, flush: 'sync' })
watch(effectiveSource, (source) => {
  releaseDragging()
  viewer.selectSource(source)
}, { immediate: true, flush: 'sync' })
watch(imageRenderKey, (key) => {
  activeLoad = { key, generation: viewer.beginImageLoad() }
}, { immediate: true, flush: 'sync' })
watch(
  () => [
    props.item.media.crop_url,
    props.previousItem?.media.crop_url,
    props.nextItem?.media.crop_url,
  ],
  refreshPreloads,
  { immediate: true },
)

onMounted(() => {
  const canvas = canvasElement.value
  if (!canvas) return
  const updateSize = (width: number, height: number) => {
    viewer.setCanvasSize({ width, height })
  }
  const initialRect = canvas.getBoundingClientRect()
  updateSize(initialRect.width, initialRect.height)
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver((entries) => {
      const rect = entries[0]?.contentRect
      if (rect) updateSize(rect.width, rect.height)
    })
    resizeObserver.observe(canvas)
  }
})

onBeforeUnmount(() => {
  releaseDragging()
  resizeObserver?.disconnect()
  clearPreloads()
})
</script>

<template>
  <section class="review-evidence-viewer" aria-label="答卷证据查看器">
    <p v-if="reviewItem.media.originals_available === false" class="review-evidence-cleared" role="status">原卷已清理，分数和作答记录仍保留。</p>
    <div v-else class="review-evidence-toolbar" role="toolbar" aria-label="图片查看工具">
      <slot name="leading">
        <div v-if="!expandable && !annotations && availableSources.length > 1" class="review-deep-workspace__sources" role="group" aria-label="证据来源">
          <button v-for="source in availableSources" :key="source" type="button"
            :aria-pressed="viewer.source.value === source" @click="viewer.selectSource(source)">{{ sourceLabels[source] }}</button>
        </div>
      </slot>
      <span class="review-evidence-toolbar__spacer" aria-hidden="true"></span>
      <div class="review-evidence-toolbar__group" role="group" aria-label="缩放方式">
        <button type="button" @click="viewer.fitWidth">适应宽度</button>
        <button type="button" @click="viewer.setActualSize">原比例</button>
      </div>
      <div class="review-evidence-toolbar__group" role="group" aria-label="缩放比例">
        <AppIconButton size="small" type="button" label="缩小" title="缩小" @click="viewer.zoomBy(-0.25)"><ZoomOut :size="14" aria-hidden="true" /></AppIconButton>
        <output aria-label="当前缩放比例">{{ scaleLabel }}</output>
        <AppIconButton size="small" type="button" label="放大" title="放大" @click="viewer.zoomBy(0.25)"><ZoomIn :size="14" aria-hidden="true" /></AppIconButton>
      </div>
      <div class="review-evidence-toolbar__group" role="group" aria-label="旋转">
        <AppIconButton size="small" type="button" label="向左旋转" title="向左旋转" @click="viewer.rotateBy(-90)"><RotateCcw :size="14" aria-hidden="true" /></AppIconButton>
        <AppIconButton size="small" type="button" label="向右旋转" title="向右旋转" @click="viewer.rotateBy(90)"><RotateCw :size="14" aria-hidden="true" /></AppIconButton>
      </div>
      <AppIconButton
        v-if="expandable !== false"
        label="弹窗放大"
        :icon="Maximize2"
        size="small"
        variant="secondary"
        aria-haspopup="dialog"
        @click="emit('expand')"
      />
      <button
        v-if="isOriginalSource || stepMarks.length || blanks.length || answerMarks.some(mark => mark.tone !== 'neutral')"
        type="button"
        :aria-pressed="marksVisible"
        :aria-keyshortcuts="wasdShortcuts ? 'M' : undefined"
        @click="marksVisible = !marksVisible"
      >批改标记</button>
    </div>

    <div
      v-if="reviewItem.media.originals_available !== false"
      ref="canvasElement"
      class="review-evidence-canvas"
      :class="{ 'is-dragging': isDragging }"
      tabindex="0"
      :aria-label="`${sourceLabel}图片，可拖动或用${wasdShortcuts ? ' Shift + W/A/S/D ' : '方向键'}查看`"
      :aria-keyshortcuts="wasdShortcuts ? 'Shift+W Shift+A Shift+S Shift+D' : undefined"
      @keydown="onCanvasKeydown"
      @pointerdown="onPointerDown"
      @pointermove="onPointerMove"
      @pointerup="stopDragging"
      @pointercancel="stopDragging"
      @lostpointercapture="stopDragging"
      @click.capture="pointerTravel >= 5 && $event.detail && $event.stopPropagation()"
      @click="expandable !== false && pointerTravel < 5 && emit('expand')"
    >
      <div
        v-if="isOriginalSource"
        :key="imageRenderKey"
        class="review-evidence-page"
        :style="{
          width: `${naturalSize.width + scoreGutter}px`,
          height: `${naturalSize.height}px`,
          transform: viewer.transform.value,
          '--paper-score-gutter': `${scoreGutter}px`,
        }"
      >
        <div class="review-evidence-paper" :style="{ marginInlineStart: `${scoreGutter}px`, width: `${naturalSize.width}px`, height: `${naturalSize.height}px` }">
          <img
            :src="sourceUrl ?? undefined"
            :data-load-key="imageRenderKey"
            :alt="`${item.student_name} 的${sourceLabel}`"
            :class="{ 'is-unavailable': viewer.loadState.value === 'error' }"
            draggable="false"
            decoding="async"
            @load="onImageLoad"
            @error="onImageError"
          >
          <Transition name="fx-disclosure-popover">
            <PaperMarksLayer
              v-if="marksVisible && pageMarks.length"
              :marks="pageMarks"
              :selected-item-key="reviewItem.review_item_id"
              :interactive="false"
              presentation="scores"
            />
          </Transition>
          <Transition name="fx-disclosure-popover">
            <StepMarksLayer
              v-if="marksVisible && viewer.loadState.value === 'ready' && (pageStepMarks.length || answerMarks.length)"
              :marks="pageStepMarks"
              :answers="answerMarks"
              :scale="viewer.scale.value"
              :rotation="viewer.rotation.value"
            />
          </Transition>
        </div>
      </div>
      <div
        v-else
        :key="imageRenderKey"
        class="review-evidence-crop"
        :style="{ transform: viewer.transform.value }"
      >
        <img
          :src="sourceUrl ?? undefined"
          :data-load-key="imageRenderKey"
          :alt="`${item.student_name} 的${sourceLabel}`"
          :class="{ 'is-unavailable': viewer.loadState.value === 'error' }"
          draggable="false"
          decoding="async"
          @load="onImageLoad"
          @error="onImageError"
        >
        <Transition name="fx-disclosure-popover">
          <StepMarksLayer
            v-if="marksVisible && viewer.loadState.value === 'ready' && (cropStepMarks.length || answerMarks.length)"
            :marks="cropStepMarks"
            :answers="answerMarks"
            :scale="viewer.scale.value"
            :rotation="viewer.rotation.value"
          />
        </Transition>
      </div>
      <p v-if="!sourceUrl" class="review-evidence-state" role="status">这份答卷未提供图片，仍可查看评分记录。</p>
      <p v-else-if="viewer.loadState.value === 'loading'" class="review-evidence-state" role="status">
        正在读取图片…
      </p>
      <div v-else-if="viewer.loadState.value === 'error'" class="review-evidence-state" role="alert">
        <p>{{ errorMessage }}</p>
        <AppButton type="button" variant="secondary" size="small" @click.stop="retryImage">重新加载</AppButton>
      </div>
    </div>

    <div v-if="marksVisible" class="viewer-notes">
      <StepMarkRail :blanks="blanks" />
      <ReviewStepNotes v-if="issues.length" :marks="issues" />
    </div>
  </section>
</template>

<style scoped>
.viewer-notes:not(:has(.grading-note, .mark-rail__blank, .smp-tag)) { display: none; }
.viewer-notes {
  grid-row: 3;
  max-height: 24vh;
  overflow: auto;
  background: var(--card);
  padding: var(--space-2) var(--space-3);
}

.review-evidence-cleared { display: grid; place-items: center; min-height: 260px; margin: 0; padding: 20px; color: var(--color-text-muted); background: var(--color-bg-subtle); border: 1px solid var(--color-border-subtle); border-radius: var(--radius-panel); text-align: center; }
</style>
