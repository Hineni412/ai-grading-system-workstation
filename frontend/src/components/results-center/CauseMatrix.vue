<script setup lang="ts">
import { computed, ref, shallowRef } from 'vue'
import type { Finding } from '../../api/overview-findings'
import type { CauseDetailTarget } from './CauseDetailDrawer.vue'
import FindingFocus from './FindingFocus.vue'
import FindingMatrix from './FindingMatrix.vue'
import { axes, groupBy, metrics, rank, type FindingScope, type Focus, type Group, type Metric } from './finding-groups'
import type { FindingsQuestion } from './overview-findings'

const props = defineProps<{
  sessionId: number
  sessionName: string
  data: FindingScope
  questions: FindingsQuestion[]
  reading: boolean
}>()
const emit = defineEmits<{
  detail: [target: CauseDetailTarget, event: MouseEvent]
  question: [id: string]
}>()
const metric = ref<Metric>('people')
const focus = shallowRef<Focus>()
const groups = computed(() => axes(props.data.facts))
const pairs = computed(() => rank(groups.value.pairs, metric.value))

function inspect(group: Group) {
  focus.value = { group, cohort: metric.value === 'repeat' ? 'repeat' : 'all' }
}
function answers(event: MouseEvent, group: Group, rows: Finding[], fact: Finding) {
  const students = [...groupBy(rows, f => f.student_id)].map(([id, items]) => {
    const questionIds = [...new Set(items.map(f => f.question_id))]
    const papers = [{ sessionId: props.sessionId, sessionName: props.sessionName, questionIds }]
    if (group.axis === 'pair' || group.axis === 'kind') {
      for (const h of props.data.history.get(fact.kind) ?? []) {
        if (h.student_id === id) papers.push({ sessionId: h.session_id, sessionName: h.session_name, questionIds: h.question_ids })
      }
    }
    return { ...props.data.studentsById.get(id)!, papers }
  })
  emit('detail', { kind: 'roster', students, title: group.title, reason: fact.kind,
    initialId: fact.student_id, questionId: fact.question_id }, event)
}
</script>

<template>
  <div class="metrics" role="group" aria-label="交叉统计指标">
    <button v-for="(name, key) in metrics" :key="key" :aria-pressed="metric === key" @click="metric = key">{{ name }}</button>
  </div>
  <FindingMatrix v-if="pairs.length" :axes="groups" :pairs="pairs" :metric="metric" @inspect="inspect" />
  <p v-else>{{ metric === 'repeat' ? '当前范围没有同一步同类错的跨题反复记录。' : '没有能直接关联关键步骤的明确错因。' }}</p>
  <FindingFocus v-if="focus" :initial="focus" :open="!reading" :data="data" :questions="questions"
    @close="focus = undefined" @jump="emit('question', $event.question_id)" @answers="answers" />
</template>

<style scoped>
.metrics { display: flex; gap: var(--space-2); margin-bottom: var(--space-3); }
button { cursor: pointer; border-radius: var(--radius-control); background: var(--color-bg-subtle); border: none; color: var(--color-text-secondary); padding: var(--space-2) var(--space-3); }
button[aria-pressed=true] { background: var(--color-accent); color: white; }
</style>
