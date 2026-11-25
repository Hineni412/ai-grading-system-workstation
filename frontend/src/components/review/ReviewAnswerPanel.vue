<script setup lang="ts">
import QuestionAnswerPreview from '../question-bank/QuestionAnswerPreview.vue'
import AppIconButton from '../design-system/AppIconButton.vue'
import AppButton from '../design-system/AppButton.vue'
import { ChevronRight, GripVertical } from '@lucide/vue'
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { KeyStepStats } from '../../api/step-diagnosis'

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
  compactQuestion?: boolean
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
  placeCard(window.innerWidth - panel.value.offsetWidth - 24, 88)
  panel.value.focus({ preventScroll: true })
  window.addEventListener('resize', keepCardVisible)
})

onBeforeUnmount(() => {
  if (props.embedded === true) return
  window.removeEventListener('resize', keepCardVisible)
  if (panel.value?.contains(document.activeElement)) {
    const target = returnFocus?.isConnected ? returnFocus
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

const rubricParts = computed(() => {
  const parts = new Map<string, { partId: string; label: string; reference: ReviewRubricPoint; points: ReviewRubricPoint[] }>()
  for (const point of rubric.value?.points ?? []) {
    const part = parts.get(point.part_id)
    if (part) part.points.push(point)
    else parts.set(point.part_id, { partId: point.part_id, label: point.part_label, reference: point, points: [point] })
  }
  return [...parts.values()]
})

function statsFor(point: ReviewRubricPoint): KeyStepStats | undefined {
  return props.stepStats?.find((step) => step.step_id === point.step_id && step.part_id === point.part_id)
}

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
  const cacheKey = `${props.sessionId}::${props.questionId}`
  const cached = previewCache.get(cacheKey)
  preview.value = cached ?? null
  previewState.value = cached ? 'ready' : 'loading'
  if (cached) return
  try {
    const loaded = await classAnalysisApi.getQuestionPreview(
      props.sessionId,
      props.questionId,
    )
    if (generation !== previewGeneration) return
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

watch(
  () => [props.sessionId, props.questionId],
  () => {
    void loadPreview()
    void loadRubric()
  },
  { immediate: true },
)
</script>

<template>
  <Teleport to="body" :disabled="props.embedded === true">
  <aside
    v-bind="$attrs"
    ref="panel"
    class="review-answer-panel"
    :class="{ 'review-answer-panel--embedded': props.embedded === true, 'review-answer-panel--floating': props.embedded !== true, 'is-dragging': dragging }"
    :style="floatingStyle"
    data-testid="review-answer-panel"
    :role="props.embedded === true ? undefined : 'dialog'"
    :aria-modal="props.embedded === true ? undefined : false"
    :tabindex="props.embedded === true ? undefined : -1"
    aria-label="题目与答案"
    @keydown.esc="closeOnEscape"
  >
    <header v-if="props.embedded !== true" class="review-answer-panel__header">
      <h3><button type="button" class="review-answer-panel__drag-handle"
        aria-label="移动题目与答案题卡，按方向键调整位置" title="拖动移动；方向键微调"
        @pointerdown="startDrag" @pointermove="moveCard" @pointerup="stopDrag"
        @pointercancel="stopDrag" @lostpointercapture="stopDrag" @keydown="moveWithKeys"
      ><GripVertical :size="16" aria-hidden="true" />题目与答案</button></h3>
      <AppIconButton label="关闭题目与答案面板" icon="close" @click="emit('close')" />
    </header>

    <div class="review-answer-panel__scroll">
      <section class="review-answer-panel__section" aria-labelledby="review-answer-question-title">
        <h4 id="review-answer-question-title">原题</h4>
        <p v-if="subIndex !== null" class="review-answer-panel__muted">
          本题为第 {{ subIndex }} 小问
        </p>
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
            :blocks="preview.rich_content.question_blocks"
            :fallback="preview.text"
            empty-label="此题尚无可预览的原题内容"
            image-alt="原题配图"
            media-mode="detail"
            :dense="compactQuestion"
            typeset-text
          />
        </template>
      </section>

      <section class="review-answer-panel__section"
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
        <section v-for="part in rubricParts" :key="part.partId" class="review-answer-panel__part">
          <h5 v-if="rubricParts.length > 1">{{ part.label || part.partId }}</h5>
          <QuestionAnswerPreview label="参考解答与小问规则" :title="[questionId, part.label || part.partId].filter(Boolean).join(' · ')"
            :question="preview ? { question_text: preview.text, rich_content: preview.rich_content } : null">
            <dl class="review-answer-panel__details">
              <template v-if="part.reference.standard_answer">
                <dt>{{ part.points.some(point => point.answer_kind === 'conditions') ? '参考解答与示例答案' : '参考解答' }}</dt>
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
          </QuestionAnswerPreview>
          <details
            v-for="point in part.points"
            :key="`${point.part_id}:${point.step_id}`"
            class="review-answer-panel__point"
          >
            <summary class="review-answer-panel__point-header">
              <ChevronRight v-if="embedded" class="review-answer-panel__point-chevron" :size="14" aria-hidden="true" />
              <span class="review-answer-panel__point-identity">{{ point.step_id }}</span>
              <QuestionHtmlBlock
                class="review-answer-panel__point-goal"
                :text="point.core_goal || point.part_label"
                inline
                typeset-text
              />
              <span v-if="!importSession" class="review-answer-panel__point-score">{{ formatScore(point.score) }} 分</span>
              <span v-if="statsFor(point)" class="review-answer-panel__step-stats">
                <span class="review-answer-panel__step-targets">
                  <button v-for="target in statsFor(point)?.key_steps" :key="target.key" type="button"
                    class="review-answer-panel__key-step"
                    :disabled="!canOpenKeyStep(target.key)"
                    :title="canOpenKeyStep(target.key) ? '查看本关键步骤的诊断' : '本场没有该关键步骤的可汇总记录'"
                    @click.stop.prevent="emit('selectKeyStep', target.key)">{{ target.name }}</button>
                  <span v-if="!statsFor(point)?.key_steps.length">未挂关键步骤</span>
                </span>
                <span v-if="!Object.values(statsFor(point)?.counts ?? {}).some(Boolean)">
                  暂无逐步记录
                </span>
                <span v-else class="review-answer-panel__step-counts">
                  <span><span>独立失分</span><b>{{ statsFor(point)?.counts.independent ?? 0 }} 人</b></span>
                  <span><span>受前一步影响</span><b>{{ statsFor(point)?.counts.carried ?? 0 }} 人</b></span>
                  <span><span>整题未作答</span><b>{{ statsFor(point)?.counts.blank ?? 0 }} 人</b></span>
                  <span v-if="statsFor(point)?.counts.uncertain"><span>AI 判不准</span><b>{{ statsFor(point)?.counts.uncertain }} 人</b></span>
                </span>
                <span v-if="statsFor(point)?.counts.independent_confirmed_ai">其中 {{ statsFor(point)?.counts.independent_confirmed_ai }} 人为教师确认总分，步骤为 AI 判断</span>
              </span>
            </summary>
            <p v-if="point.answer_kind === 'conditions'" class="review-answer-panel__answer-kind">
              按条件判对，参考答案只是示例。满足全部条件即可得分。
            </p>
            <dl class="review-answer-panel__details">
              <template v-if="point.required_elements.length">
                <dt>{{ point.answer_kind === 'conditions' ? '判对条件' : '得分条件' }}</dt>
                <dd><QuestionHtmlBlock :text="point.required_elements.join('；')" typeset-text /></dd>
              </template>
            </dl>
            <details v-if="point.deduction_rules.length" class="review-answer-panel__exceptions">
              <summary>扣分例外</summary>
              <QuestionHtmlBlock :text="point.deduction_rules.join('；')" typeset-text />
            </details>
          </details>
        </section>
      </section>
    </div>
  </aside>
  </Teleport>
</template>
