<script setup lang="ts">
import StudentMechanisms from '../knowledge-overview/StudentMechanisms.vue'
import { computed, nextTick, ref, shallowRef, useId, watch } from 'vue'
import { ChevronDown, ChevronLeft } from '@lucide/vue'

import { skillLeafLabel } from '../../api/question-bank'
import { trainingApi, trainingTargetLabelForKey, trainingTargetNodeKinds, type TrainingDiagnosis, type TrainingReadDiagnosis, type TrainingReadStudent } from '../../api/training'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'
import { useSemesterPublication } from '../../features/evidence-scope/use-semester-publication'
import { useCurriculumScopeStore } from '../../stores/curriculum-scope'
import { formatPercent } from '../../lib/format'
import { formatClassName } from '../../utils/class-label'
import AppButton from '../design-system/AppButton.vue'
import StatePanel from '../design-system/StatePanel.vue'
import { moveInList } from '../../features/training/list-navigation'
import StudentTargetQuestions from './StudentTargetQuestions.vue'
import { TIER_LABELS } from '../knowledge-overview/model'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'

type StudentIdentity = Omit<TrainingReadStudent, 'weak_points'>
const props = defineProps<{
  student: StudentIdentity | TrainingReadStudent | null
  diagnosis?: TrainingReadDiagnosis
  initialTarget?: string
  initialLabel?: string
}>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ 'wrong-book': [studentId: string] }>()

const tiers = ['weak', 'unsteady'] as const
const previewCount = 4
const expanded = ref({ weak: false, unsteady: false })
const selectedKey = ref('')
const rowButtons = new Map<string, HTMLButtonElement>()
const curriculum = useCurriculumScopeStore()
const detail = shallowRef<TrainingDiagnosis | null>(null)
const readState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const pending = ref(false)
const showMechanisms = ref(false)
const retry = ref(0)
const basis = computed(() => detail.value ?? props.diagnosis)
const personal = computed(() => detail.value?.students.find(s => s.student_id === props.student?.student_id))
const facts = computed(() => new Map(personal.value?.weak_points.map(point => [point.knowledge_key, point])))
const listId = useId()
const title = ref<HTMLElement | null>(null)
let opener: HTMLElement | null = null

const groups = computed(() => {
  const allowedKinds = trainingTargetNodeKinds(basis.value?.target_kind)
  const keys = new Set((basis.value?.knowledge_catalog ?? [])
    .filter(node => allowedKinds.includes(node.node_kind ?? ''))
    .map(node => node.knowledge_key))
  const points = new Map<string, TrainingReadStudent['weak_points'][number]>()
  const student = personal.value ?? (props.student && 'weak_points' in props.student ? props.student : null)
  for (const point of student?.weak_points ?? []) {
    if (!keys.has(point.knowledge_key) || (point.tier !== 'weak' && point.tier !== 'unsteady')) continue
    // 同一目标同时出现在两档时，与名单一致，计入明显薄弱。
    if (point.tier === 'weak' || points.get(point.knowledge_key)?.tier !== 'weak') {
      points.set(point.knowledge_key, point)
    }
  }
  return tiers.map(tier => {
    const items = [...points.values()].filter(point => point.tier === tier)
      .sort((a, b) => (a.mastery ?? Infinity) - (b.mastery ?? Infinity))
    return { tier, items }
  })
})
const selected = computed(() => {
  const key = selectedKey.value
  if (!key) return null
  // 从学情的「全部题型」进入时，已掌握和证据不足的题型也应留在左栏。
  return facts.value.get(key) ?? groups.value.flatMap(group => group.items).find(point => point.knowledge_key === key)
    ?? (key === props.initialTarget && props.initialLabel ? { knowledge_key: key, knowledge_point: props.initialLabel } : null)
})
const populatedGroups = computed(() => groups.value.filter(group => group.items.length))
function isType(key: string) { return trainingTargetLabelForKey(basis.value, key) === '题型' }

const score = computed(() => {
  const student = props.student
  return student?.score_rate_source === 'current_exam' && typeof student.score_rate === 'number'
    ? formatPercent(student.score_rate) : '无成绩'
})

watch([open, () => props.student?.student_id, () => curriculum.selectedVolumeId], ([visible]) => {
  expanded.value = { weak: false, unsteady: false }
  selectedKey.value = visible ? props.initialTarget ?? '' : ''
  detail.value = null
  pending.value = false
}, { immediate: true })

watch([open, () => props.student?.student_id, () => curriculum.selectedVolumeId, retry], async ([visible, id, volume], _, onCleanup) => {
  if (!visible || !id || !volume) { readState.value = 'idle'; return }
  const controller = new AbortController()
  onCleanup(() => controller.abort())
  readState.value = 'loading'
  try {
    const result = await trainingApi.diagnose({
      scope: { mode: 'selected', student_ids: [id], use_historical_fallback: false },
      exam_scope: { mode: 'semester', curriculum_volume_id: volume, session_ids: [] },
      include_student_detail: false,
    }, controller.signal, value => { if (!controller.signal.aborted) pending.value = value })
    if (controller.signal.aborted) return
    detail.value = result
    readState.value = 'ready'
    const group = groups.value.find(g => g.items.findIndex(p => p.knowledge_key === selectedKey.value) >= previewCount)
    if (group) expanded.value[group.tier] = true
    if (!selected.value) selectedKey.value = ''
  } catch {
    if (!controller.signal.aborted) readState.value = 'error'
  }
}, { immediate: true })

useSemesterPublication(() => open.value && pending.value ? curriculum.selectedVolumeId : null,
  () => readState.value === 'loading', () => { retry.value++ })

function closeTarget() {
  const key = selectedKey.value
  selectedKey.value = ''
  void nextTick(() => (rowButtons.get(key) ?? title.value)?.focus({ preventScroll: true }))
}
function escape(event: KeyboardEvent) {
  if (selectedKey.value) { event.preventDefault(); closeTarget() }
}
function rowRef(key: string, element: unknown) {
  if (element instanceof HTMLButtonElement) rowButtons.set(key, element)
  else rowButtons.delete(key)
}
function toggleGroup(tier: 'weak' | 'unsteady') {
  if (expanded.value[tier] && groups.value.find(g => g.tier === tier)?.items.slice(previewCount).some(p => p.knowledge_key === selectedKey.value)) {
    selectedKey.value = ''
  }
  expanded.value[tier] = !expanded.value[tier]
}

function focusTitle(event: Event) {
  event.preventDefault()
  opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
  title.value?.focus({ preventScroll: true })
}

function returnToRoster(event: Event) {
  event.preventDefault()
  opener?.focus({ preventScroll: true })
}
</script>

<template>
  <Sheet v-model:open="open">
    <SheetContent class="practice-student-drawer" :class="{ 'has-target': selected }" :aria-describedby="undefined"
      @escape-key-down="escape" @open-auto-focus="focusTitle" @close-auto-focus="returnToRoster">
      <Transition name="fx-disclosure-popover">
        <StudentTargetQuestions v-if="selected && student && curriculum.selectedVolumeId"
          :key="student.student_id" :student-id="student.student_id" :volume-id="curriculum.selectedVolumeId"
          :target-key="selected.knowledge_key" :label="skillLeafLabel(selected.knowledge_point)"
          :point="facts.get(selected.knowledge_key)" :read-state="readState"
          @close="closeTarget" @retry="retry++" />
      </Transition>
      <div class="student-overview__summary">
        <SheetHeader class="student-overview__header">
          <SheetTitle as-child>
            <h2 ref="title" tabindex="-1">{{ student?.student_name }}</h2>
          </SheetTitle>
          <p class="student-overview__identity">
            <span>{{ formatClassName(student?.class_id) }}</span>
            <span v-if="student?.student_code">学号 {{ student.student_code }}</span>
          </p>
          <p class="student-overview__score">
            <span>本学期考试得分率</span><strong>{{ score }}</strong>
          </p>
        </SheetHeader>

        <div class="student-overview__body" @keydown="moveInList($event, '.student-overview__target')">
          <StatePanel v-if="readState === 'error'" kind="error" compact title="暂时无法读取该生考试作答" retry-label="重试" @retry="retry++" />
          <p v-else-if="pending" class="student-overview__note" role="status">正在更新学情，当前为上次发布的记录。</p>
          <StatePanel v-if="!populatedGroups.length && readState === 'loading'" kind="loading" compact title="正在读取学生概况…" />
          <StatePanel v-else-if="!populatedGroups.length && readState === 'ready'" kind="empty" compact title="本册暂无明显薄弱或还不稳的项目" />
          <details v-if="student && basis?.exam_scope.session_ids.length" :key="student.student_id"
            class="student-overview__group" @toggle="showMechanisms = ($event.currentTarget as HTMLDetailsElement).open">
            <summary>学习肖像与历次作答</summary>
            <StudentMechanisms v-if="showMechanisms" :student="student" :session-ids="basis.exam_scope.session_ids" />
          </details>
          <section v-for="{ tier, items } in populatedGroups" :key="tier" class="student-overview__group"
            :class="`is-${tier}`" :aria-labelledby="`${listId}-${tier}-title`">
            <header class="student-overview__group-head">
              <h3 :id="`${listId}-${tier}-title`">{{ TIER_LABELS[tier] }}</h3>
              <span class="student-overview__count">{{ items.length }} {{ basis?.target_kind === 'type' ? '个题型' : '项' }}</span>
              <span v-if="items.length" class="student-overview__column">掌握度</span>
            </header>
            <TransitionGroup name="fx-disclosure" tag="ul" v-if="items.length" :id="`${listId}-${tier}`">
              <li v-for="point in (expanded[tier] ? items : items.slice(0, previewCount))" :key="point.knowledge_key">
                <button v-if="isType(point.knowledge_key)" type="button" class="student-overview__target"
                  :ref="el => rowRef(point.knowledge_key, el)" :aria-pressed="selectedKey === point.knowledge_key"
                  @click="selectedKey = point.knowledge_key">
                  <ChevronLeft :size="15" aria-hidden="true" />
                  <span class="student-overview__name">{{ skillLeafLabel(point.knowledge_point) }}
                    <small v-if="facts.has(point.knowledge_key)">{{ facts.get(point.knowledge_key)!.source_question_refs.length }} 条考试作答，{{ facts.get(point.knowledge_key)!.deduction_count }} 条失分</small>
                  </span>
                  <span class="student-overview__mastery">{{ formatPercent(point.mastery) }}</span>
                </button>
                <template v-else><span class="student-overview__name" :title="point.knowledge_point">
                  <small>{{ trainingTargetLabelForKey(basis, point.knowledge_key) }}</small>
                  {{ skillLeafLabel(point.knowledge_point) }}
                </span>
                <span class="student-overview__mastery">{{ formatPercent(point.mastery) }}</span></template>
              </li>
            </TransitionGroup>
            <button v-if="items.length > previewCount" type="button" class="student-overview__toggle app-disclosure"
              :aria-expanded="expanded[tier]" :aria-controls="`${listId}-${tier}`" @click="toggleGroup(tier)">
              {{ expanded[tier] ? '收起' : `展开其余 ${items.length - previewCount} 项` }}
              <ChevronDown :size="14" aria-hidden="true" />
            </button>
          </section>
        </div>

        <footer v-if="student" class="student-overview__footer">
          <AppButton @click="openStudentStuckChain(student.student_id)">看卡点链路</AppButton>
          <AppButton v-if="diagnosis" variant="primary" @click="emit('wrong-book', student.student_id)">只给此人出错题本</AppButton>
        </footer>
      </div>
    </SheetContent>
  </Sheet>
</template>

<style>
/* 只有选择、收起题型才改变这个值。拖动窗口时两栏直接取新的可用宽度。 */
@property --student-detail-open {
  syntax: '<number>';
  inherits: false;
  initial-value: 0;
}
[data-slot="sheet-content"].practice-student-drawer {
  --student-detail-open: 0;
  --summary-width: min(440px, 100vw);
  --expanded-width: min(1220px, 100vw);
  display: grid;
  grid-template-columns: minmax(0, 1fr) calc(var(--summary-width) + (min(440px, 36vw) - var(--summary-width)) * var(--student-detail-open));
  width: calc(var(--summary-width) + (var(--expanded-width) - var(--summary-width)) * var(--student-detail-open));
  max-width: 100%;
  gap: 0;
  overflow: hidden;
  background: var(--color-bg-surface);
  color: var(--color-text-primary);
}
[data-slot="sheet-content"].practice-student-drawer.has-target {
  --student-detail-open: 1;
}

@media (prefers-reduced-motion: no-preference) {
  [data-slot="sheet-content"].practice-student-drawer {
    transition: translate var(--duration-drawer) var(--ease-drawer),
      --student-detail-open var(--duration-fast) ease-in-out;
  }

  [data-slot="sheet-content"].practice-student-drawer.has-target { transition-duration: var(--duration-drawer), var(--duration-base); }
  [data-slot="sheet-content"].practice-student-drawer[data-state="closed"] { transition-duration: var(--duration-fast); }
}
</style>

<style scoped>
.student-overview__summary { grid-column: 2; grid-row: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; }
.student-overview__note { color: var(--color-text-secondary); font-size: var(--font-size-caption); }
.student-overview__header {
  flex: none;
  gap: 0;
  padding: var(--space-6) var(--space-6) var(--space-4);
  border-bottom: 1px solid var(--color-border-subtle);
}
.student-overview__header h2 {
  margin: 0;
  padding-right: var(--control-height-default);
  font-size: var(--font-size-h2);
  line-height: var(--line-height-tight);
  overflow-wrap: anywhere;
}
.student-overview__identity {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--space-2);
  margin: var(--space-1) 0 0;
  color: var(--color-text-secondary);
  font-size: var(--font-size-caption);
}
.student-overview__identity span + span {
  padding-left: var(--space-2);
  border-left: 1px solid var(--color-border-strong);
}
.student-overview__score {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin: var(--space-4) 0 0;
  padding: var(--space-2) var(--space-3);
  border-radius: var(--radius-control);
  background: var(--color-bg-subtle);
  color: var(--color-text-secondary);
  font-size: var(--font-size-dense);
}
.student-overview__score strong {
  color: var(--color-text-primary);
  font-size: var(--font-size-h3);
  font-variant-numeric: tabular-nums;
}
.student-overview__body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: var(--space-5) var(--space-6);
  scrollbar-gutter: stable;
}
.student-overview__group + .student-overview__group { margin-top: var(--space-6); }
.student-overview__group-head {
  display: flex;
  align-items: baseline;
  gap: var(--space-2);
  padding-bottom: var(--space-2);
  border-bottom: 1px solid var(--color-border-default);
}
.student-overview__group-head h3 {
  margin: 0;
  font-size: var(--font-size-question);
  font-weight: var(--font-weight-semibold);
}
.student-overview__count {
  padding: 0 var(--space-2);
  border-radius: var(--radius-tag);
  font-size: var(--font-size-caption);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}
.is-weak .student-overview__count { background: var(--color-danger-subtle); color: var(--color-danger); }
.is-unsteady .student-overview__count { background: var(--color-warning-subtle); color: var(--color-warning); }
.student-overview__column { margin-left: auto; color: var(--color-text-muted); font-size: var(--font-size-caption); }
.student-overview__group ul { margin: 0; padding: 0; list-style: none; }
.student-overview__group li {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  align-items: baseline;
  gap: var(--space-4);
  padding: var(--space-2) 0;
  border-bottom: 1px solid var(--color-border-subtle);
  font-size: var(--font-size-dense);
  line-height: var(--line-height-body);
}
.student-overview__name { overflow-wrap: anywhere; }
.student-overview__group li:has(.student-overview__target) { display: block; padding: 0; }
.student-overview__target {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr) auto;
  align-items: center;
  gap: var(--space-2);
  width: 100%;
  padding: var(--space-2);
  border: 0;
  border-radius: var(--radius-control);
  background: transparent;
  color: var(--color-text-primary);
  text-align: left;
  cursor: pointer;
}
.student-overview__target svg { color: var(--color-accent); }
.student-overview__target .student-overview__name { color: var(--color-accent-active); }
.student-overview__target:hover { background: var(--color-bg-subtle); }
.student-overview__target[aria-pressed="true"] { background: var(--color-bg-selected); color: var(--color-accent-active); }
.student-overview__target small { display: block; margin-top: 2px; }
.student-overview__name small { margin-right: var(--space-1); color: var(--color-text-muted); font-size: var(--font-size-caption); }
.student-overview__mastery { color: var(--color-text-secondary); font-variant-numeric: tabular-nums; white-space: nowrap; }
.student-overview__toggle {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  min-height: var(--control-height-small);
  margin-top: var(--space-1);
  border: 0;
  background: transparent;
  color: var(--color-accent);
  cursor: pointer;
  font-size: var(--font-size-caption);
}
.student-overview__toggle:hover { text-decoration: underline; }
.student-overview__toggle[aria-expanded="true"] svg { transform: rotate(180deg); }
.student-overview__footer {
  display: flex;
  flex: none;
  justify-content: flex-end;
  flex-wrap: wrap;
  gap: var(--space-2);
  padding: var(--space-4) var(--space-6);
  border-top: 1px solid var(--color-border-default);
}
</style>
