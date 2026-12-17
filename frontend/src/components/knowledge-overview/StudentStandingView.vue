<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Checkbox as TCheckbox, type SelectValue } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, nextTick, ref, useTemplateRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type {
  StandingTier,
  TrainingOverview,
  TrainingOverviewNode,
  TrainingOverviewStudent,
} from '../../api/training'
import AppButton from '../design-system/AppButton.vue'
import AppHelpTooltip from '../design-system/AppHelpTooltip.vue'
import StatePanel from '../design-system/StatePanel.vue'
import StudentQuickView from '../knowledge-training/StudentQuickView.vue'
import StudentStandingInspector from './StudentStandingInspector.vue'
import StudentStandingSummary from './StudentStandingSummary.vue'
import {
  STANDING_TIER_META as TIER_META, TIER_LABELS, shortNodeName, tierOf,
  type MasteryTier, type StudentStandingTargets,
} from './model'
import { isItem } from './metrics'
import { standingSparkline, type StandingChartPoint } from './standing-chart'
import { provideStudentPortraits } from './student-portraits'
import { summarizeStandingRoster } from './standing-roster-summary'
import { saveEvidenceScope, semesterEvidenceQuery } from '../../features/evidence-scope/session'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'
import { moveInList } from '../../features/training/list-navigation'
import { formatClassName } from '../../utils/class-label'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useMasteryOverviewStore } from '../../stores/mastery-overview'
import StudentSearchInput from '../students/StudentSearchInput.vue'
import { emptyStudentSearch, matchesStudent, withRosterPinyin, type StudentSearchFilter } from '../../utils/student-search'

const SWING_BIG = 0.3
const TREND_STEP = 0.15
const TIER_ORDER: StandingTier[] = ['top', 'upper', 'lower', 'support']
const CONDS: Array<[string, string]> = [
  ['swing', '波动大（位次相差≥30 个点）'],
  ['up', '最近上升（相差 15 个点以上）'],
  ['down', '最近下滑（相差 15 个点以上）'],
  ['weak', '有明显薄弱项'],
  ['preset', '提分候选（中上/中下且有明显薄弱项）'],
]

const props = defineProps<{ overview: TrainingOverview; stuckCounts: Record<string, number> | null }>()
const route = useRoute()
const router = useRouter()
const curriculum = useCurriculumScopeStore()
const store = useMasteryOverviewStore()
const portraits = provideStudentPortraits(() => props.overview)

const win = ref<'semester' | 'recent'>('semester')
const tierFilter = ref(new Set<string>())
const conds = ref(new Set<string>())
const search = ref<StudentSearchFilter<string>>(emptyStudentSearch)
const sortKey = ref<'avg' | 'trend' | 'weak' | 'stuck'>('avg')
const sortDir = ref(-1)
const checked = ref(new Set<string>())
const selectedId = ref<string | null>(null)
const tableCard = useTemplateRef<HTMLDivElement>('standingTableCard')
const workspace = useTemplateRef<HTMLDivElement>('standingWorkspace')
const detailOpen = ref(false)
const detailStudent = ref<TrainingOverviewStudent | null>(null)
const detailTarget = ref('')
const detailTargetLabel = ref('')

const sessions = computed(() => {
  const names = new Map((props.overview.exam_scope.sessions ?? [])
    .map(s => [s.session_id, s.session_name]))
  const source = props.overview.students.find(s => s.exam_positions.length)
  return (source?.exam_positions ?? [])
    .map(p => ({ session_id: p.session_id, session_name: names.get(p.session_id) ?? '' }))
})
const windowSessions = computed(() =>
  win.value === 'recent' ? sessions.value.slice(-3) : sessions.value)
const examWindowLabel = computed(() => win.value === 'recent' ? '最近 3 场' : `本学期 ${sessions.value.length} 场`)
const typeMode = computed(() => props.overview.target_kind === 'type')
const targetLabel = computed(() => (typeMode.value ? '题型' : '训练目标'))
const weakTargetLabel = computed(() => `明显薄弱${targetLabel.value}`)

function shortSessionName(name: string): string {
  const short = name.replace(/学情反馈|复习卷/g, '')
  const m = short.match(/^(第[^周]*周)(月考|期中|期末|摸底|测试|周测)?/)
  return m ? m[1] + (m[2] ?? '') : short
}

function pointsOf(student: TrainingOverviewStudent): StandingChartPoint[] {
  return windowSessions.value.map(s => ({
    sessionId: s.session_id,
    name: shortSessionName(s.session_name) || `考试 ${s.session_id}`,
    fullName: s.session_name || `考试 ${s.session_id}`,
    position: student.exam_positions.find(p => p.session_id === s.session_id) ?? null,
  }))
}

function standingOf(student: TrainingOverviewStudent) {
  return student.standing?.[win.value] ?? null
}

const emptyTargets: StudentStandingTargets = {
  items: [], distribution: { weak: 0, unsteady: 0, stable: 0, insufficient: 0 },
}
const concernTiers: MasteryTier[] = ['weak', 'unsteady']
const otherTiers: MasteryTier[] = ['stable', 'insufficient']
const targetMap = computed(() => {
  const map = new Map<string, StudentStandingTargets>()
  const byKey = new Map(props.overview.nodes.map(node => [node.knowledge_key, node]))
  for (const node of props.overview.nodes) {
    if (node.in_volume === false || !isItem(node)) continue
    const chapterNode = byKey.get(node.chapter_key)
    const chapter = chapterNode ? shortNodeName(chapterNode) : '其他'
    for (const entry of node.students) {
      let t = map.get(entry.student_id)
      if (!t) {
        t = { items: [], distribution: { ...emptyTargets.distribution } }
        map.set(entry.student_id, t)
      }
      const tier = tierOf(entry.tier)
      t.items.push({ node, chapter, tier, evidence: entry })
      t.distribution[tier] += 1
    }
  }
  return map
})
function targetsOf(student: TrainingOverviewStudent): StudentStandingTargets {
  return targetMap.value.get(student.student_id) ?? emptyTargets
}

function attentionTiers(targets: StudentStandingTargets): MasteryTier[] {
  const { weak, unsteady } = targets.distribution
  return (weak || unsteady ? concernTiers : otherTiers).filter(tier => targets.distribution[tier] > 0)
}

const tierCounts = computed(() => {
  const counts = new Map<string, number>()
  for (const s of props.overview.students) {
    const tier = standingOf(s)?.tier ?? '__none__'
    counts.set(tier, (counts.get(tier) ?? 0) + 1)
  }
  return counts
})
const tierOptions = computed(() => [
  ...TIER_ORDER.map(tier => ({ value: tier, label: `${TIER_META[tier].label}（${tierCounts.value.get(tier) ?? 0} 人）` })),
  { value: '__none__', label: `场次不足（${tierCounts.value.get('__none__') ?? 0} 人）` },
])
const tierSummary = computed(() => {
  const selected = tierOptions.value.filter(option => tierFilter.value.has(option.value))
  return selected.length === 1 ? selected[0]!.label : `已选 ${selected.length} 个档次`
})
const conditionOptions = CONDS.map(([value, label]) => ({ value, label }))
const conditionSummary = computed(() => {
  const selected = CONDS.filter(([key]) => conds.value.has(key))
  return selected.length === 1 ? selected[0]![1].replace(/（.*$/, '') : `已选 ${selected.length} 项条件`
})
function filterValues(value: SelectValue): Set<string> {
  return new Set(Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [])
}

function passConds(student: TrainingOverviewStudent): boolean {
  const st = standingOf(student)
  const weakCount = targetsOf(student).distribution.weak
  for (const c of conds.value) {
    if (c === 'swing' && !((st?.swing ?? 0) >= SWING_BIG)) return false
    if (c === 'up' && !((st?.trend ?? 0) >= TREND_STEP)) return false
    if (c === 'down' && !((st?.trend ?? 0) <= -TREND_STEP)) return false
    if (c === 'weak' && weakCount === 0) return false
    if (c === 'preset' && !((st?.tier === 'upper' || st?.tier === 'lower') && weakCount > 0)) return false
  }
  return true
}

const scopedStudents = computed(() =>
  withRosterPinyin(props.overview.students, store.students).filter(s => {
    const st = standingOf(s)
    if (tierFilter.value.size && !tierFilter.value.has(st?.tier ?? '__none__')) return false
    if (!passConds(s)) return false
    return true
  })
)
const filtered = computed(() => scopedStudents.value.filter(student => matchesStudent(student, search.value)))
const rosterSummary = computed(() => summarizeStandingRoster(filtered.value.map(student => ({
  targets: targetsOf(student), standing: standingOf(student),
})), TREND_STEP))

const rows = computed(() => filtered.value.slice().sort((a, b) =>
  (sortValue(a) - sortValue(b)) * sortDir.value
  || a.student_code.localeCompare(b.student_code, 'zh')))
const selectedIndex = computed(() => rows.value.findIndex(student => student.student_id === selectedId.value))
const selectedStudent = computed(() => rows.value[selectedIndex.value] ?? null)
// 名单总览显示期间，先挂载一次已读好的首行档案，首次点选也能复用图表和控件。
const prepared = ref(false)
const inspectorStudent = computed(() => selectedStudent.value ?? (prepared.value ? rows.value[0] : null))
watch([rows, selectedIndex, portraits.revision], ([students, index], _, onCleanup) => {
  prepared.value = false
  let current = true
  let timer = window.setTimeout(() => {
    const next = portraits.prefetch(students[index + 1])
    portraits.prefetch(students[index < 0 ? 1 : index - 1])
    if (index < 0 && next) void next.request.then(view => {
      if (!current || !view) return
      prepared.value = true
      timer = window.setTimeout(() => { prepared.value = false }, next.expires - Date.now())
    }, () => { /* 预读失败不影响名单，点选时再读取。 */ })
  }, 20)
  onCleanup(() => {
    current = false
    window.clearTimeout(timer)
  })
}, { immediate: true })
function sortValue(s: TrainingOverviewStudent): number {
  const st = standingOf(s)
  if (sortKey.value === 'avg') return st?.percentile ?? Number.NEGATIVE_INFINITY
  if (sortKey.value === 'trend') return st?.trend ?? Number.NEGATIVE_INFINITY
  if (sortKey.value === 'stuck') return props.stuckCounts == null ? 0 : (props.stuckCounts[s.student_id] ?? -1)
  return targetsOf(s).distribution.weak
}
function toggleSort(key: 'avg' | 'trend' | 'weak' | 'stuck') {
  if (sortKey.value === key) sortDir.value *= -1
  else { sortKey.value = key; sortDir.value = -1 }
}
function sortOrder(key: 'avg' | 'trend' | 'weak' | 'stuck') {
  return sortKey.value === key ? (sortDir.value === 1 ? 'ascending' : 'descending') : 'none'
}

const rowItems = computed(() => {
  const items: Array<
    { type: 'divider'; key: string; label: string }
    | { type: 'student'; key: string; student: TrainingOverviewStudent; standing: ReturnType<typeof standingOf>; targets: StudentStandingTargets; stuck: number | null }
  > = []
  let lastTier: string | null = null
  for (const student of rows.value) {
    const standing = standingOf(student)
    if (sortKey.value === 'avg') {
      const tier = standing?.tier ?? '__none__'
      if (tier !== lastTier) {
        lastTier = tier
        items.push({ type: 'divider', key: 'tier-' + tier, label: tier === '__none__' ? '场次不足' : TIER_META[tier].label })
      }
    }
    items.push({ type: 'student', key: student.student_id, student, standing, targets: targetsOf(student), stuck: stuckCountOf(student) })
  }
  return items
})

const hasFilters = computed(() => Boolean(search.value.text || search.value.studentId || tierFilter.value.size || conds.value.size))
function clearFilters() {
  search.value = emptyStudentSearch
  tierFilter.value = new Set()
  conds.value = new Set()
}
const previousSelection = ref<Set<string> | null>(null)
const checkedInView = computed(() => filtered.value.filter(s => checked.value.has(s.student_id)).length)
function setChecked(ids: Set<string>) {
  previousSelection.value = checked.value
  checked.value = ids
}
function toggleStudentCheck(id: string) {
  const next = new Set(checked.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  setChecked(next)
}
function undoSelection() {
  if (previousSelection.value) checked.value = previousSelection.value
  previousSelection.value = null
}

function studentButton(id: string) {
  return tableCard.value?.querySelector<HTMLButtonElement>(`[data-standing-student="${CSS.escape(id)}"]`)
}

function stackedInspector() {
  const container = workspace.value
  const pane = container?.querySelector<HTMLElement>('#standing-student-inspector')
  return pane && container && pane.getBoundingClientRect().left === container.getBoundingClientRect().left ? pane : null
}

async function toggleStudent(id: string) {
  selectedId.value = selectedId.value === id ? null : id
  if (!selectedId.value) return
  await nextTick()
  const stacked = stackedInspector()
  if (stacked) stacked.scrollIntoView({ block: 'start' })
  else studentButton(id)?.focus({ preventScroll: true })
}

async function closeStudent() {
  const id = selectedId.value
  const stacked = stackedInspector() !== null
  selectedId.value = null
  await nextTick()
  if (id) studentButton(id)?.focus({ preventScroll: !stacked })
}

async function moveStudent(direction: -1 | 1) {
  const student = rows.value[selectedIndex.value + direction]
  if (!student) return
  selectedId.value = student.student_id
  await nextTick()
  if (!stackedInspector()) studentButton(student.student_id)?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
}

function stuckCountOf(student: TrainingOverviewStudent): number | null {
  if (props.stuckCounts == null) return null
  const value = props.stuckCounts[student.student_id]
  return value === undefined ? null : value
}
function openStuckChain(student: TrainingOverviewStudent) {
  openStudentStuckChain(student.student_id)
}
function inspectTarget(key: string) {
  void router.replace({ query: { ...route.query, view: 'students', focus: key }, hash: route.hash })
}
function openTarget(student: TrainingOverviewStudent, node: TrainingOverviewNode) {
  if (node.kind !== 'type') {
    inspectTarget(node.knowledge_key)
    return
  }
  detailStudent.value = student
  detailTarget.value = node.knowledge_key
  detailTargetLabel.value = node.display_name
  detailOpen.value = true
}
function toggleFiltered() {
  const next = new Set(checked.value)
  const allChecked = checkedInView.value === filtered.value.length
  for (const { student_id: id } of filtered.value) {
    if (allChecked) next.delete(id)
    else next.add(id)
  }
  setChecked(next)
}
function trainSelected() {
  const ids = [...checked.value]
  if (!ids.length) return
  saveEvidenceScope(semesterEvidenceQuery(
    { mode: 'selected', student_ids: ids }, curriculum.selectedVolumeId))
  void router.push({ name: 'training', query: { mode: 'setup' } })
}

watch([() => store.scopeSelection, () => curriculum.selectedVolumeId], () => {
  checked.value = new Set()
  previousSelection.value = null
  selectedId.value = null
})
watch(() => route.query.student, (id) => {
  if (typeof id !== 'string' || !id) return
  const student = props.overview.students.find(s => s.student_id === id)
  if (!student) return
  tierFilter.value = new Set()
  conds.value = new Set()
  search.value = { text: student.student_name, studentId: student.student_id }
  selectedId.value = id
}, { immediate: true })
</script>
<template>
  <div class="standing-view">
    <div v-memo="[sessions, win, tierOptions, tierFilter, conds, search, scopedStudents, rows.length]"
      class="card standing-filters" role="group" aria-label="学生筛选">
      <div v-if="sessions.length > 3" class="standing-filter-field">
        <span class="standing-filter-label">位次范围</span>
        <TSelect v-select-input :value="win" class="app-select standing-window-select" aria-label="位次范围" placeholder="位次范围"
          :options="[{ value: 'semester', label: `本学期全部（${sessions.length} 场）` }, { value: 'recent', label: '最近 3 场' }]"
          @change="value => { if (value === 'semester' || value === 'recent') win = value }" />
      </div>
      <div class="standing-filter-field">
        <span class="standing-filter-label">档次<AppHelpTooltip label="档次计算说明"><p>档次按全部学生同卷位次计算，切换班级不改变档次。</p></AppHelpTooltip></span>
        <TSelect v-select-input :value="[...tierFilter]" :value-display="tierFilter.size ? tierSummary : undefined"
          :options="tierOptions" multiple clearable class="app-select standing-tier-select" aria-label="学生档次"
          placeholder="全部档次" panel-bottom-content="多选时满足任一档次。"
          @change="tierFilter = filterValues($event)" />
      </div>
      <div class="standing-filter-field">
        <span class="standing-filter-label">条件</span>
        <TSelect v-select-input :value="[...conds]" :value-display="conds.size ? conditionSummary : undefined"
          :options="conditionOptions" multiple clearable class="app-select standing-condition-select" aria-label="学生筛选条件"
          placeholder="全部条件" panel-bottom-content="多选时须同时满足。" @change="conds = filterValues($event)" />
      </div>
      <StudentSearchInput v-model="search" class="standing-search" label="搜索学情学生" :students="scopedStudents" />
      <span class="standing-result-count">显示 {{ rows.length }} 人</span>
    </div>

    <div ref="standingWorkspace" class="standing-workspace">
      <div class="standing-list">
        <div ref="standingTableCard" class="card standing-table-card"
          @keydown="moveInList($event, '[data-standing-student]')" @keydown.esc="selectedStudent && closeStudent()">
          <table class="standing-table">
            <thead><tr>
              <th aria-label="选择学生"><TCheckbox aria-label="全选当前筛选结果" :disabled="!rows.length"
                :checked="rows.length > 0 && checkedInView === rows.length" :indeterminate="checkedInView > 0 && checkedInView < rows.length"
                @change="toggleFiltered" /></th><th>学生</th><th>班级</th><th>档次</th>
              <th class="is-sortable" :aria-sort="sortOrder('avg')">
                <AppButton variant="ghost" size="small" aria-label="按位置排序" @click="toggleSort('avg')">位置<span v-if="sortKey === 'avg'" aria-hidden="true">{{ sortDir === 1 ? ' ▲' : ' ▼' }}</span><span v-else aria-hidden="true"> ↕</span></AppButton>
              </th>
              <th>各场走势</th>
              <th class="is-sortable" :aria-sort="sortOrder('trend')">
                <AppButton variant="ghost" size="small" aria-label="按最近走势排序" @click="toggleSort('trend')">最近<span v-if="sortKey === 'trend'" aria-hidden="true">{{ sortDir === 1 ? ' ▲' : ' ▼' }}</span><span v-else aria-hidden="true"> ↕</span></AppButton>
              </th>
              <th class="is-sortable" :aria-sort="sortOrder('weak')">
                <AppButton variant="ghost" size="small" :aria-label="`按${weakTargetLabel}数量排序`" :title="`按${weakTargetLabel}数量排序`" @click="toggleSort('weak')">学情关注<span v-if="sortKey === 'weak'" aria-hidden="true">{{ sortDir === 1 ? ' ▲' : ' ▼' }}</span><span v-else aria-hidden="true"> ↕</span></AppButton>
              </th>
              <th class="is-sortable" :aria-sort="sortOrder('stuck')">
                <AppButton variant="ghost" size="small" title="本学期至少在 2 道小问独立失分的关键步骤数，点数字查看卡点溯源" aria-label="按反复卡点数量排序" @click="toggleSort('stuck')">反复卡点<span v-if="sortKey === 'stuck'" aria-hidden="true">{{ sortDir === 1 ? ' ▲' : ' ▼' }}</span><span v-else aria-hidden="true"> ↕</span></AppButton>
              </th>
            </tr></thead>
            <tbody>
              <tr v-if="!rows.length"><td colspan="9">
                <StatePanel kind="empty" compact :title="hasFilters ? '没有符合筛选条件的学生' : '当前班级范围内没有学生'">
                  <template v-if="hasFilters" #actions>
                    <AppButton size="small" variant="secondary" @click="clearFilters">清除档次、条件和搜索</AppButton>
                  </template>
                </StatePanel>
              </td></tr>
              <tr v-for="item in rowItems" :key="item.key" v-memo="[item, selectedId === item.key, checked.has(item.key)]"
                :class="item.type === 'divider' ? 'standing-divider' : { 'standing-row': true, 'is-open': selectedId === item.key, 'is-checked': checked.has(item.key) }"
                @pointerenter="item.type === 'student' && portraits.hover(item.student)" @pointerleave="portraits.hover()"
                @pointerdown="item.type === 'student' && portraits.prefetch(item.student)"
                @click="item.type === 'student' && toggleStudent(item.key)">
                <td v-if="item.type === 'divider'" colspan="9">{{ item.label }}</td>
                <template v-else>
                  <td @click.stop><TCheckbox :checked="checked.has(item.student.student_id)" :aria-label="`选择 ${item.student.student_name}`" @change="toggleStudentCheck(item.student.student_id)" /></td>
                  <td class="standing-name">
                    <AppButton variant="ghost" size="small" class="standing-student-toggle"
                      :data-standing-student="item.student.student_id"
                      title="上下键切换学生，Esc 关闭档案"
                      :aria-label="`${selectedId === item.student.student_id ? '关闭' : '查看'}${item.student.student_name}的学情档案`"
                      :aria-expanded="selectedId === item.student.student_id"
                      :aria-controls="selectedId === item.student.student_id ? 'standing-student-inspector' : undefined"
                      @click.stop="toggleStudent(item.student.student_id)">
                      <span class="standing-student-identity"><strong>{{ item.student.student_name }}</strong><small>{{ item.student.student_code }}</small></span>
                    </AppButton>
                  </td>
                  <td class="standing-class">{{ formatClassName(item.student.class_id) }}</td>
                  <td><span v-if="item.standing?.tier" class="standing-tier" :class="`is-${item.standing.tier}`">{{ TIER_META[item.standing.tier].label }}</span>
                    <span v-else class="standing-tier is-none">场次不足</span></td>
                  <td class="standing-pos">
                    <span v-if="item.standing?.percentile != null"
                      :title="`第 ${item.standing.rank} / ${item.standing.ranked_count} 名 · 平均超过 ${Math.round(item.standing.percentile * 100)}% 的同学`">
                      <span class="pos-rank">第{{ item.standing.rank }}</span>
                    </span>
                    <span v-else class="standing-muted">—</span>
                  </td>
                  <td><span class="standing-sparkline" v-html="standingSparkline(pointsOf(item.student))"></span></td>
                  <td><div v-if="item.standing?.trend != null" class="standing-trend">
                      <span v-if="item.standing.trend >= TREND_STEP" class="trend-up">↑ +{{ Math.round(item.standing.trend * 100) }}</span>
                      <span v-else-if="item.standing.trend <= -TREND_STEP" class="trend-down">↓ {{ Math.round(item.standing.trend * 100) }}</span>
                      <span v-else class="standing-muted">持平</span>
                      <span v-if="item.standing.swing != null && item.standing.swing >= SWING_BIG" class="warn-badge"
                        :title="`最好与最差一场位次相差 ${Math.round(item.standing.swing * 100)} 个点`">波动大</span>
                    </div><span v-else class="standing-muted">—</span></td>
                  <td class="standing-coverage">
                    <template v-if="item.targets.items.length">
                      <div class="standing-attention"><span v-for="tier in attentionTiers(item.targets)" :key="tier" :class="`is-${tier}`">
                        {{ TIER_LABELS[tier] }} <strong>{{ item.targets.distribution[tier] }}</strong>
                      </span></div>
                      <small class="standing-evidence">有作答 {{ item.targets.items.length }} 项</small>
                    </template>
                    <span v-else class="standing-muted">暂无{{ targetLabel }}作答</span>
                  </td>
                  <td><button type="button" class="standing-stuck app-text-action" :aria-label="`查看 ${item.student.student_name} 的卡点溯源`" @click.stop="openStuckChain(item.student)">
                      <template v-if="item.stuck === null">—</template>
                      <b v-else class="weaknum" :class="{ zero: !item.stuck }">{{ item.stuck }}</b>
                    </button></td>
                </template>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="standing-select-bar">
          <span role="status" v-if="checked.size">已选 {{ checked.size }} 人<template v-if="checked.size > checkedInView"> · {{ checked.size - checkedInView }} 人不在筛选结果中</template></span>
          <span v-else>勾选学生可出训练</span>
          <AppButton variant="ghost" size="small" :disabled="!checked.size" @click="setChecked(new Set())">清空勾选</AppButton>
          <AppButton variant="ghost" size="small" :disabled="!previousSelection" @click="undoSelection">撤销</AppButton>
          <AppButton size="small" variant="primary" :disabled="!checked.size" @click="trainSelected">给这些学生出训练</AppButton>
        </div>
      </div>
      <StudentStandingInspector
        v-if="inspectorStudent"
        :inert="!selectedStudent"
        :student="inspectorStudent"
        :standing="standingOf(inspectorStudent)"
        :targets="targetsOf(inspectorStudent)"
        :target-label="targetLabel"
        :points="pointsOf(inspectorStudent)"
        :index="Math.max(0, selectedIndex)"
        :total="rows.length"
        :stuck-count="stuckCountOf(inspectorStudent)"
        @close="closeStudent"
        @move="moveStudent"
        @target="node => selectedStudent && openTarget(selectedStudent, node)"
        @stuck="selectedStudent && openStuckChain(selectedStudent)"
      />
      <StudentStandingSummary v-if="!selectedStudent" @open-target="inspectTarget" :summary="rosterSummary" :target-label="targetLabel" :exam-scope="examWindowLabel" />
    </div>

    <StudentQuickView v-model:open="detailOpen" :student="detailStudent" :initial-target="detailTarget" :initial-label="detailTargetLabel" />
  </div>
</template>

<style scoped>
.standing-student[inert] { visibility: hidden; }
@container (width > 1080px) {
  .standing-workspace > .standing-inspector { grid-area: 1 / 2; }
}
@container (max-width: 1080px) {
  .standing-student[inert] { display: none; }
}
.standing-student-toggle {
  height: auto;
  min-height: var(--control-height-small);
  max-width: 100%;
  padding-inline: 0;
  color: var(--color-accent-active);
}

.standing-student-identity {
  display: flex;
  flex-direction: column;
  align-items: baseline;
  line-height: var(--line-height-tight);
  text-align: left;
}
.standing-stuck {
  border: 0;
  background: transparent;
  color: inherit;
  font: inherit;
  cursor: pointer;
}
.standing-stuck:hover .weaknum { text-decoration: underline; }
</style>
