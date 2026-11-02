<script setup lang="ts">
import { ref, watch } from 'vue'
import AppButton from '../design-system/AppButton.vue'
import AppDialog from '../design-system/AppDialog.vue'

const props = defineProps<{ open: boolean; src: string; label: string; focus: number[] | null }>()
const emit = defineEmits<{ 'update:open': [boolean]; save: [number[] | null] }>()
const box = ref<HTMLElement | null>(null), img = ref<HTMLImageElement | null>(null)
const rect = ref<number[] | null>(null)
let start: [number, number] | null = null

watch(() => props.open, v => { if (v) rect.value = props.focus ? [...props.focus] : null })
function norm(e: PointerEvent) {
  const r = img.value!.getBoundingClientRect()
  return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)),
          Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))] as [number, number]
}
function down(e: PointerEvent) { start = norm(e); (e.target as HTMLElement).setPointerCapture(e.pointerId) }
function move(e: PointerEvent) {
  if (!start) return
  const [x2, y2] = norm(e), [x1, y1] = start
  const next = [Math.min(x1, x2), Math.min(y1, y2), Math.abs(x2 - x1), Math.abs(y2 - y1)]
  rect.value = next[2]! >= 0.02 && next[3]! >= 0.02 ? next : null
}
function up() { start = null }
const styleOf = (f: number[] | null) => f ? {
  left: f[0]! * 100 + '%', top: f[1]! * 100 + '%', width: f[2]! * 100 + '%', height: f[3]! * 100 + '%',
} : { display: 'none' }
</script>

<template>
  <AppDialog :open="open" :title="`设聚焦框 · ${label}`" width="wide" @update:open="emit('update:open', $event)">
    <div ref="box" class="rl-focus-box" @pointerdown="down" @pointermove="move" @pointerup="up">
      <img ref="img" :src="src" :alt="label" draggable="false">
      <i class="rl-focus-rect" :style="styleOf(rect)" />
    </div>
    <p class="review-lesson__muted">拖动框选要放大的区域；保存后课堂中可用“聚焦”放大此处。</p>
    <div class="review-lesson__row">
      <AppButton :disabled="!rect" @click="emit('save', null); emit('update:open', false)">清除</AppButton>
      <span class="review-lesson__spacer" />
      <AppButton @click="emit('update:open', false)">取消</AppButton>
      <AppButton variant="primary" :disabled="!rect" @click="emit('save', rect); emit('update:open', false)">保存</AppButton>
    </div>
  </AppDialog>
</template>
