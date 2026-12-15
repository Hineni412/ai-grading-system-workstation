<script setup lang="ts">
import { computed, ref, shallowRef, watch } from 'vue'
import { ChevronLeft, ChevronRight } from '@lucide/vue'
import { cropUrlWithoutOutline, fetchReviewItems, resolveReviewItem, type ResolvedReviewItem } from '../../api/review'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { reviewStatus } from '../review/review-status'
import { filterSpotCheck, isSpotCheckScope, spotCheckLabel, type SpotCheckScope } from '../review/spot-check'
import ScanPaperImage from './ScanPaperImage.vue'

const props = defineProps<{
  sessionId: number
  questionId: string
  maxScore: number
  reason?: string
  scope: 'all' | 'teacher_pending' | SpotCheckScope
}>()
defineEmits<{ open: [] }>()

const items = shallowRef<ResolvedReviewItem[]>([])
const state = ref<'loading' | 'ready' | 'error'>('loading')
const reload = ref(0)
const offset = ref(0)
const scopeLabel = computed(() => isSpotCheckScope(props.scope)
  ? spotCheckLabel(props.scope) : props.scope === 'teacher_pending' ? '待处理' : '全部答卷')
const pair = computed(() => items.value.slice(offset.value, offset.value + 2))

// 预览独立读取，不改动复核工作台的队列、选中项或评分草稿。
watch(() => [props.sessionId, props.questionId, props.scope, reload.value] as const,
  async ([sessionId, questionId, scope], _, onCleanup) => {
    const controller = new AbortController()
    onCleanup(() => controller.abort())
    state.value = 'loading'
    offset.value = 0
    items.value = []
    try {
      const rows = await fetchReviewItems(sessionId, questionId, {
        scope: isSpotCheckScope(scope) ? 'all' : scope, signal: controller.signal,
      })
      if (controller.signal.aborted) return
      const resolved = rows.map(resolveReviewItem)
      items.value = isSpotCheckScope(scope) ? filterSpotCheck(resolved, questionId, scope) : resolved
      state.value = 'ready'
    } catch {
      if (!controller.signal.aborted) state.value = 'error'
    }
  }, { immediate: true })
</script>

<template>
  <section class="scan-comparison" aria-label="同题答卷对照">
    <header class="review-rates__head">
      <h2>{{ questionId }}</h2>
      <small>{{ scopeLabel }}</small>
      <AppButton size="small" variant="primary" @click="$emit('open')">进入复核工作台</AppButton>
    </header>
    <StatePanel v-if="state === 'loading'" compact kind="loading" title="正在读取答卷…" />
    <StatePanel v-else-if="state === 'error'" compact kind="error" title="答卷暂时无法读取"
      retry-label="重新读取" @retry="reload++" />
    <StatePanel v-else-if="!items.length" compact kind="empty" title="当前范围没有可对照的答卷" />
    <template v-else>
      <div class="scan-comparison__pager">
        <span class="scan-comparison__context">满分 {{ maxScore }} 分 · 只读对照</span>
        <span aria-live="polite">第 {{ offset + 1 }}{{ pair.length > 1 ? '–' + (offset + pair.length) : '' }} 份，共 {{ items.length }} 份</span>
        <AppIconButton label="上一组答卷" size="small" :disabled="!offset" @click="offset -= 2">
          <ChevronLeft :size="16" aria-hidden="true" />
        </AppIconButton>
        <AppIconButton label="下一组答卷" size="small" :disabled="offset + 2 >= items.length" @click="offset += 2">
          <ChevronRight :size="16" aria-hidden="true" />
        </AppIconButton>
      </div>
      <div v-if="reason" class="scan-comparison__reason">{{ reason }}</div>
      <div class="scan-comparison__papers">
        <article v-for="item in pair" :key="item.review_item_id">
          <header>
            <strong>{{ item.student_name }} {{ item.student_code }}</strong>
            <span>{{ reviewStatus[item.score_status].label }}<template v-if="item.score_awarded !== null"> · {{ item.score_awarded }}/{{ item.max_score }} 分</template></span>
          </header>
          <ScanPaperImage v-if="item.media.crop_url" :key="item.media.crop_url"
            :src="cropUrlWithoutOutline(item.media.crop_url)!" :alt="item.student_name + ' ' + questionId + ' 答题区'" />
          <p v-else>原卷图片不可用</p>
        </article>
      </div>
    </template>
  </section>
</template>

<style scoped>
.scan-comparison { min-width: 0; }
.scan-comparison .review-rates__head small { margin-inline-end: auto; }
.scan-comparison__pager, .scan-comparison__papers header {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
  font-size: var(--font-size-dense);
  color: var(--color-text-secondary);
}
.scan-comparison__pager { justify-content: end; margin-bottom: var(--space-2); }
.scan-comparison__context { margin-inline-end: auto; }
.scan-comparison__reason {
  margin-bottom: var(--space-3);
  padding: var(--space-3);
  border-radius: var(--radius-control);
  background: var(--color-accent-subtle);
  color: var(--color-accent);
  font-size: var(--font-size-dense);
}
.scan-comparison__papers { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: var(--space-3); }
.scan-comparison__papers article { overflow-wrap: anywhere; border: var(--border-width) solid var(--border); border-radius: var(--radius-control); overflow: hidden; }
.scan-comparison__papers article:only-child { grid-column: 1 / -1; }
.scan-comparison__papers header { justify-content: space-between; padding: var(--space-2); background: var(--color-bg-subtle); }
.scan-comparison__papers strong { color: var(--color-text-primary); }
.scan-comparison__papers :deep(img) { width: 100%; display: block; }
.scan-comparison__papers p { text-align: center; color: var(--color-text-secondary); }
</style>
