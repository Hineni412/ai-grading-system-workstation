<script setup lang="ts">
import StatePanel from '../design-system/StatePanel.vue'
import { computed } from 'vue'
import { useRouter } from 'vue-router'
import type { TrainingOverviewNode, TrainingOverviewStudent } from '../../api/training'
import { TIER_LABELS, formatPercent, isFocusStudent, sortStudentChips, studentChipTitle, tierOf, type MasteryTier } from './model'
import { rateBand } from './metrics'
import type { MasteryOrigin } from './type-mastery-source'
const emit = defineEmits<{ openStudent: [] }>()
const props = defineProps<{
  node: TrainingOverviewNode
  students: TrainingOverviewStudent[]
  weakShares: ReadonlyMap<string, number>
  focusOnly?: boolean
  limit?: number
  origin?: MasteryOrigin
  returnTo?: string
}>()
const router = useRouter()
const byId = computed(() => new Map(props.students.map(s => [s.student_id, s])))
const tiers: MasteryTier[] = ['weak', 'unsteady', 'stable', 'insufficient']
const groups = computed(() => {
  const sorted = sortStudentChips(props.node.students, byId.value, props.weakShares)
  const grouped = props.focusOnly
    ? [{ tier: null, entries: sorted.filter(isFocusStudent) }]
    : tiers.map(tier => ({ tier, entries: sorted.filter(entry => tierOf(entry.tier) === tier) }))
  return grouped.filter(group => group.entries.length)
})
function scoreText(studentId: string) {
  const rate = byId.value.get(studentId)?.score_rate
  return rate === null || rate === undefined ? '无成绩' : formatPercent(rate)
}
function open(studentId: string) {
  emit('openStudent')
  void router.push({ name: 'student-evidence', params: { studentId },
    query: { knowledge: props.node.knowledge_key, klabel: props.node.display_name, from: props.origin ?? 'overview', returnTo: props.returnTo } })
}
</script>
<template>
  <div class="student-tier-groups">
    <div v-for="group in groups" :key="group.tier ?? 'focus'" class="student-tier-group" :class="group.tier && `is-${group.tier}`">
      <h4 v-if="group.tier">{{ TIER_LABELS[group.tier] }}（{{ group.entries.length }} 人）</h4>
      <div class="student-tier-chips">
        <button v-for="entry in group.entries.slice(0, limit ?? group.entries.length)" :key="entry.student_id"
          type="button" class="student-tier-chip" :title="studentChipTitle(entry, byId.get(entry.student_id))" @click="open(entry.student_id)">
          {{ byId.get(entry.student_id)?.student_name ?? entry.student_id }} <span class="student-score-rate" :class="`rate-${rateBand(byId.get(entry.student_id)?.score_rate)}`">{{ scoreText(entry.student_id) }}</span>
        </button>
        <span v-if="limit && group.entries.length > limit" class="student-tier-more">+{{ group.entries.length - limit }}</span>
      </div>
    </div>
    <StatePanel v-if="!groups.length" kind="empty" compact :title="focusOnly ? '当前范围暂无优先补弱或明显薄弱的学生。' : '当前范围暂无作答证据。'" />
  </div>
</template>
