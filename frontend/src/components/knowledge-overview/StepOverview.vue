<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { Crosshair, GitFork, Users, Search } from '@lucide/vue'
import type { StepTrace, TraceNode } from '../../api/step-diagnosis'
import { STEP_STATE_LABELS } from '../../api/step-diagnosis'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'
import { saveEvidenceScope, semesterEvidenceQuery } from '../../features/evidence-scope/session'
import { presetFocusedTraining } from '../../features/training/paper-selection-session'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StepTraceGraph from './StepTraceGraph.vue'
import { rate, seventhBadge, toneLabel } from './step-trace'

const props = defineProps<{ trace: StepTrace; volume: string; exams: { session_id: number; session_name: string }[] }>()
const router = useRouter()
const chapter = ref('')
const search = ref('')
const sort = ref<'rate' | 'people' | 'repeat'>('rate')
const root = ref('')
const picked = ref('')
const outcomes = ['independent', 'carried', 'met', 'blank', 'uncertain'] as const
const all = computed(() => Object.keys(props.trace.paths).map(key => ({
  node: props.trace.nodes[key]!, badge: seventhBadge(props.trace, key),
})))
const chapters = computed(() => [...new Set(all.value.map(row => row.node.chapter))])
const repeats = computed(() => new Set(all.value.flatMap(row => row.node.repeated_students.map(s => s.student_id))))
const unchecked = computed(() => Object.values(props.trace.nodes).filter(n => n.volume <= 2 && !n.observed))
function value(node: TraceNode) {
  if (sort.value === 'repeat') return node.repeated_students.length
  if (sort.value === 'rate') return node.independent / node.observed
  return node.independent
}
const ranked = computed(() => all.value.filter(({ node }) =>
  (!chapter.value || node.chapter === chapter.value) && node.name.includes(search.value.trim()))
  .sort((a, b) => value(b.node) - value(a.node) || b.node.independent - a.node.independent
    || rate(b.node) - rate(a.node) || b.node.repeated_students.length - a.node.repeated_students.length
    || b.node.volume - a.node.volume))
function select(key: string) {
  root.value = picked.value = key
}
watch(ranked, entries => {
  if (!entries.some(x => x.node.key === root.value)) select(entries[0]?.node.key ?? '')
}, { immediate: true })
watch(() => props.trace, () => {
  if (!chapters.value.includes(chapter.value)) chapter.value = ''
  select(ranked.value[0]?.node.key ?? '')
})
const node = computed(() => props.trace.nodes[picked.value])
const status = computed(() => props.trace.paths[root.value]?.[picked.value])
const questions = computed(() => {
  const groups = new Map<number, string[]>()
  for (const q of node.value?.questions ?? []) {
    if (!groups.has(q.session_id)) groups.set(q.session_id, [])
    groups.get(q.session_id)!.push(q.question_id)
  }
  return [...groups].map(([id, ids]) => ({ id, name: props.exams.find(exam => Number(exam.session_id) === id)?.session_name || '考试 ' + id, ids }))
})
function train(step: TraceNode) {
  const student_ids = step.repeated_students.map(s => s.student_id)
  if (!student_ids.length) return
  saveEvidenceScope(semesterEvidenceQuery({ mode: 'selected', student_ids }, props.volume))
  presetFocusedTraining({ targetKeys: [step.key], rangeKeys: [step.key.replace(/^sk_/, 'kp_').replace(/_\d+$/, '')] })
  void router.push({ name: 'training', query: { mode: 'setup' } })
}
</script>

<template>
  <StatePanel v-if="!all.length" kind="empty" title="当前范围暂无独立失分的关键步骤" />
  <div v-else class="trace-workspace">
    <div class="trace-summary">
      <span><Crosshair /> 关键步骤卡点 <b>{{ all.length }}</b> 个</span>
      <span><GitFork /> 实证溯源到七年级 <b>{{ all.filter(row => row.badge?.tone === 'hot').length }}</b> 个</span>
      <span><Users /> 反复卡住学生 <b>{{ repeats.size }}</b> 人</span>
      <span><Search /> 建议排查的七年级基础 <b>{{ unchecked.length }}</b> 项</span>
    </div>
    <div class="trace-columns">
      <aside class="trace-panel trace-rank">
        <header>
          <h3>卡点排行 <small>{{ ranked.length }} 项</small></h3>
          <div>
            <select v-model="chapter" aria-label="筛选章节"><option value="">全部章节</option>
              <option v-for="item in chapters" :key="item">{{ item }}</option>
            </select>
            <select v-model="sort" aria-label="卡点排序">
              <option value="people">失分人数</option><option value="rate">失分率</option><option value="repeat">反复人数</option>
            </select>
          </div>
          <input v-model="search" type="search" placeholder="搜索关键步骤" aria-label="搜索关键步骤">
        </header>
        <div class="trace-overflow">
          <button v-for="({ node: entry, badge }, index) in ranked" :key="entry.key" type="button" :aria-pressed="root === entry.key"
            class="trace-rank-row" @click="select(entry.key)">
            <strong><small>{{ index + 1 }}</small>{{ entry.name }}</strong>
            <span class="trace-meter"><i :style="{ width: rate(entry) + '%' }" /></span>
            <span class="trace-qty"><b>{{ rate(entry) }}%</b> {{ entry.independent }}/{{ entry.observed }} 人
              <span v-if="badge" :class="['trace-badge','trace-' + badge.tone]">{{ badge.label }}</span>
            </span>
          </button>
        </div>
      </aside>
      <StatePanel v-if="!node || !status" kind="empty" title="没有匹配的步骤" />
      <template v-else>
        <StepTraceGraph :trace="trace" :root="root" :selected="picked" @select="picked = $event" />
        <aside class="trace-panel trace-diagnosis">
          <div :key="picked" class="trace-overflow">
            <header><small>{{ picked === root ? '当前卡点' : '上游先修' }} · {{ node.chapter }}</small>
              <h3>{{ node.name }}</h3>
              <p :class="['trace-note','trace-' + status.tone]">
                <template v-if="status.tone === 'check'">本学期没有这一步做对或独立失分的明确记录，建议课堂抽查。</template>
                <template v-else-if="picked === root">{{ node.independent }} 人独立失分，失分率 {{ rate(node) }}%。</template>
                <template v-else>{{ toneLabel[status.tone] }} · {{ status.shared }} 人在这一步和当前卡点都独立失分。</template>
              </p>
            </header>
            <section>
              <h4>实测分布 <small>按学生去重</small></h4>
              <div v-for="state in outcomes" :key="state" class="trace-stat">{{ STEP_STATE_LABELS[state] }} <b>{{ node[state] }} 人</b></div>
              <p v-if="node.process_count">其中 {{ node.process_count }} 人的解题过程明确记载了这类失误。失分率只按有明确记录的 {{ node.observed }} 人计算。</p>
            </section>
            <section v-if="node.independent">
              <h4>关联失误机制</h4>
              <div v-for="(count, label) in node.mechanisms" :key="label" class="trace-stat">
                {{ label }} <b>{{ count }} 人</b>
                <span class="trace-meter"><i :style="{ width: 100 * count / node.independent + '%' }" /></span>
              </div>
            </section>
            <section v-if="node.repeated_students.length">
              <h4>反复卡住 · {{ node.repeated_students.length }} 人</h4>
              <button v-for="student in node.repeated_students" :key="student.student_id" type="button" class="trace-student"
                @click="openStudentStuckChain(student.student_id, node.key)">{{ student.student_name }} · {{ student.fails }} 次</button>
            </section>
            <section v-if="questions.length"><h4>涉及小问</h4>
              <p v-for="q in questions" :key="q.id">{{ q.name }} · {{ q.ids.join('、') }}</p>
            </section>
          </div>
          <footer v-if="node.repeated_students.length">
            <AppButton @click="train(node)">给反复卡住的 {{ node.repeated_students.length }} 人出针对训练</AppButton>
          </footer>
        </aside>
      </template>
    </div>
  </div>
</template>

<style scoped src="./step-overview.css"></style>
