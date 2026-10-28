<script setup lang="ts">
import { computed, ref } from 'vue'
import type { TrendCitation, TrendOccurrence, TrendStatistics } from '../../api/entrance-trends'

const props = defineProps<{ statistics: Pick<TrendStatistics, 'papers' | 'occurrences'> }>()
const emit = defineEmits<{ evidence: [citation: TrendCitation] }>()
const hidden = ref(new Set<number>())
const hovered = ref<{ year: number | null; row: TrendOccurrence } | null>(null)
const colors = ['var(--color-accent)', 'var(--color-warning)', 'var(--color-info)']
const papers = computed(() => [...props.statistics.papers].sort((a, b) => (a.year ?? 0) - (b.year ?? 0)))
const positions = computed(() => [...new Set(props.statistics.occurrences.map(r => `${r.form}:${r.position}`))])
const x = (index: number) => 44 + index * (876 / Math.max(positions.value.length - 1, 1))
const y = (value: number) => 240 - (value - 1) * (210 / 9)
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
      <div><span class="trend-eyebrow">系统统计</span><h3 id="trend-difficulty-title">难度落在什么位置</h3></div>
      <p>点击年份切换曲线，点击题目圆点查看原题。</p>
    </header>
    <div class="trend-difficulty__legend" aria-label="年份与平均公式难度">
      <button v-for="s in series" :key="s.paper.id" type="button" :aria-pressed="!hidden.has(s.paper.id)"
        :style="{ '--series-color': s.color }" @click="toggle(s.paper.id)">
        <span class="trend-difficulty__dot" aria-hidden="true" />
        <span>{{ s.paper.year }} <small>平均</small> <strong>{{ s.mean }}</strong></span>
        <small>{{ s.valid.length }}/{{ s.rows.length }} 题有难度</small>
      </button>
    </div>
    <div class="trend-difficulty__plot">
      <svg viewBox="0 0 960 278" role="group" aria-label="各年按题位排列的公式难度，范围 1 至 10">
        <g v-for="value in [1, 4, 7, 10]" :key="value" aria-hidden="true">
          <line x1="44" :y1="y(value)" x2="920" :y2="y(value)" stroke="var(--color-border-default)" stroke-dasharray="3 4" />
          <text x="26" :y="y(value) + 4" text-anchor="end">{{ value }}</text>
        </g>
        <g v-for="s in series" :key="s.paper.id" :visibility="hidden.has(s.paper.id) ? 'hidden' : 'visible'">
          <path :d="s.path" fill="none" :stroke="s.color" stroke-width="2.5" />
          <circle v-for="row in s.valid" :key="`${row.position}:${row.question_id}`"
            :cx="x(positions.indexOf(`${row.form}:${row.position}`))" :cy="y(row.difficulty)" r="5"
            :fill="s.color" stroke="var(--color-bg-surface)" stroke-width="2" role="button" tabindex="0"
            :aria-label="`${s.paper.year} 年第 ${row.number} 题，公式难度 ${row.difficulty}，查看原题`"
            @mouseenter="hovered = { year: s.paper.year, row }" @focus="hovered = { year: s.paper.year, row }"
            @mouseleave="hovered = null" @blur="hovered = null" @click="inspect(row)"
            @keydown.enter="inspect(row)" @keydown.space.prevent="inspect(row)" />
        </g>
        <text v-for="(position, i) in positions" :key="position" :x="x(i)" y="267" text-anchor="middle" aria-hidden="true">
          {{ statistics.occurrences.find(r => `${r.form}:${r.position}` === position)?.number }}
        </text>
      </svg>
    </div>
    <p class="trend-difficulty__hover" aria-live="polite">{{ hovered ? `${hovered.year} 年 · 第 ${hovered.row.number} 题 · 公式难度 ${hovered.row.difficulty}` : '横轴按作答形式与题序排列；缺失难度不连线、不计入平均值。' }}</p>
    <p class="trend-note">整题难度取最难小问的公式估计值，年度平均值按有难度的题目等权计算。它不代表学生得分率，也不能单独证明整卷变难或变易。</p>
    <details class="trend-difficulty__table"><summary>查看逐题数值</summary>
      <div class="trend-table-scroll"><table><thead><tr><th>题位</th><th v-for="s in series" :key="s.paper.id">{{ s.paper.year }}</th></tr></thead>
        <tbody><tr v-for="position in positions" :key="position"><th>{{ position.split(':').slice(1).join(':') }}</th>
          <td v-for="s in series" :key="s.paper.id">{{ s.rows.find(r => `${r.form}:${r.position}` === position)?.difficulty ?? '待补充' }}</td>
        </tr></tbody>
      </table></div>
    </details>
  </section>
</template>

<style scoped>
.trend-difficulty__legend { display: flex; flex-wrap: wrap; gap: 12px; margin: 20px 0 4px; }
.trend-difficulty__legend button { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; padding: 10px 14px; border: 1px solid var(--color-border-default); border-radius: 8px; cursor: pointer; background: var(--color-bg-surface); color: var(--color-text-primary); }
.trend-difficulty__legend button[aria-pressed='false'] { opacity: .5; }
.trend-difficulty__legend strong { font-size: 20px; font-variant-numeric: tabular-nums; }
.trend-difficulty__legend small { color: var(--color-text-secondary); font-size: 13px; }
.trend-difficulty__dot { width: 9px; height: 9px; border-radius: 50%; background: var(--series-color); }
.trend-difficulty__plot { overflow-x: auto; margin-top: 16px; }
svg { display: block; width: 100%; min-width: 560px; max-height: 330px; }
svg text { fill: var(--color-text-secondary); font-size: 13px; }
svg circle { cursor: pointer; }
svg circle:hover, svg circle:focus-visible { r: 7; stroke: var(--color-text-primary); outline: none; }
.trend-difficulty__hover { min-height: 22px; margin: 8px 0; color: var(--color-text-secondary); font-size: 13px; }
.trend-difficulty__table { margin-top: 12px; }
summary { cursor: pointer; color: var(--color-accent); font-size: 14px; }
</style>
