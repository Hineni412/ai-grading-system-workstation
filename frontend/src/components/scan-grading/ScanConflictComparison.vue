<script setup lang="ts">
import { computed, shallowRef, watch } from 'vue'
import { fetchRegionWorkspace } from '../../api/template-regions'
import AppButton from '../design-system/AppButton.vue'
import ScanPaperImage from './ScanPaperImage.vue'
import type { ConflictTarget, ScanPreflightController } from './useScanPreflight'

const props = defineProps<{
  sessionId: number
  conflict: NonNullable<ScanPreflightController['selectedConflict']['value']>
  disabled: boolean
}>()
defineEmits<{ jump: [key: string]; keep: [target: ConflictTarget]; view: [target: ConflictTarget] }>()

// 使用正式样卷坐标，只裁显示范围，不生成或保存新的答卷图片。
const frame = shallowRef<Record<string, string> | null>(null)
watch(() => props.sessionId, async (sessionId, _, onCleanup) => {
  frame.value = null
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  try {
    const workspace = await fetchRegionWorkspace(sessionId, controller.signal)
    if (controller.signal.aborted || workspace.session_id !== sessionId || !workspace.template.is_confirmed) return
    const name = workspace.formal_regions.find(region => region.page === 'front'
      && ['__student_name__', 'student_name', 'name', '姓名', '姓名区域'].includes(region.mapped_question_id ?? ''))
    if (!name || name.w <= 0 || name.h <= 0) return
    const page = workspace.template.pages.front
    const x = Math.max(0, name.x - name.w * 0.15)
    const y = Math.max(0, name.y - name.h * 0.25)
    const width = Math.min(page.width, name.x + name.w * 1.15) - x
    const height = Math.min(page.height, name.y + name.h * 1.25) - y
    if (width <= 0 || height <= 0) return
    frame.value = {
      aspectRatio: String(width / height),
      width: Math.round(140 * width / height) + 'px',
      '--paper-width': (page.width / width) * 100 + '%',
      '--paper-height': (page.height / height) * 100 + '%',
      '--paper-left': -(x / width) * 100 + '%',
      '--paper-top': -(y / height) * 100 + '%',
    }
  } catch { /* 旧场次或样卷不可读时直接展示正面卷首。 */ }
}, { immediate: true })

const papers = computed(() => props.conflict.card.targets.map(target => ({
  target,
  key: target.targetType + ':' + target.targetId,
  src: String(target.item?.front_media_url || ''),
  evidence: [target.item?.detected_name, target.item?.detected_class_name].filter(Boolean).join(' · '),
  locked: !target.item || target.item.assignment_locked || target.item.assignment_paper_id != null || target.item.discarded,
})))
</script>

<template>
  <section class="scan-conflict" aria-label="冲突答卷对照">
    <div class="scan-conflict__heading">
      <strong>{{ papers.length }} 份答卷指向同一名学生</strong>
      <span>{{ frame ? '对照姓名区' : '对照卷首' }} · 请核对姓名和学号</span>
    </div>
    <div class="scan-conflict__papers">
      <article v-for="paper in papers" :key="paper.key" :class="{ 'is-current': paper.target === conflict.target }">
        <header>
          <button type="button" class="text-button app-text-action" @click="$emit('jump', paper.key)">
            {{ paper.target.label }}
          </button>
          <AppButton variant="ghost" size="small" :disabled="!paper.src" @click="$emit('view', paper.target)">看原卷</AppButton>
        </header>
        <div v-if="paper.src" class="scan-conflict__crop" :class="{ 'has-frame': frame }"
          :style="frame ?? undefined">
          <ScanPaperImage :key="paper.src" :src="paper.src" :alt="paper.target.label + ' 正面'" />
        </div>
        <p v-else>原卷图片不可用</p>
        <footer>
          <span>{{ paper.evidence ? '识别为 ' + paper.evidence : '未识别到姓名或班级' }} · {{ paper.target.owner }}</span>
          <AppButton v-if="conflict.card.persisted" size="small" variant="secondary"
            :disabled="disabled || papers.some(other => other !== paper && other.locked)"
            @click="$emit('keep', paper.target)">保留这份</AppButton>
          <AppButton v-else size="small" variant="secondary" @click="$emit('jump', paper.key)">核对归属</AppButton>
        </footer>
      </article>
    </div>
    <small>{{ conflict.card.persisted ? '保留一份后，其他卷转为待处理，原卷不会删除。' : '匹配选择尚未保存，请逐份核对归属。' }}</small>
  </section>
</template>

<style scoped>
.scan-conflict { display: grid; gap: var(--space-2); min-width: 0; }
.scan-conflict__heading, .scan-conflict header, .scan-conflict footer {
  display: flex; align-items: center; justify-content: space-between; gap: var(--space-2);
  color: var(--color-text-secondary); font-size: var(--font-size-dense);
}
.scan-conflict__heading strong { color: var(--color-text-primary); }
.scan-conflict__papers { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-3); }
.scan-conflict article { padding: var(--space-3); border: var(--border-width) solid var(--border); border-radius: var(--radius-control); }
.scan-conflict .is-current { border-color: var(--color-accent); background: var(--color-accent-subtle); }
.scan-conflict .text-button { text-align: start; white-space: normal; overflow-wrap: anywhere; }
.scan-conflict .app-button { flex-shrink: 0; }
.scan-conflict__crop { position: relative; margin: var(--space-2) auto; overflow: hidden; background: var(--color-bg-subtle); }
.scan-conflict__crop:not(.has-frame) { max-height: 175px; overflow-y: auto; }
.scan-conflict__crop :deep(img) { display: block; width: 100%; max-width: none; }
.scan-conflict__crop.has-frame { max-width: 100%; }
.scan-conflict__crop.has-frame :deep(img) {
  position: absolute; width: var(--paper-width); height: var(--paper-height);
  left: var(--paper-left); top: var(--paper-top);
}
.scan-conflict small { color: var(--color-text-secondary); }
</style>
