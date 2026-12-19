<script setup lang="ts">
import { ArrowRight, History } from '@lucide/vue'
import { moveNavigationFocus } from '../../lib/navigation-focus'
import type { CauseBranch } from './step-trace'

defineProps<{
  title: string
  branches: CauseBranch[]
  selected?: string
  personal?: boolean
}>()
const emit = defineEmits<{ select: [key: string]; compare: [key: string] }>()
</script>

<template>
  <section v-if="branches.length" class="root-chain" aria-label="失分表现到错误根因"
    @keydown="moveNavigationFocus($event, '[data-node]', { wrap: false })">
    <div class="root-chain__source">
      <span>失分表现</span>
      <button type="button" data-node :aria-pressed="!selected" @click="emit('select', '')">{{ title }}</button>
    </div>
    <ArrowRight aria-hidden="true" :size="20" :stroke-width="1.5" />
    <div class="root-chain__branches">
      <span>错误根因</span>
      <div v-for="item in branches" :key="item.id" class="root-chain__row">
        <button type="button" data-node :aria-pressed="selected === item.id" @click="emit('select', item.id)">
          <span>{{ item.foundation ? '之前的基础步骤' : '本步新方法' }}</span>
          <strong>{{ item.name }}</strong>
          <span v-if="item.mechanism && item.mechanism !== item.name">{{ item.mechanism }}</span>
          <b v-if="item.count">{{ item.count }} {{ personal ? '次' : '人' }}</b>
        </button>
        <button v-if="item.repeated" type="button" class="root-chain__compare" @click="emit('compare', item.id)">
          <History :size="15" :stroke-width="1.5" />跨场再错
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped>
.root-chain {
  display: grid;
  grid-template-columns: minmax(96px, 28%) auto minmax(0, 1fr);
  align-items: center;
  gap: var(--space-2);
  font-size: var(--font-size-dense);
  color: var(--color-text-primary);
  text-align: left;
  container-type: inline-size;
}
.root-chain > svg { color: var(--color-accent); }
.root-chain__source, .root-chain__branches { display: grid; gap: var(--space-2); min-width: 0; }
.root-chain__row, .root-chain button {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--space-2);
}
.root-chain button {
  border: 0;
  background: var(--color-bg-subtle);
  border-radius: var(--radius-control);
  min-height: var(--control-height-default);
  text-align: left;
  font: inherit;
  color: inherit;
  padding: var(--space-2) var(--space-3);
  cursor: pointer;
  overflow-wrap: anywhere;
  transition: background-color var(--duration-fast), color var(--duration-fast);
}
.root-chain button[data-node] { flex: 1 1 140px; }
.root-chain span { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.root-chain strong, .root-chain b { font-weight: var(--font-weight-semibold); }
.root-chain b { margin-left: auto; white-space: nowrap; font-variant-numeric: tabular-nums; }
.root-chain button:hover { background: var(--color-bg-subtle); }
.root-chain button[aria-pressed="true"] { background: var(--color-bg-selected); color: var(--color-accent-hover); }
.root-chain button:focus-visible { outline: 2px solid var(--color-accent); outline-offset: 2px; }
.root-chain .root-chain__compare { color: var(--color-warning); background: transparent; padding: 0 var(--space-1); }
@container (max-width: 520px) {
  .root-chain__row { gap: var(--space-1); }
  .root-chain__row button[data-node] { flex-basis: 100%; }
}
@media (prefers-reduced-motion: reduce) {
  .root-chain button { transition: none; }
}
</style>
