<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { Finding } from '../../api/overview-findings'
import { groupBy, usable } from './finding-groups'
import FindingComparison from './FindingComparison.vue'

const props = defineProps<{ rows: Finding[]; selected?: number }>()
const emit = defineEmits<{ select: [studentId: number] }>()
const entries = computed(() => [...groupBy(props.rows, f => f.student_id).values()].map(rows =>
  rows.find(usable) ?? rows.find(f => f.ink) ?? rows[0]!))
const page = ref(0)
watch(() => props.rows, () => { page.value = 0 })
const index = computed(() => props.selected === undefined ? page.value : entries.value.findIndex(f => f.student_id === props.selected))
const fact = computed(() => entries.value[index.value])
function move(delta: number) {
  const n = entries.value.length
  if (!n) return
  page.value = (index.value + delta + n) % n
  emit('select', entries.value[page.value]!.student_id)
}
</script>

<template>
  <div v-if="entries.length" class="examples" @keydown.left.prevent="move(-1)" @keydown.right.prevent="move(1)">
    <div v-if="entries.length > 1 || !fact" class="examples__pager">
      <button aria-label="上一个作答示例" @click="move(-1)">←</button>
      {{ index + 1 }} / {{ entries.length }} 人
      <button aria-label="下一个作答示例" @click="move(1)">→</button>
    </div>
    <FindingComparison v-if="fact" :fact="fact" />
    <small v-else>当前学生没有可配对的作答示例。</small>
  </div>
</template>

<style scoped>
.examples { min-width: 0; width: 100%; grid-column: 1 / -1; margin-block: var(--space-2); }
.examples__pager { display: flex; align-items: center; gap: var(--space-2); justify-content: flex-end; margin-bottom: var(--space-2); }
.examples__pager button { cursor: pointer; background: var(--color-bg-subtle); color: var(--color-accent); border: 0; padding: 4px 10px; border-radius: var(--radius-control); }
</style>
