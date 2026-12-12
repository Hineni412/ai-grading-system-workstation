<script setup lang="ts">
import { computed } from 'vue'
import type { TrainingOverviewNode } from '../../api/training'
import { examCoverageLabel, formatPercent, nodeMastery, shortNodeName } from './model'
import OverviewTierBar from './OverviewTierBar.vue'

const props = defineProps<{
  nodes: TrainingOverviewNode[]
  catalog: TrainingOverviewNode[]
  heat: Map<string, number>
  priorityRanks: Map<string, number>
  selectedKey: string
  showKind: boolean
}>()
const emit = defineEmits<{ select: [node: TrainingOverviewNode, event: MouseEvent] }>()

const RANK_MARKS = ['①', '②', '③', '④', '⑤']
const KIND_LABELS: Record<string, string> = { topic: '知识点', skill: '关键步骤', type: '题型' }

const bands = computed(() => {
  const groups = new Map<string, TrainingOverviewNode[]>()
  for (const node of props.nodes) {
    const key = node.section_key || node.display_name.split(/[|｜]/).slice(0, -1).join('｜')
    groups.set(key, [...(groups.get(key) ?? []), node])
  }
  return [...groups.entries()].map(([key, nodes], index) => {
    const catalogNode = props.catalog.find(n => n.knowledge_key === key)
    const name = catalogNode ? shortNodeName(catalogNode)
      : (nodes[0]?.display_name.split(/[|｜]/).slice(-2, -1)[0] || '未提供小节')
    const suffix = key.split('_').pop() ?? ''
    const num = /^\d+$/.test(suffix) ? suffix : String(index + 1)
    return { key, label: name.startsWith(num) ? name : `${num} ${name}`, nodes }
  })
})

function cardLabel(node: TrainingOverviewNode): string {
  const rate = node.evidence_student_count > 0
    ? `群体掌握度 ${formatPercent(nodeMastery(node))}，明显薄弱 ${node.distribution.weak} 人 / 有证据 ${node.evidence_student_count} 人，${examCoverageLabel(node)}`
    : '无证据'
  return `${node.display_name}，${KIND_LABELS[node.kind] ?? node.kind}，${rate}`
}
</script>

<template>
  <div v-for="band in bands" :key="band.key" class="overview-sec-band">
    <div class="overview-sec-name">{{ band.label }}</div>
    <div class="overview-item-grid">
      <button
        v-for="node in band.nodes"
        :key="node.knowledge_key"
        type="button"
        class="overview-item-card"
        :class="[`heat-${heat.get(node.knowledge_key) ?? 0}`, { 'is-selected': selectedKey === node.knowledge_key }]"
        :data-knowledge="node.knowledge_key"
        :title="cardLabel(node)"
        :aria-label="cardLabel(node)"
        :aria-pressed="selectedKey === node.knowledge_key"
        @click="emit('select', node, $event)"
      >
        <span v-if="priorityRanks.has(node.knowledge_key)" class="overview-item-rank">{{ RANK_MARKS[priorityRanks.get(node.knowledge_key)! - 1] }}</span>
        <span class="overview-item-name" :class="{ 'has-rank': priorityRanks.has(node.knowledge_key) }">{{ shortNodeName(node) }}</span>
        <span v-if="showKind" class="overview-item-kind">{{ KIND_LABELS[node.kind] ?? node.kind }}</span>
        <span class="overview-item-meta"><b>{{ node.distribution.weak }}</b><i>人</i>
          <span class="overview-item-mast">{{ nodeMastery(node) === null ? '无证据' : `掌握 ${formatPercent(nodeMastery(node))}` }}</span></span>
        <OverviewTierBar class="overview-item-bar" :distribution="node.distribution" />
      </button>
    </div>
  </div>
</template>
