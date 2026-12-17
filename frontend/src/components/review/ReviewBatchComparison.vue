<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useEventListener, useResizeObserver } from '@vueuse/core'
import { ChevronDown, X } from '@lucide/vue'
import type { ResolvedReviewItem, ReviewRubricSection } from '../../api/review'
import { aiStepFor, stepNeedsReview, stepNumber, type ReviewDraft } from '../../stores/review-drafts'
import { formatScore } from '../../lib/format'
import AppIconButton from '../design-system/AppIconButton.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { useStepFocus } from '../results-center/step-focus'
import { stepLabel, type StepMark } from '../results-center/step-marks'
import type { BatchStepNote } from './batch-step-notes'
import ReviewBatchStepInput from './ReviewBatchStepInput.vue'
import ReviewStepRecord from './ReviewStepRecord.vue'

const props = defineProps<{
  item: ResolvedReviewItem
  draft: ReviewDraft
  rubric?: ReviewRubricSection | null
  marks: StepMark[]
  notes: BatchStepNote[]
  explanation: string
  blank: string
  position: number
  disabled: boolean
  issue: string | null
}>()
const emit = defineEmits<{ close: [restore: boolean]; scoreKeydown: [event: KeyboardEvent] }>()
const { active, hover } = useStepFocus()
const panel = ref<HTMLElement>()
const body = ref<HTMLElement>()
const editing = defineModel<number | null>('editing', { required: true })
const card = computed(() => panel.value?.closest<HTMLElement>('.review-answer-sheet'))
const viewport = computed(() => panel.value?.closest<HTMLElement>('.review-batch-body'))

function place() {
  const el = panel.value
  const anchor = card.value?.getBoundingClientRect()
  const area = viewport.value?.getBoundingClientRect()
  if (!el || !anchor || !area) return
  const spaceLeft = anchor.left - area.left
  const spaceRight = area.right - anchor.right
  const width = Math.min(Math.max(spaceLeft, spaceRight) - 24, 620)
  const w = Math.min(area.width - 24, Math.max(430, width))
  const x = spaceLeft > spaceRight ? anchor.left - w - 12 : anchor.right + 12
  el.style.width = w + 'px'
  el.style.left = Math.max(area.left + 12, Math.min(x, area.right - w - 12)) + 'px'
  el.style.maxHeight = Math.max(180, area.height - 24) + 'px'
  el.style.top = Math.max(area.top + 12, Math.min(anchor.top, area.bottom - el.offsetHeight - 12)) + 'px'
}

function leave(event: Event) {
  if (event.target instanceof Node && !card.value?.contains(event.target)) emit('close', false)
}
useEventListener(document, 'pointerdown', leave, { capture: true })
useEventListener(document, 'focusin', leave)
// 撤销后按钮会被移除，焦点回到页面，此时仍可用 Esc 关闭明细。
useEventListener(document, 'keydown', (event) => {
  if (event.target === document.body && event.key === 'Escape') escape(event)
})
useEventListener(viewport, 'scroll', () => emit('close', false))
useResizeObserver([panel, viewport, card], place)
// 判定区展开或高度改变时，只滚动表格，保留左侧或右侧卷面的位置。
function revealEditingRow() {
  const area = body.value
  if (!area || editing.value === null) return
  const row = area.querySelector('tr.is-editing')?.getBoundingClientRect()
  if (!row) return
  const bounds = area.getBoundingClientRect()
  const top = bounds.top + (area.querySelector('thead')?.offsetHeight ?? 0)
  if (row.top < top) area.scrollTop += row.top - top
  else if (row.bottom > bounds.bottom) area.scrollTop += row.bottom - bounds.bottom
}
watch(editing, revealEditingRow, { flush: 'post' })
useResizeObserver(body, revealEditingRow)
onMounted(() => {
  panel.value?.showPopover()
  place()
  panel.value?.focus({ preventScroll: true })
})
watch(() => props.item.revision, () => emit('close', false))

// 根据小问和步骤身份对齐，缺少 AI 分步时保留空位，不能用总分反推。
const rows = computed(() => {
  const steps = props.draft.stepScores
  const source = steps ?? props.marks
  const rows = source.map((entry, index) => {
    const key = `${entry.partId}::${entry.stepId}`
    const step = steps?.[index]
    const mark = steps ? props.marks.find(m => m.key === key) : props.marks[index]
    const point = props.rubric?.points.find(p => p.part_id === entry.partId && p.step_id === entry.stepId)
    const ai = aiStepFor(props.item, entry)?.score_awarded
    const note = mark && props.notes.find(n => n.marks.includes(mark))
    const review = step && stepNeedsReview(props.item, step)
    const fallback = props.blank ? '未作答' : mark?.tone === 'success' ? '达成'
      : review?.red ? review.label : typeof ai === 'number' ? '' : '无 AI 步骤分'
    return {
      key, step, mark, note, fallback, index, span: 1,
      label: step || !mark ? stepNumber(index) : stepLabel(mark),
      goal: point?.core_goal || mark?.goal || entry.stepId,
      processRequired: point?.process_required === true,
      ai: typeof ai === 'number' ? formatScore(ai) : '—',
    }
  })
  // 合并相邻的相同依据。隔行的相同说明引用首次出现的步骤。
  let start = 0
  for (let i = 1; i < rows.length; i++) {
    const head = rows[start]!
    const row = rows[i]!
    if (row.note === head.note && (row.note || row.fallback === head.fallback)) {
      head.span++
      row.span = 0
    } else start = i
  }
  return rows
})
const selected = computed(() => editing.value === null ? null : rows.value[editing.value])
const unmatched = computed(() => props.notes.filter(note => !rows.value.some(row => row.note === note)))

function escape(event: KeyboardEvent) {
  if (event.defaultPrevented || event.isComposing) return
  event.preventDefault()
  emit('close', true)
}
</script>

<template>
  <section ref="panel" class="batch-comparison" role="dialog" popover="manual" tabindex="-1"
    :aria-label="`${item.student_name} 分步明细`" @keydown.esc.stop="escape">
    <header>
      <strong>{{ item.student_name }}</strong><span>{{ item.question_id }}</span>
      <span class="batch-comparison__total">{{ draft.stepScores ? '合计' : '教师给分' }}
        <b>{{ draft.scoreText || '—' }}</b> / {{ formatScore(item.max_score) }}</span>
      <AppIconButton label="关闭明细" :icon="X" size="small" @click="emit('close', true)" />
    </header>
    <div ref="body" class="batch-comparison__body">
      <p v-if="blank && !rows.length">{{ blank }}</p>
      <p v-if="explanation"><QuestionHtmlBlock :text="explanation" inline wrap typeset-text /></p>
      <p v-for="note in unmatched" :key="note.marks[0]!.key">
        {{ note.marks.map(stepLabel).join('、') }} <QuestionHtmlBlock :text="note.text" inline wrap typeset-text />
      </p>
      <table v-if="rows.length" aria-label="分步对照">
        <thead><tr>
          <th>评分点</th><th>AI</th><th>{{ item.teacher_locked ? '确认依据' : '判分依据' }}</th>
          <th v-if="draft.stepScores">给分</th><th v-if="draft.stepScores">判定</th>
        </tr></thead>
        <tbody>
          <tr v-for="row in rows" :key="row.key" :class="{ 'is-linked': active === row.key, 'is-editing': editing === row.index }"
            @mouseenter="hover(row.key)" @mouseleave="hover(null)">
            <th scope="row"><b>{{ row.label }}</b> <QuestionHtmlBlock :text="row.goal" inline wrap typeset-text /></th>
            <td>{{ row.ai }}</td>
            <td v-if="row.span" :rowspan="row.span" class="batch-comparison__basis" :data-tone="row.mark?.tone">
              <template v-if="row.note">
                <template v-if="row.note.marks[0] !== row.mark">同{{ stepLabel(row.note.marks[0]!) }}</template>
                <template v-else>
                  <b v-if="row.note.tone === 'warning'">待核 </b>
                  <QuestionHtmlBlock :text="row.note.text" inline wrap typeset-text />
                  <small v-if="row.note.teacher">教师给分</small>
                  <small v-if="row.note.unlocated">未定位笔迹</small>
                </template>
              </template>
              <template v-else>{{ row.fallback }}</template>
            </td>
            <template v-if="row.step">
              <td class="batch-comparison__grade">
                <ReviewBatchStepInput :item="item" :draft="draft" :step="row.step" :index="row.index"
                  :position="position" :disabled="disabled" :issue="issue" mirror @keydown="emit('scoreKeydown', $event)" />
                / {{ row.step.maxScore }}
              </td>
              <td>
                <button type="button" :aria-expanded="editing === row.index"
                  :aria-label="`第${row.label}步判定`" @click="editing = editing === row.index ? null : row.index">
                  {{ row.step.recheck ? '重核' : row.step.carriedFrom ? '沿用' : row.step.note ? '批注' : '判定' }}
                  <ChevronDown :size="13" aria-hidden="true" />
                </button>
              </td>
            </template>
          </tr>
        </tbody>
      </table>
    </div>
    <div v-if="selected?.step" :key="selected.key" class="batch-comparison__record">
      <strong>{{ selected.label }} 步骤判定</strong>
      <ReviewStepRecord :item="item" :draft="draft" :index="selected.index"
        :disabled="disabled" :process-required="selected.processRequired" />
    </div>
    <p v-if="issue && !item.teacher_locked" class="review-field-error">{{ issue }}</p>
  </section>
</template>

<style scoped>
.batch-comparison {
  position: fixed; inset: auto; margin: 0; padding: 0; overflow: visible; min-height: 0;
  color: var(--color-text-primary); background: var(--color-bg-surface);
  border: 1px solid var(--color-border-default); border-radius: var(--radius-overlay);
  box-shadow: var(--shadow-overlay); font-size: var(--font-size-dense); outline: none;
}
.batch-comparison:popover-open { display: flex; flex-direction: column; }
header {
  display: flex; align-items: center; gap: var(--space-2); padding: 7px 12px; flex: none;
  border-bottom: 1px solid var(--color-border-subtle);
}
header strong { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: var(--font-size-body); }
header span { color: var(--color-text-secondary); white-space: nowrap; }
.batch-comparison__total { margin-left: auto; }
.batch-comparison__total b { color: var(--color-text-primary); font-size: var(--font-size-h3); }
.batch-comparison__body { padding: 0 12px 10px; overflow: auto; overscroll-behavior: contain; scroll-padding-block: 38px 8px; }
.batch-comparison__body p { margin: 7px 0; overflow-wrap: anywhere; }
table { width: 100%; text-align: left; border-collapse: collapse; table-layout: fixed; font-size: var(--font-size-caption); }
th, td { padding: 3px 4px; border-bottom: 1px solid var(--color-border-subtle); overflow-wrap: anywhere; font-weight: 400; }
thead { position: sticky; top: 0; z-index: 1; background: var(--color-bg-subtle); color: var(--color-text-secondary); }
thead th:nth-child(2) { width: 42px; }
thead th:nth-child(4) { width: 80px; }
thead th:nth-child(5) { width: 65px; }
th:nth-child(2), td:nth-child(2), thead th:nth-child(n+4), .batch-comparison__grade { text-align: center; }
tbody tr.is-linked, tbody tr.is-editing { background: var(--color-bg-selected); }
.batch-comparison__basis { color: var(--color-text-secondary); }
.batch-comparison__basis[rowspan]:not([rowspan="1"]) { border-inline: 1px solid var(--color-border-subtle); padding: 5px 8px; }
.batch-comparison__basis[data-tone="success"] { color: var(--color-success); }
.batch-comparison__basis[data-tone="warning"] b { color: var(--color-warning); }
.batch-comparison__basis small { display: block; color: var(--color-text-muted); font-size: inherit; }
.batch-comparison__grade { white-space: nowrap; color: var(--color-text-secondary); }
.batch-comparison__grade .batch-step-score { width: 45px; min-height: 28px; }
td button {
  display: flex; align-items: center; justify-content: center; gap: 3px; background: transparent;
  color: var(--color-accent); border: 0; border-radius: var(--radius-control);
  padding: 2px; min-height: 26px; width: 100%; cursor: pointer; font: inherit; white-space: nowrap;
}
td button:hover, td button[aria-expanded="true"] { background: var(--color-bg-selected); }
td button[aria-expanded="true"] svg { transform: rotate(180deg); }
.batch-comparison__record {
  padding: 8px 14px 12px; max-height: 38dvh; overflow: auto; overscroll-behavior: contain; flex: none;
  border-top: 1px solid var(--color-border-default);
}
.batch-comparison__record .review-step-record { display: grid; gap: 5px; margin-top: 4px; }
.batch-comparison__record :deep(.review-step-record__carry .app-select) { width: 100%; }
.batch-comparison__record :deep(.review-step-record__text) { display: block; }
.review-field-error { padding: 0 12px 8px; }
</style>
