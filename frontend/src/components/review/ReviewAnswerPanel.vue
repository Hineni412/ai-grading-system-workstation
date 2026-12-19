<script setup lang="ts">
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import { ChevronDown, ChevronRight, ChevronUp, GripVertical, PanelLeft, PanelRight } from '@lucide/vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { STEP_STATE_LABELS, type KeyStepStats } from '../../api/step-diagnosis'

import {
  classAnalysisApi,
  type ClassQuestionPreview,
} from '../../api/class-analysis'
import type {
  ReviewRubricPoint,
  ReviewRubricSection,
} from '../../api/review'
import {
  formatScore,
  subQuestionOf,
} from '../results-center/results-overview'
import QuestionContentRenderer from '../question-bank/QuestionContentRenderer.vue'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import { dedupeAcceptedAnswers } from '../../utils/answer-dedupe'
import { loadReviewRubric } from './review-rubric-cache'
import '../../styles/review-answer-panel.css'

defineOptions({ inheritAttrs: false })

const props = defineProps<{
  sessionId: number
  questionId: string
  embedded?: boolean
  diagnosis?: boolean
  referenceTarget?: HTMLElement | null
  importSession?: boolean
  stepStats?: KeyStepStats[]
  availableStepKeys?: string[]
}>()

const emit = defineEmits<{
  close: []
  selectKeyStep: [key: string]
}>()

const panel = ref<HTMLElement | null>(null)
const position = ref<{ x: number; y: number } | null>(null)
const dragging = ref(false)
const collapsed = ref(false)
const onLeft = computed(() => (position.value?.x ?? window.innerWidth) + (panel.value?.offsetWidth ?? 0) / 2 < window.innerWidth / 2)
let returnFocus: HTMLElement | null = null
let dragStart: { pointerId: number; x: number; y: number; left: number; top: number } | null = null
const floatingStyle = computed(() => props.embedded !== true && position.value
  ? { left: `${position.value.x}px`, top: `${position.value.y}px`, right: 'auto' }
  : undefined)

function placeCard(x: number, y: number): void {
  if (!panel.value || props.embedded === true) return
  const bounds = panel.value.getBoundingClientRect()
  position.value = {
    x: Math.max(16, Math.min(x, window.innerWidth - bounds.width - 16)),
    y: Math.max(16, Math.min(y, window.innerHeight - bounds.height - 16)),
  }
}

function keepCardVisible(): void {
  if (!panel.value) return
  const bounds = panel.value.getBoundingClientRect()
  placeCard(bounds.left, bounds.top)
}

function placeBesideWork(side: 'left' | 'right'): void {
  if (!panel.value) return
  const workspace = document.querySelector('.review-page')?.getBoundingClientRect()
  const toolbar = document.querySelector('.review-batch-toolbar, .review-deep-workspace__header')
  const left = side === 'left' ? (workspace?.left ?? 0) + 16 : (workspace?.right ?? window.innerWidth) - panel.value.offsetWidth - 16
  placeCard(left, (toolbar?.getBoundingClientRect().bottom ?? 80) + 8)
}

async function toggleCollapse(): Promise<void> {
  collapsed.value = !collapsed.value
  await nextTick()
  keepCardVisible()
}

function startDrag(event: PointerEvent): void {
  if (event.button !== 0 || !panel.value) return
  event.preventDefault()
  const bounds = panel.value.getBoundingClientRect()
  dragStart = { pointerId: event.pointerId, x: event.clientX, y: event.clientY, left: bounds.left, top: bounds.top }
  dragging.value = true
  const handle = event.currentTarget as HTMLElement
  handle.setPointerCapture(event.pointerId)
}

function moveCard(event: PointerEvent): void {
  if (!dragStart || event.pointerId !== dragStart.pointerId) return
  placeCard(dragStart.left + event.clientX - dragStart.x, dragStart.top + event.clientY - dragStart.y)
}

function stopDrag(): void {
  dragStart = null
  dragging.value = false
}

function moveWithKeys(event: KeyboardEvent): void {
  if (event.isComposing || event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey) return
  const directions: Record<string, [number, number]> = { ArrowLeft: [-16, 0], ArrowRight: [16, 0], ArrowUp: [0, -16], ArrowDown: [0, 16] }
  const direction = directions[event.key]
  if (!direction || !panel.value) return
  event.preventDefault()
  event.stopPropagation()
  const bounds = panel.value.getBoundingClientRect()
  placeCard(bounds.left + direction[0], bounds.top + direction[1])
}

function closeOnEscape(event: KeyboardEvent): void {
  if (props.embedded === true) return
  event.preventDefault()
  event.stopPropagation()
  emit('close')
}

onMounted(() => {
  if (props.embedded === true || !panel.value) return
  returnFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null
  placeBesideWork('right')
  if (returnFocus?.matches('.review-deep-workspace__panel-toggle')) panel.value.focus({ preventScroll: true })
  window.addEventListener('resize', keepCardVisible)
})

onBeforeUnmount(() => {
  if (props.embedded === true) return
  window.removeEventListener('resize', keepCardVisible)
  if (panel.value?.contains(document.activeElement)) {
    const target = returnFocus?.isConnected && returnFocus.matches('.review-deep-workspace__panel-toggle') ? returnFocus
      : document.querySelector<HTMLElement>('.review-page .review-deep-workspace__panel-toggle')
    target?.focus({ preventScroll: true })
  }
})

const preview = ref<ClassQuestionPreview | null>(null)
const previewState = ref<'loading' | 'ready' | 'error'>('loading')
const previewCache = new Map<string, ClassQuestionPreview>()
let previewGeneration = 0

const rubric = ref<ReviewRubricSection | null>(null)
const rubricState = ref<'loading' | 'ready' | 'error'>('loading')
let rubricGeneration = 0

const subIndex = computed(() => subQuestionOf(props.questionId)?.index ?? null)
const expandedQuestion = ref(false)
const partUnavailable = ref(false)
const currentPartOnly = computed(() => subIndex.value !== null
  && (!props.embedded || (props.diagnosis === true && !expandedQuestion.value)))
const stepCountStates = ['independent', 'carried', 'blank', 'uncertain'] as const

interface AnswerStep {
  point: ReviewRubricPoint
  stats?: KeyStepStats
  counts: { state: typeof stepCountStates[number]; count: number }[]
  noRecords: boolean
}

const rubricParts = computed(() => {
  const parts = new Map<string, { partId: string; label: string; reference: ReviewRubricPoint; steps: AnswerStep[] }>()
  for (const point of rubric.value?.points ?? []) {
    const stats = props.stepStats?.find(step => step.step_id === point.step_id && step.part_id === point.part_id)
    const counts = stepCountStates.map(state => ({ state, count: stats?.counts[state] ?? 0 })).filter(({ count }) => count > 0)
    const step = { point, stats, counts, noRecords: Boolean(stats && !Object.values(stats.counts).some(Boolean)) }
    const part = parts.get(point.part_id)
    if (part) part.steps.push(step)
    else parts.set(point.part_id, { partId: point.part_id, label: point.part_label, reference: point, steps: [step] })
  }
  return [...parts.values()]
})

const referenceGroups = computed(() => {
  const parts = rubricParts.value
  if (props.diagnosis && parts.length) return [{ id: props.questionId, title: props.questionId, parts }]
  return parts.map(part => ({
    id: part.partId,
    title: [props.questionId, part.label || part.partId].filter(Boolean).join(' · '),
    parts: [part],
  }))
})

function canOpenKeyStep(key: string): boolean {
  return props.availableStepKeys?.includes(key) ?? true
}

function dedupedAnswers(point: ReviewRubricPoint): string[] {
  return dedupeAcceptedAnswers(point.accepted_answers, point.standard_answer)
}

function finalAnswerText(point: ReviewRubricPoint): string {
  const base = point.require_final_answer ? '必须明确写出' : '不要求单独写出'
  return point.final_answer_rule ? `${base}；${point.final_answer_rule}` : base
}

async function loadPreview(): Promise<void> {
  const generation = ++previewGeneration
  const cacheKey = `${props.sessionId}::${props.questionId}::${currentPartOnly.value}`
  const cached = previewCache.get(cacheKey)
  preview.value = cached ?? null
  previewState.value = cached ? 'ready' : 'loading'
  if (cached) return
  try {
    const loaded = await classAnalysisApi.getQuestionPreview(
      props.sessionId,
      props.questionId,
      { currentPartOnly: currentPartOnly.value },
    )
    if (generation !== previewGeneration) return
    if (props.embedded && props.diagnosis && currentPartOnly.value && !loaded.text?.trim() && !loaded.rich_content.question_blocks.length) {
      partUnavailable.value = true
      expandedQuestion.value = true
      return
    }
    previewCache.set(cacheKey, loaded)
    preview.value = loaded
    previewState.value = 'ready'
  } catch {
    if (generation !== previewGeneration) return
    previewState.value = 'error'
  }
}

async function loadRubric(): Promise<void> {
  const generation = ++rubricGeneration
  rubric.value = null
  rubricState.value = 'loading'
  try {
    const loaded = await loadReviewRubric(props.sessionId, props.questionId)
    if (generation !== rubricGeneration) return
    rubric.value = loaded
    rubricState.value = 'ready'
  } catch {
    if (generation !== rubricGeneration) return
    rubricState.value = 'error'
  }
}

watch([() => props.sessionId, () => props.questionId], () => {
  expandedQuestion.value = false
  partUnavailable.value = false
  void loadRubric()
}, { immediate: true })
watch([() => props.sessionId, () => props.questionId, currentPartOnly], loadPreview, { immediate: true })
</script>

<template>
  <aside
    v-bind="$attrs"
    ref="panel"
    class="review-answer-panel"
    :class="{ 'review-answer-panel--embedded': embedded, 'review-answer-panel--floating': !embedded, 'review-answer-panel--diagnosis': diagnosis, 'is-dragging': dragging, 'is-collapsed': collapsed }"
    :style="floatingStyle"
    data-testid="review-answer-panel"
    :role="props.embedded === true ? undefined : 'dialog'"
    :aria-modal="props.embedded === true ? undefined : false"
    :tabindex="props.embedded === true ? undefined : -1"
    aria-label="题目与答案"
    @keydown.esc="closeOnEscape"
  >
    <header v-if="props.embedded !== true" class="review-answer-panel__header question-heading">
      <h3 class="question-number"><button type="button" class="review-answer-panel__drag-handle"
        aria-label="移动题目与答案题卡，按方向键调整位置" title="拖动题卡或按方向键微调"
        @pointerdown="startDrag" @pointermove="moveCard" @pointerup="stopDrag"
        @pointercancel="stopDrag" @lostpointercapture="stopDrag" @keydown="moveWithKeys"
      ><GripVertical :size="16" aria-hidden="true" />题目与答案 <span :title="questionId">{{ questionId }}</span></button></h3>
      <AppIconButton size="small" :label="onLeft ? '移到右侧' : '移到左侧'" :icon="onLeft ? PanelRight : PanelLeft"
        @click="placeBesideWork(onLeft ? 'right' : 'left')" />
      <AppIconButton size="small" :label="collapsed ? '展开题卡' : '收起题卡'" :icon="collapsed ? ChevronDown : ChevronUp"
        :aria-expanded="!collapsed" @click="toggleCollapse" />
      <AppIconButton label="关闭题目与答案面板" icon="close" @click="emit('close')" />
    </header>

    <div v-show="!collapsed" :key="`${sessionId}:${questionId}`" class="review-answer-panel__scroll">
      <section class="review-answer-panel__section review-answer-panel__stem question-reading"
        :aria-labelledby="diagnosis ? undefined : 'review-answer-question-title'" :aria-label="diagnosis ? '原题' : undefined">
        <h4 v-if="!diagnosis" id="review-answer-question-title">{{ currentPartOnly ? `第 ${subIndex} 小问题干` : '原题' }}</h4>
        <div v-else-if="subIndex !== null && !partUnavailable" class="diagnosis-stem-switch">
          <b>{{ currentPartOnly ? '当前小问' : '整题题面' }}</b>
          <button type="button" class="app-text-action" :aria-expanded="expandedQuestion"
            @click="expandedQuestion = !expandedQuestion">
            {{ currentPartOnly ? '展开整题' : '只看当前小问' }}
            <component :is="currentPartOnly ? ChevronDown : ChevronUp" :size="15" />
          </button>
        </div>
        <div
          v-if="previewState === 'loading'"
          class="review-answer-panel__skeleton"
          role="status"
        >
          正在读取原题…
        </div>
        <p v-else-if="previewState === 'error'" class="review-answer-panel__warning" role="alert">
          原题暂时无法读取。
          <AppButton type="button" variant="secondary" size="small" @click="loadPreview">重试</AppButton>
        </p>
        <template v-else-if="preview">
          <p v-if="preview.notice" class="review-answer-panel__muted">{{ preview.notice }}</p>
          <QuestionContentRenderer
            v-if="preview.rich_content.question_blocks.length || preview.text || !preview.notice"
            :blocks="preview.rich_content.question_blocks"
            :fallback="preview.text"
            empty-label="此题尚无可预览的原题内容"
            image-alt="原题配图"
            typeset-text
          />
        </template>
      </section>

      <section class="review-answer-panel__section review-answer-panel__rubric"
        :aria-labelledby="embedded ? undefined : 'review-answer-rubric-title'"
        :aria-label="embedded ? '参考答案与给分要点' : undefined"
      >
        <h4 v-if="!embedded" id="review-answer-rubric-title">参考答案与给分要点</h4>
        <p v-if="rubricState === 'loading'" class="review-answer-panel__muted">
          正在读取评分标准…
        </p>
        <p v-else-if="rubricState === 'error'" class="review-answer-panel__warning" role="alert">
          评分标准暂时无法读取。
          <AppButton type="button" variant="secondary" size="small" @click="loadRubric">重试</AppButton>
        </p>
        <p v-else-if="rubric && rubric.points.length === 0" class="review-answer-panel__muted">
          当前题没有更细的评分要点。
        </p>
        <p v-else-if="!rubric" class="review-answer-panel__muted">
          当前题没有可展示的评分标准。
        </p>
        <section v-for="group in referenceGroups" :key="group.id" class="review-answer-panel__part">
          <h5 v-if="!diagnosis && rubricParts.length > 1">{{ group.parts[0]?.label || group.id }}</h5>
          <span v-if="!embedded" class="review-answer-panel__reference-label">参考解答与小问规则</span>
          <Teleport :to="referenceTarget ?? 'body'" :disabled="!referenceTarget">
            <QuestionAnswerPreview label="参考解答与小问规则" :title="group.title"
              :stem-label="currentPartOnly ? '本小问题干' : undefined"
              :question="preview ? { question_text: preview.text, rich_content: preview.rich_content } : null">
              <template v-for="part in group.parts" :key="part.partId">
                <h3 v-if="group.parts.length > 1" class="review-answer-panel__reference-title">{{ part.label || part.partId }}</h3>
                <dl class="review-answer-panel__details">
                  <template v-if="part.reference.standard_answer">
                    <dt>{{ part.steps.some(({ point }) => point.answer_kind === 'conditions') ? '参考解答与示例答案' : '参考解答' }}</dt>
                    <dd><QuestionHtmlBlock :text="part.reference.standard_answer" :inline="false" typeset-text /></dd>
                  </template>
                  <template v-if="dedupedAnswers(part.reference).length">
                    <dt>等价答案</dt>
                    <dd><QuestionHtmlBlock :text="dedupedAnswers(part.reference).join('；')" typeset-text /></dd>
                  </template>
                  <template v-if="part.reference.answer_only_max_score !== null">
                    <dt>仅写答案</dt>
                    <dd>最高 {{ formatScore(part.reference.answer_only_max_score) }} 分</dd>
                  </template>
                  <template v-if="part.reference.require_final_answer !== null">
                    <dt>最终答案要求</dt>
                    <dd><QuestionHtmlBlock :text="finalAnswerText(part.reference)" typeset-text /></dd>
                  </template>
                </dl>
              </template>
            </QuestionAnswerPreview>
          </Teleport>
          <template v-for="part in group.parts" :key="part.partId">
            <h3 v-if="diagnosis && group.parts.length > 1" class="review-answer-panel__part-title">{{ part.label || part.partId }}</h3>
            <details
              v-for="{ point, stats, counts, noRecords } in part.steps"
              :key="`${point.part_id}:${point.step_id}`"
              class="review-answer-panel__point"
            >
              <summary class="review-answer-panel__point-header">
                <ChevronRight class="review-answer-panel__point-chevron" :size="14" aria-hidden="true" />
                <span class="review-answer-panel__point-identity">{{ point.step_id }}</span>
                <QuestionHtmlBlock
                  class="review-answer-panel__point-goal fx-disclosure-clamp"
                  :text="point.core_goal || point.part_label"
                  inline
                  typeset-text
                />
                <span v-if="!importSession" class="review-answer-panel__point-score">{{ formatScore(point.score) }} 分</span>
                <span v-if="counts.length || stats?.key_steps.length || noRecords" class="review-answer-panel__step-stats">
                  <span v-if="noRecords">无逐步记录</span>
                  <span v-else-if="counts.length" class="review-answer-panel__step-counts">
                    <span v-for="entry in counts" :key="entry.state">
                      {{ STEP_STATE_LABELS[entry.state] }} <b>{{ entry.count }} 人</b>
                    </span>
                  </span>
                  <span v-if="stats?.key_steps.length" class="review-answer-panel__step-targets">
                    <button v-for="target in stats.key_steps" :key="target.key" type="button"
                      class="review-answer-panel__key-step app-text-action"
                      :disabled="!canOpenKeyStep(target.key)"
                      :title="canOpenKeyStep(target.key) ? '查看本关键步骤的诊断' : '本场没有该关键步骤的可汇总记录'"
                      @click.stop.prevent="emit('selectKeyStep', target.key)">
                      {{ target.name }}
                      <ChevronRight v-if="canOpenKeyStep(target.key)" :size="12" aria-hidden="true" />
                    </button>
                  </span>
                </span>
              </summary>
              <p v-if="!embedded && !point.required_elements.length && !point.deduction_rules.length && point.answer_kind !== 'conditions'"
                class="review-answer-panel__muted">未列出其他得分条件或扣分例外。</p>
              <p v-if="point.answer_kind === 'conditions'" class="review-answer-panel__answer-kind">
                按条件判对，参考答案只是示例。满足全部条件即可得分。
              </p>
              <dl v-if="point.required_elements.length || point.deduction_rules.length" class="review-answer-panel__details">
                <template v-if="point.required_elements.length">
                  <dt>{{ point.answer_kind === 'conditions' ? '判对条件' : '得分条件' }}</dt>
                  <dd><QuestionHtmlBlock :text="point.required_elements.join('；')" typeset-text /></dd>
                </template>
                <template v-if="point.deduction_rules.length">
                  <dt>扣分例外</dt>
                  <dd><QuestionHtmlBlock :text="point.deduction_rules.join('；')" typeset-text /></dd>
                </template>
              </dl>
              <p v-if="stats?.counts.independent_confirmed_ai" class="review-answer-panel__step-note">
                独立失分中有 {{ stats.counts.independent_confirmed_ai }} 人由教师确认总分，步骤沿用 AI 判断。
              </p>
              <p v-if="stats && !stats.key_steps.length" class="review-answer-panel__step-note">未挂关键步骤</p>
            </details>
          </template>
        </section>
      </section>
    </div>
  </aside>
</template>
