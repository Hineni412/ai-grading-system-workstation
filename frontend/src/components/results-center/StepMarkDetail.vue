<script setup lang="ts">
import { onMounted, ref, watchPostEffect } from 'vue'
import { useElementBounding, useElementSize, useIntersectionObserver, useRafFn, useWindowSize } from '@vueuse/core'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'

// 原生浮层不受裁剪容器、原卷的缩放变换或弹窗层级影响。
const props = defineProps<{ anchor: HTMLElement; text: string; pinned: boolean }>()
const popup = ref<HTMLElement>()
const anchor = useElementBounding(() => props.anchor)
const size = useElementSize(popup, undefined, { box: 'border-box' })
const viewport = useWindowSize()
const inView = ref(true)
useIntersectionObserver(() => props.anchor, ([entry]) => { inView.value = !!entry?.isIntersecting })
// 拖拽用 transform 移动图片，不会触发 resize 或 scroll。仅在说明展开期间跟随。
useRafFn(() => { if (inView.value) anchor.update() })
onMounted(() => popup.value?.showPopover?.())
watchPostEffect(() => {
  const el = popup.value
  if (!el) return
  const width = viewport.width.value
  const height = viewport.height.value
  const left = props.anchor.dataset.side === 'left' ? anchor.right.value - size.width.value : anchor.left.value
  const x = Math.min(left, width - size.width.value - 10)
  const below = anchor.bottom.value + 7
  const above = anchor.top.value - 7 - size.height.value
  el.style.left = Math.max(10, x) + 'px'
  const aboveFirst = props.anchor.dataset.side === 'above' && above >= 10
  el.style.top = Math.max(10, aboveFirst || below + size.height.value > height - 10 ? above : below) + 'px'
  el.style.visibility = inView.value ? 'visible' : 'hidden'
})
</script>

<template>
  <div ref="popup" class="step-detail" popover="manual" role="tooltip">
    <QuestionHtmlBlock :text="text" inline wrap typeset-text />
    <small v-if="pinned">已固定 · 再点取消</small>
  </div>
</template>

<style scoped>
.step-detail {
  position: fixed;
  inset: auto;
  margin: 0;
  width: max-content;
  max-width: min(360px, calc(100vw - 24px));
  padding: 9px 12px;
  border-radius: var(--radius-control);
  background: var(--color-bg-surface);
  border: 1px solid var(--color-border-default);
  box-shadow: var(--shadow-overlay);
  color: var(--color-text-primary);
  font: 400 14px/1.6 system-ui, sans-serif;
  text-align: left;
  overflow-wrap: anywhere;
  pointer-events: none;
}
small { display: block; color: var(--color-text-muted); margin-top: 3px; }
</style>
