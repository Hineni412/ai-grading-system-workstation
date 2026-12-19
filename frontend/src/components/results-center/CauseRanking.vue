<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { ArrowDown, ChevronLeft, ChevronRight, ChevronsUpDown, Search, X } from '@lucide/vue'
import type { CauseOverviewCategory, CauseTheme } from '../../api/cause-overview'
import { vSelectInput } from '../../lib/utils'
import AppButton from '../design-system/AppButton.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import CauseDistribution from './CauseDistribution.vue'
import { splitCategories } from './mechanisms'

const props = defineProps<{ categories: CauseOverviewCategory[]; mechanism?: string }>()
const emit = defineEmits<{
  inspect: [theme: CauseTheme, questionId?: string]
  state: [theme: CauseTheme, event: MouseEvent]
  select: [theme: string]
  question: [id: string]
}>()
const groups = computed(() => splitCategories(props.categories))
const pageSize = 17
const category = ref('')
const search = ref('')
const searching = ref(false)
const input = ref<HTMLInputElement>()
const searchButton = ref<InstanceType<typeof AppIconButton>>()
const fields = {
  student_count: { label: '涉及人数', short: '涉及' },
  within_count: { label: '本场跨题', short: '跨题' },
  repeat_count: { label: '反复出错', short: '反复' },
}
const order = ref<keyof typeof fields>('student_count')
const page = ref(0)
const key = ref('')
const distribution = ref<HTMLElement>()

const options = computed(() => [
  { value: '', label: '全部类别' },
  ...groups.value.ranked.map(c => ({ value: c.category, label: `${c.category} · ${c.student_count} 人` })),
])
const rows = computed(() => {
  const term = search.value.trim().toLowerCase()
  return groups.value.ranked
    .filter(c => !category.value || c.category === category.value)
    .flatMap(c => c.themes)
    .filter(t => !term || t.theme.toLowerCase().includes(term)
      || t.manifestations.some(m => m.reason.toLowerCase().includes(term)))
    .sort((a, b) => b[order.value] - a[order.value] || b.student_count - a.student_count)
})
const pages = computed(() => Math.ceil(rows.value.length / pageSize))
const start = computed(() => page.value * pageSize)
const visible = computed(() => rows.value.slice(start.value, start.value + pageSize))
const current = computed(() => visible.value.find(t => t.key === key.value) ?? visible.value[0])
const max = computed(() => Math.max(1, ...rows.value.map(t => t.student_count)))

watch([category, search, order], () => {
  page.value = 0
  key.value = ''
}, { flush: 'sync' })
watch(pages, count => { page.value = Math.max(0, Math.min(page.value, count - 1)) })
watch(() => props.categories, categories => {
  if (!categories.some(c => c.category === category.value)) category.value = ''
})

function reset() {
  category.value = ''
  search.value = ''
  order.value = 'student_count'
}

async function toggleSearch() {
  searching.value = !searching.value
  if (!searching.value) search.value = ''
  await nextTick()
  if (searching.value) input.value?.focus()
  else searchButton.value?.focus()
}

function select(theme: CauseTheme) {
  key.value = theme.key
  emit('select', theme.theme)
  const area = distribution.value
  if (area && area.getBoundingClientRect().top > window.innerHeight * 0.55) {
    area.scrollIntoView({ block: 'nearest' })
  }
}

function reveal(theme: CauseTheme) {
  reset()
  const index = rows.value.findIndex(t => t.key === theme.key)
  if (index < 0) return
  page.value = Math.floor(index / pageSize)
  key.value = theme.key
}
defineExpose({ reveal })
watch([() => props.mechanism, groups], ([name]) => {
  const theme = groups.value.ranked.flatMap(c => c.themes).find(t => t.key === name || t.theme === name)
  if (!theme) return
  if (key.value !== theme.key || !visible.value.includes(theme)) reveal(theme)
  void nextTick(() => distribution.value?.parentElement?.querySelector('.entry[aria-pressed=true]')
    ?.scrollIntoView?.({ block: 'nearest' }))
}, { immediate: true })
</script>

<template>
  <div class="chart-layout">
    <section class="ranking" aria-label="错因排行">
      <header>
        <h2>失误机制排行</h2>
        <div class="tools">
          <AppSelect v-select-input class="category" :value="category" :options="options"
            aria-label="筛选错因类别" @change="v => { if (typeof v === 'string') category = v }" />
          <template v-if="searching">
            <input ref="input" v-model="search" class="app-input" type="search" aria-label="搜索机制或步骤"
              placeholder="搜索机制或步骤" @keydown.esc.stop="toggleSearch">
            <AppIconButton label="关闭搜索" :icon="X" @click="toggleSearch" />
          </template>
          <AppIconButton v-else ref="searchButton" label="搜索机制或步骤" variant="secondary" :icon="Search" @click="toggleSearch" />
        </div>
      </header>

      <div class="grid-row headings app-choice-heading">
        <span class="label">失误机制</span>
        <span class="legend">
          <span><i />只错一次</span>
          <span><i class="repeat" />反复出错</span>
        </span>
        <button v-for="({ label, short }, field) in fields" :key="field" type="button"
          :aria-pressed="order === field" :aria-label="'按' + label + '排序'"
          @click="order = field">
          {{ short }}
          <component :is="order === field ? ArrowDown : ChevronsUpDown" :size="14" aria-hidden="true" />
        </button>
      </div>
      <div v-if="visible.length" class="rows">
        <button v-for="(t, i) in visible" :key="t.key" class="grid-row entry app-choice-mark" type="button"
          :aria-pressed="t === current" :aria-label="`${t.theme}，涉及 ${t.student_count} 人，反复 ${t.repeat_count} 人`"
          @click="select(t)">
          <span class="index">{{ String(start + i + 1).padStart(2, '0') }}</span>
          <span class="name">{{ t.theme }}<small>跨题 {{ t.within_count }} 人 · 跨考 {{ t.earlier_count }} 人</small></span>
          <span aria-hidden="true" class="bar" :style="{ width: t.student_count * 100 / max + '%' }">
            <i :style="{ width: (t.student_count - t.repeat_count) * 100 / (t.student_count || 1) + '%' }" />
          </span>
          <b>{{ t.student_count }}</b>
          <b>{{ t.within_count }}</b>
          <b :class="t.repeat_count ? 'repeated' : 'none'">{{ t.repeat_count || '—' }}</b>
          <ChevronRight :size="16" aria-hidden="true" />
        </button>
      </div>
      <div v-else class="empty" role="status">
        {{ order === 'repeat_count' ? '当前范围没有符合条件的反复错因' : '没有符合条件的错因' }}
        <AppButton size="small" @click="reset">清除筛选</AppButton>
      </div>
      <footer v-if="rows.length">
        <span aria-live="polite">{{ start + 1 }} – {{ start + visible.length }}　共 {{ rows.length }} 项</span>
        <template v-if="pages > 1">
          <AppIconButton variant="secondary" size="small" label="上一页" :icon="ChevronLeft" :disabled="page === 0" @click="page--" />
          {{ page + 1 }} / {{ pages }}
          <AppIconButton variant="secondary" size="small" label="下一页" :icon="ChevronRight" :disabled="page + 1 >= pages" @click="page++" />
        </template>
      </footer>
      <details v-if="groups.states.length" class="answer-states">
        <summary>作答状态（不计入明确错因排行）</summary>
        <button v-for="t in groups.states" :key="t.key" @click="emit('state', t, $event)">
          {{ t.theme }} · {{ t.student_count }} 人 <ChevronRight :size="14" />
        </button>
      </details>
    </section>
    <div v-if="current" ref="distribution" class="selected">
      <CauseDistribution :theme="current" @inspect="qid => current && emit('inspect', current, qid)"
        @question="emit('question', $event)" />
    </div>
  </div>
</template>

<style scoped>
.chart-layout {
  --once-color: color-mix(in srgb, var(--color-chart-medium) 91%, var(--color-bg-surface));
  --repeat-color: var(--color-warning-mark);
  display: grid;
  grid-template-columns: minmax(0, 1.6fr) minmax(350px, 1fr);
  gap: var(--space-5);
  font-variant-numeric: tabular-nums;
}
.ranking, .selected {
  min-width: 0;
  padding: var(--space-5);
  border: 1px solid var(--color-border-default);
  border-radius: var(--radius-overlay);
  background: var(--color-bg-surface);
}
.selected { display: grid; scroll-margin-top: var(--page-header-height); }
.ranking {
  display: flex;
  flex-direction: column;
  gap: var(--space-3);
  padding-bottom: var(--space-3);
  min-height: clamp(510px, calc(100dvh - 198px), 720px);
}
.ranking:only-child { grid-column: 1 / -1; min-height: 280px; }
header, .tools, .legend, .legend span, footer, .empty { display: flex; align-items: center; gap: var(--space-2); }
header, .tools, .legend { flex-wrap: wrap; }
h2 { margin: 0 auto 0 0; color: var(--color-text-primary); font-size: var(--font-size-h2); font-weight: var(--font-weight-semibold); }
.tools .category { width: 178px; }
.tools input { width: 155px; }
.grid-row {
  display: grid;
  grid-template-columns: 24px minmax(125px, 30%) minmax(0, 1fr) repeat(3, 48px) 16px;
  gap: var(--space-2);
  align-items: center;
}
.headings, footer { font-size: var(--font-size-caption); color: var(--color-text-muted); }
.headings { padding-inline-end: 10px; }
.label { grid-column: 2; }
.legend { gap: var(--space-1) var(--space-3); }
.legend i { width: 9px; height: 9px; background: var(--once-color); border-radius: 2px; }
.legend .repeat, .bar { background: var(--repeat-color); }
button { cursor: pointer; background: transparent; border: 0; padding: 0; color: inherit; font: inherit; text-align: left; border-radius: var(--radius-control); }
button:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 2px; }
.headings button { display: flex; align-items: center; justify-content: end; gap: 2px; min-height: 32px; }
.headings button:hover, .headings button[aria-pressed=true] { color: var(--color-accent); font-weight: var(--font-weight-semibold); }
.rows { flex: 1; display: flex; flex-direction: column; gap: var(--space-1); }
.entry {
  margin: 0;
  padding: var(--space-1) 10px;
  flex: 1;
  min-height: 43px;
  max-height: none;
  color: var(--color-text-primary);
  font-size: var(--font-size-body);
}
.entry:hover { background: var(--color-bg-app); }
.entry[aria-pressed=true] { background: var(--color-bg-selected); color: var(--color-accent-active); }
.entry[aria-pressed=true] .name { font-weight: var(--font-weight-semibold); }
.name { overflow-wrap: anywhere; }
.index, .entry svg { color: var(--color-text-muted); font-size: var(--font-size-caption); }
.bar { display: block; height: clamp(13px, 1.9vh, 18px); border-radius: 4px; overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--once-color); }
.entry b { text-align: right; padding-right: var(--space-2); font-weight: var(--font-weight-semibold); font-size: var(--font-size-h3); }
.entry .repeated { color: var(--color-warning); }
.entry .none { color: var(--color-text-muted); font-weight: var(--font-weight-regular); }
footer { border-top: 1px solid var(--color-border-subtle); padding-top: var(--space-3); }
footer span { margin-right: auto; }
.empty { flex: 1; flex-direction: column; justify-content: center; color: var(--color-text-muted); }
@container cause (max-width: 935px) {
  .chart-layout { grid-template-columns: minmax(0, 1fr); }
  .ranking { min-height: auto; }
  .selected { min-height: 450px; }
}
@container cause (max-width: 560px) {
  .grid-row { grid-template-columns: 24px 1fr repeat(3, 44px) 14px; }
  .label { display: none; }
  .legend { grid-column: 1 / 3; }
  .bar { grid-row: 2; grid-column: 2; height: 7px; }
  .entry { max-height: none; }
}
.name small { display: block; font-size: var(--font-size-dense); color: var(--color-text-secondary); font-weight: 400; }
.rows { max-height: 38rem; overflow: auto; }
.entry { flex-shrink: 0; min-height: 60px; }
.answer-states { padding-top: var(--space-2); border-top: 1px solid var(--color-border-subtle); }
.answer-states summary { cursor: pointer; color: var(--color-text-secondary); }
.answer-states button { display: block; padding: var(--space-2); color: var(--color-accent); }
</style>
