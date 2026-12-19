<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ChevronDown, Crosshair, GitFork, Users } from '@lucide/vue'
import type { LossSource, StepTrace, TraceNode } from '../../api/step-diagnosis'
import { STEP_STATE_LABELS } from '../../api/step-diagnosis'
import type { TrainingKeyStepTypeStatsResponse, TrainingOverview } from '../../api/training'
import { vSelectInput } from '../../lib/utils'
import { formatClassName } from '../../utils/class-label'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'
import { saveEvidenceScope, semesterEvidenceQuery } from '../../features/evidence-scope/session'
import { presetFocusedTraining } from '../../features/training/paper-selection-session'
import AppButton from '../design-system/AppButton.vue'
import AppSelect from '../design-system/AppSelect.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StepEvidenceList from './StepEvidenceList.vue'
import StepAttemptHistory from './StepAttemptHistory.vue'
import StepTraceGraph from './StepTraceGraph.vue'
import { shortNodeName } from './model'
import { rate, seventhBadge, stepStatus, type StepMember } from './step-trace'

const props = defineProps<{ stats: TrainingKeyStepTypeStatsResponse; volume: string; overview: TrainingOverview }>()
const router = useRouter(), route = useRoute()
const trace = computed<StepTrace>(() => props.stats.trace ?? { paths: {}, nodes: {} })
const chapter = ref('all')
const search = ref('')
const sort = ref('rate')
const outcome = ref('all')
const sortOptions = [{ value: 'rate', label: '失分率' }, { value: 'people', label: '失分人数' }, { value: 'repeat', label: '反复人数' }]
const statuses = Object.keys(stepStatus)
const statusOptions = [{ value: 'all', label: '全部状态' }, ...Object.entries(stepStatus).map(([value, label]) => ({ value, label }))]
const root = ref('')
const picked = ref('')
const outcomes = ['independent', 'carried', 'met', 'blank', 'uncertain'] as const
const all = computed(() => Object.keys(trace.value.paths).map(key => ({
  node: trace.value.nodes[key]!, badge: seventhBadge(trace.value, key),
})))
const studentId = computed(() => route.query.student)
const student = computed(() => props.overview.students.find(s => s.student_id === studentId.value))
const typeKey = computed(() => route.query.type)
const scopeLabel = computed(() => {
  if (studentId.value) return student.value?.student_name ?? '所选学生'
  if (!typeKey.value) return ''
  const type = props.overview.nodes.find(n => n.knowledge_key === typeKey.value)
  return type ? shortNodeName(type) : '所选题型'
})
const records = computed(() => {
  const groups = new Map<string, StepMember[]>()
  for (const student of props.overview.students) {
    if (studentId.value && student.student_id !== studentId.value) continue
    for (const item of props.stats.step_mastery?.[student.student_id] ?? []) {
      if (typeKey.value && !item.events.some(e => e.type_keys.includes(String(typeKey.value)))) continue
      if (!groups.has(item.key)) groups.set(item.key, [])
      groups.get(item.key)!.push({ student, item })
    }
  }
  return groups
})
const chapters = computed(() => {
  const names = new Set(scopeLabel.value ? [] : all.value.map(row => row.node.chapter))
  for (const group of records.value.values()) names.add(group[0]!.item.chapter)
  return [{ value: 'all', label: '全部章节' }, ...[...names].map(value => ({ value, label: value }))]
})
const repeats = computed(() => new Set(all.value.flatMap(row => row.node.repeated_students.map(s => s.student_id))))
const foundations = computed(() => all.value.filter(row => row.badge).length)
const evidence = ref<LossSource[]>()
function chooseBranch(key: string, sources?: LossSource[]) {
  picked.value = key
  evidence.value = sources
}
const filtered = computed(() => !!scopeLabel.value || outcome.value !== 'all')
const query = computed(() => search.value.trim())
const searchHint = computed(() => studentId.value ? '搜索步骤或章节' : '搜索步骤、姓名或学号')
function matchesStep(step: { name: string; chapter: string }) {
  return step.name.includes(query.value) || step.chapter.includes(query.value)
}
const matches = computed(() => {
  const groups = new Map<string, StepMember[]>()
  for (const [key, group] of records.value) {
    const byStep = matchesStep(trace.value.nodes[key] ?? group[0]!.item)
    const rows = group.filter(({ student, item }) =>
      (outcome.value === 'all' || item.status === outcome.value)
      && (byStep || (!studentId.value && (student.student_name.includes(query.value) || student.student_code.includes(query.value)))))
    if (rows.length) groups.set(key, rows)
  }
  return groups
})
const include = computed(() => {
  const type = typeKey.value
  if (!filtered.value && !query.value) return
  const group = matches.value.get(root.value) ?? []
  const eligible = new Map(group.map(m => [m.student.student_id, m.item]))
  return (s: LossSource) => {
    const item = eligible.get(s.student_id)
    return !!item && (!type || item.events.some(e => e.lost && e.session_id === s.session_id
      && e.question_id === s.question_id && e.type_keys.includes(String(type))))
  }
})
const members = computed(() => {
  const selected = evidence.value
  if (!selected) return [...(matches.value.get(picked.value) ?? [])]
  const ids = new Set(selected.map(s => s.student_id))
  return (records.value.get(picked.value) ?? []).filter(m => ids.has(m.student.student_id))
})
const orderedMembers = computed(() => [...members.value].sort((a, b) =>
  statuses.indexOf(a.item.status) - statuses.indexOf(b.item.status)
  || b.item.losses - a.item.losses || a.student.student_code.localeCompare(b.student.student_code)))
function inChapter(name: string) { return chapter.value === 'all' || name === chapter.value }
function value(node: TraceNode) {
  if (sort.value === 'repeat') return node.repeated_students.length
  if (sort.value === 'rate') return node.independent / node.observed
  return node.independent
}
// 个人入口只展示本人的步骤记录，班级失分率和溯源图仅用于群体分析。
const ranked = computed(() => studentId.value ? [] : all.value.filter(({ node }) =>
  inChapter(node.chapter) && (matches.value.has(node.key) || (!filtered.value && matchesStep(node))))
  .sort((a, b) => value(b.node) - value(a.node) || b.node.independent - a.node.independent
    || rate(b.node) - rate(a.node) || b.node.repeated_students.length - a.node.repeated_students.length
    || b.node.volume - a.node.volume))
// 没有考试失分的步骤也可以有作答记录，不据此构造卡点或失分率。
const otherSteps = computed(() => [...matches.value.values()]
  .map(group => ({ item: group[0]!.item, count: group.length }))
  .filter(({ item }) => (studentId.value || !trace.value.paths[item.key]) && inChapter(item.chapter))
  .sort((a, b) => (studentId.value ? statuses.indexOf(a.item.status) - statuses.indexOf(b.item.status) : b.count - a.count)
    || a.item.name.localeCompare(b.item.name, 'zh-CN')))

const keys = computed(() => [...ranked.value.map(row => row.node.key), ...otherSteps.value.map(row => row.item.key)])
function select(key: string) {
  root.value = key
  chooseBranch(key)
}
watch([() => route.query.step, studentId, typeKey, () => props.stats], () => {
  chapter.value = outcome.value = 'all'
  search.value = ''
  select(String(route.query.step ?? ''))
}, { immediate: true })
watch([keys, root], ([available, current]) => {
  if (!available.includes(current)) select(available[0] ?? '')
}, { immediate: true })
watch([chapter, outcome, search], () => chooseBranch(root.value))
const node = computed(() => trace.value.nodes[picked.value])
const observedStates = computed(() => outcomes.filter(state => node.value?.[state]))
const status = computed(() => studentId.value ? undefined
  : trace.value.paths[root.value]?.[picked.value] ?? trace.value.paths[picked.value]?.[picked.value])
const extra = computed(() => !status.value ? orderedMembers.value[0] : undefined)
const questions = computed(() => {
  const groups = new Map<number, string[]>()
  for (const q of node.value?.questions ?? []) {
    if (!groups.has(q.session_id)) groups.set(q.session_id, [])
    groups.get(q.session_id)!.push(q.question_id)
  }
  return [...groups].map(([id, ids]) => ({ id, name: props.overview.exam_scope.sessions.find(exam => Number(exam.session_id) === id)?.session_name || '考试 ' + id, ids }))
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
  <StatePanel v-if="!all.length && !records.size && !scopeLabel" kind="empty" title="请选择有关键步骤作答的范围" />
  <div v-else class="trace-workspace">
    <div v-if="all.length && !scopeLabel" class="trace-summary">
      <span><Crosshair /> 关键步骤卡点 <b>{{ all.length }}</b> 个</span>
      <span v-if="foundations"><GitFork /> 七年级基础失分 <b>{{ foundations }}</b> 个</span>
      <span v-if="repeats.size"><Users /> 反复卡住学生 <b>{{ repeats.size }}</b> 人</span>
    </div>
    <div class="trace-columns">
      <aside class="trace-panel trace-rank">
        <header>
          <div class="trace-rank-title">
            <h3>{{ ranked.length ? '卡点排行' : '步骤记录' }}</h3>
            <AppSelect v-if="ranked.length > 1" v-select-input :value="sort" :options="sortOptions" aria-label="卡点排序"
              @change="sort = String($event)" />
          </div>
          <div v-if="scopeLabel" class="trace-filter">
            <strong>{{ scopeLabel }} <small v-if="student">{{ formatClassName(student.class_id) }} {{ student.student_code }}</small></strong>
            <button type="button" class="app-text-action" @click="router.replace({ query: { view: 'steps' } })">返回班级</button>
          </div>
          <input v-model="search" class="app-input" type="search" :placeholder="searchHint" :aria-label="searchHint">
          <div class="trace-filters">
            <AppSelect v-select-input :value="chapter" :options="chapters" aria-label="筛选章节" @change="chapter = String($event)" />
            <AppSelect v-if="records.size" v-select-input :value="outcome" :options="statusOptions" aria-label="筛选步骤状态"
              @change="outcome = String($event)" />
          </div>
        </header>
        <div class="trace-overflow">
          <button v-for="{ node: entry, badge } in ranked" :key="entry.key" type="button" :aria-pressed="root === entry.key"
            class="trace-rank-row app-choice-mark" @click="select(entry.key)">
            <strong>{{ entry.name }}</strong>
            <span class="trace-meter"><i :style="{ width: rate(entry) + '%' }" /></span>
            <span class="trace-qty"><b>{{ rate(entry) }}%</b> {{ entry.independent }}/{{ entry.observed }} 人
              <span v-if="badge" :class="['trace-badge','trace-' + badge.tone]">{{ badge.label }}</span>
            </span>
          </button>
          <h4 v-if="otherSteps.length && ranked.length" class="trace-other">其他有作答的步骤 <small>{{ otherSteps.length }} 项</small></h4>
          <button v-for="{ item, count } in otherSteps" :key="item.key" type="button" class="trace-rank-row app-choice-mark"
            :aria-pressed="root === item.key" @click="select(item.key)">
            <strong>{{ item.name }}</strong>
            <span class="trace-qty">
              <small>{{ item.chapter }}</small>
              <span v-if="studentId" class="step-state" :class="item.status">{{ stepStatus[item.status] }}</span>
              <small v-else>· {{ count }} 人有记录</small>
            </span>
          </button>
        </div>
      </aside>
      <StepTraceGraph v-if="node && (status || extra)" :trace="trace" :root="root" :selected="picked"
        :personal="!!studentId" :include="include" @select="chooseBranch" @compare="(key, id) => openStudentStuckChain(id, key)">
        <template #selection>
          <strong>{{ node.name }}</strong>
          <span v-if="node.independent && !filtered">{{ node.independent }} 人有失分作答</span>
        </template>
      </StepTraceGraph>
      <section v-if="extra" :key="picked" class="trace-panel trace-extra">
        <header>
          <div>
            <small>{{ extra.item.chapter }}</small>
            <h3>{{ extra.item.name }}</h3>
          </div>
          <span v-if="studentId" class="step-state" :class="extra.item.status">{{ stepStatus[extra.item.status] }}</span>
        </header>
        <div class="trace-overflow">
          <StepAttemptHistory v-if="studentId" :member="extra" :overview="overview" personal />
          <StepEvidenceList v-else :members="orderedMembers" :overview="overview" :by-type="!!typeKey" />
        </div>
      </section>
      <template v-else-if="node && status">
        <aside class="trace-panel trace-diagnosis">
          <div :key="picked" class="trace-overflow">
            <header>
              <small>{{ picked === root ? '当前卡点' : '错误根因' }} · {{ node.chapter }}</small>
              <h3>{{ node.name }}</h3>
              <p v-if="node.independent" class="trace-note">{{ node.independent }} 人在这一步失分</p>
            </header>
            <details v-if="observedStates.length || questions.length || node.repeated_students.length || Object.keys(node.mechanisms).length"
              :open="!members.length" class="trace-exam">
              <summary>考试明细 <small>按学生去重</small><ChevronDown :size="15" aria-hidden="true" /></summary>
              <div class="trace-outcomes">
                <span v-for="state in observedStates" :key="state">{{ STEP_STATE_LABELS[state] }} <b>{{ node[state] }}</b> 人</span>
              </div>
              <p v-if="node.process_count">其中 {{ node.process_count }} 人的解题过程明确记载了这类失误。</p>
              <h4 v-if="Object.keys(node.mechanisms).length">关联失误机制</h4>
              <div v-for="(count, label) in node.mechanisms" :key="label" class="trace-stat">
                {{ label }} <b>{{ count }} 人</b>
                <span class="trace-meter"><i :style="{ width: 100 * count / node.independent + '%' }" /></span>
              </div>
              <h4 v-if="node.repeated_students.length">多次失分 · {{ node.repeated_students.length }} 人</h4>
              <button v-for="student in node.repeated_students" :key="student.student_id" type="button" class="trace-student"
                @click="openStudentStuckChain(student.student_id, node.key)">{{ student.student_name }} · {{ student.fails }} 次</button>
              <h4 v-if="questions.length">涉及小问</h4>
              <p v-for="q in questions" :key="q.id">{{ q.name }} · {{ q.ids.join('、') }}</p>
            </details>
            <section v-if="members.length" class="trace-members">
              <StepEvidenceList :members="orderedMembers" :overview="overview" :by-type="!!typeKey" />
            </section>
            <p v-else-if="filtered && node.observed" class="trace-no-members">这一步没有符合筛选条件的学生作答。</p>
          </div>
          <footer v-if="node.key.startsWith('sk_') && node.repeated_students.length && !filtered && matchesStep(node)">
            <AppButton variant="primary" block @click="train(node)">给反复卡住的 {{ node.repeated_students.length }} 人出针对训练</AppButton>
          </footer>
        </aside>
      </template>
      <StatePanel v-else class="trace-empty" kind="empty" title="没有匹配的步骤" description="可尝试清除筛选条件，或搜索其他步骤和学生。" />
    </div>
  </div>
</template>

<style scoped src="./step-overview.css"></style>
