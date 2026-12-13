<script setup lang="ts">
import AppIconButton from '../design-system/AppIconButton.vue'
import { vSelectInput } from '../../lib/utils'
import { Option as TOption, Checkbox as TCheckbox } from 'tdesign-vue-next'
import TSelect from '../design-system/AppSelect.vue'
import { computed, ref, watch } from 'vue'
import { Info } from '@lucide/vue'
import { trainingTargetNodeKinds, type TrainingReadDiagnosis, type TrainingReadStudent, type StandingTier } from '../../api/training'
import { STANDING_TIER_META } from '../knowledge-overview/model'
import { moveInList } from '../../features/training/list-navigation'
import AppButton from '../design-system/AppButton.vue'
import AppClassFilter from '../design-system/AppClassFilter.vue'
import { formatClassName as classLabel } from '../../utils/class-label'
import StatePanel from '../design-system/StatePanel.vue'
import StudentSearchInput from '../students/StudentSearchInput.vue'
import type { StudentSummary } from '../../api/students'
import { emptyStudentSearch, matchesStudent, withRosterPinyin, type StudentSearchFilter } from '../../utils/student-search'

const props = withDefaults(defineProps<{ diagnosis: TrainingReadDiagnosis | null; loadFailed?: boolean; roster: StudentSummary[]; classes?: string[]; selectedClass?: string;
  scoreMin?: number | null; scoreMax?: number | null; tiers?: Map<string, StandingTier>; canUndo?: boolean }>(), { selectedClass: '', scoreMin: null, scoreMax: null })
const selected = defineModel<string[]>({ required: true })
const emit = defineEmits<{ 'show-student': [student: TrainingReadStudent]; 'select-class': [name: string]; undo: [];
  'score-range': [min: number | null, max: number | null]; filtered: [ids: string[]] }>()
const search = ref<StudentSearchFilter<string>>(emptyStudentSearch)
const onlyWeak = ref(false)
const tierFilter = ref<StandingTier[]>([])
const tierOptions = ['top', 'upper', 'lower', 'support'] as const
function toggleTier(tier: StandingTier) {
  tierFilter.value = tierFilter.value.includes(tier) ? tierFilter.value.filter(value => value !== tier) : [...tierFilter.value, tier]
}
const sort = ref<'class' | 'scoreAsc' | 'scoreDesc' | 'weak'>('class')
const minimum = ref(''), maximum = ref(''), rangeError = ref('')
const customOpen = ref(false)
const anchor = ref<string | null>(null)
watch([() => props.scoreMin, () => props.scoreMax], ([min, max]) => {
  minimum.value = min == null ? '' : String(Math.round(min * 100))
  maximum.value = max == null ? '' : String(Math.round(max * 100))
}, { immediate: true })
const classes = computed(() => props.classes ?? [...new Set((props.diagnosis?.students ?? []).map(student => student.class_id).filter(Boolean))]
  .sort((a, b) => a.localeCompare(b, 'zh-CN', { numeric: true })))
const counts = computed(() => {
  const kinds = new Map((props.diagnosis?.knowledge_catalog ?? []).map(node => [node.knowledge_key, node.node_kind]))
  const listed = trainingTargetNodeKinds(props.diagnosis?.target_kind)
  return new Map((props.diagnosis?.students ?? []).map(student => [student.student_id, new Set(student.weak_points
    .filter(point => point.tier === 'weak' && listed.includes(kinds.get(point.knowledge_key) ?? ''))
    .map(point => point.knowledge_key)).size]))
})
const duplicateNames = computed(() => {
  const seen = new Set<string>()
  const duplicated = new Set<string>()
  for (const student of props.diagnosis?.students ?? []) {
    if (seen.has(student.student_name)) duplicated.add(student.student_name)
    else seen.add(student.student_name)
  }
  return duplicated
})
function currentScore(student: TrainingReadStudent) {
  return student.score_rate_source === 'current_exam' && typeof student.score_rate === 'number' ? student.score_rate : null
}
function compareIdentity(left: TrainingReadStudent, right: TrainingReadStudent) {
  return left.class_id.localeCompare(right.class_id, 'zh-CN', { numeric: true })
    || left.student_code.localeCompare(right.student_code, 'zh-CN', { numeric: true })
    || left.student_id.localeCompare(right.student_id)
}
const scopedStudents = computed(() => withRosterPinyin<TrainingReadStudent>(props.diagnosis?.students ?? [], props.roster).filter(student => {
  const score = currentScore(student)
  return (!props.selectedClass || student.class_id === props.selectedClass)
    && (!onlyWeak.value || (counts.value.get(student.student_id) ?? 0) > 0)
    && (!tierFilter.value.length || tierFilter.value.includes(props.tiers?.get(student.student_id) as StandingTier))
    && (props.scoreMin == null || (score != null && score >= props.scoreMin))
    && (props.scoreMax == null || (score != null && score <= props.scoreMax))
}).sort((left, right) => {
  if (sort.value === 'weak') return (counts.value.get(right.student_id) ?? 0) - (counts.value.get(left.student_id) ?? 0)
    || (currentScore(left) ?? 2) - (currentScore(right) ?? 2) || compareIdentity(left, right)
  if (sort.value === 'scoreAsc') return (currentScore(left) ?? 2) - (currentScore(right) ?? 2) || compareIdentity(left, right)
  if (sort.value === 'scoreDesc') return (currentScore(right) ?? -1) - (currentScore(left) ?? -1) || compareIdentity(left, right)
  return compareIdentity(left, right)
}))
const filtered = computed(() => scopedStudents.value.filter(student => matchesStudent(student, search.value)))
const hiddenCount = computed(() => {
  const ids = new Set(filtered.value.map(student => student.student_id))
  return selected.value.filter(id => !ids.has(id)).length
})
const hasFilters = computed(() => Boolean(search.value.text || search.value.studentId || onlyWeak.value || tierFilter.value.length
  || props.scoreMin != null || props.scoreMax != null))
function clearFilters() {
  search.value = emptyStudentSearch
  tierFilter.value = []
  onlyWeak.value = false
  preset('', '')
}
watch(filtered, list => emit('filtered', list.map(student => student.student_id)), { immediate: true })
const rosterGroups = computed(() => {
  if (sort.value !== 'class') return [{ cls: '', showClass: true, list: filtered.value }]
  const groups = new Map<string, TrainingReadStudent[]>()
  for (const student of filtered.value) {
    const key = student.class_id || '未分班'
    if (!groups.has(key)) groups.set(key, [])
    groups.get(key)!.push(student)
  }
  return [...groups.entries()].map(([cls, list]) => ({ cls, showClass: false, list }))
})
function groupSelected(group: { cls: string; list: TrainingReadStudent[] }) { return group.list.filter(student => selected.value.includes(student.student_id)).length }
function toggleClass(group: { cls: string; list: TrainingReadStudent[] }) {
  const ids = new Set(group.list.map(student => student.student_id))
  const all = ids.size > 0 && [...ids].every(id => selected.value.includes(id))
  selected.value = all ? selected.value.filter(id => !ids.has(id)) : [...new Set([...selected.value, ...ids])]
}
const allFilteredSelected = computed(() => filtered.value.length > 0 && filtered.value.every(student => selected.value.includes(student.student_id)))
function toggle(id: string, event: MouseEvent | KeyboardEvent) {
  const ids = filtered.value.map(student => student.student_id)
  const at = ids.indexOf(id), from = anchor.value ? ids.indexOf(anchor.value) : -1
  const range = event.shiftKey && from >= 0 && at >= 0 ? ids.slice(Math.min(from, at), Math.max(from, at) + 1) : [id]
  const next = new Set(selected.value)
  const adding = !next.has(id)
  for (const key of range) { if (adding) next.add(key); else next.delete(key) }
  selected.value = [...next]
  anchor.value = id
}
function toggleFiltered() {
  const ids = new Set(filtered.value.map(student => student.student_id))
  selected.value = allFilteredSelected.value ? selected.value.filter(id => !ids.has(id)) : [...new Set([...selected.value, ...ids])]
}
function applyRange() {
  const min = String(minimum.value).trim() === '' ? null : Number(minimum.value) / 100
  const max = String(maximum.value).trim() === '' ? null : Number(maximum.value) / 100
  if ([min, max].some(value => value != null && (!Number.isFinite(value) || value < 0 || value > 1))) {
    rangeError.value = '考试得分率必须在 0% 至 100% 之间。'; return
  }
  if (min != null && max != null && min > max) { rangeError.value = '得分率下限不能高于上限。'; return }
  rangeError.value = ''
  if (min !== props.scoreMin || max !== props.scoreMax) emit('score-range', min, max)
}
function preset(min: string, max: string) { customOpen.value = false; minimum.value = min; maximum.value = max; applyRange() }
const boundText = (value: number | null | undefined) => (value == null ? '' : String(Math.round(value * 100)))
const scorePresets: [string, string, string][] = [['', '', '不限'], ['', '60', '≤60%'], ['60', '80', '60–80%'], ['80', '', '≥80%']]
const presetOn = (a: string, b: string) => boundText(props.scoreMin) === a && boundText(props.scoreMax) === b
const isCustom = computed(() => !scorePresets.some(([a, b]) => presetOn(a, b)))
function score(student: TrainingReadStudent) { const value = currentScore(student); return value == null ? '无成绩' : Math.round(value * 100) + '%' }
function scoreClass(student: TrainingReadStudent) { const value = currentScore(student); return value == null ? 'none' : value >= .8 ? 'high' : value >= .6 ? 'middle' : 'low' }
function codeText(student: TrainingReadStudent, showClass: boolean) {
  const parts: string[] = []
  if (duplicateNames.value.has(student.student_name) && student.student_code) parts.push(student.student_code)
  if (showClass) parts.push(classLabel(student.class_id || '未分班'))
  return parts.join(' · ')
}
</script>
<template>
  <section class="practice-box student-picker" aria-label="选学生">
    <header class="picker-head">
      <strong>学生</strong>
      <span class="picker-head-count" role="status">筛出 {{ filtered.length }} 人<template v-if="selected.length"> · 已选 {{ selected.length }} 人</template><template v-if="hiddenCount && diagnosis">（筛选外 {{ hiddenCount }} 人）</template></span>
      <small class="picker-head-count">Shift 连选</small>
      <span class="picker-head-actions">
        <AppButton variant="ghost" size="small" :disabled="!filtered.length" @click="toggleFiltered">{{ allFilteredSelected ? '取消勾选这 ' : '勾选这 ' }}{{ filtered.length }} 人</AppButton>
        <AppButton variant="ghost" size="small" :disabled="!selected.length" @click="selected = []; anchor = null">清空勾选</AppButton>
        <AppButton variant="ghost" size="small" :disabled="!canUndo" @click="emit('undo'); anchor = null">撤销</AppButton>
      </span>
    </header>
    <slot name="mode" />
      <div class="picker-filter">
        <StudentSearchInput v-model="search" class="picker-search" label="检索学生" :students="scopedStudents" />
        <AppClassFilter :model-value="selectedClass" :classes="classes" all-value="" aria-label="训练名单班级"
          @change="emit('select-class', $event ?? '')" />
        <span v-if="tiers?.size" class="picker-tier-group" role="group" aria-label="学生档次">
          <span class="picker-filter-label">档次</span>
          <button type="button" class="picker-chip" :class="{ 'is-on': !tierFilter.length }" :aria-pressed="!tierFilter.length" @click="tierFilter = []">全部</button>
          <button v-for="tier in tierOptions" :key="tier" type="button" class="picker-chip" :class="{ 'is-on': tierFilter.includes(tier) }" :aria-pressed="tierFilter.includes(tier)" @click="toggleTier(tier)">{{ STANDING_TIER_META[tier].label }}</button>
        </span>
      </div>
      <div class="picker-filter picker-filter-score">
        <span class="picker-filter-label">得分率</span>
        <button v-for="[a, b, label] in scorePresets" :key="label" type="button" class="picker-chip" :aria-pressed="presetOn(a, b)" :class="{ 'is-on': presetOn(a, b) }" @click="preset(a, b)">{{ label }}</button>
        <button type="button" class="picker-chip" :aria-expanded="customOpen" :class="{ 'is-on': customOpen || isCustom }" @click="customOpen = !customOpen">
          {{ isCustom && !customOpen ? `${boundText(scoreMin) || '0'}–${boundText(scoreMax) || '100'}%` : '自定义' }}
        </button>
        <Transition name="fx-disclosure-popover">
          <span v-if="customOpen" class="picker-custom-range">
            <input v-model="minimum" class="app-input picker-bound" type="number" min="0" max="100" aria-label="得分率下限" :aria-invalid="!!rangeError" :aria-describedby="rangeError ? 'picker-range-error' : undefined" placeholder="不限" @blur="applyRange" @keydown.enter="applyRange"><span>% 至</span>
            <input v-model="maximum" class="app-input picker-bound" type="number" min="0" max="100" aria-label="得分率上限" :aria-invalid="!!rangeError" :aria-describedby="rangeError ? 'picker-range-error' : undefined" placeholder="不限" @blur="applyRange" @keydown.enter="applyRange"><span>%</span>
            <AppButton size="small" @click="applyRange">应用</AppButton>
          </span>
        </Transition>
        <span v-if="rangeError" id="picker-range-error" role="alert" class="picker-range-error">{{ rangeError }}</span>
        <span class="picker-filter-spacer" />
        <TCheckbox v-model="onlyWeak">只看明显薄弱</TCheckbox>
        <label class="picker-sort">排序<TSelect v-select-input v-model="sort" class="app-select" aria-label="学生排序"><TOption value="class" label="班级学号" /><TOption value="scoreAsc" label="得分率升序" /><TOption value="scoreDesc" label="得分率降序" /><TOption value="weak" label="明显薄弱项数" /></TSelect></label>
      </div>
      <div class="picker-roster" @keydown="moveInList($event, '.picker-row', false)">
        <template v-for="group in rosterGroups" :key="group.cls || 'all'">
          <div v-if="group.cls" class="picker-group">{{ classLabel(group.cls) }} · {{ group.list.length }} 人<template v-if="groupSelected(group)"> · 已选 {{ groupSelected(group) }}</template>
            <AppButton variant="ghost" size="small" @click="toggleClass(group)">{{ groupSelected(group) === group.list.length ? '取消本班' : '全选本班' }}</AppButton>
          </div>
          <div class="picker-grid">
            <div v-for="student in group.list" :key="student.student_id" class="picker-row" :class="{ 'is-selected': selected.includes(student.student_id) }" role="group" :aria-label="'学生' + student.student_name" :title="student.student_name + ' ' + student.student_code" tabindex="0" @click="toggle(student.student_id, $event)" @keydown.space.prevent="toggle(student.student_id, $event)" @keydown.enter.prevent="toggle(student.student_id, $event)">
              <TCheckbox :aria-label="'选择' + student.student_name" :checked="selected.includes(student.student_id)" @click.stop @keydown.stop @change="(_, { e }) => toggle(student.student_id, e as MouseEvent | KeyboardEvent)" />
              <span class="picker-id"><strong class="picker-name">{{ student.student_name }}</strong><small v-if="codeText(student, group.showClass)" class="picker-code">{{ codeText(student, group.showClass) }}</small></span>
              <span class="picker-tail"><span class="student-picker-score" :class="scoreClass(student)">{{ score(student) }}</span><span v-if="counts.get(student.student_id)" class="picker-weak">薄弱 {{ counts.get(student.student_id) }}</span>
              <AppIconButton size="compact" type="button" class="picker-info" :label="'查看' + student.student_name + '概况'" :title="'查看' + student.student_name + '概况'" @click.stop="emit('show-student', student)" @keydown.stop><Info :size="15" aria-hidden="true" /></AppIconButton></span>
            </div>
          </div>
        </template>
        <StatePanel v-if="!diagnosis && loadFailed" kind="empty" compact title="暂时无法按学情选学生" description="请重试诊断，已选名单会保留。" />
        <StatePanel v-else-if="!diagnosis" kind="loading" compact title="正在读取学生学情…" />
        <StatePanel v-else-if="!filtered.length" kind="empty" compact
          :title="hasFilters ? '没有符合筛选条件的学生' : '当前班级范围内没有学生'">
          <template v-if="hasFilters" #actions>
            <AppButton variant="secondary" size="small" @click="clearFilters">清除筛选，保留班级</AppButton>
          </template>
        </StatePanel>
      </div>
  </section>
</template>
<style scoped>
.picker-head{display:flex;flex-wrap:wrap;align-items:baseline;gap:var(--space-2);padding:var(--space-3) var(--space-4) var(--space-2)}
.picker-head>strong{font-size:var(--font-size-h3);font-weight:var(--font-weight-semibold)}
.picker-head-count{color:var(--color-text-muted);font-size:var(--font-size-caption)}
.picker-head-actions{margin-left:auto;display:flex;gap:var(--space-1)}
.picker-filter{display:flex;align-items:center;gap:var(--space-2);flex-wrap:wrap;padding:0 var(--space-4) var(--space-2);font-size:var(--font-size-dense)}
.picker-search{flex:1 1 220px;max-width:260px}
.picker-filter-label{color:var(--color-text-secondary)}
.picker-tier-group{display:inline-flex;align-items:center;gap:var(--space-2);flex-wrap:wrap}
.picker-chip{min-height:var(--control-height-small);border-radius:var(--radius-control);background:var(--color-bg-subtle);border:1px solid transparent;padding:var(--space-1) var(--space-3);font-size:var(--font-size-dense);color:var(--color-text-secondary);cursor:pointer}
.picker-chip:hover{border-color:var(--color-border-strong)}
.picker-chip.is-on{background:var(--color-accent-subtle);color:var(--color-accent)}
.picker-filter-score .picker-bound.app-input{flex:0 0 56px;width:56px;min-width:0;padding:0 var(--space-1);text-align:center;height:28px}
.picker-custom-range{display:inline-flex;align-items:center;gap:var(--space-2)}
.picker-range-error{color:var(--color-warning);font-size:var(--font-size-caption)}
.picker-filter-spacer{flex:1}
.picker-sort{display:flex;align-items:center;gap:var(--space-2);color:var(--color-text-secondary);font-size:var(--font-size-caption);white-space:nowrap;flex-wrap:nowrap}
.picker-sort .app-select{--app-control-height:var(--control-height-small);width:120px;min-width:0}
.picker-roster{flex:1;min-height:0;overflow-y:auto;scroll-padding-top:var(--control-height-small);border-top:1px solid var(--color-border-subtle);padding:0 var(--space-2) var(--space-2);user-select:none}
.picker-group{position:sticky;top:0;z-index:2;background:var(--color-bg-app);height:32px;display:flex;align-items:center;gap:var(--space-2);padding:0 var(--space-2);font-size:var(--font-size-caption);font-weight:var(--font-weight-semibold)}
.picker-group .app-button{margin-left:auto}
.picker-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr))}
.picker-row{display:flex;align-items:center;gap:var(--space-2);height:36px;padding:0 var(--space-2);border-radius:var(--radius-control);cursor:pointer;min-width:0}
.picker-row:hover{background:var(--color-bg-subtle)}
.picker-row.is-selected{background:var(--color-accent-subtle)}
.picker-id{display:flex;align-items:baseline;gap:var(--space-2);min-width:0}
.picker-name,.picker-code{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.picker-name{font-size:var(--font-size-dense);font-weight:var(--font-weight-medium)}
.picker-code{font-size:var(--font-size-caption);color:var(--color-text-muted);flex-shrink:0;max-width:55%}
.picker-tail{margin-left:auto;display:flex;align-items:center;gap:var(--space-2);flex:none}
.student-picker-score{border-radius:var(--radius-control);padding:2px 5px;font-size:var(--font-size-caption);white-space:nowrap}.high{background:var(--color-success-subtle);color:var(--color-success)}.middle{background:var(--color-warning-subtle);color:var(--color-warning)}.low{background:var(--color-danger-subtle);color:var(--color-danger)}.none{background:var(--color-bg-subtle);color:var(--color-text-muted)}
.picker-weak{font-size:var(--font-size-caption);color:var(--color-danger);white-space:nowrap}
.picker-info{flex:none}
input[type=checkbox]{accent-color:var(--color-accent);flex:none}
@media(max-width:1199px){.picker-roster{max-height:420px;flex:none}}
</style>
