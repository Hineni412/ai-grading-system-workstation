<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowUpRight, LockKeyhole, ZoomIn } from '@lucide/vue'
import type { ScanStudentMatchOption } from '../../api/scan-grading'
import { formatClassName } from '../../utils/class-label'
import AppDialog from '../design-system/AppDialog.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import type { ReviewRow } from './useScanPreflight'
import type { ScanHeaderFrame } from './useScanHeaderFrame'

const props = defineProps<{
  row: ReviewRow
  name: string
  student?: ScanStudentMatchOption
  status: string
  frame: ScanHeaderFrame
  sessionId: number | null
}>()
const open = ref(false)
const failed = ref(false)
const retry = ref(0)
const imageRatio = ref(0)
const front = computed(() => String(props.row.item.front_media_url || ''))
const detectedClass = computed(() => props.row.item.detected_class_name
  ? formatClassName(String(props.row.item.detected_class_name)) : '')
const differentClass = computed(() => Boolean(detectedClass.value && props.student?.class_name
  && detectedClass.value !== formatClassName(props.student.class_name)))
const tone = computed(() => {
  if (props.row.bucket === 'conflict') return 'danger'
  if (props.row.item.discarded) return 'neutral'
  if (props.row.bucket === 'unmatched') return 'warning'
  return props.student ? 'success' : 'neutral'
})

// 旧卷没有姓名框时，小窗对准卷首标题下方，点开仍显示完整的顶部四分之一。
const crop = computed(() => props.frame ?? {
  aspectRatio: String(imageRatio.value * 4 || 4),
  '--paper-width': '100%', '--paper-height': '400%',
  '--paper-left': '0%', '--paper-top': '0%',
  '--name-offset-y': '-15%',
})
const frameStyle = computed(() => ({ ...crop.value, '--ratio': crop.value.aspectRatio }))
function loaded(event: Event) {
  const image = event.target as HTMLImageElement
  imageRatio.value = image.naturalWidth / image.naturalHeight
}
function showCrop() {
  if (failed.value) {
    failed.value = false
    retry.value++
  } else open.value = true
}
</script>

<template>
  <header class="paper-heading">
    <div class="identity">
      <h3 aria-live="polite">{{ name }} <StatusBadge :label="status" :tone="tone" /></h3>
      <div v-if="student || detectedClass" class="facts">
        <span v-if="student?.student_code">学号 <b>{{ student.student_code }}</b></span>
        <span v-if="student">所在班级 <b>{{ formatClassName(student.class_name) }}</b></span>
        <span v-if="detectedClass" :class="{ mismatch: differentClass }">卷面班级 <b>{{ detectedClass }}</b></span>
      </div>
    </div>
    <button v-if="front" type="button" class="strip" :disabled="!failed && !imageRatio"
      :aria-label="failed ? '重试读取卷头' : '放大查看正面卷头'" :aria-haspopup="failed ? undefined : 'dialog'"
      :title="failed ? '重试读取卷头' : '放大查看正面卷头'" @click="showCrop">
      <span v-if="failed">卷头读取失败，点击重试</span>
      <template v-else>
        <span v-if="!imageRatio">正在读取卷头…</span>
        <span v-show="imageRatio" class="strip-image" :style="crop">
          <img :key="retry" :src="front" alt="" draggable="false" decoding="async" @load="loaded" @error="failed = true">
        </span>
        <ZoomIn v-if="imageRatio" :size="17" aria-hidden="true" />
      </template>
    </button>
    <div v-if="row.item.assignment_paper_id != null" class="paper-actions"><slot /></div>
    <div v-else-if="row.item.assignment_locked" class="locked">
      <span><LockKeyhole :size="14" aria-hidden="true" />{{ row.item.unclaimed ? '已解除关联，批改结果保留待认领' : '已有批改结果' }}</span>
      <RouterLink :to="{ path: '/results', query: { session: String(sessionId), tab: 'details' } }">
        到成绩中心调整归属 <ArrowUpRight :size="15" aria-hidden="true" />
      </RouterLink>
    </div>
    <AppDialog :open="open" width="wide" title="原卷正面 · 卷头" @update:open="open = $event">
      <div class="enlarged" :style="frameStyle">
        <img :src="front" alt="原卷正面卷头" draggable="false">
      </div>
      <div class="facts enlarged-info">
        <strong>{{ name }}</strong><StatusBadge :label="status" :tone="tone" />
        <span v-if="student?.student_code">学号 <b>{{ student.student_code }}</b></span>
        <span v-if="student">所在班级 <b>{{ formatClassName(student.class_name) }}</b></span>
        <span v-if="detectedClass" :class="{ mismatch: differentClass }">卷面班级 <b>{{ detectedClass }}</b></span>
      </div>
    </AppDialog>
  </header>
</template>

<style scoped>
.paper-heading {
  display: flex; align-items: center; gap: var(--space-2) var(--space-5); flex-wrap: wrap;
  padding: var(--space-2) var(--space-4); background: var(--color-bg-surface);
}
.identity { min-width: 0; }
h3, .facts, .locked span, .locked a, .paper-actions {
  display: flex; align-items: center; gap: var(--space-2); flex-wrap: wrap;
}
h3 { margin: 0; font-size: var(--font-size-h3); line-height: var(--line-height-tight); }
.facts, .locked, .strip { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.facts { margin-top: var(--space-1); gap: var(--space-1) var(--space-3); }
.facts b, .facts strong { color: var(--color-text-primary); font-weight: var(--font-weight-medium); }
.facts .mismatch, .facts .mismatch b { color: var(--color-warning); font-weight: var(--font-weight-semibold); }
.locked, .paper-actions { margin-inline-start: auto; }
.locked { display: grid; justify-items: end; gap: var(--space-1); }
.locked span, .locked a { gap: var(--space-1); }
.locked a { color: var(--color-accent); }
.locked a:hover { text-decoration: underline; }
.strip {
  height: 54px; flex: 1 1 16rem; max-width: 34rem; min-width: 0; display: flex; position: relative;
  align-items: center; justify-content: center; padding: 0;
  border: 1px solid var(--color-border-default); border-radius: var(--radius-control);
  background: var(--color-bg-app); cursor: zoom-in; overflow: hidden;
}
.strip:not(:disabled):hover { color: var(--color-accent); border-color: var(--color-accent); }
.strip:disabled { cursor: wait; }
.strip:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 2px; }
.strip svg {
  position: absolute; top: var(--space-1); right: var(--space-1); padding: 3px;
  box-sizing: content-box; border-radius: var(--radius-control); background: var(--color-bg-surface);
}
.strip-image { position: absolute; inset: 0; width: 100%; height: 100%; }
.strip-image img, .enlarged img {
  position: absolute; width: var(--paper-width); max-width: none; left: var(--paper-left);
}
.strip-image img { top: 50%; translate: 0 var(--name-offset-y); height: auto; }
.enlarged { position: relative; overflow: hidden; width: min(100%, calc(52vh * var(--ratio))); margin: auto; }
.enlarged img { top: var(--paper-top); height: var(--paper-height); }
.enlarged-info { margin-top: var(--space-4); font-size: var(--font-size-dense); }
@container (max-width: 760px) {
  .paper-heading { padding-inline: var(--space-3); gap: var(--space-2); }
  .strip { order: 3; flex-basis: 100%; max-width: none; }
}
</style>
