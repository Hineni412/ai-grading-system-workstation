<script setup lang="ts">
import StatePanel from '../design-system/StatePanel.vue'
import { computed } from 'vue'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'
import { knowledgeLeafLabel } from '../../api/question-bank'
import { trainingTargetNodeKinds, trainingTargetLabelForKey, type TrainingReadDiagnosis, type TrainingReadStudent } from '../../api/training'
import AppButton from '../design-system/AppButton.vue'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'
const props = defineProps<{ student: TrainingReadStudent | null; diagnosis: TrainingReadDiagnosis }>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ 'wrong-book': [studentId: string] }>()
const points = computed(() => {
  const kinds = new Map((props.diagnosis.knowledge_catalog ?? []).map(node => [node.knowledge_key, node.node_kind]))
  // Typed releases list question types here; legacy releases keep skills/topics.
  const listed = trainingTargetNodeKinds(props.diagnosis.target_kind)
  return [...new Map((props.student?.weak_points ?? []).filter(point => ['weak', 'unsteady'].includes(point.tier ?? '')
    && listed.includes(kinds.get(point.knowledge_key) ?? '')).map(point => [point.knowledge_key, point])).values()]
    .sort((a, b) => (a.mastery ?? 1) - (b.mastery ?? 1)).slice(0, 10)
})
</script>
<template>
  <Sheet v-model:open="open"><SheetContent class="practice-student-drawer gap-0" :aria-describedby="undefined">
      <SheetHeader class="p-0"><SheetTitle>{{ student?.student_name }}</SheetTitle></SheetHeader>
      <p>{{ student?.student_code }} · {{ student?.class_id || '未分班' }}</p>
      <p>本学期考试得分率 <strong>{{ student?.score_rate_source === 'current_exam' && typeof student.score_rate === 'number' ? `${Math.round(student.score_rate * 100)}%` : '无成绩' }}</strong></p>
      <h3>明显薄弱与还不稳</h3>
      <ul><li v-for="point in points" :key="point.knowledge_key"><span>{{ trainingTargetLabelForKey(diagnosis, point.knowledge_key) }} · {{ knowledgeLeafLabel(point.knowledge_point) }}</span><small>{{ point.mastery === null || point.mastery === undefined ? '—' : `${Math.round(point.mastery * 100)}%` }} · {{ point.tier === 'weak' ? '明显薄弱' : '还不稳' }}</small></li></ul>
      <StatePanel v-if="!points.length" kind="empty" compact title="暂无明显薄弱或还不稳的条目。" />
      <footer><AppButton variant="primary" @click="student && emit('wrong-book', student.student_id)">只给此人出错题本</AppButton><button v-if="student" type="button" class="practice-student-drawer__stuck" @click="openStudentStuckChain(student.student_id)">看卡点链路 →</button></footer>
    </SheetContent></Sheet>
</template>
<style scoped>
.practice-student-drawer{width:min(400px,100vw);padding:var(--space-5);overflow-y:auto;color:var(--color-text-primary)}[data-slot="sheet-header"]{margin-bottom:var(--space-2)}p{font-size:var(--font-size-dense);color:var(--color-text-secondary);line-height:1.7}h3{font-size:var(--font-size-h3);margin-top:var(--space-6)}ul{list-style:none;padding:0}li{display:flex;justify-content:space-between;gap:var(--space-3);padding:var(--space-3) 0;border-bottom:1px solid var(--color-border-subtle);font-size:var(--font-size-dense)}small{color:var(--color-text-muted);white-space:nowrap}footer{display:grid;gap:var(--space-4);margin-top:var(--space-6)}a,.practice-student-drawer__stuck{color:var(--color-accent);font-size:var(--font-size-dense);text-decoration:none;background:none;border:0;padding:0;cursor:pointer;text-align:left}
</style>
