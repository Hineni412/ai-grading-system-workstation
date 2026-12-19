<script setup lang="ts">
import { vContentChange, vSelectInput } from '../../lib/utils'
import { moveInList } from '../../features/training/list-navigation'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import { Option as TOption } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, ref, watch } from 'vue'
import type { TrainingPaperGroup, TrainingPaperSummary } from '../../api/training'
import { PAPER_STAGES, paperStepIndex } from '../../features/training/training-papers'
import { formatTime } from '../../lib/format'

const props = defineProps<{ items: TrainingPaperSummary[]; selectedId: string; olderTotal?: number; loadingMore?: boolean; moreError?: boolean; dismissing?: boolean }>()
const emit = defineEmits<{ select: [id: string, button?: HTMLButtonElement]; loadMoreOlder: [] }>()

const FILTERS = [
  { id: 'todo', label: '待我处理' }, { id: 'active', label: '进行中' },
  { id: 'done', label: '已完成' }, { id: 'all', label: '全部' },
] as const
type StatusFilter = (typeof FILTERS)[number]['id']
type KindFilter = 'all' | TrainingPaperSummary['kind']
const fState = ref<StatusFilter>(props.items.some(p => p.group === 'needs_you' || p.group === 'waiting') ? 'active' : 'all')
const kState = ref<KindFilter>('all')
const GROUP_ORDER: TrainingPaperGroup[] = ['needs_you', 'waiting', 'done', 'older']
const GROUP_TITLES: Record<TrainingPaperGroup, string> = {
  needs_you: '需要你处理', waiting: '等学生交卷', done: '已完成', older: '更早的训练卷',
}
const inScope = (g: TrainingPaperGroup) =>
  fState.value === 'all' ? true
  : fState.value === 'done' ? g === 'done' || g === 'older'
  : fState.value === 'active' ? g === 'needs_you' || g === 'waiting'
  : g === 'needs_you'
const visible = (p: TrainingPaperSummary) =>
  inScope(p.group) && (kState.value === 'all' || p.kind === kState.value)
const olderLoaded = computed(() => props.items.filter(p => p.group === 'older').length)
const olderMore = computed(() => Math.max(0, (props.olderTotal ?? 0) - olderLoaded.value))
const scroll = ref<HTMLElement | null>(null)
watch([() => props.selectedId, () => props.items], () => {
  const sel = props.items.find(p => p.draft_id === props.selectedId)
  if (sel && !visible(sel)) { fState.value = 'all'; kState.value = 'all' }
}, { immediate: true })
watch([() => props.selectedId, scroll], () => {
  const row = scroll.value?.querySelector<HTMLElement>('.is-selected')
  row?.closest('details')?.setAttribute('open', '')
  row?.scrollIntoView({ block: 'nearest' })
}, { flush: 'post' })
const groups = computed(() => GROUP_ORDER.map(g => ({
  key: g, title: GROUP_TITLES[g], items: props.items.filter(p => p.group === g && visible(p)),
})))

const visibleItems = computed(() => groups.value.flatMap(g => g.items))
function neighbor(id: string) {
  const index = visibleItems.value.findIndex(item => item.draft_id === id)
  return (visibleItems.value[index + 1] ?? visibleItems.value[index - 1])?.draft_id
}
defineExpose({ neighbor })
function reconcileSelection() {
  if (visibleItems.value.some(p => p.draft_id === props.selectedId)) return
  const firstId = visibleItems.value[0]?.draft_id ?? ''
  if (firstId !== props.selectedId) emit('select', firstId)
}
watch(() => props.items, () => { if (!props.selectedId) reconcileSelection() })
function resetFilters() {
  fState.value = 'all'
  kState.value = 'all'
  reconcileSelection()
}
function changeStatusFilter(value: StatusFilter) {
  fState.value = value
  reconcileSelection()
}
function changeKindFilter(value: KindFilter) {
  kState.value = value
  reconcileSelection()
}

const KIND_LABEL = { training: '训练卷', handout: '讲义' } as const
const dotStates = (p: TrainingPaperSummary) => {
  const idx = paperStepIndex(p.stage, p.kind)
  const total = p.kind === 'handout' ? 2 : 5
  return Array.from({ length: total }, (_, i) =>
    i < idx ? 'done' : i === idx ? (p.stage === 'done' || p.stage === 'exported' ? 'done' : 'in_progress') : 'todo')
}
const isDraft = (p: TrainingPaperSummary) => p.stage === 'draft' || p.stage === 'to_export'
const draftMinute = (p: TrainingPaperSummary) => formatTime(p.created_at).slice(0, 16)
const draftTimeKey = (p: TrainingPaperSummary) => `${draftMinute(p)} ${p.title}`
const draftTimeCounts = computed(() => {
  const counts = new Map<string, number>()
  for (const p of props.items.filter(isDraft)) {
    const key = draftTimeKey(p)
    counts.set(key, (counts.get(key) ?? 0) + 1)
  }
  return counts
})
function dateOf(p: TrainingPaperSummary) {
  const draft = isDraft(p)
  const stamp = draft ? draftMinute(p) : p.last_activity_at || p.created_at
  const date = stamp.slice(5, 10).replace('-', '月') + '日'
  if (!draft) return date
  const time = stamp.slice(11)
  const suffix = (draftTimeCounts.value.get(draftTimeKey(p)) ?? 0) > 1 ? ` · ${p.draft_id.slice(-6)}` : ''
  return `${date} ${time}${suffix}`.trim()
}
</script>

<template>
  <aside class="tpl" aria-label="训练卷列表">
    <div class="tpl__filters">
      <div class="app-segmented" role="group" aria-label="状态筛选">
        <button v-for="f in FILTERS" :key="f.id" type="button"
          :aria-pressed="fState === f.id" @click="changeStatusFilter(f.id)">{{ f.label }}</button>
      </div>
      <TSelect v-select-input :value="kState" class="app-select tpl__kind" aria-label="用途筛选"
        @change="changeKindFilter($event as KindFilter)">
        <TOption value="all" label="全部用途" />
        <TOption value="training" label="训练卷" />
        <TOption value="handout" label="讲义" />
      </TSelect>
    </div>
    <div ref="scroll" class="tpl__scroll" v-content-change="fState + ':' + kState" @keydown="moveInList($event, '.tpl__item')">
      <template v-for="g in groups" :key="g.key">
        <section v-if="g.key !== 'older' && g.items.length" class="tpl__group">
          <h3 class="tpl__groupTitle">{{ g.title }}（{{ g.items.length }}）</h3>
          <button v-for="p in g.items" :key="p.draft_id" type="button" class="tpl__item app-choice-mark"
            :class="{ 'is-selected': p.draft_id === selectedId }" :aria-pressed="p.draft_id === selectedId" @click="emit('select', p.draft_id, $event.currentTarget as HTMLButtonElement)">
            <span class="tpl__l1">
              <span class="tpl__tag" :class="{ 'tpl__tag--handout': p.kind === 'handout' }">{{ KIND_LABEL[p.kind] }}</span>
              <span class="tpl__who">{{ p.title }}</span>
              <span class="tpl__date">{{ dateOf(p) }}</span>
            </span>
            <span class="tpl__l2">
              <span class="tpl__dots" aria-hidden="true"><i v-for="(d, i) in dotStates(p)" :key="i" :class="`dot--${d}`"></i></span>
              <StatusBadge :tone="PAPER_STAGES[p.stage].tone" :label="PAPER_STAGES[p.stage].label" />
            </span>
          </button>
        </section>
        <details v-else-if="g.key === 'older' && g.items.length" class="tpl__older" :open="g.items.some(p => p.draft_id === selectedId)">
          <summary>{{ g.title }}（{{ g.items.length }}）</summary>
          <button v-for="p in g.items" :key="p.draft_id" type="button" class="tpl__item app-choice-mark"
            :class="{ 'is-selected': p.draft_id === selectedId }" :aria-pressed="p.draft_id === selectedId" @click="emit('select', p.draft_id, $event.currentTarget as HTMLButtonElement)">
            <span class="tpl__l1">
              <span class="tpl__tag" :class="{ 'tpl__tag--handout': p.kind === 'handout' }">{{ KIND_LABEL[p.kind] }}</span>
              <span class="tpl__who">{{ p.title }}</span>
              <span class="tpl__date">{{ dateOf(p) }}</span>
            </span>
            <span class="tpl__l2">
              <span class="tpl__dots" aria-hidden="true"><i v-for="(d, i) in dotStates(p)" :key="i" :class="`dot--${d}`"></i></span>
              <StatusBadge :tone="PAPER_STAGES[p.stage].tone" :label="PAPER_STAGES[p.stage].label" />
            </span>
          </button>
        </details>
      </template>
      <StatePanel v-if="!visibleItems.length" compact kind="empty" title="当前筛选没有匹配的训练卷或讲义">
        <template v-if="fState !== 'all' || kState !== 'all'" #actions>
          <AppButton size="small" variant="secondary" @click="resetFilters">清除筛选</AppButton>
        </template>
      </StatePanel>
      <template v-if="inScope('older') && olderMore > 0">
        <StatePanel v-if="moreError" compact kind="error" title="更早的训练卷读取失败" retry-label="重试" @retry="emit('loadMoreOlder')" />
        <AppButton v-else variant="ghost" block size="small" :loading="loadingMore" :disabled="dismissing"
          loading-label="正在读取…" @click="emit('loadMoreOlder')">加载更早的记录（剩 {{ olderMore }} 份）</AppButton>
      </template>
    </div>
  </aside>
</template>

<style scoped>
.tpl { width: 448px; flex: none; display: flex; flex-direction: column; border: 1px solid var(--color-border-default); border-radius: var(--radius-panel); background: var(--color-bg-surface); overflow: hidden; }
.tpl__filters { display: flex; align-items: center; gap: var(--space-2); padding: var(--space-3); border-bottom: 1px solid var(--color-border-subtle); }
.tpl__filters .app-segmented { flex: none; }
.tpl__kind { margin-left: auto; width: 116px; min-width: 110px; --app-control-height:var(--control-height-small); }
.tpl__scroll { overflow: auto; flex: 1; padding: 8px; }
.tpl__group { margin-bottom: 10px; }
.tpl__groupTitle { font-size: var(--font-size-caption); font-weight: 600; color: var(--color-text-muted); margin: 6px 4px; }
.tpl__older { margin-top: 4px; }
.tpl__older summary { font-size: var(--font-size-caption); color: var(--color-text-muted); cursor: pointer; padding: 4px; }
.tpl__item { display: block; width: 100%; padding: 8px 10px; border: 0; border-radius: var(--radius-panel); background: transparent; cursor: pointer; margin-bottom: 2px; text-align: start; }
.tpl__item:hover { background: var(--color-bg-subtle); }
.tpl__item.is-selected { background: var(--color-bg-selected); }
.tpl__item.is-selected .tpl__who { color: var(--color-accent-hover); }
.tpl__l1 { display: flex; align-items: center; gap: 8px; }
.tpl__tag { flex: none; font-size: var(--font-size-caption); padding: 1px 7px; border-radius: 5px; background: var(--color-accent-subtle); color: var(--color-accent); }
.tpl__tag--handout { background: var(--color-warning-subtle); color: var(--color-warning); }
.tpl__who { font-size: var(--font-size-dense); font-weight: var(--font-weight-semibold); color: var(--color-text-primary); overflow-wrap: anywhere; min-width: 0; }
.tpl__date { margin-left: auto; flex: none; font-size: var(--font-size-caption); color: var(--color-text-muted); }
.tpl__l2 { display: flex; align-items: center; gap: 8px; margin-top: 5px; }
.tpl__dots { display: inline-flex; gap: 4px; }
.tpl__dots i { width: 7px; height: 7px; border-radius: 50%; background: var(--color-border-strong); }
.tpl__dots i.dot--done { background: var(--color-success); }
.tpl__dots i.dot--in_progress { background: var(--color-accent); box-shadow: 0 0 0 2px var(--color-accent-subtle); }
</style>
