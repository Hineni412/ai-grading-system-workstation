<script setup lang="ts">
import { computed, useId } from 'vue'
import { moveNavigationFocus } from '../../lib/navigation-focus'

export interface StuckChainGraphNode {
  id: number
  key: string
  name: string
  parent: number | null
  col: number
  row: number
  tone: 'red' | 'orange'
  edgeTone: 'red' | 'orange'
  badge: string
  title: string
}

const NODE_W = 148
const NODE_H = 44
const COL = 192
const ROW = 62
const PAD_L = 16
const PAD_T = 34
const PAD_B = 8

const props = defineProps<{
  nodes: StuckChainGraphNode[]
  cols: number
  earlierCols: number
  selectedId: number | null
}>()
const emit = defineEmits<{ select: [id: number | null] }>()

const markerId = useId()
const canvasSize = computed(() => {
  const lastRow = props.nodes.reduce((last, node) => Math.max(last, node.row), 0)
  return { width: PAD_L + (props.cols || 1) * COL, height: PAD_T + lastRow * ROW + NODE_H + PAD_B }
})
const dividerLeft = computed(() => props.earlierCols > 0 ? PAD_L + props.earlierCols * COL - 12 : null)

function nodeLeft(node: StuckChainGraphNode): number { return PAD_L + node.col * COL }
function nodeTop(node: StuckChainGraphNode): number { return PAD_T + node.row * ROW }

const edges = computed(() => {
  const byId = new Map(props.nodes.map((node) => [node.id, node]))
  return props.nodes.flatMap((node) => {
    const parent = node.parent === null ? undefined : byId.get(node.parent)
    if (!parent) return []
    const startX = nodeLeft(parent) + NODE_W
    const startY = nodeTop(parent) + NODE_H / 2
    const endY = nodeTop(node) + NODE_H / 2
    return [{
      id: node.id,
      tone: node.edgeTone,
      points: `${startX},${startY} ${startX + 14},${startY} ${startX + 14},${endY} ${nodeLeft(node)},${endY}`,
    }]
  })
})
</script>

<template>
  <div class="stuck-chain" data-testid="stuck-chain" @keydown="moveNavigationFocus($event, '.stuck-chain__node')">
    <div class="stuck-chain__direction" :style="{ width: `${Math.max(canvasSize.width, 360)}px` }" aria-hidden="true">
      <span>先学的内容</span><i class="stuck-chain__direction-line" /><i class="stuck-chain__direction-arrow" /><span>后学的内容</span>
    </div>
    <div class="stuck-chain__canvas" :style="{ width: `${canvasSize.width}px`, height: `${canvasSize.height}px` }">
      <svg class="stuck-chain__lines" :width="canvasSize.width" :height="canvasSize.height" aria-hidden="true">
        <marker
          v-for="tone in ['red', 'orange']"
          :id="`${markerId}-${tone}`"
          :key="tone"
          markerUnits="userSpaceOnUse"
          markerWidth="9"
          markerHeight="9"
          refX="8"
          refY="4.5"
          orient="auto"
        ><path d="M1,1 L8,4.5 L1,8 Z" :class="`is-${tone}`" /></marker>
        <polyline
          v-for="edge in edges"
          :key="edge.id"
          :points="edge.points"
          :class="`is-${edge.tone}`"
          :marker-end="`url(#${markerId}-${edge.tone})`"
        />
      </svg>
      <template v-if="dividerLeft !== null">
        <i class="stuck-chain__divider" :style="{ left: `${dividerLeft}px` }" />
        <span class="stuck-chain__zone" :style="{ right: `${canvasSize.width - dividerLeft + 6}px` }">之前学期</span>
        <span class="stuck-chain__zone" :style="{ left: `${dividerLeft + 8}px` }">本学期</span>
      </template>
      <span v-else class="stuck-chain__zone" :style="{ left: `${PAD_L}px` }">本学期</span>
      <button
        v-for="node in nodes"
        :key="node.id"
        type="button"
        class="stuck-chain__node"
        :class="[`is-${node.tone}`, { 'is-selected': selectedId === node.id }]"
        :style="{ left: `${nodeLeft(node)}px`, top: `${nodeTop(node)}px` }"
        :title="node.title"
        :aria-label="node.title"
        :aria-pressed="selectedId === node.id"
        :data-chain-key="node.key"
        @click="emit('select', selectedId === node.id ? null : node.id)"
      >
        <span class="stuck-chain__name">{{ node.name }}</span>
        <span class="stuck-chain__count">{{ node.badge }}</span>
      </button>
    </div>
  </div>
</template>

<style scoped>
.stuck-chain {
  overflow-x: auto;
  padding-bottom: var(--space-2);
}
.stuck-chain__direction {
  display: flex;
  align-items: center;
  gap: var(--space-2);
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
  white-space: nowrap;
}
.stuck-chain__direction-line {
  flex: 1;
  min-width: 60px;
  margin-right: calc(var(--space-2) * -1);
  border-top: 1.5px solid var(--color-border-strong);
}
.stuck-chain__direction-arrow {
  border-top: 4px solid transparent;
  border-bottom: 4px solid transparent;
  border-left: 6px solid var(--color-border-strong);
}
.stuck-chain__canvas { position: relative; }
.stuck-chain__lines {
  position: absolute;
  inset: 0;
  overflow: visible;
  pointer-events: none;
}
.stuck-chain__lines polyline {
  fill: none;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.stuck-chain__lines polyline.is-red { stroke: var(--color-danger); stroke-width: 2.5px; opacity: .7; }
.stuck-chain__lines polyline.is-orange { stroke: var(--color-warning); stroke-width: 1.75px; opacity: .75; }
.stuck-chain__lines path.is-red { fill: var(--color-danger); }
.stuck-chain__lines path.is-orange { fill: var(--color-warning); }
.stuck-chain__divider {
  position: absolute;
  top: 0;
  bottom: 0;
  border-left: 2px dashed var(--color-border-strong);
}
.stuck-chain__zone {
  position: absolute;
  top: var(--space-1);
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
  white-space: nowrap;
}
.stuck-chain__node {
  position: absolute;
  display: flex;
  align-items: center;
  width: 148px;
  height: 44px;
  padding: 0 var(--space-2);
  border: 1.5px solid var(--color-warning);
  border-radius: var(--radius-control);
  background: color-mix(in srgb, var(--color-warning) 14%, var(--color-bg-surface));
  color: var(--color-text-primary);
  font: inherit;
  font-size: var(--font-size-caption);
  line-height: 1.3;
  text-align: left;
  cursor: pointer;
}
.stuck-chain__node.is-red {
  border-color: var(--color-danger);
  background: color-mix(in srgb, var(--color-danger) 14%, var(--color-bg-surface));
}
.stuck-chain__node:hover { border-color: var(--color-accent); }
.stuck-chain__node.is-selected {
  outline: 2px solid var(--color-accent);
  outline-offset: 1px;
}
.stuck-chain__name {
  display: -webkit-box;
  overflow: hidden;
  overflow-wrap: anywhere;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}
.stuck-chain__count {
  position: absolute;
  top: -12px;
  right: 6px;
  padding: 0 var(--space-1);
  border: 1px solid var(--color-warning);
  border-radius: 9px;
  background: var(--color-bg-surface);
  color: var(--color-warning);
  font-size: var(--font-size-caption);
  font-weight: var(--font-weight-semibold);
  font-variant-numeric: tabular-nums;
  line-height: 1.15;
}
.stuck-chain__node.is-red .stuck-chain__count {
  border-color: var(--color-danger);
  color: var(--color-danger);
}
</style>
