<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import type { PrintFigure } from './print-model'

const props = defineProps<{ figure: PrintFigure; selected: boolean; number?: number; disabled: boolean }>()
const emit = defineEmits<{ select: []; edit: []; resize: [scale: number] }>()
const corners = ['nw', 'ne', 'sw', 'se'] as const
type Corner = typeof corners[number]
const drag = ref<{ corner: Corner; x: number; y: number; width: number; height: number; scale: number; pointer: number }>()
const label = computed(() => props.figure.kind === 'options' ? '四个选项图' : '题干配图')
const cutout = ref<HTMLCanvasElement>()
const original = computed(() => {
  const f = props.figure
  return { left: f.x + '%', top: f.y + '%', width: f.width + '%', height: f.height + '%' }
})
const box = computed(() => {
  const f = props.figure
  const d = drag.value
  const change = d ? d.scale / f.scale - 1 : 0
  const x = f.x - (d?.corner.endsWith('w') ? f.width * change : 0)
  const y = f.y - (d?.corner.startsWith('n') ? f.height * change : 0)
  return { left: x + '%', top: y + '%', width: f.width * (1 + change) + '%', height: f.height * (1 + change) + '%' }
})
watch([() => props.disabled, () => props.figure], () => { drag.value = undefined })

async function start(event: PointerEvent, corner: Corner) {
  if (props.disabled || drag.value || event.button !== 0) return
  const target = event.currentTarget as HTMLElement
  const { width, height } = target.parentElement!.getBoundingClientRect()
  target.setPointerCapture(event.pointerId)
  target.focus({ preventScroll: true })
  drag.value = { corner, x: event.clientX, y: event.clientY, width, height, pointer: event.pointerId, scale: props.figure.scale }
  // Scale a crop of this exact printed page while dragging. A single new
  // layout is requested on release, when the surrounding text can reflow.
  const page = target.closest('.pw-page')?.querySelector('img')
  await nextTick()
  const canvas = cutout.value
  if (!canvas || !page?.naturalWidth) return
  const f = props.figure
  const w = page.naturalWidth / 100
  const h = page.naturalHeight / 100
  canvas.width = Math.round(f.width * w)
  canvas.height = Math.round(f.height * h)
  canvas.getContext('2d')?.drawImage(page, f.x * w, f.y * h, f.width * w, f.height * h, 0, 0, canvas.width, canvas.height)
}

function clamp(value: number) {
  return Math.max(40, Math.min(props.figure.max_scale, Math.round(value)))
}

function move(event: PointerEvent) {
  const d = drag.value
  if (!d || event.pointerId !== d.pointer) return
  const dx = (event.clientX - d.x) * (d.corner.endsWith('w') ? -1 : 1)
  const dy = (event.clientY - d.y) * (d.corner.startsWith('n') ? -1 : 1)
  const delta = (dx * d.width + dy * d.height) / (d.width ** 2 + d.height ** 2)
  d.scale = clamp(props.figure.scale * (1 + delta))
}

function finish(event: PointerEvent) {
  if (event.pointerId !== drag.value?.pointer) return
  move(event)
  const scale = drag.value.scale
  drag.value = undefined
  if (scale !== props.figure.scale) emit('resize', scale)
}

function nudge(step: number) {
  const scale = clamp(props.figure.scale + step)
  if (scale !== props.figure.scale) emit('resize', scale)
}
</script>

<template>
  <div v-if="drag" class="pw-figure-mask" :style="original" />
  <div class="pw-figure" :class="{ resizing: drag, selected }" :style="box" :data-figure="figure.id"
    :title="label + ' · 拖动角点等比缩放，双击调整排版'"
    @click.stop="emit('select')" @dblclick.stop="emit('edit')">
    <canvas v-if="drag" ref="cutout" aria-hidden="true" />
    <button v-for="corner in corners" :key="corner" :class="corner" :disabled="disabled"
      :aria-label="'第 ' + number + ' 题' + label + '大小，当前 ' + figure.scale + '%'"
      :tabindex="corner === 'se' ? 0 : -1" @click.stop @dblclick.stop
      @pointerdown.prevent.stop="start($event, corner)" @pointermove="move" @pointerup="finish"
      @pointercancel="drag = undefined" @lostpointercapture="drag = undefined"
      @keydown.esc.prevent="drag = undefined" @keydown.left.prevent="nudge(-5)" @keydown.right.prevent="nudge(5)" />
    <span v-if="drag" class="pw-measure">{{ label }} · {{ drag.scale }}% · {{ (figure.width_mm * drag.scale / figure.scale / 10).toFixed(1) }} 厘米</span>
  </div>
</template>
