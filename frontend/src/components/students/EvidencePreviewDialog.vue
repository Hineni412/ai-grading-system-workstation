<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { useResizeObserver } from '@vueuse/core'

import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppDialog from '../design-system/AppDialog.vue'
import { useEvidenceViewer, type ViewerPoint } from '../../composables/use-evidence-viewer'

const props = defineProps<{
  preview: { url: string; label: string } | null
}>()
const emit = defineEmits<{
  close: []
}>()

const previewViewer = useEvidenceViewer()
const ready = computed(() => previewViewer.loadState.value === 'ready')
const previewCanvas = ref<HTMLElement | null>(null)
const previewDragging = ref(false)
const previewKey = computed(() => `${props.preview?.url ?? ''}:${previewViewer.imageKey.value}`)
let previewLoad = { key: '', generation: 0 }
let previewPointerId: number | null = null
let previewPointer: ViewerPoint = { x: 0, y: 0 }

watch(() => props.preview?.url, (url) => {
  stopPreviewDragging()
  if (url) previewViewer.resetForRecord(url)
}, { immediate: true })
watch(previewKey, (key) => {
  if (props.preview) previewLoad = { key, generation: previewViewer.beginImageLoad() }
}, { flush: 'sync', immediate: true })
useResizeObserver(previewCanvas, ([entry]) => {
  if (entry) previewViewer.setCanvasSize({ width: entry.contentRect.width, height: entry.contentRect.height })
})

function onPreviewLoad(event: Event): void {
  if (!(event.currentTarget instanceof HTMLImageElement)) return
  const image = event.currentTarget
  if (image.dataset.loadKey !== previewLoad.key) return
  previewViewer.acceptImage(previewLoad.generation, { width: image.naturalWidth, height: image.naturalHeight })
}

function onPreviewError(event: Event): void {
  if (!(event.currentTarget instanceof HTMLImageElement)) return
  if (event.currentTarget.dataset.loadKey === previewLoad.key) previewViewer.failImage(previewLoad.generation)
}

function onPreviewPointerDown(event: PointerEvent): void {
  if (!ready.value || event.button !== 0 || !(event.currentTarget instanceof HTMLElement)) return
  if (event.target instanceof Element && event.target.closest('button')) return
  previewPointerId = event.pointerId
  previewPointer = { x: event.clientX, y: event.clientY }
  previewDragging.value = true
  event.currentTarget.setPointerCapture?.(event.pointerId)
}

function onPreviewPointerMove(event: PointerEvent): void {
  if (!previewDragging.value || previewPointerId !== event.pointerId) return
  previewViewer.panBy({ x: event.clientX - previewPointer.x, y: event.clientY - previewPointer.y })
  previewPointer = { x: event.clientX, y: event.clientY }
}

function stopPreviewDragging(event?: PointerEvent): void {
  if (event && event.pointerId !== previewPointerId) return
  const canvas = previewCanvas.value
  const pointerId = previewPointerId
  previewPointerId = null
  previewDragging.value = false
  if (canvas && pointerId !== null && canvas.hasPointerCapture?.(pointerId)) canvas.releasePointerCapture?.(pointerId)
}

function onPreviewKeydown(event: KeyboardEvent): void {
  if (!ready.value || event.target !== event.currentTarget || event.ctrlKey || event.metaKey || event.altKey || event.isComposing) return
  const deltas: Record<string, ViewerPoint> = {
    ArrowLeft: { x: -32, y: 0 }, ArrowRight: { x: 32, y: 0 },
    ArrowUp: { x: 0, y: -32 }, ArrowDown: { x: 0, y: 32 },
  }
  const delta = deltas[event.key]
  if (delta) previewViewer.panBy(delta)
  else if (event.key === '+' || event.key === '=') previewViewer.zoomBy(0.25)
  else if (event.key === '-') previewViewer.zoomBy(-0.25)
  else if (event.key === '0') previewViewer.fitWidth()
  else return
  event.preventDefault()
  event.stopPropagation()
}

function focusCanvas(event?: Event) {
  if (!previewCanvas.value) return
  event?.preventDefault()
  previewCanvas.value.focus({ preventScroll: true })
}

function retry() {
  previewViewer.retry()
  focusCanvas()
}

function closePreview(): void {
  stopPreviewDragging()
  emit('close')
}

onBeforeUnmount(() => stopPreviewDragging())
</script>

<template>
  <AppDialog :open="preview !== null" title="作答证据大图" class="evidence-preview-dialog"
    @open-auto-focus="focusCanvas" @update:open="(value: boolean) => { if (!value) closePreview() }">
    <template #header-extra><strong class="evidence-preview__label">{{ preview?.label }}</strong></template>
    <div v-if="preview" class="evidence-preview__viewer">
      <div class="evidence-preview__tools" role="group" aria-label="作答证据图片查看工具">
        <AppButton variant="secondary" size="small" :disabled="!ready" @click="previewViewer.fitWidth">适应宽度</AppButton>
        <AppButton variant="secondary" size="small" :disabled="!ready" @click="previewViewer.setActualSize">原比例</AppButton>
        <AppButton variant="secondary" size="small" :disabled="!ready" @click="previewViewer.zoomBy(-0.25)">缩小</AppButton>
        <output v-if="ready" aria-label="当前缩放比例">{{ Math.round(previewViewer.scale.value * 100) }}%</output>
        <AppButton variant="secondary" size="small" :disabled="!ready" @click="previewViewer.zoomBy(0.25)">放大</AppButton>
        <span v-if="ready">在画布上拖动或用方向键移动，＋ / − 缩放，0 适应宽度</span>
      </div>
      <div ref="previewCanvas" class="evidence-preview__canvas" :class="{ 'is-dragging': previewDragging, 'is-ready': ready }"
        role="region" tabindex="0" :aria-label="`${preview.label} 作答图片画布`" @keydown="onPreviewKeydown"
        @pointerdown="onPreviewPointerDown" @pointermove="onPreviewPointerMove"
        @pointerup="stopPreviewDragging" @pointercancel="stopPreviewDragging" @lostpointercapture="stopPreviewDragging">
        <img :key="previewKey" :src="preview.url" :data-load-key="previewKey" :alt="`${preview.label} 作答图像`"
          :style="{ transform: previewViewer.transform.value }" :class="{ 'is-unavailable': previewViewer.loadState.value === 'error' }"
          draggable="false" @load="onPreviewLoad" @error="onPreviewError">
        <div v-if="!ready" class="evidence-preview__state">
          <StatePanel v-if="previewViewer.loadState.value === 'error'" kind="error" compact title="作答图片暂时无法读取" retry-label="重新加载" @retry="retry" />
          <StatePanel v-else kind="loading" compact title="正在读取图片…" />
        </div>
      </div>
    </div>
  </AppDialog>
</template>

<style scoped>
:global(.app-dialog.evidence-preview-dialog) { width: min(94vw, 1200px); height: min(88dvh, 900px); }
:global(.app-dialog.evidence-preview-dialog .app-dialog__title) { flex: none; }
:global(.app-dialog.evidence-preview-dialog .app-dialog__body) { display: flex; min-height: 0; overflow: hidden; padding: 0; }
.evidence-preview__label { flex: 1; min-width: 0; max-height: 15dvh; overflow: auto; overflow-wrap: anywhere; color: var(--color-text-secondary); font-size: var(--font-size-dense); }
.evidence-preview__viewer { display: grid; flex: 1; min-width: 0; min-height: 0; grid-template-rows: auto minmax(0, 1fr); }
.evidence-preview__tools { display: flex; align-items: center; flex-wrap: wrap; gap: var(--space-2); padding: var(--space-2) var(--space-3); background: var(--color-bg-surface); }
.evidence-preview__tools output, .evidence-preview__tools span { font-size: var(--font-size-caption); color: var(--color-text-secondary); }
.evidence-preview__canvas { position: relative; min-height: 0; overflow: hidden; background: var(--color-text-primary); touch-action: none; user-select: none; }
.evidence-preview__canvas:focus-visible { outline: 2px solid var(--color-accent); outline-offset: -2px; }
.evidence-preview__canvas.is-ready { cursor: grab; }
.evidence-preview__canvas.is-dragging { cursor: grabbing; }
.evidence-preview__canvas > img { position: absolute; top: 50%; left: 50%; max-width: none; max-height: none; transform-origin: center; pointer-events: none; }
.evidence-preview__canvas > img.is-unavailable { visibility: hidden; }
.evidence-preview__state { position: absolute; inset: 0; display: grid; align-content: center; justify-items: center; gap: var(--space-2); margin: 0; color: var(--color-text-secondary); background: var(--color-bg-subtle); }
</style>
