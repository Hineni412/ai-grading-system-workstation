<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { reviewLessonsApi, extractPlan, type LessonDraft, type LessonDeck, type StagePage } from '../../api/review-lessons'

const props = defineProps<{
  draft: LessonDraft
  deck: LessonDeck
  question: string | null
  page: StagePage
}>()
const emit = defineEmits<{ navigate: [id: string, page: StagePage] }>()
const host = ref<HTMLDivElement>()
const frame = ref<HTMLIFrameElement>()
const html = ref('')
const error = ref('')
const loading = ref(false)
const retry = ref(0)
const full = ref(false)
const width = ref(1280)
const scale = ref(1)
let observer: ResizeObserver | undefined

function fit() {
  const rect = host.value?.getBoundingClientRect()
  if (!rect) return
  const w = Math.min(rect.width, rect.height * 16 / 9)
  width.value = Math.max(1280, Math.floor(w))
  scale.value = w / width.value
}

async function present() {
  if (!host.value) return
  if (document.fullscreenElement === host.value) await document.exitFullscreen()
  else if (full.value) full.value = false
  else {
    try { await host.value.requestFullscreen() } catch { full.value = true }
    frame.value?.focus()
  }
}
function fullscreenChange() {
  full.value = document.fullscreenElement === host.value
  fit()
}
function message(event: MessageEvent) {
  if (event.source !== frame.value?.contentWindow) return
  if (event.data?.type === 'lesson-page' && !loading.value &&
    ['diagnosis','steps','paper','chart'].includes(event.data.kind)) {
    emit('navigate', event.data.id, event.data.kind)
  }
  if (event.data === 'lesson-fullscreen') void present()
  if (event.data === 'lesson-escape' && full.value && !document.fullscreenElement) full.value = false
}
onMounted(() => {
  observer = new ResizeObserver(fit)
  observer.observe(host.value!)
  window.addEventListener('message', message)
  document.addEventListener('fullscreenchange', fullscreenChange)
})
onBeforeUnmount(() => {
  observer?.disconnect()
  window.removeEventListener('message', message)
  document.removeEventListener('fullscreenchange', fullscreenChange)
})
// Existing questions are already in the frame. Switching them needs no network or crop work.
function selectQuestion() {
  frame.value?.contentWindow?.postMessage({ type: 'lesson-select', id: props.question, kind: props.page }, '*')
}
watch(() => [props.question, props.page], () => { if (!loading.value) selectQuestion() }, { flush: 'post' })
watch(() => [props.draft.source_id, JSON.stringify(extractPlan(props.deck)), retry.value],
  (_, previous, cleanup) => {
    const controller = new AbortController()
    const { signal } = controller
    if (previous?.[0] !== props.draft.source_id) html.value = ''
    loading.value = true
    error.value = ''
    const timer = window.setTimeout(async () => {
      try {
        const result = await reviewLessonsApi.stage(props.draft, extractPlan(props.deck), props.question, props.page, signal)
        if (!signal.aborted) html.value = result
      } catch (failure) {
        if (!signal.aborted) error.value = failure instanceof Error ? failure.message : '预览暂不可用'
      } finally { if (!signal.aborted) loading.value = false }
    }, 90)
    cleanup(() => { window.clearTimeout(timer); controller.abort() })
  }, { immediate: true })
defineExpose({ present })
</script>

<template>
  <div ref="host" class="rl-player" :class="{ 'rl-screen': full }" :aria-busy="loading">
    <iframe v-if="html && !error" ref="frame" title="课堂讲评 16:9" sandbox="allow-scripts" @load="selectQuestion"
      :srcdoc="html" :style="{ width: width + 'px', height: width * 9 / 16 + 'px', transform: 'scale(' + scale + ')' }" />
    <span v-if="loading" role="status">正在刷新预览…</span>
    <span v-else-if="error" role="alert">{{ error }} <button @click="retry++">重试</button></span>
  </div>
</template>

<style scoped>
.rl-player{position:relative;display:grid;place-items:center;overflow:hidden;width:100%;height:100%;min-height:0}
.rl-player.rl-screen,.rl-player:fullscreen{position:fixed;inset:0;z-index:10000;background:#12262a}
iframe{position:absolute;inset:auto;border:none;max-width:none;max-height:none;transform-origin:center;background:white}
span{position:absolute;border-radius:6px;background:var(--color-bg-subtle);padding:8px 12px}
</style>
