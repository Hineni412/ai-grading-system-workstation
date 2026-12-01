<script setup lang="ts">
import { vSelectInput } from '../../lib/utils'
import { Checkbox as TCheckbox, type SelectValue } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, ref, watch } from 'vue'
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
import { STANDING_TIER_META as TIER_META, shortNodeName, tierOf } from './model'
import { isItem } from './metrics'
import { standingDetailChart, standingSparkline, type StandingChartPoint } from './standing-chart'
import { saveEvidenceScope, semesterEvidenceQuery } from '../../features/evidence-scope/session'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { useMasteryOverviewStore } from '../../stores/mastery-overview'
import StudentSearchInput from '../students/StudentSearchInput.vue'
import { emptyStudentSearch, matchesStudent, withRosterPinyin, type StudentSearchFilter } from '../../utils/student-search'

const SWING_BIG = 0.3
const TREND_STEP = 0.15
const WEAK_GROUP_PREVIEW = 6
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

const win = ref<'semester' | 'recent'>('semester')
const tierFilter = ref(new Set<string>())
const conds = ref(new Set<string>())
const search = ref<StudentSearchFilter<string>>(emptyStudentSearch)
const sortKey = ref<'avg' | 'trend' | 'weak' | 'stuck'>('avg')
const sortDir = ref(-1)
const checked = ref(new Set<string>())
const expanded = ref(new Set<string>())
const weakExpanded = ref(new Set<string>())
const detailOpen = ref(false)
const detailStudent = ref<TrainingOverviewStudent | null>(null)
const detailTarget = ref('')

const sessions = computed(() => {
  const names = new Map((props.overview.exam_scope.sessions ?? [])
    .map(s => [s.session_id, s.session_name]))
  const source = props.overview.students.find(s => s.exam_positions.length)
  return (source?.exam_positions ?? [])
    .map(p => ({ session_id: p.session_id, session_name: names.get(p.session_id) ?? '' }))
})
const windowSessions = computed(() =>
  win.value === 'recent' ? sessions.value.slice(-3) : sessions.value)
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
    name: shortSessionName(s.session_name),
    position: student.exam_positions.find(p => p.session_id === s.session_id) ?? null,
  }))
}

function standingOf(student: TrainingOverviewStudent) {
  return student.standing?.[win.value] ?? null
}

type WeakEntry = { node: TrainingOverviewNode; mastery: number }
type WeakTargets = { weak: WeakEntry[]; unsteady: WeakEntry[]; evidence: number; chapters: Map<string, number> }
const detailTiers = ['weak', 'unsteady'] as const
const nodeByKey = computed(() => new Map(props.overview.nodes.map(n => [n.knowledge_key, n])))
function chapterName(node: TrainingOverviewNode): string {
  const chapter = nodeByKey.value.get(node.chapter_key)
  return chapter ? shortNodeName(chapter) : '其他'
}
const targetMap = computed(() => {
  const map = new Map<string, WeakTargets>()
  for (const node of props.overview.nodes) {
    if (node.in_volume === false || !isItem(node)) continue
    const chapter = chapterName(node)
    for (const entry of node.students) {
      let t = map.get(entry.student_id)
      if (!t) { t = { weak: [], unsteady: [], evidence: 0, chapters: new Map<string, number>() }; map.set(entry.student_id, t) }
      t.evidence += 1
      t.chapters.set(chapter, (t.chapters.get(chapter) ?? 0) + 1)
      const tier = tierOf(entry.tier)
      if (tier === 'weak' || tier === 'unsteady') t[tier].push({ node, mastery: entry.mastery })
    }
  }
  for (const t of map.values()) {
    for (const tier of detailTiers) t[tier].sort((a, b) => a.mastery - b.mastery)
  }
  return map
})
function targetsOf(student: TrainingOverviewStudent): WeakTargets {
  return targetMap.value.get(student.student_id)
    ?? { weak: [], unsteady: [], evidence: 0, chapters: new Map<string, number>() }
}
function weakPreview(student: TrainingOverviewStudent): string {
  const weak = targetsOf(student).weak
  return weak.slice(0, 2).map(w => shortNodeName(w.node)).join('、') + (weak.length > 2 ? ' 等' : '')
}

type WeakGroup = { name: string; key: string; open: boolean; total: number; evidence: number; items: WeakEntry[] }
function weakGroups(student: TrainingOverviewStudent, tier: typeof detailTiers[number]): WeakGroup[] {
  const targets = targetsOf(student)
  const groups = new Map<string, WeakEntry[]>()
  for (const item of targets[tier]) {
    const name = chapterName(item.node)
    groups.set(name, [...(groups.get(name) ?? []), item])
  }
  return [...groups].map(([name, all]) => {
    const key = `${student.student_id}|${tier}|${name}`
    const open = weakExpanded.value.has(key)
    return {
      name, key, open, total: all.length,
      evidence: targets.chapters.get(name) ?? 0,
      items: open ? all : all.slice(0, WEAK_GROUP_PREVIEW),
    }
  })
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
  const weakCount = targetsOf(student).weak.length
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

const rows = computed(() => filtered.value.slice().sort((a, b) =>
  (sortValue(a) - sortValue(b)) * sortDir.value
  || a.student_code.localeCompare(b.student_code, 'zh')))
function sortValue(s: TrainingOverviewStudent): number {
  const st = standingOf(s)
  if (sortKey.value === 'avg') return st?.percentile ?? Number.NEGATIVE_INFINITY
  if (sortKey.value === 'trend') return st?.trend ?? Number.NEGATIVE_INFINITY
  if (sortKey.value === 'stuck') return props.stuckCounts == null ? 0 : (props.stuckCounts[s.student_id] ?? -1)
  return targetsOf(s).weak.length
}
function toggleSort(key: 'avg' | 'trend' | 'weak' | 'stuck') {
  if (sortKey.value === key) sortDir.value *= -1
  else { sortKey.value = key; sortDir.value = -1 }
}
function sortOrder(key: 'avg' | 'trend' | 'weak' | 'stuck') {
  return sortKey.value === key ? (sortDir.value === 1 ? 'ascending' : 'descending') : 'none'
}

function tierOfStudent(s: TrainingOverviewStudent): StandingTier | null {
  return standingOf(s)?.tier ?? null
}

const rowItems = computed(() => {
  const items: Array<{ type: 'divider'; label: string } | { type: 'student'; student: TrainingOverviewStudent }> = []
  let lastTier: string | null = null
  for (const student of rows.value) {
    if (sortKey.value === 'avg') {
      const tier = tierOfStudent(student) ?? '__none__'
      if (tier !== lastTier) {
        lastTier = tier
        items.push({ type: 'divider', label: tier === '__none__' ? '场次不足' : TIER_META[tier as StandingTier].label })
      }
    }
    items.push({ type: 'student', student })
  }
  return items
})

function toggle(set: Set<string>, key: string) {
  if (set.has(key)) set.delete(key)
  else set.add(key)
}

function stuckCountOf(student: TrainingOverviewStudent): number | null {
  if (props.stuckCounts == null) return null
  const value = props.stuckCounts[student.student_id]
  return value === undefined ? null : value
}
function openStuckChain(student: TrainingOverviewStudent) {
  openStudentStuckChain(student.student_id)
}
function openTarget(student: TrainingOverviewStudent, node: TrainingOverviewNode) {
  if (node.kind !== 'type') {
    void router.push({ name: 'knowledge-overview', query: { view: 'types', focus: node.knowledge_key } })
    return
  }
  detailStudent.value = student
  detailTarget.value = node.knowledge_key
  detailOpen.value = true
}
function selectAllFiltered() {
  const next = new Set(checked.value)
  for (const s of filtered.value) next.add(s.student_id)
  checked.value = next
}
function trainSelected() {
  const ids = [...checked.value]
  if (!ids.length) return
  saveEvidenceScope(semesterEvidenceQuery(
    { mode: 'selected', student_ids: ids }, curriculum.selectedVolumeId))
  void router.push({ name: 'training', query: { mode: 'setup' } })
}

watch(() => store.scopeSelection, () => {
  checked.value = new Set()
})
watch(() => route.query.student, (id) => {
  if (typeof id !== 'string' || !id) return
  const student = props.overview.students.find(s => s.student_id === id)
  if (!student) return
  tierFilter.value = new Set()
  conds.value = new Set()
  search.value = { text: student.student_name, studentId: student.student_id }
  expanded.value = new Set([id])
}, { immediate: true })
</script>
<template>
  <div class="standing-view">
    <div class="card standing-filters" role="group" aria-label="学生筛选">
      <div v-if="sessions.length > 3" class="standing-filter-field">
        <span class="standing-filter-label">考试范围</span>
        <TSelect v-select-input :value="win" class="app-select standing-window-select" aria-label="考试范围" placeholder="考试范围"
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

    <div class="card standing-table-card">
      <table class="standing-table">
        <thead><tr>
          <th></th><th>学生</th><th>班</th><th>档次</th>
          <th class="is-sortable" :aria-sort="sortOrder('avg')">
            <AppButton variant="ghost" size="small" aria-label="按位置排序" @click="toggleSort('avg')">位置<span v-if="sortKey === 'avg'" aria-hidden="true">{{ sortDir === 1 ? ' ▲' : ' ▼' }}</span><span v-else aria-hidden="true"> ↕</span></AppButton>
          </th>
          <th>各场走势</th>
          <th class="is-sortable" :aria-sort="sortOrder('trend')">
            <AppButton variant="ghost" size="small" aria-label="按最近走势排序" @click="toggleSort('trend')">最近<span v-if="sortKey === 'trend'" aria-hidden="true">{{ sortDir === 1 ? ' ▲' : ' ▼' }}</span><span v-else aria-hidden="true"> ↕</span></AppButton>
          </th>
          <th class="is-sortable" :aria-sort="sortOrder('weak')">
            <AppButton variant="ghost" size="small" :aria-label="`按${weakTargetLabel}数量排序`" @click="toggleSort('weak')">{{ weakTargetLabel }}<span v-if="sortKey === 'weak'" aria-hidden="true">{{ sortDir === 1 ? ' ▲' : ' ▼' }}</span><span v-else aria-hidden="true"> ↕</span></AppButton>
          </th>
          <th class="is-sortable" :aria-sort="sortOrder('stuck')">
            <AppButton variant="ghost" size="small" title="本学期同一关键步骤或知识点在至少 2 道小问独立失分的个数，点数字看卡点链路" aria-label="按反复卡点数量排序" @click="toggleSort('stuck')">反复卡点<span v-if="sortKey === 'stuck'" aria-hidden="true">{{ sortDir === 1 ? ' ▲' : ' ▼' }}</span><span v-else aria-hidden="true"> ↕</span></AppButton>
          </th>
        </tr></thead>
        <tbody>
          <tr v-if="!rows.length"><td colspan="9"><StatePanel kind="empty" compact title="当前筛选条件下没有匹配的学生。" /></td></tr>
          <template v-for="item in rowItems" :key="item.type === 'divider' ? 'd-' + item.label : item.student.student_id">
            <tr v-if="item.type === 'divider'" class="standing-divider"><td colspan="9">{{ item.label }}</td></tr>
            <template v-else>
              <tr class="standing-row" :class="{ 'is-open': expanded.has(item.student.student_id), 'is-checked': checked.has(item.student.student_id) }"
                @click="toggle(expanded, item.student.student_id)">
                <td @click.stop><TCheckbox :checked="checked.has(item.student.student_id)" :aria-label="`选择 ${item.student.student_name}`" @change="toggle(checked, item.student.student_id)" /></td>
                <td class="standing-name">
                  <AppButton variant="disclosure" size="small" class="standing-student-toggle"
                    :aria-label="`${expanded.has(item.student.student_id) ? '收起' : '展开'}${item.student.student_name}的学情详情`"
                    :aria-expanded="expanded.has(item.student.student_id)"
                    @click.stop="toggle(expanded, item.student.student_id)">
                    <span class="standing-student-identity"><strong>{{ item.student.student_name }}</strong><small>{{ item.student.student_code }}</small></span>
                  </AppButton>
                </td>
                <td>{{ item.student.class_id ? (/^\d+$/.test(item.student.class_id) ? item.student.class_id + ' 班' : item.student.class_id) : '—' }}</td>
                <td><span v-if="tierOfStudent(item.student)" class="standing-tier" :class="`is-${tierOfStudent(item.student)}`">{{ TIER_META[tierOfStudent(item.student)!].label }}</span>
                  <span v-else class="standing-tier is-none">场次不足</span></td>
                <td class="standing-pos">
                  <template v-if="standingOf(item.student)?.percentile != null">
                    <span class="pos-track" :title="`第 ${standingOf(item.student)!.rank} / ${standingOf(item.student)!.ranked_count} 名 · 平均超过 ${Math.round(standingOf(item.student)!.percentile! * 100)}% 的同学`">
                      <i class="pos-dot" :style="{ left: `${(standingOf(item.student)!.percentile! * 100).toFixed(1)}%` }"></i></span>
                    <span class="pos-rank">第{{ standingOf(item.student)!.rank }}</span>
                  </template>
                  <span v-else class="standing-muted">—</span>
                </td>
                <td><span class="standing-sparkline" v-html="standingSparkline(pointsOf(item.student))"></span></td>
                <td><template v-if="standingOf(item.student)">
                    <span v-if="(standingOf(item.student)!.trend ?? 0) >= TREND_STEP" class="trend-up">↑ +{{ Math.round(standingOf(item.student)!.trend! * 100) }}</span>
                    <span v-else-if="(standingOf(item.student)!.trend ?? 0) <= -TREND_STEP" class="trend-down">↓ {{ Math.round(standingOf(item.student)!.trend! * 100) }}</span>
                    <span v-else class="standing-muted">持平</span>
                    <span v-if="(standingOf(item.student)!.swing ?? 0) >= SWING_BIG" class="warn-badge"
                      :title="`最好与最差一场位次相差 ${Math.round(standingOf(item.student)!.swing! * 100)} 个点`">波动大</span>
                  </template><span v-else class="standing-muted">—</span></td>
                <td><span class="weak-bar-wrap"
                    :title="targetsOf(item.student).weak.length ? '明显薄弱：' + targetsOf(item.student).weak.slice(0, 5).map(w => shortNodeName(w.node)).join('、') + (targetsOf(item.student).weak.length > 5 ? ` 等 ${targetsOf(item.student).weak.length} 项` : '') + ` · 还不稳 ${targetsOf(item.student).unsteady.length} 项` : '暂无明显薄弱项'">
                    <b class="weaknum" :class="{ zero: !targetsOf(item.student).weak.length }">{{ targetsOf(item.student).weak.length }}</b>
                    <span v-if="targetsOf(item.student).weak.length" class="weaknames">{{ weakPreview(item.student) }}</span>
                  </span></td>
                <td><button type="button" class="standing-stuck app-text-action" :aria-label="`查看 ${item.student.student_name} 的卡点链路`" @click.stop="openStuckChain(item.student)">
                    <template v-if="stuckCountOf(item.student) === null">—</template>
                    <b v-else class="weaknum" :class="{ zero: !stuckCountOf(item.student) }">{{ stuckCountOf(item.student) }}</b>
                  </button></td>
              </tr>
              <Transition name="fx-disclosure">
                <tr v-if="expanded.has(item.student.student_id)" class="standing-detail-row fx-disclosure-row"><td colspan="9">
                  <div class="detail-grid fx-disclosure-cell">
                    <div class="chart-box"><h4>各场位置（当前考试范围）</h4><span v-html="standingDetailChart(pointsOf(item.student))"></span></div>
                    <div class="weak-box">
                      <div v-for="tier in detailTiers" :key="tier">
                        <h4 v-if="tier === 'weak' || targetsOf(item.student)[tier].length">{{ tier === 'weak' ? '明显薄弱' : '还不稳' }} {{ targetsOf(item.student)[tier].length }}</h4>
                        <div v-for="group in weakGroups(item.student, tier)" :key="group.key">
                          <div class="chap-label">{{ group.name }} · {{ group.total }} / {{ group.evidence }} 项</div>
                          <TransitionGroup name="fx-disclosure">
                            <button v-for="w in group.items" :key="w.node.knowledge_key" type="button" class="mchip"
                              :title="`掌握度 ${Math.round(w.mastery * 100)}% · ${w.node.kind === 'type' ? '查看该生错题和同题型题目' : '查看学情详情'}`"
                              :style="tier === 'unsteady' ? { background: 'var(--color-warning-subtle)', color: 'var(--color-warning)' } : { background: `rgba(179,64,42,${(Math.min(0.88, Math.max(0.2, 0.2 + (0.5 - w.mastery) / 0.5 * 0.7))).toFixed(2)})`, color: Math.min(0.88, Math.max(0.2, 0.2 + (0.5 - w.mastery) / 0.5 * 0.7)) > 0.5 ? '#fff' : 'var(--color-danger)' }"
                              @click.stop="openTarget(item.student, w.node)">{{ shortNodeName(w.node) }}</button>
                          </TransitionGroup>
                          <button :aria-expanded="group.open" v-if="group.total > WEAK_GROUP_PREVIEW" type="button" class="link-btn2 app-disclosure app-disclosure--caret"
                            @click.stop="toggle(weakExpanded, group.key)">{{ group.open ? '收起' : `还有 ${group.total - WEAK_GROUP_PREVIEW} 项` }}</button>
                        </div>
                      </div>
                      <button type="button" class="link-btn2 app-text-action" @click.stop="openStuckChain(item.student)">看卡点链路</button>
                    </div>
                  </div>
                </td></tr>
              </Transition>
            </template>
          </template>

        </tbody>
      </table>
    </div>

    <div v-if="checked.size" class="standing-select-bar">
      <span>已选 {{ checked.size }} 人</span>
      <AppButton variant="ghost" size="small" @click="selectAllFiltered">全选当前筛选结果</AppButton>
      <AppButton variant="primary" @click="trainSelected">给这些学生出训练</AppButton>
      <AppButton variant="ghost" size="small" @click="checked = new Set()">清空</AppButton>
    </div>
    <StudentQuickView v-model:open="detailOpen" :student="detailStudent" :initial-target="detailTarget" />
  </div>
</template>

<style scoped>
.standing-student-toggle {
  height: auto;
  padding: 0;
}

.standing-student-identity {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  line-height: var(--line-height-body);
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
