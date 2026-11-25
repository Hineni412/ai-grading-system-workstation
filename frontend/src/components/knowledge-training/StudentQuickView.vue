<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { ChevronDown } from '@lucide/vue'

import { skillLeafLabel } from '../../api/question-bank'
import { trainingTargetLabelForKey, trainingTargetNodeKinds, type TrainingReadDiagnosis, type TrainingReadStudent } from '../../api/training'
import { openStudentStuckChain } from '../../features/student-stuck-chain/dialog'
import { formatPercent } from '../../lib/format'
import { formatClassName } from '../../utils/class-label'
import AppButton from '../design-system/AppButton.vue'
import { TIER_LABELS } from '../knowledge-overview/model'
import { Sheet, SheetContent, SheetHeader, SheetTitle } from '../ui/sheet'

const props = defineProps<{ student: TrainingReadStudent | null; diagnosis: TrainingReadDiagnosis }>()
const open = defineModel<boolean>('open', { default: false })
const emit = defineEmits<{ 'wrong-book': [studentId: string] }>()

const tiers = ['weak', 'unsteady'] as const
const previewCount = 4
const expanded = ref({ weak: false, unsteady: false })
const listId = useId()
const title = ref<HTMLElement | null>(null)
let opener: HTMLElement | null = null

const groups = computed(() => {
  const allowedKinds = trainingTargetNodeKinds(props.diagnosis.target_kind)
  const keys = new Set((props.diagnosis.knowledge_catalog ?? [])
    .filter(node => allowedKinds.includes(node.node_kind ?? ''))
    .map(node => node.knowledge_key))
  const points = new Map<string, TrainingReadStudent['weak_points'][number]>()
  for (const point of props.student?.weak_points ?? []) {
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

const score = computed(() => {
  const student = props.student
  return student?.score_rate_source === 'current_exam' && typeof student.score_rate === 'number'
    ? formatPercent(student.score_rate) : '无成绩'
})

watch([open, () => props.student?.student_id], () => {
  expanded.value = { weak: false, unsteady: false }
})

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
    <SheetContent class="practice-student-drawer" :aria-describedby="undefined"
      @open-auto-focus="focusTitle" @close-auto-focus="returnToRoster">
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

      <div class="student-overview__body">
        <section v-for="{ tier, items } in groups" :key="tier" class="student-overview__group"
          :class="`is-${tier}`" :aria-labelledby="`${listId}-${tier}-title`">
          <header class="student-overview__group-head">
            <h3 :id="`${listId}-${tier}-title`">{{ TIER_LABELS[tier] }}</h3>
            <span class="student-overview__count">{{ items.length }} {{ diagnosis.target_kind === 'type' ? '个题型' : '项' }}</span>
            <span v-if="items.length" class="student-overview__column">掌握度</span>
          </header>
          <ul v-if="items.length" :id="`${listId}-${tier}`">
            <li v-for="point in (expanded[tier] ? items : items.slice(0, previewCount))" :key="point.knowledge_key">
              <span class="student-overview__name" :title="point.knowledge_point">
                <small v-if="diagnosis.target_kind !== 'type'">{{ trainingTargetLabelForKey(diagnosis, point.knowledge_key) }}</small>
                {{ skillLeafLabel(point.knowledge_point) }}
              </span>
              <span class="student-overview__mastery">{{ formatPercent(point.mastery) }}</span>
            </li>
          </ul>
          <button v-if="items.length > previewCount" type="button" class="student-overview__toggle app-disclosure"
            :aria-expanded="expanded[tier]" :aria-controls="`${listId}-${tier}`" @click="expanded[tier] = !expanded[tier]">
            {{ expanded[tier] ? '收起' : `展开其余 ${items.length - previewCount} 项` }}
            <ChevronDown :size="14" aria-hidden="true" />
          </button>
        </section>
      </div>

      <footer v-if="student" class="student-overview__footer">
        <AppButton @click="openStudentStuckChain(student.student_id)">看卡点链路</AppButton>
        <AppButton variant="primary" @click="emit('wrong-book', student.student_id)">只给此人出错题本</AppButton>
      </footer>
    </SheetContent>
  </Sheet>
</template>

<style>
[data-slot="sheet-content"].practice-student-drawer {
  display: flex;
  flex-direction: column;
  width: min(440px, 100vw);
  max-width: 100%;
  gap: 0;
  overflow: hidden;
  background: var(--color-bg-surface);
  color: var(--color-text-primary);
}
</style>

<style scoped>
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
.student-overview__name small { margin-right: var(--space-1); color: var(--color-text-muted); font-size: var(--font-size-caption); }
.student-overview__mastery { color: var(--color-text-secondary); font-variant-numeric: tabular-nums; white-space: nowrap; }
.student-overview__toggle {
  display: inline-flex;
  align-items: center;
  gap: var(--space-1);
  min-height: var(--control-height-small);
  margin-top: var(--space-1);
  padding: 0 var(--space-1);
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
