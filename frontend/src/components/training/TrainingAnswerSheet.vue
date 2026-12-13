<script setup lang="ts">
import { preferredScrollBehavior, vContentChange } from '../../lib/utils'
import { computed, nextTick, ref, watch } from 'vue'
import type { TrainingScanPage, TrainingSubmission } from '../../api/training'
import { issueLabel } from '../../features/training/training-return'
import StatePanel from '../design-system/StatePanel.vue'
const props = defineProps<{ submission?: TrainingSubmission; issue?: TrainingScanPage; pages: TrainingScanPage[]; currentPage: number; hint?: string; jump?: { page: number; y: number; seq: number } | null }>()
const emit = defineEmits<{ page: [number: number] }>()
const numbers = computed(() => Array.from({ length: props.submission?.expected_total_pages ?? 0 }, (_, i) => i + 1))
const page = computed(() => props.issue ?? props.pages.filter(p => p.submission_id === props.submission?.submission_id && p.state === 'assigned').find(p => p.page_number === props.currentPage))
const failed = ref(false)
const zoom = ref(100)
const body = ref<HTMLElement | null>(null)
const dragging = ref(false)
let dragStart = { x: 0, y: 0, left: 0, top: 0 }
watch(() => page.value?.scan_page_id, () => {
  failed.value = false
  zoom.value = 100
  dragging.value = false
  if (body.value) {
    body.value.scrollTop = 0
    body.value.scrollLeft = 0
  }
})
function zoomBy(delta: number) { zoom.value = Math.min(300, Math.max(100, Math.round(zoom.value + delta))) }
function wheel(e: WheelEvent) {
  if (!e.ctrlKey || !page.value || failed.value) return
  e.preventDefault()
  zoomBy(e.deltaY < 0 ? 20 : -20)
}
function dragDown(e: PointerEvent) {
  if (!body.value || zoom.value <= 100) return
  dragging.value = true
  dragStart = { x: e.clientX, y: e.clientY, left: body.value.scrollLeft, top: body.value.scrollTop }
  ;(e.target as HTMLElement).setPointerCapture?.(e.pointerId)
}
function dragMove(e: PointerEvent) {
  if (!dragging.value || !body.value) return
  body.value.scrollLeft = dragStart.left - (e.clientX - dragStart.x)
  body.value.scrollTop = dragStart.top - (e.clientY - dragStart.y)
}
function dragUp() { dragging.value = false }
watch(() => props.jump?.seq, async () => {
  const jump = props.jump
  if (!jump || !body.value) return
  if (props.currentPage !== jump.page) return
  await nextTick()
  const img = body.value?.querySelector('img')
  if (!img) return
  if (!img.complete) {
    try { await img.decode() } catch { return }
  }
  if (props.jump !== jump || !body.value?.contains(img) || !img.naturalWidth) return
  const target = jump.y * (img?.height ?? 0) - (body.value?.clientHeight ?? 0) * 0.05
  if (body.value.scrollTo) body.value.scrollTo({ top: Math.max(0, target), behavior: preferredScrollBehavior() })
  else body.value.scrollTop = Math.max(0, target)
})
</script>
<template>
  <section v-content-change="page?.scan_page_id" class="return-answer" aria-label="原始扫描答卷">
    <header>
      <strong>{{ issue ? `上传文件第 ${issue.upload_page_number} 页 · 异常页` : `${submission?.student_name || submission?.student_code || submission?.student_id} · V${submission?.series_version} · ${submission?.expected_total_pages} 页` }}</strong>
      <nav v-if="!issue" aria-label="答卷页码">
        <button v-for="n in numbers" :key="n" type="button" :aria-pressed="currentPage === n" @click="emit('page', n)">第 {{ n }} 页</button>
      </nav>
      <div v-if="page && !failed" class="answer-zoom" role="group" aria-label="缩放">
        <button type="button" :disabled="zoom <= 100" @click="zoomBy(-20)">缩小</button>
        <button type="button" title="恢复原始大小" aria-label="恢复原始大小" :disabled="zoom === 100" @click="zoom = 100">{{ zoom }}%</button>
        <button type="button" :disabled="zoom >= 300" @click="zoomBy(20)">放大</button>
      </div>
      <a v-if="page" :href="page.preview_url" target="_blank" rel="noopener">新窗口打开</a>
    </header>
    <p v-if="hint" class="answer-issue" role="status">{{ hint }}</p>
    <p v-if="issue" class="answer-issue">{{ issueLabel(issue.issue_code) }}</p>
    <div ref="body" class="return-answer__body" :class="{ 'is-zoomed': zoom > 100, 'is-dragging': dragging }"
      @wheel="wheel" @pointerdown="dragDown" @pointermove="dragMove" @pointerup="dragUp" @pointercancel="dragUp">
      <div v-if="!page" class="missing-page">缺第 {{ currentPage }} 页，请补传答卷或匹配异常页。</div>
      <StatePanel v-else-if="failed" kind="error" compact title="扫描页暂时无法显示" retry-label="重新加载" @retry="failed = false" />
      <img v-else :key="page.scan_page_id" :src="page.preview_url" :style="{ width: `${zoom}%` }"
        :alt="issue ? `待人工核对的上传文件第 ${issue.upload_page_number} 页` : `原始答卷第 ${currentPage} 页`"
        draggable="false" @error="failed = true; zoom = 100" @dblclick="zoomBy(50)">
    </div>
  </section>
</template>
<style scoped>
.return-answer{display:flex;flex-direction:column;min-width:0;min-height:0}header{display:flex;align-items:center;flex-wrap:wrap;gap:var(--space-2);padding:var(--space-3);border:1px solid var(--color-border-default);border-radius:var(--radius-panel);background:var(--color-bg-surface);font-size:var(--font-size-dense)}header strong{overflow-wrap:anywhere}header>a{margin-left:auto;font-size:var(--font-size-caption);white-space:nowrap}a{color:var(--color-accent)}nav{display:flex;gap:var(--space-1);flex-wrap:wrap}nav button{padding:var(--space-1) var(--space-2);border:0;background:transparent;font:inherit;font-size:var(--font-size-caption);border-radius:var(--radius-control);cursor:pointer}nav button[aria-pressed=true]{background:var(--color-accent-subtle);color:var(--color-accent)}.answer-zoom{display:flex;align-items:center;gap:var(--space-1);font-size:var(--font-size-caption);color:var(--color-text-secondary)}.answer-zoom button{padding:var(--space-1) var(--space-2);border:1px solid var(--color-border-default);border-radius:var(--radius-control);background:var(--color-bg-surface);font:inherit;font-size:var(--font-size-caption);color:var(--color-text-secondary);cursor:pointer}.answer-zoom button:disabled{opacity:.45;cursor:default}.answer-issue{padding:var(--space-2) var(--space-3);background:var(--color-warning-subtle);color:var(--color-warning);font-size:var(--font-size-dense);margin:var(--space-2) 0 0}
.return-answer__body{flex:1;min-height:0;overflow:auto;padding:var(--space-4);text-align:center}.return-answer__body.is-zoomed{cursor:grab}.return-answer__body.is-dragging{cursor:grabbing;user-select:none}.return-answer img{display:block;margin:0 auto;max-width:none;height:auto;background:white;box-shadow:var(--shadow-raised)}.return-answer p{font-size:var(--font-size-dense)}.missing-page{display:grid;place-items:center;aspect-ratio:210/297;border:1px dashed var(--color-border-strong);background:var(--color-bg-subtle);color:var(--color-text-muted)}
</style>
