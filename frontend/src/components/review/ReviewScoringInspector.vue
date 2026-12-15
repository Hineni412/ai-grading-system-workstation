<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, reactive, ref, watch } from 'vue'

import {
  type ReviewRubricPoint,
  type ReviewRubricSection,
} from '../../api/review'
import {
  reviewDraftKey,
  reviewTarget,
  scoreIssue,
  useReviewDraftStore,
  canReviewSteps as supportsStepReview,
  type ReviewTarget, stepNeedsReview, stepNumber,
} from '../../stores/review-drafts'
import { useReviewQueueStore } from '../../stores/review-queue'
import { displayErrorCategory, displayStepEvidence, isRubricOnlyDeduction, stepExplanation, translateGradingReason } from '../../utils/grading-reasons'
import { formatPercent, formatScore } from '../../lib/format'
import { invalidateSessionResults } from '../results-center/session-results-cache'
import {
  cachedReviewRubric,
  hasReviewRubric,
  loadReviewRubric,
  reviewRubricCacheKey,
} from './review-rubric-cache'
import {
  buildStepMarks,
  draftStepsToScoreMap,
  teacherStepsFor,
  type StepMark,
} from '../results-center/step-marks'
import QuestionHtmlBlock from '../question-bank/QuestionHtmlBlock.vue'
import StatePanel from '../design-system/StatePanel.vue'
import AppButton from '../design-system/AppButton.vue'
import StatusBadge from '../design-system/StatusBadge.vue'
import ReviewFeedbackToast from './ReviewFeedbackToast.vue'
import ReviewShortcutGuide from './ReviewShortcutGuide.vue'
import ReviewStepRecord from './ReviewStepRecord.vue'
import { reviewStatus } from './review-status'
import { useReviewEditUndo } from './useReviewEditUndo'

const reviewStore = useReviewQueueStore()
const draftStore = useReviewDraftStore()
const props = withDefaults(
  defineProps<{
    stayAfterConfirm?: boolean
    refreshingSavedScore?: boolean
  }>(),
  { stayAfterConfirm: false, refreshingSavedScore: false },
)
const rubric = ref<ReviewRubricSection | null>(null)
const rubricState = ref<'idle' | 'loading' | 'ready' | 'error'>('idle')
const submitting = ref(false)
const feedback = ref('')
const stepModeNotice = computed(() => currentDraft.value?.stepNotice ?? '')
let rubricGeneration = 0
let selectionVersion = 0

const emit = defineEmits<{
  confirmed: [target: ReviewTarget, isCurrent: () => boolean]
}>()

const item = computed(() => reviewStore.currentItem)
const sessionDraftCount = computed(() => Object.values(draftStore.drafts)
  .filter(draft => draft.sessionId === item.value?.session_id && draft.dirty).length)
const currentDraft = computed(() => {
  const current = item.value
  return current === null ? null : draftStore.drafts[reviewDraftKey(current)] ?? null
})
const { previous, undo } = useReviewEditUndo(currentDraft)
watch([
  () => reviewStore.contextGeneration, () => reviewStore.mode,
  () => item.value?.session_id, () => item.value?.question_id, () => item.value?.student_id,
  () => item.value?.review_item_id, () => item.value?.result_id, () => item.value?.detail_id,
], () => {
  selectionVersion += 1
  feedback.value = ''
  quickInvalid.clear()
  quickNotice.value = ''
}, { flush: 'sync' })

const stepMarks = computed<StepMark[]>(() => {
  const it = item.value
  if (!it) return []
  return buildStepMarks(
    it,
    rubric.value,
    teacherStepsFor(it) ?? draftStepsToScoreMap(currentDraft.value?.stepScores ?? []),
  )
})
const stepMarkByKey = computed(() => new Map(stepMarks.value.map((m) => [m.key, m])))
const stepMarkFocusKey = computed(() => {
  const focus = reviewStore.stepMarkFocus
  return focus && focus.reviewItemId === item.value?.review_item_id ? focus.stepKey : null
})
const rubricPointsEl = ref<HTMLElement | null>(null)
function stepMarkFor(point: ReviewRubricPoint): StepMark | undefined {
  return stepMarkByKey.value.get(`${point.part_id}::${point.step_id}`)
}
function onStepRowHover(point: ReviewRubricPoint): void {
  const mark = item.value && stepMarkFor(point)
  if (mark) reviewStore.setStepMarkHover(item.value!.review_item_id, mark.key)
}
function onStepRowLeave(): void {
  if (item.value) reviewStore.setStepMarkHover(item.value.review_item_id, null)
}
watch(stepMarkFocusKey, (key) => {
  if (!key || reviewStore.stepMarkFocus?.source !== 'click') return
  nextTick(() => {
    rubricPointsEl.value
      ?.querySelector(`[data-step-mark-key="${CSS.escape(key)}"]`)
      ?.scrollIntoView({ block: 'nearest' })
  })
})
const rubricTargetKey = computed(() => {
  const current = item.value
  return current
    ? reviewRubricCacheKey(current.session_id, current.question_id)
    : null
})
const issue = computed(() => {
  if (!item.value || !currentDraft.value) return null
  return scoreIssue(currentDraft.value.scoreText, item.value.max_score)
})
const submitDisabled = computed(() =>
  !item.value ||
  !currentDraft.value ||
  quickInvalid.size > 0 ||
  issue.value !== null ||
  (currentDraft.value?.stepScores?.some((step) => scoreIssue(step.scoreText, step.maxScore) !== null) ?? false) ||
  submitting.value || props.refreshingSavedScore,
)
const disabledReason = computed(() => {
  if (!item.value) return '请先选择一条复核记录'
  if (quickInvalid.size > 0) return '请先修正标红的步骤分'
  if (issue.value) return issue.value
  if (submitting.value) return '正在确认当前评分'
  if (props.refreshingSavedScore) return '请先重新读取已保存的评分'
  return ''
})
const evidenceSteps = computed(() => stringList(item.value?.metadata.evidence_steps))
const writingReview = computed(() => {
  const meta = item.value?.metadata
  const check = meta?.equation_check
  if (!check || typeof check !== 'object') return []
  const values = check as Record<string, unknown>
  const notes: string[] = []
  const deduction = Number(meta?.presentation_deduction)
  const category = 'verification' in values ? '专项分' : '书写分'
  if (deduction > 0) notes.push(`AI 另扣${category} ${deduction} 分，数学步骤分保留。复核时请确认扣分后的总分。`)
  for (const [key, name] of [['setup', '设元'], ['conclusion', '答句'], ['verification', '验根']] as const) {
    if (!(key in values)) continue
    if (key === 'conclusion' && values[key] === 'not_applicable') {
      notes.push('结果未得分，不扣答句分')
      continue
    }
    const verdict = ({ present: '已写', missing: '缺失', invalid: '未排除不合要求的根', reversed: '对象写反', not_applicable: '无需填写' } as Record<string, string>)[String(values[key])] ?? '待核对'
    const excerpt = values[key + '_evidence']
    notes.push(`${name}${verdict}${excerpt ? ' · ' + excerpt : ''}`)
  }
  return notes
})
const missingSteps = computed(() => stringList(item.value?.metadata.missing_steps))
const stepAssessments = computed(() => {
  const raw = item.value?.metadata.step_assessments
  if (!Array.isArray(raw)) return []
  return raw.flatMap((entry) => {
    if (!entry || typeof entry !== 'object') return []
    const record = entry as Record<string, unknown>
    const stepId = typeof record.step_id === 'string' ? record.step_id.trim() : ''
    if (!stepId) return []
    const score = typeof record.score_awarded === 'number' && Number.isFinite(record.score_awarded)
      ? record.score_awarded
      : null
    const achievement = typeof record.achievement === 'string' ? record.achievement.trim() : ''
    const reason = stepExplanation(record.reason, record.brief)
    const studentEvidence = displayStepEvidence(record.student_evidence)
    const missingOrError = stepExplanation(record.missing_or_error)
    const partId = typeof record.part_id === 'string' ? record.part_id.trim() : ''
    return [{ stepId, partId, score, achievement, reason: reason === missingOrError ? '' : reason, studentEvidence, missingOrError }]
  })
})
const canReviewSteps = computed(() => Boolean(item.value && supportsStepReview(item.value, rubric.value)))
function beginStepReview(): void {
  if (item.value) draftStore.ensureSteps(item.value, rubric.value)
}

function setStepScore(partId: string, stepId: string, value: string): void {
  if (!currentDraft.value?.stepScores) return
  const index = currentDraft.value.stepScores.findIndex((step) => step.partId === partId && step.stepId === stepId)
  draftStore.updateStep(currentDraft.value.key, index, { scoreText: value })
}

function stepDraft(partId: string, stepId: string) {
  return currentDraft.value?.stepScores?.find((step) => step.partId === partId && step.stepId === stepId)
}

function stepState(partId: string, stepId: string, maxScore: number): {
  text: string
  tone: 'teacher' | 'warning' | 'muted'
} {
  const value = stepDraft(partId, stepId)?.scoreText ?? ''
  if (value === '') return { text: `—/${formatScore(maxScore)} 待评分`, tone: 'muted' }
  return Number(value) === maxScore
    ? { text: `${value}/${formatScore(maxScore)} 达成`, tone: 'teacher' }
    : { text: `${value}/${formatScore(maxScore)} 未达成`, tone: 'warning' }
}

function hasStepEvidence(point: ReviewRubricPoint): boolean {
  const assessment = stepAssessmentFor(point)
  return Boolean(
    assessment?.reason || assessment?.studentEvidence || assessment?.missingOrError,
  )
}

function stepAssessmentFor(point: ReviewRubricPoint) {
  const matches = stepAssessments.value.filter((step) => step.stepId === point.step_id
    && (!step.partId || step.partId === point.part_id))
  return matches.length === 1 ? matches[0] : null
}

function stepAiVerdict(point: ReviewRubricPoint): string | null {
  const assessment = stepAssessmentFor(point)
  if (!assessment) return null
  const parts: string[] = []
  if (assessment.achievement) parts.push(achievementLabel(assessment.achievement))
  parts.push(`${formatScore(assessment.score)}/${formatScore(point.score)}`)
  return `AI · ${parts.join(' ')}`
}

const achievementLabel = (value: string): string => ({
  full: '完成',
  equivalent: '等价完成',
  partial: '部分完成',
  none: '未完成',
  uncertain: '无法确定（按最优判断给分）',
}[value] ?? value)
const aiScore = computed(() => {
  const original = item.value?.metadata.ai_score_awarded
  if (typeof original === 'number' && Number.isFinite(original)) return original
  return item.value?.score_source === 'ai' ? item.value.score_awarded : null
})
const hasAiAssessment = computed(() => aiScore.value != null || stepAssessments.value.length > 0
  || evidenceSteps.value.length > 0 || missingSteps.value.length > 0)
const statusLabel = computed(() => item.value ? reviewStatus[item.value.score_status].label : '')
const statusTone = computed(() => item.value ? reviewStatus[item.value.score_status].tone : 'neutral')
const candidates = computed(() => (item.value?.candidate_scores ?? []).flatMap((candidate) => {
  const score = typeof candidate.score === 'number' && Number.isFinite(candidate.score)
    ? candidate.score
    : null
  const confidence = typeof candidate.confidence === 'number' && Number.isFinite(candidate.confidence)
    ? candidate.confidence
    : null
  const reason = typeof candidate.reason === 'string' ? candidate.reason.trim() : ''
  if (score === null && !reason) return []
  return [{ score, confidence, reason }]
}))

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((entry) => {
    if (typeof entry !== 'string') return []
    const text = entry.trim()
    return text ? [text] : []
  })
}

function formatConfidence(value: number | null): string {
  if (value === null) return '未提供'
  return formatPercent(value)
}


const riskText = computed(() => {
  const current = item.value
  if (!current) return ''
  const parts: string[] = []
  // 教师已确认的条目只展示扣分原因；error_summary 里的流程性说明（如
  // teacher_score_locked）与最终分锁互相矛盾，不再并列显示。
  if (current.score_status === 'teacher_final') {
    const reason = current.deduction_reason?.trim()
    if (reason) parts.push(stepExplanation(translateGradingReason(reason)))
  } else {
    if (current.score_status === 'ungraded') parts.push('当前记录尚未评分')
    else if (current.score_status === 'failed') parts.push('自动处理失败，请教师直接评分')
    for (const value of [current.deduction_reason, displayErrorCategory(current.error_category), current.error_summary]) {
      if (rubric.value?.points.length && isRubricOnlyDeduction(value)) continue
      const text = typeof value === 'string' ? stepExplanation(translateGradingReason(value)) : ''
      if (text && text !== '需复核') parts.push(text)
    }
    if (current.score_status === 'ai_review' && !parts.length) parts.push('AI 结果需要教师复核')
  }
  return [...new Set(parts)].join('；')
})

// 快捷给分条：逐步骤数字输入，与草稿为同一来源；聚焦时高亮并滚到对应步骤卡。
const quickBar = ref<HTMLElement | null>(null)
const inspectorRoot = ref<HTMLElement | null>(null)
const activeStepKey = ref('')
const quickInvalid = reactive(new Set<string>())
const quickNotice = ref('')

function onQuickStepFocus(step: { partId: string; stepId: string }): void {
  activeStepKey.value = stepKey(step)
  inspectorRoot.value
    ?.querySelector<HTMLElement>(`[data-step-key="${CSS.escape(stepKey(step))}"]`)
    ?.scrollIntoView?.({ block: 'nearest' })
}

function onQuickStepBlur(): void {
  activeStepKey.value = ''
}

function focusQuickInput(partId: string, stepId: string, event: MouseEvent): void {
  if ((event.target as HTMLElement).closest('details, summary, input, button, a')) return
  const index = currentDraft.value?.stepScores?.findIndex(
    (step) => step.partId === partId && step.stepId === stepId,
  ) ?? -1
  quickBar.value?.querySelectorAll<HTMLInputElement>('input')[index]?.focus()
}

function stepKey(step: { partId: string; stepId: string }): string {
  return `${step.partId}:${step.stepId}`
}

function quickStepMaxLength(maxScore: number): number {
  // 多留一位让"直接打新数字覆盖旧值"先进入输入框，再由校验归一化或标错。
  return Math.max(1, Math.min(3, String(Math.max(0, maxScore)).length + 1))
}

function onQuickStep(step: { partId: string; stepId: string; maxScore: number }, index: number, event: Event): void {
  const input = event.target as HTMLInputElement
  const raw = input.value.trim()
  const key = stepKey(step)
  quickNotice.value = ''
  // 直接打新数字覆盖旧值时浏览器会得到类似 "02" 的串，按整数归一化后照常接受。
  const normalized = /^\d+$/.test(raw) ? String(Number(raw)) : raw
  if (raw === '' || (/^\d+$/.test(raw) && scoreIssue(normalized, step.maxScore) === null)) {
    quickInvalid.delete(key)
    setStepScore(step.partId, step.stepId, normalized)
    input.value = normalized
    // 当前值仍可能追加成合法的多位数（如满分 12 时先输入 1）就不前进焦点。
    const mayExtend = normalized !== ''
      && String(step.maxScore).length > normalized.length
      && Number(normalized) * 10 <= step.maxScore
    if (normalized !== '' && !mayExtend) {
      const inputs = [...(quickBar.value?.querySelectorAll<HTMLInputElement>('input') ?? [])]
      const next = inputs[index + 1]
      if (next) {
        next.focus()
        next.select()
      }
    }
    return
  }
  // 非法输入不写草稿，仅标记错误样式；原输入内容保留在框内供教师修改。
  quickInvalid.add(key)
  quickNotice.value = `第 ${index + 1} 步请填 0–${formatScore(step.maxScore)} 的整数`
}

function onQuickTotal(event: Event): void {
  quickNotice.value = ''
  setScoreText((event.target as HTMLInputElement).value)
}

function onQuickEnter(event: KeyboardEvent): void {
  if (event.isComposing || event.repeat || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return
  if (submitDisabled.value) {
    quickNotice.value = disabledReason.value || '当前评分暂不能提交'
    return
  }
  void submitCurrent()
}

function onQuickEscape(event: KeyboardEvent): void {
  ;(event.target as HTMLInputElement).blur()
}

// 深查条目打开/切换完成后把焦点落到快捷给分首格；搜索框、答案面板或别处输入中不抢焦点。
watch(
  () => `${currentDraft.value?.key ?? ''}:${currentDraft.value?.stepScores ? 'steps' : 'total'}`,
  async () => {
    if (!currentDraft.value) return
    await nextTick()
    const active = document.activeElement
    if (active instanceof Element
      && active.closest('.review-student-strip, .review-deep-workspace__header, .review-deep-workspace__divider, .review-answer-panel, [role="dialog"], input, textarea, [contenteditable]')) return
    quickBar.value?.querySelector<HTMLInputElement>('input:not(:disabled)')?.focus()
  },
  { immediate: true },
)

function setScoreText(value: string): void {
  if (!currentDraft.value) return
  draftStore.updateScore(currentDraft.value.key, value)
}

function selectScore(event: Event): void {
  ;(event.currentTarget as HTMLInputElement).select()
}

async function submitCurrent(): Promise<void> {
  const submittedItem = item.value
  const draft = currentDraft.value
  if (!submittedItem || !draft || submitDisabled.value || submitting.value
    || draft.sessionId !== submittedItem.session_id || draft.questionId !== submittedItem.question_id
    || draft.reviewItemId !== submittedItem.review_item_id) return

  const target = reviewTarget(submittedItem)
  const version = selectionVersion
  const isCurrent = () => version === selectionVersion
  submitting.value = true
  feedback.value = ''
  try {
    const outcome = await draftStore.confirmSingle(submittedItem, draft)
    if (outcome === 'saved') {
      invalidateSessionResults(target.sessionId)
      emit('confirmed', target, isCurrent)
    } else if (isCurrent()) {
      feedback.value = outcome === 'conflict'
        ? '这份答卷已在别处更新。教师草稿已保留，请返回批量页刷新后核对。'
        : '确认失败，教师草稿已保留。请检查网络后重试。'
    }
  } finally {
    submitting.value = false
  }
}

async function loadRubric(sessionId: number, questionId: string): Promise<void> {
  const generation = ++rubricGeneration
  const cacheKey = reviewRubricCacheKey(sessionId, questionId)
  rubric.value = null
  if (hasReviewRubric(cacheKey)) {
    rubric.value = cachedReviewRubric(cacheKey) ?? null
    rubricState.value = 'ready'
    return
  }

  rubricState.value = 'loading'
  try {
    const loaded = await loadReviewRubric(sessionId, questionId)
    if (generation !== rubricGeneration) return
    rubric.value = loaded
    rubricState.value = 'ready'
  } catch {
    if (generation !== rubricGeneration) return
    rubricState.value = 'error'
  }
}

watch(
  [item, currentDraft, submitting, () => props.refreshingSavedScore],
  ([current, draft, saving, refreshing], [previous]) => {
    if (current && (current !== previous || (draft === null && !saving && !refreshing))) {
      draftStore.ensureDraft(current)
    }
  },
  { immediate: true },
)

// 可分步复核时默认进入按步骤给分；草稿里已有步骤分则不覆盖教师已有输入。
watch(
  [canReviewSteps, currentDraft],
  ([ready, draft]) => {
    if (ready && draft && !draft.stepScores) beginStepReview()
  },
)

watch(
  rubricTargetKey,
  (next) => {
    const current = item.value
    if (!next || !current) {
      rubricGeneration += 1
      rubric.value = null
      rubricState.value = 'idle'
      return
    }
    void loadRubric(current.session_id, current.question_id)
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  selectionVersion += 1
  rubricGeneration += 1
})
</script>

<template>
  <section
    ref="inspectorRoot"
    class="review-scoring-inspector"
    data-testid="review-scoring-inspector"
    aria-label="评分与复核检查器"
  >
    <ReviewFeedbackToast
      :message="feedback"
      tone="error"
      @dismiss="feedback = ''"
    />
    <StatePanel
      v-if="!item || !currentDraft"
      kind="empty"
      :title="item ? '重新读取评分后可继续编辑' : '请选择一份答卷'"
    />

    <template v-else>
      <div :style="{ '--review-status-color': reviewStatus[item.score_status].color }" :data-score-status="item.score_status" class="review-scoring-inspector__scroll" data-testid="scoring-scroll-region">
        <header class="review-scoring-inspector__header">
          <p class="review-scoring-inspector__heading">
            <span class="review-scoring-inspector__heading-title">
              {{ item.question_id }} · {{ formatScore(item.max_score) }} 分
            </span>
            <StatusBadge
              v-if="currentDraft.dirty"
              tone="warning"
              label="教师草稿未确认"
            />
            <StatusBadge
              v-else
              :tone="statusTone"
              :label="statusLabel"
            />
          </p>
        </header>

        <section class="review-scoring-section" aria-labelledby="review-rubric-title">
          <h3 id="review-rubric-title">评分步骤</h3>
          <p v-for="note in writingReview" :key="note" class="review-scoring-section__muted">{{ note }}</p>
          <p v-if="rubricState === 'loading'" class="review-scoring-section__muted">正在读取当前题评分标准…</p>
          <p v-else-if="rubricState === 'error'" class="review-scoring-section__warning">
            评分标准暂时无法读取，不影响查看和编辑当前分数。
            <AppButton size="small" :disabled="submitting" @click="loadRubric(item.session_id, item.question_id)">重试</AppButton>
          </p>
          <p v-else-if="rubricState === 'ready' && !rubric" class="review-scoring-section__warning">
            当前题没有可展示的评分标准，请以原始证据和既有满分为准。
          </p>
          <template v-else-if="rubric">
            <ul v-if="rubric.knowledge_labels.length" class="review-scoring-tags" aria-label="知识点">
              <li v-for="label in rubric.knowledge_labels" :key="label">{{ label }}</li>
            </ul>
            <p v-if="currentDraft.stepScores && stepModeNotice" class="review-scoring-section__warning">{{ stepModeNotice }}</p>
            <div
              v-if="rubric.points.length"
              ref="rubricPointsEl"
              class="review-rubric-points"
              data-testid="review-rubric-points"
            >
              <article
                v-for="(point, pointIndex) in rubric.points"
                :key="`${point.part_id}:${point.step_id}`"
                class="review-rubric-point"
                :class="{ 'review-rubric-point--active': activeStepKey === `${point.part_id}:${point.step_id}`, 'review-rubric-point--red': stepNeedsReview(item, stepDraft(point.part_id, point.step_id)).red, 'review-rubric-point--linked': stepMarkFocusKey === `${point.part_id}::${point.step_id}` }"
                :data-step-key="`${point.part_id}:${point.step_id}`"
                :data-step-mark-key="`${point.part_id}::${point.step_id}`"
                @click="focusQuickInput(point.part_id, point.step_id, $event); stepMarkFor(point) && item && reviewStore.setStepMarkClick(item.review_item_id, `${point.part_id}::${point.step_id}`)"
                @mouseenter="onStepRowHover(point)"
                @mouseleave="onStepRowLeave"
              >
                <header class="review-rubric-point__header">
                  <span
                    class="review-rubric-point__goal"
                    :title="point.core_goal || point.part_label"
                  >
                    <span
                      v-if="stepMarkFor(point) && stepMarkFor(point)?.tone !== 'success'"
                      class="step-mark-badge"
                      :class="`is-${stepMarkFor(point)!.tone}`"
                    >{{ stepNumber(pointIndex) }}</span>
                    <template v-else>{{ stepNumber(pointIndex) }} </template><QuestionHtmlBlock :text="point.core_goal || point.part_label" inline typeset-text />
                    <i v-if="stepNeedsReview(item, stepDraft(point.part_id, point.step_id)).red" class="review-red-tag">{{ stepNeedsReview(item, stepDraft(point.part_id, point.step_id)).label }}</i>
                  </span>
                  <span
                    v-if="currentDraft.stepScores && stepDraft(point.part_id, point.step_id)"
                    class="review-rubric-point__state"
                    :data-tone="stepState(point.part_id, point.step_id, point.score).tone"
                  >
                    {{ stepState(point.part_id, point.step_id, point.score).text }}
                  </span>
                  <span v-else class="review-rubric-point__max">{{ formatScore(point.score) }} 分</span>
                </header>
                <div
                  v-if="stepAiVerdict(point) || hasStepEvidence(point)"
                  class="review-rubric-point__ai-line"
                >
                  <span v-if="stepAiVerdict(point)" class="review-rubric-point__ai">
                    {{ stepAiVerdict(point) }}
                  </span>
                  <span
                    v-if="stepAiVerdict(point) && hasStepEvidence(point)"
                    class="review-rubric-point__ai-separator"
                    aria-hidden="true"
                  >·</span>
                  <details
                    v-if="hasStepEvidence(point)"
                    class="review-rubric-point__evidence"
                  >
                    <summary>AI 依据</summary>
                    <div v-if="stepAssessmentFor(point)?.reason" class="review-rubric-point__evidence-block">
                      <QuestionHtmlBlock :text="stepAssessmentFor(point)!.reason" typeset-text />
                    </div>
                    <div v-if="stepAssessmentFor(point)?.studentEvidence" class="review-rubric-point__evidence-block">
                      <span class="review-rubric-point__evidence-label">依据</span>
                      <QuestionHtmlBlock :text="stepAssessmentFor(point)!.studentEvidence" typeset-text />
                    </div>
                    <div
                      v-if="stepAssessmentFor(point)?.missingOrError"
                      class="review-rubric-point__evidence-block review-rubric-point__evidence-block--warning"
                    >
                      <span class="review-rubric-point__evidence-label">缺漏</span>
                      <QuestionHtmlBlock :text="stepAssessmentFor(point)!.missingOrError" typeset-text />
                    </div>
                  </details>
                </div>
                <ReviewStepRecord v-if="currentDraft.stepScores && stepDraft(point.part_id, point.step_id)" :item="item" :draft="currentDraft" :index="pointIndex" :disabled="submitting" :process-required="point.process_required === true" />
              </article>
            </div>
            <p v-else class="review-scoring-section__muted">评分配置只提供了本题满分，暂无更细步骤。</p>
          </template>
        </section>

        <details
          v-if="hasAiAssessment"
          class="review-scoring-section review-scoring-section--ai review-ai-details"
        >
          <summary class="review-ai-details__line">
            AI {{ formatScore(aiScore) }}/{{ formatScore(item.max_score) }}
            · 置信度 {{ formatConfidence(item.confidence_score) }} · AI 依据
          </summary>
          <div class="review-ai-details__body">
            <ul v-if="evidenceSteps.length" class="review-evidence-list">
              <li v-for="entry in evidenceSteps" :key="entry">
                已有证据：<QuestionHtmlBlock :text="entry" typeset-text />
              </li>
            </ul>
            <ul v-if="missingSteps.length" class="review-evidence-list review-evidence-list--warning">
              <li v-for="entry in missingSteps" :key="entry">
                缺失步骤：<QuestionHtmlBlock :text="entry" typeset-text />
              </li>
            </ul>
            <ul v-if="!canReviewSteps && stepAssessments.length" class="review-step-list">
              <li v-for="step in stepAssessments" :key="`${step.partId}:${step.stepId}`" class="review-step-item">
                <strong>{{ step.partId }} {{ step.stepId }}</strong>
                <span v-if="step.score !== null"> · {{ formatScore(step.score) }} 分</span>
                <span v-if="step.achievement"> · {{ achievementLabel(step.achievement) }}</span>
                <QuestionHtmlBlock v-if="step.reason" :text="step.reason" typeset-text />
                <QuestionHtmlBlock
                  v-if="step.studentEvidence"
                  class="review-step-item__evidence"
                  :text="step.studentEvidence"
                  typeset-text
                />
                <QuestionHtmlBlock
                  v-if="step.missingOrError"
                  class="review-step-item__evidence review-step-item__evidence--warning"
                  :text="step.missingOrError"
                  typeset-text
                />
              </li>
            </ul>
            <ul v-if="candidates.length" class="review-candidate-list">
              <li v-for="(candidate, index) in candidates" :key="index">
                <strong v-if="candidate.score !== null">{{ formatScore(candidate.score) }} 分</strong>
                <span v-if="candidate.confidence !== null"> · {{ formatConfidence(candidate.confidence) }}</span>
                <QuestionHtmlBlock v-if="candidate.reason" :text="candidate.reason" typeset-text />
              </li>
            </ul>
            <p
              v-if="!evidenceSteps.length && !missingSteps.length && !candidates.length && (canReviewSteps || !stepAssessments.length)"
              class="review-scoring-section__muted"
            >暂无更多依据</p>
          </div>
        </details>

        <div v-if="riskText" class="review-scoring-section review-scoring-inspector__risk">
          <QuestionHtmlBlock :text="riskText" typeset-text />
        </div>

      </div>

      <footer class="review-scoring-inspector__footer" data-testid="scoring-footer">
        <div ref="quickBar" class="review-quick-score" data-testid="quick-score">
          <div :key="currentDraft.key" class="review-quick-score__row">
            <template v-if="currentDraft.stepScores">
              <span
                v-for="(step, index) in currentDraft.stepScores"
                :key="stepKey(step)"
                class="review-quick-score__step"
              >
                <input
                  class="review-quick-score__input"
                  :class="{ 'review-quick-score__input--invalid': quickInvalid.has(stepKey(step)), 'review-score-red': stepNeedsReview(item, step).red }"
                  :value="step.scoreText"
                  type="text"
                  inputmode="numeric"
                  :maxlength="quickStepMaxLength(step.maxScore)"
                  :aria-label="`第${index + 1}步 给分，满分${formatScore(step.maxScore)}`"
                  :aria-invalid="quickInvalid.has(stepKey(step)) ? 'true' : 'false'"
                  :title="quickInvalid.has(stepKey(step))
                    ? `请输入 0-${formatScore(step.maxScore)} 的整数`
                    : `第${index + 1}步给分，满分${formatScore(step.maxScore)}`"
                  :disabled="submitting"
                  @input="onQuickStep(step, index, $event)"
                  @keydown.enter.prevent="onQuickEnter"
                  @keydown.esc="onQuickEscape"
                  @focus="selectScore($event); onQuickStepFocus(step)"
                  @blur="onQuickStepBlur"
                  @click="selectScore"
                >
                <small>{{ stepNumber(index) }} / {{ formatScore(step.maxScore) }} <i v-if="stepNeedsReview(item, step).red" class="review-red-tag">{{ stepNeedsReview(item, step).label }}</i></small>
              </span>
            </template>
            <template v-else>
              <input
                id="teacher-score"
                data-testid="teacher-score"
                class="review-quick-score__input"
                :class="{ 'review-score-red': stepNeedsReview(item).red }"
                :value="currentDraft.scoreText"
                type="text"
                inputmode="decimal"
                :maxlength="quickStepMaxLength(item.max_score) + 1"
                aria-label="教师最终分"
                :aria-invalid="issue ? 'true' : 'false'"
                aria-describedby="teacher-score-error"
                :disabled="submitting"
                @input="onQuickTotal"
                @keydown.enter.prevent="onQuickEnter"
                @keydown.esc="onQuickEscape"
                @focus="selectScore"
                @click="selectScore"
              >
              <span class="review-quick-score__unit">/ {{ formatScore(item.max_score) }} 分</span>
            </template>
            <span class="review-quick-score__total">
              {{ currentDraft.stepScores ? '合计 ' : '' }}{{ currentDraft.scoreText || '—' }} / {{ formatScore(item.max_score) }}
            </span>
          </div>
          <div class="review-quick-score__meta">
            <ReviewShortcutGuide mode="deep" />
            <AppButton v-if="previous && !quickInvalid.size" size="small" variant="ghost" :disabled="submitting || refreshingSavedScore"
              @click="undo(); quickNotice = ''">撤销上次修改</AppButton>
            <span v-if="quickNotice" class="review-quick-score__notice" role="status">{{ quickNotice }}</span>
            <span v-if="sessionDraftCount > 0" class="review-quick-score__drafts">
              本场 {{ sessionDraftCount }} 条草稿未确认
            </span>
          </div>
        </div>
        <p v-if="issue" id="teacher-score-error" class="review-field-error">{{ issue }}</p>
        <AppButton
          variant="primary" block :loading="submitting" loading-label="正在确认评分"
          class="review-scoring-inspector__confirm"
          data-testid="confirm-single"
          :disabled="submitDisabled"
          :title="disabledReason"
          @click="submitCurrent"
        >
          {{ stayAfterConfirm ? '确认此份' : '确认此份并返回' }}
        </AppButton>
      </footer>
    </template>
  </section>
</template>
