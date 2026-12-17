<script setup lang="ts">
import { computed } from 'vue'
import type { PortraitDimension } from '../../api/cause-overview'

const props = defineProps<{ dimensions: PortraitDimension[]; selected: number; span: number }>()
const emit = defineEmits<{ select: [index: number] }>()
const ticks = computed(() => ['−' + props.span, '0', '+' + props.span])
function point(i: number, r: number) {
  const angle = i * Math.PI / 3
  return { x: 180 + r * Math.sin(angle), y: 123 - r * Math.cos(angle) }
}
const axes = computed(() => props.dimensions.map((d, i) => ({
  name: d.dimension,
  label: point(i, i % 3 ? 110 : 108),
  edge: point(i, 90),
  own: d.comparison.gap != null ? point(i, 45 * (1 + d.comparison.gap / props.span)) : null,
  value: d.comparison.gap == null ? '可对照项不足 3 个' : d.comparison.gap + ' 个百分点',
  status: d.comparison.status,
})))
const rings = [90, 67.5, 45, 22.5].map(r => Array.from({ length: 6 }, (_, i) => {
  const p = point(i, r)
  return `${p.x},${p.y}`
}).join(' '))
const segments = computed(() => {
  const points = axes.value.map(a => a.own)
  return points.map((p, i) => {
    const next = points[(i + 1) % points.length]
    return p && next ? `M${p.x} ${p.y}L${next.x} ${next.y}` : ''
  }).join('')
})
</script>

<template>
  <figure>
    <svg viewBox="0 0 360 246" aria-label="同题达成率差值，虚线为同水平参照，单位为百分点">
      <g class="grid-lines">
        <polygon v-for="ring in rings" :key="ring" :points="ring" />
        <line v-for="a in axes" :key="a.name" x1="180" y1="123" :x2="a.edge.x" :y2="a.edge.y" />
      </g>
      <polygon v-if="axes.every(a => a.own)" class="area" :points="axes.map(a => `${a.own?.x},${a.own?.y}`).join(' ')" />
      <path class="own" :d="segments" />
      <polygon class="peer" :points="rings[2]" />
      <text v-for="(tick, i) in ticks" :key="tick" class="tick"
        x="173" :y="127 - i * 45" text-anchor="end">{{ tick }}</text>
      <g v-for="(a, i) in axes" :key="a.name" role="button" tabindex="0" :aria-pressed="selected === i"
        :aria-label="a.name + ' ' + a.value" :data-status="a.status"
        @click="emit('select', i)" @keydown.enter.prevent="emit('select', i)" @keydown.space.prevent="emit('select', i)">
        <circle v-if="selected === i && a.own" class="halo" :cx="a.own.x" :cy="a.own.y" r="10" />
        <circle v-if="a.own" :cx="a.own.x" :cy="a.own.y" :r="selected === i ? 5 : 4" class="marker" />
        <circle :cx="(a.own ?? a.edge).x" :cy="(a.own ?? a.edge).y" r="16" fill="transparent" />
        <text :x="a.label.x" :y="a.label.y + 4" :text-anchor="i % 3 === 0 ? 'middle' : i < 3 ? 'start' : 'end'">
          {{ a.name }}
        </text>
      </g>
    </svg>
  </figure>
</template>

<style scoped>
figure { margin: 0; color: var(--color-text-secondary); }
svg { display: block; max-width: 390px; width: 100%; margin: auto; }
.grid-lines, path { fill: none; stroke: var(--color-border-default); }
.area { fill: var(--color-accent); fill-opacity: .1; }
.halo { fill: var(--color-accent); fill-opacity: .18; }
.peer { fill: none; stroke: var(--baseline); stroke-width: 1.6; stroke-dasharray: 5 4; }
.own { stroke: var(--color-accent); stroke-width: 2.5; }
.marker { fill: var(--color-accent); stroke: white; }
[data-status="weak"] .marker { fill: var(--color-danger); }
[data-status="strong"] .marker { fill: var(--color-success); }
g[role] { cursor: pointer; outline: none; }
g[role]:focus-visible text { text-decoration: underline; }
g[role]:focus-visible circle:first-child { stroke: var(--color-accent-active); stroke-width: 3; }
text { fill: currentColor; font-size: 13px; }
g[aria-pressed="true"] text, g:hover text, g:focus-visible text { fill: var(--color-accent); font-weight: 700; }
.tick { font-size: 12px; paint-order: stroke; stroke: white; stroke-width: 3px; pointer-events: none; }
</style>
