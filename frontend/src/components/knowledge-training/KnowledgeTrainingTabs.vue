<script lang="ts">
// 三个页面各自挂载页头，离开时记录指示线实际位置供下一页接续。
let previousTab: { path: string; bounds: DOMRect } | undefined
</script>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { onBeforeRouteLeave, RouterLink, useRoute } from 'vue-router'
import { ChartNoAxesCombined, ClipboardList, FileOutput } from '@lucide/vue'
import { positionTabIndicator } from '../../lib/utils'

const route = useRoute()
const bar = ref<HTMLElement>()

const current = computed<'overview' | 'setup' | 'paper'>(() => {
  if (route.name === 'training-papers') return 'paper'
  if (route.name !== 'training') return 'overview'
  return 'setup'
})

const tabs = [
  {
    id: 'overview',
    label: '学情',
    icon: ChartNoAxesCombined,
    to: { name: 'knowledge-overview' },
  },
  {
    id: 'setup',
    label: '出训练',
    icon: ClipboardList,
    to: { name: 'training', query: { mode: 'setup' } },
  },
  {
    id: 'paper',
    label: '训练卷',
    icon: FileOutput,
    to: { name: 'training-papers' },
  },
] as const

onBeforeRouteLeave(to => {
  const line = bar.value?.querySelector('.page-tab-line')
  previousTab = line && tabs.some(tab => tab.to.name === to.name)
    ? { path: to.fullPath, bounds: line.getBoundingClientRect() } : undefined
})
onMounted(() => {
  if (bar.value) positionTabIndicator(bar.value, previousTab?.path === route.fullPath ? previousTab.bounds : undefined)
  previousTab = undefined
})
</script>

<template>
  <nav ref="bar" class="page-tabs knowledge-training-tabs" aria-label="知识与训练页面">
    <RouterLink
      v-for="tab in tabs"
      :key="tab.id"
      :to="tab.to"
      :class="{ 'is-active': current === tab.id }"
      :aria-current="current === tab.id ? 'page' : undefined"
    >
      <component :is="tab.icon" :size="15" :stroke-width="2" aria-hidden="true" />
      <span>{{ tab.label }}</span>
    </RouterLink>
  </nav>
</template>

<style>
.knowledge-training-page {
  --knowledge-training-inset: var(--page-inset-x);
}

.knowledge-training-page > .knowledge-training-header {
  flex: none;
  min-width: 0;
  min-height: 72px;
  border-bottom-color: var(--color-border-subtle);
}

.knowledge-training-header .page-header__title {
  white-space: nowrap;
}

.knowledge-training-header .page-header__meta {
  font-size: var(--font-size-caption);
}

.knowledge-training-header .page-header__navigation {
  min-width: 0;
}

</style>
