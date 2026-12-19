<script setup lang="ts">
import { computed, ref } from 'vue'
import type { TrendCitation, TrendOccurrence, TrendStatistics } from '../../api/entrance-trends'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'

const props = defineProps<{ statistics: Pick<TrendStatistics, 'papers' | 'occurrences'> }>()
const emit = defineEmits<{ evidence: [citation: TrendCitation] }>()
const hidden = ref(new Set<number>())
const hovered = ref<{ year: number | null; row: TrendOccurrence } | null>(null)
const tableOpen = ref(false)
const colors = ['var(--color-accent)', 'var(--color-warning-mark)', 'var(--color-info)']
const papers = computed(() => [...props.statistics.papers].sort((a, b) => (a.year ?? 0) - (b.year ?? 0)))
const positions = computed(() => [...new Set(props.statistics.occurrences.map(r => `${r.form}:${r.position}`))])
const x = (index: number) => 28 + index * (566 / Math.max(positions.value.length - 1, 1))
const y = (value: number) => 218 - (value - 1) * (190 / 9)
const series = computed(() => papers.value.map((paper, index) => {
  const rows = props.statistics.occurrences.filter(r => r.paper_id === paper.id)
  const valid = rows.filter((r): r is TrendOccurrence & { difficulty: number } => r.difficulty !== null)
  let connected = false
  const path = positions.value.map((key, i) => {
    const row = rows.find(r => `${r.form}:${r.position}` === key)
    if (row?.difficulty == null) { connected = false; return '' }
    const segment = `${connected ? 'L' : 'M'} ${x(i)} ${y(row.difficulty)}`
    connected = true
    return segment
  }).join(' ')
  return { paper, rows, valid, path, color: colors[index % colors.length],
    mean: valid.length ? (valid.reduce((sum, r) => sum + r.difficulty, 0) / valid.length).toFixed(1) : '待补充' }
}))
function toggle(id: number) {
  const next = new Set(hidden.value)
  if (next.has(id)) next.delete(id)
  else if (series.value.length - next.size > 1) next.add(id)
  hidden.value = next
}
function inspect(row: TrendOccurrence) {
  emit('evidence', { question_id: row.question_id, part_id: '', quote: '',
    explanation: `该题的公式难度为 ${row.difficulty ?? '待补充'}，取整题各小问的最高值。` })
}
</script>
<template>
  <section class="trend-difficulty" aria-labelledby="trend-difficulty-title">
    <header class="trend-section-heading">
      <div class="trend-difficulty__title">
        <h3 id="trend-difficulty-title">难度落在什么位置</h3>
        <AppHelpTooltip label="公式难度统计口径">
          <p>横轴按作答形式与题序排列。难度缺失处断开曲线。</p>
          <p>年度均值只纳入有难度记录的题目，每题等权。</p>
        </AppHelpTooltip>
      </div>
      <p>点年份切换曲线，点题目查看原题</p>
    </header>
    <div class="trend-difficulty__columns">
      <div class="trend-difficulty__curve">
        <svg viewBox="0 0 620 250" role="group" aria-label="各年按题位排列的公式难度，范围 1 至 10">
          <g v-for="value in [1, 4, 7, 10]" :key="value" aria-hidden="true"><line x1="28" :y1="y(value)" x2="594" :y2="y(value)" stroke="var(--color-border-default)" stroke-dasharray="3 4" /><text x="18" :y="y(value) + 4" text-anchor="end">{{ value }}</text></g>
          <g v-for="s in series" :key="s.paper.id" :visibility="hidden.has(s.paper.id) ? 'hidden' : 'visible'">
            <path :d="s.path" fill="none" :stroke="s.color" stroke-width="2" />
            <circle v-for="row in s.valid" :key="`${row.position}:${row.question_id}`" :cx="x(positions.indexOf(`${row.form}:${row.position}`))" :cy="y(row.difficulty)" r="5.5" :fill="s.color" stroke="var(--color-bg-surface)" stroke-width="1.2" role="button" tabindex="0"
              :aria-label="`${s.paper.year} 年第 ${row.number} 题，公式难度 ${row.difficulty}，查看原题`"
              @mouseenter="hovered = { year: s.paper.year, row }" @focus="hovered = { year: s.paper.year, row }" @mouseleave="hovered = null" @blur="hovered = null" @click="inspect(row)" @keydown.enter="inspect(row)" @keydown.space.prevent="inspect(row)" />
          </g>
          <text v-for="(position, i) in positions" :key="position" :x="x(i)" y="242" text-anchor="middle" aria-hidden="true">{{ statistics.occurrences.find(r => `${r.form}:${r.position}` === position)?.number }}</text>
        </svg>
        <p class="trend-note">整题取最难小问的公式估计值。判断整卷难易时，结合卷面结构和题目变化。</p>
        <p v-if="hovered" class="trend-difficulty__hover" aria-live="polite">{{ hovered.year }} 年 · 第 {{ hovered.row.number }} 题 · 公式难度 {{ hovered.row.difficulty }}</p>
      </div>
      <div class="trend-difficulty__values">
        <div class="trend-difficulty__legend" aria-label="年份与平均公式难度"><button v-for="s in series" :key="s.paper.id" type="button" :aria-pressed="!hidden.has(s.paper.id)" :style="{ '--series-color': s.color }" @click="toggle(s.paper.id)"><span class="trend-difficulty__dot" aria-hidden="true" /><span>{{ s.paper.year }} · 平均 <strong>{{ s.mean }}</strong></span><small>{{ s.valid.length }}/{{ s.rows.length }} 题</small></button></div>
      </div>
    </div>
    <div class="trend-difficulty__table">
      <AppButton variant="disclosure" size="small" :aria-expanded="tableOpen" aria-controls="trend-question-difficulty-table"
        @click="tableOpen = !tableOpen">{{ tableOpen ? '收起逐题难度' : '查看逐题难度' }}</AppButton>
      <Transition name="fx-disclosure">
        <div v-show="tableOpen" id="trend-question-difficulty-table" class="trend-table-scroll" role="region" aria-label="逐题难度表" tabindex="0">
          <table>
            <thead><tr><th scope="col">题位</th><th v-for="s in series" :key="s.paper.id" scope="col">{{ s.paper.year }}</th></tr></thead>
            <tbody><tr v-for="position in positions" :key="position">
              <th scope="row">{{ statistics.occurrences.find(r => `${r.form}:${r.position}` === position)?.number }}</th>
              <td v-for="s in series" :key="s.paper.id">{{ s.rows.find(r => `${r.form}:${r.position}` === position)?.difficulty ?? '待补充' }}</td>
            </tr></tbody>
          </table>
        </div>
      </Transition>
    </div>
  </section>
</template>

<style scoped>
.trend-difficulty__title { display: flex; align-items: center; gap: var(--space-1); }
.trend-difficulty__columns { display: grid; grid-template-columns: minmax(0, 1.55fr) minmax(220px, 1fr); gap: 28px; align-items: start; border-top: 1px solid var(--color-border-default); padding-top: 16px; }
.trend-difficulty__curve, .trend-difficulty__values { min-width: 0; }
.trend-difficulty__values { border-left: 1px solid var(--color-border-subtle); padding-left: 24px; }
svg { display: block; width: 100%; height: auto; aspect-ratio: 620 / 250; }
svg text { fill: var(--color-text-muted); font-size: 14px; }
svg circle { cursor: pointer; }
svg circle:hover, svg circle:focus-visible { r: 7; stroke: var(--color-text-primary); stroke-width: 2; outline: none; }
.trend-difficulty__legend { display: grid; }
.trend-difficulty__legend button { display: grid; grid-template-columns: 8px minmax(0, 1fr) auto; gap: 8px; align-items: baseline; padding: 11px 0; text-align: left; border: 0; border-bottom: 1px solid var(--color-border-subtle); background: transparent; color: var(--color-text-secondary); font-size: var(--font-size-caption); cursor: pointer; }
.trend-difficulty__legend button:first-child { padding-top: 0; }
.trend-difficulty__legend button[aria-pressed='false'] { opacity: .5; }
.trend-difficulty__legend strong { font-size: 19px; font-weight: 600; font-variant-numeric: tabular-nums; color: var(--color-text-primary); }
.trend-difficulty__legend small { color: var(--color-text-muted); font-size: var(--font-size-caption); }
.trend-difficulty__dot { width: 8px; height: 8px; align-self: center; border-radius: 50%; background: var(--series-color); }
.trend-difficulty__curve .trend-note { margin: 10px 0 0; font-size: var(--font-size-caption); }
.trend-difficulty__hover { margin: 8px 0 0; color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.trend-difficulty__table { margin-block-start: var(--space-3); }
.trend-difficulty__table .trend-table-scroll { max-height: 275px; margin-block-start: var(--space-2); overflow: auto; }
.trend-difficulty__table table { width: 100%; table-layout: fixed; font-size: var(--font-size-caption); }
.trend-difficulty__table th, .trend-difficulty__table td { padding: 7px 4px; text-align: center; }
@media (max-width: 1000px) { .trend-difficulty__columns { grid-template-columns: minmax(0, 1.2fr) minmax(180px, .8fr); gap: 20px; } .trend-difficulty__values { padding-left: 16px; } svg text { font-size: 20px; } }
@media (max-width: 560px) { .trend-difficulty__columns { grid-template-columns: minmax(0, 1fr); } .trend-difficulty__values { border-left: 0; padding-left: 0; } }
</style>
