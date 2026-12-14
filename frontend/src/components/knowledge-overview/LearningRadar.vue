<script setup lang="ts">
import { computed } from 'vue'
import type { PortraitDimension } from '../../api/cause-overview'

const props = defineProps<{ dimensions: PortraitDimension[]; selected: number; start: number }>()
const emit = defineEmits<{ select: [index: number] }>()
function radius(score: number) { return (score - props.start) * 90 / (100 - props.start) }
function point(i: number, r: number) {
  const angle = i * Math.PI / 3
  return { x: 180 + r * Math.sin(angle), y: 123 - r * Math.cos(angle) }
}
const axes = computed(() => props.dimensions.map((d, i) => ({
  name: d.dimension,
  label: point(i, i % 3 ? 110 : 108),
  edge: point(i, 90),
  own: d.sufficient && d.score != null ? point(i, radius(d.score)) : null,
  peer: d.class_sufficient && d.class_score != null ? point(i, radius(d.class_score)) : null,
})))
const rings = [90, 67.5, 45, 22.5].map(r => Array.from({ length: 6 }, (_, i) => {
  const p = point(i, r)
  return `${p.x},${p.y}`
}).join(' '))
function segments(series: 'own' | 'peer') {
  const points = axes.value.map(a => a[series])
  return points.map((p, i) => {
    const next = points[(i + 1) % points.length]
    return p && next ? `M${p.x} ${p.y}L${next.x} ${next.y}` : ''
  }).join('')
}
</script>

<template>
  <figure>
    <svg viewBox="0 0 360 246" :aria-label="`数学学习达成率，刻度 ${start}% 至 100%`">
      <g class="grid-lines">
        <polygon v-for="ring in rings" :key="ring" :points="ring" />
        <line v-for="a in axes" :key="a.name" x1="180" y1="123" :x2="a.edge.x" :y2="a.edge.y" />
      </g>
      <path class="own" :d="segments('own')" />
      <path class="peer" :d="segments('peer')" />
      <text v-for="(tick, i) in [start, (100 + start) / 2, 100]" :key="tick" class="tick"
        x="173" :y="127 - i * 45" text-anchor="end">{{ tick }}%</text>
      <template v-for="a in axes" :key="a.name">
        <circle v-if="a.peer" :cx="a.peer.x" :cy="a.peer.y" r="2.5" class="baseline" />
      </template>
      <g v-for="(a, i) in axes" :key="a.name" role="button" tabindex="0" :aria-pressed="selected === i"
        :aria-label="a.name + (a.own ? dimensions[i]?.score + '%' : '暂未充分考查')"
        @click="emit('select', i)" @keydown.enter.prevent="emit('select', i)" @keydown.space.prevent="emit('select', i)">
        <circle :cx="(a.own ?? a.edge).x" :cy="(a.own ?? a.edge).y" :r="selected === i ? 5 : 4"
          :class="a.own ? 'marker' : 'missing'" />
        <circle :cx="(a.own ?? a.edge).x" :cy="(a.own ?? a.edge).y" r="14" fill="transparent" />
        <text :x="a.label.x" :y="a.label.y + 4" :text-anchor="i % 3 === 0 ? 'middle' : i < 3 ? 'start' : 'end'">
          {{ a.name }}
        </text>
      </g>
    </svg>
    <figcaption>达成率 · 刻度 {{ start }}%–100% <span>个人</span><span>本班</span></figcaption>
  </figure>
</template>

<style scoped>
figure { margin: 0; color: var(--color-text-secondary); --baseline: #8295b1; }
svg { display: block; max-width: 390px; width: 100%; margin: auto; }
.grid-lines, path { fill: none; stroke: var(--color-border-default); }
.peer { stroke: var(--baseline); stroke-width: 1.6; stroke-dasharray: 5 4; }
.own { stroke: var(--color-accent); stroke-width: 2.5; }
.baseline { fill: var(--baseline); }
.marker { fill: var(--color-accent); stroke: white; }
.missing { fill: white; stroke: var(--baseline); stroke-width: 2; stroke-dasharray: 2 2; }
g[role] { cursor: pointer; outline: none; }
g[role]:focus-visible text { text-decoration: underline; }
g[role]:focus-visible circle:first-child { stroke: var(--color-accent-active); stroke-width: 3; }
text { fill: currentColor; font-size: 13px; }
g[aria-pressed="true"] text, g:hover text, g:focus-visible text { fill: var(--color-accent); font-weight: 700; }
.tick { font-size: 11px; paint-order: stroke; stroke: white; stroke-width: 3px; pointer-events: none; }
figcaption { display: flex; gap: var(--space-3); justify-content: center; font-size: var(--font-size-caption); margin-top: var(--space-2); }
span { text-align: right; font-size: var(--font-size-caption); align-self: center; }
span::before { content: ''; display: inline-block; width: 20px; margin-right: 4px; vertical-align: middle; border-top: 2px solid var(--color-accent); }
span:last-child::before { border-top: 2px dashed var(--baseline); }
</style>
