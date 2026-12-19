<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import type { TrainingKeyStepTypeStatsResponse } from '../../api/training'
import { studentStuckChainTarget } from '../../features/student-stuck-chain/dialog'
import AppDialog from '../design-system/AppDialog.vue'
import { vContentChange } from '../../lib/utils'
import RootCauseChain from './RootCauseChain.vue'
import { typeBranches } from './step-trace'

const props = defineProps<{
  open: boolean
  typeName: string
  stats: TrainingKeyStepTypeStatsResponse
  typeKey: string
  studentNames: Map<string, string>
}>()
const emit = defineEmits<{
  'update:open': [boolean]
  student: [studentId: string, key: string]
}>()

const branches = computed(() => typeBranches(props.stats, props.typeKey))
const selectedId = ref('')
watch(() => [props.open, props.stats, props.typeKey], () => { selectedId.value = '' })
const selected = computed(() => branches.value.find(node => node.id === selectedId.value))
function compare(id: string) {
  const student = branches.value.find(item => item.id === id)?.prior
  if (student) emit('student', student, id)
}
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
    <RootCauseChain :title="typeName" :branches="branches" :selected="selectedId"
      @select="selectedId = $event" @compare="compare" />
    <div v-if="selected" v-content-change="selected.id" aria-live="polite" class="type-stuck-chain__detail" data-testid="type-stuck-chain-detail">
      <p><strong>{{ selected.name }}</strong><span>失分 {{ selected.count }} 人</span></p>
      <div class="student-tier-chips">
        <button
          v-for="student in selectedStudents"
          :key="student.id"
          type="button"
          class="student-tier-chip"
          :title="`打开 ${student.name} 的卡点链路并定位到这一项`"
          @click="emit('student', student.id, selected.id)"
        >{{ student.name }}</button>
      </div>
    </div>
  </AppDialog>
</template>

<style>
.app-dialog.type-stuck-chain-dialog { width: min(1120px, calc(100vw - 2 * var(--space-5))); }
/* 学生弹窗挂在全局，可能先于此弹窗进入 DOM。保留链路选择与滚动位置，避免挡住学生作答。 */
.app-dialog.type-stuck-chain-dialog.is-reading-student { visibility: hidden; }
.type-stuck-chain__detail {
  overflow-wrap: anywhere;
  padding-block: var(--space-3);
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
