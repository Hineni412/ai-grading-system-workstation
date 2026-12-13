<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { KeyStepTypeChains } from '../../api/training'
import { studentStuckChainTarget } from '../../features/student-stuck-chain/dialog'
import AppDialog from '../design-system/AppDialog.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { vContentChange } from '../../lib/utils'
import StuckChainGraph, { type StuckChainGraphNode } from './StuckChainGraph.vue'

const props = defineProps<{
  open: boolean
  typeName: string
  chains: KeyStepTypeChains
  studentNames: Map<string, string>
}>()
const emit = defineEmits<{
  'update:open': [boolean]
  student: [studentId: string, key: string]
}>()

const selectedId = ref<number | null>(null)
watch(() => [props.open, props.chains], () => { selectedId.value = null })

const selected = computed(() => props.chains.nodes.find((node) => node.id === selectedId.value) ?? null)
const graphNodes = computed<StuckChainGraphNode[]>(() => props.chains.nodes.map((node) => ({
  id: node.id,
  key: node.key,
  name: node.name,
  parent: node.parent,
  col: node.col,
  row: node.row,
  tone: node.failed * 2 >= node.observed ? 'red' : 'orange',
  edgeTone: (node.n ?? 0) * 2 >= props.chains.observed ? 'red' : 'orange',
  badge: `${node.failed}/${node.observed}`,
  title: `${node.name} · 独立失分 ${node.failed} 人 · 有记录 ${node.observed} 人`,
})))
const selectedStudents = computed(() => (selected.value?.students ?? [])
  .map((id) => ({ id, name: props.studentNames.get(id) ?? `学生 ${id}` }))
  .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN')))
</script>

<template>
  <AppDialog
    :open="open"
    :title="`${typeName} · 卡点链路`"
    class="type-stuck-chain-dialog"
    :class="{ 'is-reading-student': studentStuckChainTarget }"
    :inert="Boolean(studentStuckChainTarget)"
    @update:open="emit('update:open', $event)"
  >
    <p class="type-stuck-chain__legend">
      <span><i class="is-red" />半数以上学生失分</span>
      <span><i class="is-orange" />有学生失分</span>
      <span>节点数字：独立失分人数 / 有记录人数（共 {{ chains.observed }} 人有记录）</span>
    </p>
    <p class="type-stuck-chain__note">箭头从先学的内容指向和它在同一步骤里一起失分的后学内容。连线只表示两项内容在同一步里一起用到，不代表失分原因。</p>
    <StatePanel v-if="!graphNodes.length" kind="empty" compact title="当前题型还没有可展示的卡点链路" />
    <StuckChainGraph v-else
      :nodes="graphNodes"
      :cols="chains.cols"
      :earlier-cols="chains.earlier_cols"
      :selected-id="selectedId"
      @select="selectedId = $event"
    />
    <div v-if="selected" v-content-change="selected.id" aria-live="polite" class="type-stuck-chain__detail" data-testid="type-stuck-chain-detail">
      <p><strong>{{ selected.name }}</strong><span>独立失分 {{ selected.failed }} 人 · 有记录 {{ selected.observed }} 人</span></p>
      <div class="student-tier-chips">
        <button
          v-for="student in selectedStudents"
          :key="student.id"
          type="button"
          class="student-tier-chip"
          :title="`打开 ${student.name} 的卡点链路并定位到这一项`"
          @click="emit('student', student.id, selected.key)"
        >{{ student.name }}</button>
      </div>
    </div>
    <p v-else-if="graphNodes.length" class="type-stuck-chain__note">选择节点查看独立失分的学生。可用左右键移动，回车选中。</p>
  </AppDialog>
</template>

<style>
.app-dialog.type-stuck-chain-dialog { width: min(1120px, calc(100vw - 2 * var(--space-5))); }
/* 学生弹窗挂在全局，可能先于此弹窗进入 DOM。保留链路选择与滚动位置，避免挡住学生作答。 */
.app-dialog.type-stuck-chain-dialog.is-reading-student { visibility: hidden; }
.type-stuck-chain__legend {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2) var(--space-4);
  margin: 0 0 var(--space-1);
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}
.type-stuck-chain__legend span { display: inline-flex; align-items: center; gap: var(--space-1); }
.type-stuck-chain__legend i {
  width: 12px;
  height: 12px;
  border: 1.5px solid var(--color-warning);
  border-radius: 3px;
  background: color-mix(in srgb, var(--color-warning) 14%, var(--color-bg-surface));
}
.type-stuck-chain__legend i.is-red {
  border-color: var(--color-danger);
  background: color-mix(in srgb, var(--color-danger) 14%, var(--color-bg-surface));
}
.type-stuck-chain__note {
  margin: 0 0 var(--space-3);
  color: var(--color-text-muted);
  font-size: var(--font-size-caption);
}
.type-stuck-chain__detail {
  overflow-wrap: anywhere;
  padding: var(--space-2) var(--space-3);
  border: 1px solid var(--color-warning);
  border-radius: var(--radius-control);
  background: var(--color-warning-subtle);
}
.type-stuck-chain__detail p {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: var(--space-3);
  margin: 0 0 var(--space-2);
}
.type-stuck-chain__detail p span { color: var(--color-text-secondary); font-size: var(--font-size-dense); }
</style>
